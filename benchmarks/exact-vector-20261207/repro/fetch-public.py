"""Prepare only the pinned public SWE-QA/Quarry snapshots for the exact-rank experiment."""
import argparse
import concurrent.futures
import hashlib
import json
import re
import subprocess
from pathlib import Path


SOURCE = "7396e17a1252664e1a0b76bc137aea81266215f8"
LOCKS = {
    "data/source.lock.json": "c1352c5659d7511e1decfdbb357c90697e9f43f85f46a9b316041dee2d2a223b",
    "expansion/data/quarry20.json": "2a927ed28942debd24491b6b1421aec139aa04e940743744021d13e8d0645bcb",
}


def git(directory, *args):
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=", "-C", directory, *args],
        text=True,
    ).strip()


def snapshots(checkout):
    if git(checkout, "rev-parse", "HEAD") != SOURCE:
        raise ValueError("unexpected zg source commit")
    locks = []
    for rel, digest in LOCKS.items():
        content = (checkout / "benchmarks/zg-retrieval" / rel).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"benchmark lock has changed: {rel}")
        locks.append(json.loads(content))
    swe, quarry = locks
    selected = {}
    for r in swe["repositories"]:
        group = r["repository"].replace("/", "__")
        selected["sweqa", group] = (r["repository"], r["commit"], group)
    for i, t in enumerate(quarry["tasks"], 1):
        group = f"task-{i}"
        slug = t["repository"].replace("/", "__") + "__" + group
        selected["quarry", group] = (t["repository"], t["revision"], slug)
    if len(selected) != 31:
        raise ValueError("expected 11 SWE-QA repos and 20 Quarry preimages")
    return selected


def materialize(root, key, record):
    suite, _ = key
    repository, revision, slug = record
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("invalid locked repository or revision")
    path = root / suite / slug
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").is_dir():
        git(path, "init", "--quiet")
    present = subprocess.run(["git", "-C", path, "cat-file", "-e", revision + "^{commit}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if present.returncode:
        git(path, "fetch", "--quiet", "--no-tags", "--depth=1",
            "https://github.com/" + repository + ".git", revision)
    git(path, "checkout", "--quiet", "--detach", revision)
    if git(path, "rev-parse", "HEAD") != revision or git(path, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"pinned source verification failed: {repository}")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--tasks", type=Path, help="validated 40-query manifest from prepare.mjs")
    parser.add_argument("--output", type=Path, help="write a relocated manifest for one job")
    parser.add_argument("--suite", choices=("sweqa", "quarry"))
    parser.add_argument("--shard", type=int, choices=range(4))
    parser.add_argument("--phase", choices=("pilot", "remaining"))
    args = parser.parse_args()
    partial = [args.tasks, args.output, args.suite, args.shard]
    if any(v is not None for v in partial) and any(v is None for v in partial):
        parser.error("use --tasks, --output, --suite and --shard together")
    selected = snapshots(args.checkout)
    if args.suite:
        selected = dict([item for item in selected.items() if item[0][0] == args.suite][args.shard::4])
    if args.phase:
        selected = {k:v for k,v in selected.items() if (k == ("sweqa", "psf__requests")) == (args.phase == "pilot")}
        if not selected:
            raise ValueError("empty pilot or remaining group")
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        futures = {k: pool.submit(materialize, args.root.resolve(), k, r) for k, r in selected.items()}
        paths = {k: future.result() for k, future in futures.items()}
    if args.output:
        manifest = json.loads(args.tasks.read_text())
        tasks = []
        for t in manifest["tasks"]:
            key = t["suite"], t["group"]
            if key not in selected:
                continue
            repo, revision, _ = selected[key]
            if (repo, revision) != (t["repository"], t["revision"]):
                raise ValueError(f"task does not match the locked input: {t['key']}")
            tasks.append(dict(t, corpus_root=str(paths[key])))
        if {t["group"] for t in tasks} != {k[1] for k in selected}:
            raise ValueError("incomplete shard")
        args.output.write_text(json.dumps(dict(manifest, tasks=tasks)) + "\n")
    print(f"Checked {len(paths)} pinned public source trees.")


if __name__ == "__main__":
    main()
