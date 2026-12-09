"""Apply the suite's standard trial validation and judge to one pilot arm."""

import argparse
import json
from pathlib import Path

from zg_bench.engines.judge import default_completion, judge_candidate
from zg_bench.engines.registry import resolve_opencode_model
from zg_bench.swe_qa.collect import _completed_job, _profile_result, _select_trials
from zg_bench.swe_qa.pairs import load_references


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("arm", choices=["control", "treatment"])
    parser.add_argument("task")
    parser.add_argument("--model", required=True)
    parser.add_argument("--jobs-dir", required=True, type=Path)
    parser.add_argument("--references", required=True, type=Path)
    args = parser.parse_args()
    job = args.jobs_dir / f"{args.task}-{args.arm}"
    _completed_job(job, expected_trials=1)
    [(trial_dir, result)] = _select_trials(job, args.task, expected_trials=1)
    trial = _profile_result(
        profile="zvec-grep", job_dir=job, trial_dir=trial_dir, result=result, trial_index=1,
    )
    configured_model = result["config"]["agent"]["model_name"]
    if configured_model.split("/")[-1] != args.model:
        raise ValueError(f"Execution model {configured_model!r} differs from {args.model!r}")
    runtime = resolve_opencode_model(args.model, require_credentials=True)
    reference = load_references(args.references)[args.task]
    destination = job / "pilot-score.json"
    if destination.exists():
        raise FileExistsError(destination)
    judge = judge_candidate(
        completion_fn=default_completion(), api_key=runtime.api_key,
        api_base=runtime.configuration.base_url, question=reference["question"],
        reference=reference["reference_answer"], candidate=trial["answer"],
        model=args.model, attempts=3,
    )
    output = {"arm": args.arm, "task": args.task, "trial": trial, "judge": judge}
    temp = destination.with_suffix(".tmp")
    temp.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n")
    temp.replace(destination)
    print(f"{args.task} {args.arm} {judge['total']}/100")


if __name__ == "__main__":
    main()
