"""Freeze a 30-query extension of the pinned Quarry preimage pilot.

Run from a zvec-grep checkout, passing --corpus to reuse the original 20
pristine benchmark Git checkouts. Missing versions are fetched by commit.
All JSON outputs, the raw labels and reports belong outside the corpus.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

OUT = Path(__file__).resolve().parent / "quarry"
LOCK = Path("benchmarks/zg-retrieval/expansion/data/quarry20.json")
SELECTION = (
    "Include every other eligible preimage query on the original 20 snapshots, "
    "in original snapshot order then query ID. For each language missing from "
    "that set in ascending language order, choose the lexicographically first "
    "(repository, preimage revision) in the original repositories with exactly "
    "four eligible queries. Keep all four in query ID order. A query must be "
    "in the test split and have nonempty positive units all in the indexed "
    "source extension. No ranking or retrieval results are used."
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(filename, value):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    filename = OUT / filename
    if not filename.exists():
        filename.write_bytes(data)
    if filename.read_bytes() != data:
        raise ValueError(f"Frozen data changed: {filename}")
    return sha(data)


def source(base, name, expected):
    file = OUT / "raw" / name
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        url = f"{base['source_url']}/resolve/{base['source_revision']}/data/{name}"
        data = subprocess.check_output(["curl", "-fsSL", "--retry", "3", url])
        assert sha(data) == expected
        file.write_bytes(data)
    data = file.read_bytes()
    assert sha(data) == expected, name
    rows = [json.loads(line) for line in data.splitlines()]
    records = {row["query_id"]: row for row in rows}
    assert len(records) == len(rows)
    return records


def select(base):
    queries = source(base, "queries.jsonl", base["queries_sha256"])
    gold = source(base, "gold-preimage.jsonl", base["gold_preimage_sha256"])
    originals = {row["id"]: row for row in base["tasks"]}
    for key, task in originals.items():
        assert queries[key]["query"] == task["query"]
        assert gold[key]["positive_units"] == task["positive_units"]
    languages = {t["repository"]: t["language"] for t in originals.values()}
    extensions = {t["language"]: Path(t["positive_units"][0]["path"]).suffix
                  for t in originals.values()}
    groups = collections.defaultdict(list)
    for key, row in gold.items():
        repo = row["repo"].replace("__", "/")
        if (key in originals or repo not in languages or row["split"] != "test"
                or row["image_stage"] != "preimage"):
            continue
        language = languages[repo]
        units = row["positive_units"]
        if not units or any(Path(u["path"]).suffix != extensions[language] for u in units):
            continue
        q = queries[key]
        assert all(q[item] == row[item] for item in
                   ("revision", "repo", "task_id", "query", "image_stage", "split"))
        assert row["image_stage"] == "preimage"
        assert all(u["revision"] == row["revision"] and u["image_stage"] == "preimage"
                   for u in units)
        groups[repo, row["revision"]].append(dict(
            id=key, source_task_id=q["task_id"], query=q["query"],
            revision=q["revision"], positive_units=units,
            repository=repo, language=language))
    existing = {(v["repository"], v["revision"]): index
                for index, v in enumerate(base["tasks"], 1)}
    selected = {key: index for key, index in existing.items() if key in groups}
    for lang in sorted(set(extensions) - {languages[repo] for repo, _ in selected}):
        key = min(k for k, g in groups.items() if languages[k[0]] == lang
                  and k not in existing and len(g) == 4)
        selected[key] = 1 + max(len(existing), max(selected.values()))
    tasks = []
    corpora = {}
    for (repo, revision), number in selected.items():
        folder = f"{repo.replace('/', '__')}__task-{number}"
        for q in sorted(groups[repo, revision], key=lambda t: t["id"]):
            tasks.append(q)
            corpora[q["id"]] = dict(
                id=f"task-{number}", directory=folder, repository=repo,
                revision=revision, extension=extensions[q["language"]][1:],
                reused=number <= len(existing))
    assert len(tasks) == len(corpora) == 30
    assert len({q["query"] for q in tasks}) == 30
    assert not {q["query"] for q in tasks} & {q["query"] for q in originals.values()}
    return dict(base, suite="quarry30", selection=SELECTION, tasks=tasks), corpora


def checkout(root, spec):
    repo = spec["repository"]
    rev = spec["revision"]
    assert re.fullmatch(r"[\w.-]+/[\w.-]+", repo)
    assert re.fullmatch(r"[0-9a-f]{40}", rev)
    folder = root / spec["directory"]
    if not folder.exists() or not (folder / ".git").exists():
        folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--quiet", str(folder)], check=True)
    def git(*args, check=True):
        return subprocess.run(
            ["git", "-C", str(folder), "-c", "core.hooksPath=/dev/null", *args],
            check=check, stdout=subprocess.PIPE, text=True,
            env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0"))
    head = git("rev-parse", "--verify", "--quiet", "HEAD", check=False)
    if head.returncode:
        assert not any(p.name != ".git" for p in folder.iterdir()), folder
        git("fetch", "--quiet", "--depth=1", f"https://github.com/{repo}.git", rev)
        git("checkout", "--quiet", "--detach", rev)
    assert git("rev-parse", "HEAD").stdout.strip() == rev
    status = git("status", "--porcelain", "--untracked-files=all", "--",
                 ".", ":(exclude).zvec-grep").stdout
    assert not status, (folder, status[:160])
    print("verified", spec["id"], repo, rev[:8], flush=True)
    return folder.resolve()


def verify(task, root):
    files, targets, seen = {}, [], set()
    for unit in task["positive_units"]:
        name = unit["path"]
        path = (root / name).resolve()
        assert root in path.parents and path.is_file()
        raw = path.read_bytes()
        raw.decode("utf8")
        files[name] = dict(path=name, bytes=len(raw), sha256=sha(raw))
        lines = raw.split(b"\n")
        a, b = unit["start_line"], unit["end_line"]
        assert 1 <= a <= b <= len(lines)
        span = b"\n".join(lines[a - 1:b])
        trimmed = span.strip()
        assert trimmed and (name, a, b) not in seen
        seen.add((name, a, b))
        assert unit["symbol"] in trimmed.decode(), (name, a, b, unit["symbol"])
        start = sum(len(t) + 1 for t in lines[:a - 1]) + len(span) - len(span.lstrip())
        end = start + len(trimmed)
        assert raw[start:end] == trimmed
        targets.append(dict(
            source_id=unit["unit_key"], path=name, start_line=a, end_line=b,
            start_byte=start, end_byte=end, sha256=sha(trimmed),
            reason=f"Published {unit['relevance'].lower()} function target: {unit['fqmn']}."))
    return dict(files=list(files.values()), targets=targets, unresolved=[])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--corpus", type=Path, help="Original 20 cached checkouts")
    parser.add_argument("--select-only", action="store_true")
    options = parser.parse_args()
    lock, corpora = select(json.loads(options.lock.read_bytes()))
    lock_hash = save("quarry30.json", lock)
    save("corpora.json", corpora)
    print("lock", lock_hash, "queries", len(corpora), "reused",
          sum(row["reused"] for row in corpora.values()), flush=True)
    if options.select_only:
        return
    groups = {spec["id"]: spec for spec in corpora.values()}
    def prepare(spec):
        parent = OUT / "corpus"
        if options.corpus and spec["reused"] and (options.corpus / spec["directory"]).is_dir():
            parent = options.corpus
        return checkout(parent, spec)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        dirs = dict(zip(groups, executor.map(prepare, groups.values())))
    entries = {row["id"]: verify(row, dirs[corpora[row["id"]]["id"]])
               for row in lock["tasks"]}
    gold_hash = save("gold.json", dict(schema_version=1, suite=lock["suite"],
                                      source_lock_sha256=lock_hash, tasks=entries))
    print("Gold", gold_hash, "targets", sum(len(row["targets"]) for row in entries.values()))


if __name__ == "__main__":
    main()
