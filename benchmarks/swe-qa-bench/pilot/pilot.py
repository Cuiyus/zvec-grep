"""Run one of the eight pilot trials using the repository's Harbor entry point."""

import argparse
import os
from pathlib import Path

from zg_bench import cli, runner


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("arm", choices=["control", "treatment"])
    parser.add_argument("task", choices=["xarray-32", "pylint-14", "conan-19", "sympy-26"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--jobs-dir", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    # The separate Harbor process imports this module from the host. Neither
    # pilot files nor file Gold are mounted into a task's searchable workspace.
    experiment_dir = str(Path(__file__).resolve().parent)
    paths = [experiment_dir, os.environ.get("PYTHONPATH")]
    os.environ["PYTHONPATH"] = os.pathsep.join(path for path in paths if path)
    runner._ZVEC_AGENT_IMPORT_PATHS["opencode"] = f"experiment_agent:{args.arm.title()}"
    return cli.main([
        "run", "swe-qa-bench", "--tier", "full", "--task", args.task,
        "--agent", "opencode", "--model", f"custom-openai/{args.model}",
        "--profile", "zvec-grep", "--n-attempts", "1", "--max-retries", "0",
        "--embedding-model", "local/potion-code-16m-v2", "--zvec-grep-package", args.package,
        "--jobs-dir", str(args.jobs_dir), "--job-name", f"{args.task}-{args.arm}",
        *(["--dry-run"] if args.dry_run else []),
    ])


if __name__ == "__main__":
    raise SystemExit(main())
