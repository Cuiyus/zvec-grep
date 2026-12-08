"""Build isolated indexes; replay each official query and score all native vectors."""
import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def command(cmd, log, *, cwd=None, env=None):
    with log.open("wb") as stream:
        subprocess.run(cmd, check=True, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)


def group_run(tasks, args):
    first = tasks[0]
    run = args.work / first["group"]
    run.mkdir(parents=True, exist_ok=True)
    root = run / "src"
    if not root.exists():
        command(["git", "-c", "core.hooksPath=/dev/null", "clone", "--local", "--no-checkout",
                 first["corpus_root"], root], run / "clone.log")
        command(["git", "-c", "core.hooksPath=/dev/null", "checkout", "--detach", first["revision"]],
                run / "checkout.log", cwd=root)
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    assert all(t["revision"] == sha and first["index_args"] == t["index_args"] for t in tasks)
    if args.prepare:
        return
    env = dict(os.environ, ZVEC_GREP_HOME=str(run / "runtime"), ZVEC_GREP_MODE="direct")
    index_args = ["--model-cache", str(args.model_cache)]
    query_args = index_args.copy()
    if args.model.startswith("local/"):
        index_args += ["--device", "cpu"]
        query_args += ["--device", "cpu"]
    else:
        assert env["ZVEC_GREP_API_KEY"] and env["ZVEC_GREP_ENDPOINT"].startswith("https://")
        index_args += ["--allow-remote", "--endpoint", env["ZVEC_GREP_ENDPOINT"]]
        query_args += ["--allow-remote"]
    if not (run / "index.ok").exists():
        command([args.zg, "--index", str(root), "--mode", "direct", "--embedding", args.model,
                 *index_args, "--fts-lang", "zh", *first["index_args"]], run / "index.log", cwd=root, env=env)
        (run / "index.ok").touch()
    print("index OK", first["group"], flush=True)
    for t in tasks:
        out = args.out / t["key"]
        out.mkdir(parents=True, exist_ok=True)
        if (out / "complete").exists():
            continue
        trace = out / "trace.jsonl"
        trace.unlink(missing_ok=True)
        command([args.zg, "--vector", t["query"], "--mode", "direct", "--refresh", "off",
                 "--preview", "full", "--limit", "10", *query_args], out / "query.log", cwd=root,
                env=dict(env, ZG_EXPERIMENT_VECTOR_TRACE=str(trace)))
        command([sys.executable, args.linear, "--library", args.library, "--index",
                 root / ".zvec-grep/index", "--trace", trace, "--out", out], out / "linear.log")
        audit = json.loads((out / "audit.json").read_text())
        traces = [json.loads(line) for line in trace.read_text().splitlines()]
        hnsw = max(traces, key=lambda x: x["depth"])
        count = sum(n for _, n in audit["native_shards"])
        for method, rows, raw in [("exact", count, "linear.jsonl.gz"),
                                  ("hnsw", len(hnsw["hnsw"]), f"hnsw-{hnsw['depth']}.jsonl.gz")]:
            command(["node", args.score, args.checkout, args.tasks, t["key"], args.model,
                     method, str(rows), out / raw, out / f"{method}.json"], out / f"{method}-score.log")
        (out / "complete").touch()
        print("query OK", t["key"], count, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("tasks", "checkout", "work", "out", "zg", "model-cache", "library", "linear", "score"):
        p.add_argument("--"+name, required=True, type=Path)
    p.add_argument("--model", required=True)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--keys", nargs="*")
    p.add_argument("--prepare", action="store_true")
    args = p.parse_args()
    groups = defaultdict(list)
    for t in json.loads(args.tasks.read_text())["tasks"]:
        if not args.keys or t["key"] in args.keys:
            groups[t["group"]].append(t)
    assert groups
    failures = []
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        futures = {pool.submit(group_run, tasks, args): group for group, tasks in groups.items()}
        for future in concurrent.futures.as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                # Avoid printing any remote credential or endpoint that may appear in subprocess args.
                print("FAILED", futures[future], type(exc).__name__, flush=True)
                failures.append(futures[future])
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
