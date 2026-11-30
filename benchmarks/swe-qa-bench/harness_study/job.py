"""Run isolated SWE-QA trials with provider accounting and independent MCP observations."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from harness_study.gateway import Gateway
from zg_bench.engines.judge import default_completion, judge_candidate
from zg_bench.engines.registry import resolve_opencode_model

BENCH = Path(__file__).resolve().parents[1]
STUDY = BENCH / "harness_study"
DATA = BENCH / "zg_bench/swe_qa/data"
MODELS = ("glm-5.2", "qwen3.7-max", "qwen3.8-max", "qwen4-max")
HARNESSES = ("qwen", "codex", "claude", "deepseek", "pi")
CANDIDATE = "583836e3058d80f447eb8bcd7d3336c9790b7d2c"
NAME = "zvec_grep_search"
REFERENCES = {v["task_id"]:v for v in json.loads((DATA/"references.json").read_text())["references"]}
TASKS = [t for t in json.loads((DATA/"selection.json").read_text())["tasks"] if t["task_id"] != "astropy:38"]
assert len(TASKS) == 19


def get(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def cmd(*args, cwd=None, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, **kwargs)


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def image(harness):
    return "harness-study-" + harness


def build_client(harness, package_dir):
    with tempfile.TemporaryDirectory() as tmp:
        build = Path(tmp)
        shutil.copytree(STUDY, build / "harness_study", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(package_dir / "candidate.tgz", build / "candidate.tgz")
        cmd("docker", "build", "--build-arg", f"HARNESS={harness}", "-f", str(build/"harness_study/Dockerfile"),
            "-t", image(harness), str(build))


def build_task(harness, task, tmp, *, baseline=False):
    source = tmp / "source"
    source.mkdir()
    if task.get("repository"):
        cmd("git", "init", "-q", str(source))
        cmd("git", "fetch", "-q", "--depth=1", task["repository_url"], task["repository_commit"], cwd=source)
        cmd("git", "checkout", "-q", "--detach", "FETCH_HEAD", cwd=source)
        assert get("git","rev-parse","HEAD",cwd=source) == task["repository_commit"]
    else:
        (source / "lookup.py").write_text("def benchmark_index_marker():\n    return " + repr(task["marker"]) + "\n")
        cmd("git","init","-q",str(source))
    dockerfile = f"FROM {image(harness)}\nCOPY --chown=study:study source/ /app/\n"
    if not baseline:
        shutil.copy2(DATA / "index.ignore", source / ".zg-bench-index.ignore")
        dockerfile += ("RUN zg --index --embedding local/potion-code-16m-v2 --ignore-file .zg-bench-index.ignore"
                       " && zg --status --check-ready\n")
    (tmp / "Dockerfile").write_text(dockerfile)
    tag = f"study-task-{task['task_slug']}"
    cmd("docker","build","-t",tag, str(tmp))
    return tag


def score(model, task, answer):
    ref = REFERENCES[task["task_id"]]
    runtime = resolve_opencode_model("custom-openai/"+model, require_credentials=True)
    return judge_candidate(completion_fn=default_completion(), api_key=runtime.api_key,
        api_base=runtime.configuration.base_url, question=ref["question"], reference=ref["reference_answer"],
        candidate=answer, attempts=3, model=model)


def search_events(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def trial(harness, model, task, trial_num, tag, network, bridge, out, pilot=False, *, baseline=False):
    # A fresh container gives each trial a clean HOME, client session and writable repository.
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o777)
    (out/"prompt.txt").write_text(task["question"])
    runtime = resolve_opencode_model("custom-openai/"+model, require_credentials=True)
    name = "study-"+uuid.uuid4().hex[:18]
    manifest = dict(harness=harness, model=model, task=task["task_slug"], trial=trial_num,
                    candidate=CANDIDATE, code=os.environ.get("GITHUB_SHA"), run=os.environ.get("GITHUB_RUN_ID"),
                    attempt=os.environ.get("GITHUB_RUN_ATTEMPT"), image=get("docker","image","inspect",image(harness),"--format","{{.Id}}"))
    if baseline:
        manifest.update(
            profile="baseline",
            source_image=get("docker", "image", "inspect", image(harness), "--format",
                             '{{index .Config.Labels "org.zvec.study.source-image"}}'),
            repository_url=task.get("repository_url"),
            repository_commit=task.get("repository_commit"),
        )
        if pilot:
            manifest["pilot_marker"] = task["marker"]
    profile_args = ["baseline"] if baseline else []
    gate_error = None
    with Gateway(model, runtime.configuration.base_url, runtime.api_key, out, bind_host=bridge) as gate:
        try:
            with (out/"client.log").open("w") as log:
                cmd("docker","run","--name",name,"--init","--network",network,"-v",str(out.resolve())+":/out",
                    tag,"python","-m","harness_study.inside",harness,model,gate.base_url,*profile_args,
                    timeout=600 if pilot else 1820, stdout=log, stderr=subprocess.STDOUT)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as e:
            gate_error=type(e).__name__
        finally:
            subprocess.run(["docker","rm","-f",name],capture_output=True)
    metrics=gate.metrics()
    events=search_events(out/"mcp.jsonl")
    calls=[e for e in events if e.get("name")==NAME]
    offered=any(NAME in e.get("catalog",()) for e in events)
    answer=(out/"answer.txt").read_text() if (out/"answer.txt").exists() else ""
    report={**manifest, **metrics, "client_listed_search":offered, "search_calls":calls,
            "adopted":any(c["outcome"] in ("hits","no_matches") for c in calls)}
    if (out/"agent.json").exists():
        report.update(json.loads((out/"agent.json").read_text()))
    error = gate_error
    if "provider_http_401" in metrics["errors"] or "provider_http_403" in metrics["errors"]:
        error = "model provider rejected access"
    report["mcp_catalog_verified"] = NAME in report.get("setup_catalog", [])
    if baseline:
        observed_tools = metrics["tools_advertised"] + [c["name"] for c in metrics["tool_calls"]]
        zg_tools = [name for name in observed_tools if "zvec_grep" in name.lower() or "mcp__zg" in name.lower()]
        report["baseline_verified"] = (
            report.get("zg_cli_absent") is True and report.get("zg_index_absent") is True
            and report.get("setup_catalog") == [] and report.get("mcp_events") == 0
            and not events and not zg_tools
        )
        setup_verified = report["baseline_verified"]
    else:
        setup_verified = report["mcp_catalog_verified"]
    if not error and (not answer or not setup_verified or metrics["request_models"]!=[model] or not metrics["response_models"]):
        error="incomplete answer, catalog, or provider model evidence"
    if not error and any(m.casefold() != model.casefold() for m in metrics["response_models"]):
        error = "provider returned an unverified model ID"
    if not error and not metrics["usage_complete"]:
        error="provider usage incomplete"
    if not error and pilot:
        if task["marker"] not in answer:
            error = "pilot did not return the repository marker"
        elif baseline and not metrics["tool_calls"]:
            error = "baseline pilot did not call a native tool"
        elif not baseline and not report["adopted"]:
            error = "pilot did not make a successful zg search"
    report["error"]=error
    write(out/"report.json",report)
    if error:
        print(f"{harness} {model} {task['task_slug']} {trial_num} failed: {error}",flush=True)
        return False
    if not pilot:
        for delay in (0,30,90):
            if delay: time.sleep(delay)
            try:
                report["judge"]=score(model,task,answer)
                break
            except Exception as exc:
                report["judge_error"]=str(exc)[:300]
        if "judge" in report:
            report.pop("judge_error",None)
        write(out/"report.json",report)
    print(f"verified {harness} {model} {task['task_slug']} {trial_num}",flush=True)
    return pilot or "judge" in report


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("mode",choices=("build","pilot","full"));ap.add_argument("harness",choices=HARNESSES)
    ap.add_argument("--model",choices=MODELS);ap.add_argument("--package-dir",type=Path)
    ap.add_argument("--shard",type=int,default=0);ap.add_argument("--tasks",default="");ap.add_argument("--trials",default="1,2,3")
    ap.add_argument("--out",type=Path,default=Path("output"))
    ap.add_argument("--baseline", action="store_true", help="Run the native client without zg")
    args=ap.parse_args()
    if args.mode=="build":
        build_client(args.harness,args.package_dir)
        return
    pilot=args.mode=="pilot"
    models=(args.model,) if args.model else MODELS
    if args.baseline:
        if not 0 <= args.shard < len(TASKS):
            ap.error("baseline shard is the zero-based task index")
        tasks = [TASKS[args.shard]]
    else:
        tasks = TASKS[args.shard::4]
    if args.tasks:
        slugs=args.tasks.split(",")
        tasks=[t for t in TASKS if t["task_slug"] in slugs]
        assert {t["task_slug"] for t in tasks}==set(slugs)
    numbers=[int(i) for i in args.trials.split(",")]
    assert len(numbers)==len(set(numbers)) and set(numbers)<={1,2,3}
    if pilot:
        marker="zg-verified-"+uuid.uuid4().hex[:12]
        question = ("Use the available native tools to find benchmark_index_marker in the repository. "
                    "Return the exact string that this function returns.") if args.baseline else (
                    "Use the available zg MCP search tool to look up benchmark_index_marker in the indexed repository. "
                    "Return the exact string that this function returns.")
        tasks = [dict(task_slug="pilot", marker=marker, question=question)]
        numbers=[1]
    failures=[]
    network="sweqa-"+uuid.uuid4().hex[:10]
    cmd("docker","network","create","--internal",network)
    try:
        bridge=get("docker","network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}",network)
        for task in tasks:
            with tempfile.TemporaryDirectory() as temp:
                tag=build_task(args.harness,task,Path(temp),baseline=args.baseline)
            try:
                for model in models:
                    for num in numbers:
                        out=args.out / model / task["task_slug"] / str(num)
                        if not trial(args.harness,model,task,num,tag,network,bridge,out,pilot,baseline=args.baseline):
                            failures.append((model,task["task_slug"],num))
            finally:
                cmd("docker","image","rm",tag)
    finally:
        cmd("docker","network","rm",network)
    if failures:raise SystemExit(f"failed trials: {failures}")
if __name__=="__main__":main()
