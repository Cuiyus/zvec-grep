"""Plan a Harbor pilot or a subset of its fixed paired experiment."""

import json
import os
import subprocess
from pathlib import Path

HARNESSES = ("qwen", "codex", "claude", "deepseek", "opencode")
MODELS = ("qwen3.8-max", "glm-5.2", "qwen4-max", "qwen3.7-max")
SELECTION = Path("benchmarks/swe-qa-bench/zg_bench/swe_qa/data/selection.json")


def verify_pilot(run_id, repository, revision):
    if not run_id.isdecimal():
        raise ValueError("image_run must identify a successful Harbor pilot")
    command = ["gh", "api", f"repos/{repository}/actions/runs/{int(run_id)}"]
    run = json.loads(subprocess.check_output(command))
    if not (
        run["head_sha"] == revision
        and run["path"] == ".github/workflows/swe-qa-bench.yml"
        and run["display_title"] == "Harbor study / pilot / all"
        and run["event"] == "workflow_dispatch"
        and run["conclusion"] == "success"
    ):
        raise ValueError(f"Run {run_id} is not a successful Harbor pilot at {revision}")


def select_shards(value, task_count):
    if value == "all":
        return list(range(task_count))
    indexes = []
    for part in value.split(","):
        first, dash, last = part.strip().partition("-")
        first = int(first)
        last = int(last) if dash else first
        if not 0 <= first <= last < task_count:
            raise ValueError(f"Invalid shard: {part}")
        indexes.extend(range(first, last + 1))
    if len(set(indexes)) != len(indexes):
        raise ValueError("Duplicate shards in selection")
    return indexes


def plan(env):
    harness, model = env["HARNESS"], env["ONE_MODEL"]
    trial_numbers = env["TRIALS"].split(",")
    if not set(trial_numbers) <= {"1", "2", "3"} or len(trial_numbers) != len(
        set(trial_numbers)
    ):
        raise ValueError("Select distinct trial numbers from 1,2,3")
    if env["STAGE"] == "pilot":
        if (
            harness != "all"
            or model
            or env["IMAGE_RUN"]
            or env["SHARDS"] != "all"
            or env["TRIALS"] != "1,2,3"
        ):
            raise ValueError("A pilot must check all five clients and four models")
        rows = [
            {"harness": h, "model": MODELS[(i + j) % len(MODELS)], "shard": 0}
            for j in range(len(MODELS))
            for i, h in enumerate(HARNESSES)
        ]
        return rows, "1"
    if env["STAGE"] != "full" or harness not in HARNESSES:
        raise ValueError("Select a single supported client for a full run")
    if model and model not in MODELS:
        raise ValueError(f"Unknown model: {model}")
    verify_pilot(env["IMAGE_RUN"], env["GITHUB_REPOSITORY"], env["GITHUB_SHA"])
    tasks = [
        t["task_id"]
        for t in json.loads(SELECTION.read_text())["tasks"]
        if t["task_id"] != "astropy:38"
    ]
    if len(tasks) != 19 or len(set(tasks)) != 19:
        raise ValueError("Expected the 19 distinct study tasks")
    rows = [
        {"harness": harness, "model": m, "shard": index}
        for index in select_shards(env["SHARDS"], len(tasks))
        for m in ([model] if model else MODELS)
    ]
    return rows, ",".join(trial_numbers)


if __name__ == "__main__":
    rows, trials = plan(os.environ)
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print("matrix=" + json.dumps({"include": rows}), file=out)
        print("trials=" + trials, file=out)
