"""Paired SWE-QA study. Harbor owns every environment, agent phase and verifier."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import importlib.metadata
import json
import os
import shlex
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.models.trial.config import TrialConfig
from harbor.models.verifier.result import VerifierResult
from harbor.trial.trial import Trial
from harbor.verifier.base import BaseVerifier
from harness_study.gateway import Gateway
from harness_study.job import (
    DATA,
    MODELS,
    NAME,
    TASKS,
    cmd,
    get,
    score,
    search_events,
    write,
)
from zg_bench.engines.registry import resolve_opencode_model

HARNESSES = ("qwen", "codex", "claude", "deepseek", "opencode")
ARMS = ("baseline", "zg")
TIMEOUT = 1800
MODULE = "harness_study.harbor_job"


def load_json(path):
    return json.loads(path.read_text())


class NativeAgent(BaseAgent):
    def __init__(self, *args, harness, profile, gateway, **kwargs):
        self.harness = harness
        self.profile = profile
        self.gateway = gateway
        super().__init__(*args, **kwargs)

    def name(self):
        return self.harness

    def version(self):
        return importlib.import_module("harness_study." + self.harness).VERSION

    async def setup(self, environment):
        result = await environment.exec(
            'test "$(id -un)" = study && test -w /out && test -d /app', user="study"
        )
        if result.return_code:
            raise RuntimeError("Harbor agent user or mount preflight failed")

    async def run(self, instruction, environment, context):
        # Harbor provides instruction.md. Send exactly those bytes to the native client.
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "prompt.txt"
            prompt.write_text(instruction)
            await environment.upload_file(prompt, "/out/prompt.txt")
        if not self.model_name:
            raise ValueError("missing model")
        command = shlex.join(
            [
                "/opt/venv/bin/python",
                "-m",
                "harness_study.inside",
                self.harness,
                self.model_name,
                self.gateway,
                self.profile,
            ]
        )
        result = await environment.exec(
            command + " > /out/client.log 2>&1", cwd="/app", user="study"
        )
        context.metadata = {
            "harness": self.harness,
            "profile": self.profile,
            "exit_code": result.return_code,
        }
        if result.return_code:
            raise RuntimeError(f"{self.harness} exited {result.return_code}")


class SelfJudge(BaseVerifier):
    def __init__(self, *, model, task_record, output, pilot, **kwargs):
        super().__init__(**kwargs)
        self.model = model
        self.task_record = task_record
        self.output = Path(output)
        self.pilot = pilot

    async def verify(self):
        answer_path = self.output / "client" / "answer.txt"
        if not answer_path.is_file() or answer_path.is_symlink():
            raise ValueError("client did not produce an answer")
        answer = answer_path.read_text().strip()
        if not answer:
            raise ValueError("model answer is empty")
        if self.pilot:
            reward = int(self.task_record["marker"] in answer)
            return VerifierResult(rewards={"marker_found": reward})
        # The reference and provider credential stay outside the agent environment.
        for attempt, delay in enumerate((0, 15, 45), start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                judged = await asyncio.to_thread(
                    score, self.model, self.task_record, answer
                )
                judged["verifier_attempt"] = attempt
                break
            except Exception:
                if attempt == 3:
                    raise
        write(self.output / "judge.json", judged)
        return VerifierResult(rewards={"score": judged["total"]})


@contextmanager
def study_network():
    network = "harbor-zg-" + uuid.uuid4().hex[:12]
    cmd("docker", "network", "create", "--internal", network)
    try:
        details = json.loads(get("docker", "network", "inspect", network))[0]
        if not details["Internal"]:
            raise RuntimeError("trial network must be internal")
        yield network, details["IPAM"]["Config"][0]["Gateway"]
    finally:
        cmd("docker", "network", "rm", network)


def task_images(harness, task, work):
    """Both profiles use the same frozen checkout; only the zg image has an index."""
    source = work / "source"
    source.mkdir()
    cmd("git", "init", "-q", str(source))
    if "repository_commit" in task:
        cmd(
            "git",
            "fetch",
            "-q",
            "--depth=1",
            task["repository_url"],
            task["repository_commit"],
            cwd=source,
        )
        cmd("git", "checkout", "-q", "--detach", "FETCH_HEAD", cwd=source)
        if get("git", "rev-parse", "HEAD", cwd=source) != task["repository_commit"]:
            raise RuntimeError("incorrect repository revision")
    else:
        (source / "lookup.py").write_text(
            "def benchmark_index_marker():\n    return " + repr(task["marker"]) + "\n"
        )
    images = {}
    for arm in ARMS:
        base = f"harbor-study-{harness}:{arm}"
        recipe = f"FROM {base}\nCOPY --chown=study:study source/ /app/\n"
        if arm == "zg":
            shutil.copy2(DATA / "index.ignore", work / "index.ignore")
            recipe += (
                "COPY --chown=study:study index.ignore /app/.zg-bench-index.ignore\n"
                "RUN zg --index --embedding local/potion-code-16m-v2 --ignore-file .zg-bench-index.ignore"
                " && zg --status --check-ready\n"
            )
        (work / "Dockerfile").write_text(recipe)
        tag = f"harbor-trial-{harness}-{task['task_slug']}:{arm}"
        cmd("docker", "build", "-t", tag, str(work))
        images[arm] = {
            "client_tag": base,
            "tag": tag,
            "client_image": image_id(base),
            "task_image": image_id(tag),
        }
    return images


def image_id(tag):
    return get("docker", "image", "inspect", tag, "--format", "{{.Id}}")


def make_task(path, task, image, network, pilot):
    env = path / "environment"
    env.mkdir(parents=True)
    (path / "instruction.md").write_text(task["question"])
    (path / "task.toml").write_text(
        'version = "1.0"\n[agent]\nuser = "study"\n'
        f"timeout_sec = {600 if pilot else TIMEOUT}\n[verifier]\ntimeout_sec = 1200\n"
        f"[environment]\ndocker_image = {json.dumps(image)}\n"
    )
    # Harbor's task environment uses a dedicated internal Docker bridge. The host
    # gateway on that bridge is the only route to the model service.
    (env / "docker-compose.yaml").write_text(
        json.dumps(
            {
                "services": {
                    "main": {
                        # As in the standard SWE-QA runner, reap the installer daemon
                        # after it exits and forward Docker stop signals to the keepalive.
                        "init": True,
                        "networks": ["default"],
                        "pull_policy": "never",
                    }
                },
                "networks": {"default": {"external": True, "name": network}},
            }
        )
    )
    (path / "tests").mkdir()
    # Harbor validates the standard task layout even for a custom verifier.
    (path / "tests" / "test.sh").write_text(
        "#!/bin/sh\nexit 1  # grading uses SelfJudge\n"
    )


def validate_report(report, info, calls, rewards, client, task, pilot):
    if report["harbor_error"]:
        return report["harbor_error"]
    if report["request_models"] != [report["model"]] or not report["response_models"]:
        return "missing model evidence"
    if any(m.casefold() != report["model"] for m in report["response_models"]):
        return "unexpected provider model"
    if info.get("version") != report["version"] or info.get("agent_seconds") is None:
        return "incomplete native client evidence"
    if (
        not (client / "answer.txt").is_file()
        or (client / "prompt.txt").read_text() != task["question"]
    ):
        return "missing answer or changed question"
    audit_path = client / "installer.json"
    if not audit_path.is_file():
        return "missing installer evidence"
    audit = load_json(audit_path)
    if audit.get("target") != report["harness"]:
        return "wrong installer target"
    if report["profile"] == "baseline":
        exposed = report["tools_advertised"] + [c["name"] for c in report["tool_calls"]]
        if (
            not (info.get("zg_cli_absent") and info.get("zg_index_absent"))
            or audit.get("ran") is not False
            or calls
            or any("zvec_grep" in name.casefold() for name in exposed)
        ):
            return "baseline isolation failed"
    elif (
        NAME not in info.get("setup_catalog", [])
        or audit.get("ran") is not True
        or audit.get("exit_code") != 0
        or audit.get("server_name") != "zvec_grep"
        or not audit.get("guidance_sha256")
    ):
        return "missing official installer or live MCP catalog evidence"
    if (
        report["profile"] == "zg"
        and report["harness"] == "qwen"
        and audit["server"].get("alwaysLoadTools") is not True
    ):
        return "Qwen official MCP entry is missing alwaysLoadTools"
    if pilot:
        if (
            rewards.get("marker_found") != 1
            or not report["tool_calls"]
            or not report["usage_complete"]
        ):
            return "pilot failed native repository marker or token accounting"
        discoverable = any(
            NAME in name or "toolsearch" in name.lower().replace("_", "")
            for name in report["tools_advertised"]
        )
        if report["profile"] == "zg" and (
            NAME not in info.get("first_client_catalog", [])
            or not report["installer_guidance_present"]
            or not (report["adopted"] or discoverable)
        ):
            return "pilot could not verify client discovery of zg search"
        if (
            report["profile"] == "zg"
            and report["harness"] == "qwen"
            and not any(NAME in name for name in report["first_tool_catalog"])
        ):
            return (
                "Qwen installer failed to expose zg in the first tool-bearing request"
            )
    elif rewards.get("score") is None:
        return "missing Harbor self-judge result"
    return None


async def run_trial(
    harness, model, task, arm, repeat, network, bridge, image, work, out, pilot
):
    out.mkdir(parents=True, exist_ok=False)
    client = out / "client"
    client.mkdir(mode=0o777)
    client.chmod(0o777)
    taskdir = work / "tasks" / arm
    if not taskdir.exists():
        make_task(taskdir, task, image["tag"], network, pilot)
    runtime = resolve_opencode_model("custom-openai/" + model, require_credentials=True)
    trace_name = f"{harness}-{task['task_slug']}-{arm}-{repeat}"
    with Gateway(
        model, runtime.configuration.base_url, runtime.api_key, out, bind_host=bridge
    ) as gateway:
        config = TrialConfig.model_validate(
            {
                "task": {"path": taskdir},
                "trials_dir": work / "trials",
                "trial_name": trace_name,
                "environment": {
                    "type": "docker",
                    "mounts": [
                        {"type": "bind", "source": str(client), "target": "/out"}
                    ],
                },
                "agent": {
                    "import_path": MODULE + ":NativeAgent",
                    "model_name": model,
                    "kwargs": {
                        "harness": harness,
                        "profile": arm,
                        "gateway": gateway.base_url,
                    },
                },
                "verifier": {
                    "import_path": MODULE + ":SelfJudge",
                    "kwargs": {
                        "model": model,
                        "task_record": task,
                        "output": str(out),
                        "pilot": pilot,
                    },
                },
            }
        )
        trial = await Trial.create(config)
        result = await trial.run()
    shutil.copytree(trial.paths.trial_dir, out / "harbor")
    rows = sorted(
        search_events(out / "gateway.jsonl"), key=lambda row: row["start_time"]
    )
    catalogs = [row["catalog"] for row in rows if row["catalog"]]
    metrics = gateway.metrics()
    info_path = client / "agent.json"
    info = load_json(info_path) if info_path.is_file() else {}
    events = search_events(client / "mcp.jsonl")
    calls = [e for e in events if e.get("name") == NAME]
    rewards = result.verifier_result.rewards if result.verifier_result else {}
    report = dict(
        harness=harness,
        model=model,
        profile=arm,
        trial=repeat,
        task=task["task_slug"],
        stage="pilot" if pilot else "full",
        candidate=os.environ["GITHUB_SHA"],
        **image,
        version=trial.agent.version(),
        harbor_version=importlib.metadata.version("harbor"),
        harbor_trial_id=str(result.id),
        harbor_trial_name=result.trial_name,
        harbor_error=result.exception_info.exception_type
        if result.exception_info
        else None,
        run=os.environ["GITHUB_RUN_ID"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
        repository_commit=task.get("repository_commit"),
        question_sha256=hashlib.sha256(task["question"].encode()).hexdigest(),
        endpoint_sha256=hashlib.sha256(
            runtime.configuration.base_url.rstrip("/").encode()
        ).hexdigest(),
        installer_guidance_present=any(
            row["installer_guidance_present"] for row in rows
        ),
        first_request_catalog=rows[0]["catalog"] if rows else [],
        first_tool_catalog=catalogs[0] if catalogs else [],
        score=rewards.get("score"),
        agent_seconds=info.get("agent_seconds"),
        search_calls=calls,
        adopted=any(e["outcome"] in ("hits", "no_matches") for e in calls),
        **metrics,
    )
    report["error"] = validate_report(
        report, info, events, rewards, client, task, pilot
    )
    write(out / "report.json", report)
    print(f"{trace_name}: {report['error'] or 'verified'}", flush=True)
    return report["error"] is None


async def run(args):
    pilot = args.stage == "pilot"
    if pilot:
        marker = "repo-" + uuid.uuid4().hex
        task = {"task_slug": "pilot", "marker": marker, "question": ""}
    else:
        task = TASKS[args.shard]
    repeats = [int(x) for x in args.trials.split(",")]
    if len(repeats) != len(set(repeats)) or set(repeats) - {1, 2, 3}:
        raise ValueError("invalid trial selection")
    if pilot:
        repeats = [1]
    with tempfile.TemporaryDirectory() as tmp, study_network() as (network, bridge):
        work = Path(tmp)
        context = work / "image-context"
        context.mkdir()
        images = task_images(args.harness, task, context)
        succeeded = True
        for repeat in repeats:
            offset = (
                repeat
                + args.shard
                + MODELS.index(args.model)
                + HARNESSES.index(args.harness)
            ) % 2
            for arm in ARMS[:: 1 if offset == 0 else -1]:
                if pilot:
                    hint = (
                        "For this connectivity check, first call the registered "
                        "zvec_grep_search MCP tool to search for the function. "
                        if arm == "zg"
                        else "Use the available native repository tools. "
                    )
                    task["question"] = hint + (
                        "Find the function that returns this repository's unique verification "
                        "string. Return the exact string from its implementation."
                    )
                out = (
                    args.out.resolve()
                    / args.model
                    / task["task_slug"]
                    / str(repeat)
                    / arm
                )
                try:
                    ok = await run_trial(
                        args.harness,
                        args.model,
                        task,
                        arm,
                        repeat,
                        network,
                        bridge,
                        images[arm],
                        work,
                        out,
                        pilot,
                    )
                except Exception as exc:  # noqa: BLE001 - preserve independent trial slots
                    out.mkdir(parents=True, exist_ok=True)
                    write(
                        out / "runner-error.json",
                        {"error": type(exc).__name__, "detail": str(exc)},
                    )
                    print(
                        f"{args.harness}/{task['task_slug']}/{repeat}/{arm} failed: {type(exc).__name__}",
                        flush=True,
                    )
                    ok = False
                succeeded = ok and succeeded
        return succeeded


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("pilot", "full"))
    parser.add_argument("harness", choices=HARNESSES)
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--shard", type=int, choices=range(19), default=0)
    parser.add_argument("--trials", default="1,2,3")
    parser.add_argument("--out", type=Path, required=True)
    if not asyncio.run(run(parser.parse_args())):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
