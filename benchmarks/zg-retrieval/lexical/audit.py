"""Verify paired Actions evidence and export query/target changes without rerunning search."""
import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = os.environ["GITHUB_REPOSITORY"]
CODE = {"sweqa": 20, "quarry": 20, "sweqa30": 30, "quarry30": 30, "aacr": 7}
DOCS = {"beir": 20, "duretrieval": 10}
VARIANTS = ["base", "A", "B", "C", "AB", "AC", "BC", "ABC"]
MODES = ("fts", "hybrid", "vector")
METRICS = ("hit_at_10", "recall_at_10", "mrr_at_10")


def api(path):
    for attempt in range(4):
        try:
            return subprocess.check_output(["gh", "api", f"repos/{REPO}/actions/{path}"])
        except subprocess.CalledProcessError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def archive(item):
    data = api(f"artifacts/{item['id']}/zip")
    assert "sha256:" + hashlib.sha256(data).hexdigest() == item["digest"]
    return zipfile.ZipFile(io.BytesIO(data))


def load(run_id):
    run = json.loads(api(f"runs/{run_id}"))
    assert run["head_branch"] == "dev/fts-lexical-508"
    assert run["conclusion"] == "success", (run_id, run["conclusion"])
    items = json.loads(api(f"runs/{run_id}/artifacts?per_page=100"))
    artifacts = {x["name"]: x for x in items["artifacts"]}
    with archive(artifacts["all-scores"]) as scores:
        for filename in scores.namelist():
            if not filename.endswith(".json"):
                continue
            row = json.loads(scores.read(filename))
            key = row["suite"], row["variant"]
            prefix = "evidence-" + "-".join(key) + "-"
            name = max((n for n in artifacts if n.startswith(prefix)),
                       key=lambda n: int(n.removeprefix(prefix)))
            yield key, (row, artifacts[name])


def inspect(item):
    (suite, variant), (scores, artifact) = item
    settings, targets = [], {}
    with archive(artifact) as evidence:
        report = json.loads(evidence.read("report.json"))
        manifests = report["repositories"] if suite == "sweqa" else [report]
        assert {m["package"]["tarball_sha256"] for m in manifests} == {os.environ["TARBALL_SHA"]}
        for path in sorted(evidence.namelist()):
            if not path.endswith(("/stages/before/status.stderr.txt", "/status-before/status.stderr.txt")):
                continue
            status, = [json.loads(line.removeprefix("Status diagnostics: "))
                       for line in evidence.read(path).decode().splitlines()
                       if line.startswith("Status diagnostics: ")]
            info = status["info"]
            fts = info["workspace_index"]["fts"]
            words = fts.get("extra_params", {}).get("code_compound_words", "")
            settings.append(dict(suite=suite, variant=variant, path=path,
                                 tokenizer=fts["tokenizer"], filters=",".join(fts["filters"]),
                                 vocabulary=len(words.split()),
                                 vocabulary_sha256=hashlib.sha256(words.encode()).hexdigest(),
                                 entities=info["status"]["entities_indexed"],
                                 files=info["status"]["files_indexed"]))
        assert len(settings) == len(scores["index"]["corpora"]), (suite, variant, len(settings))
        calls = json.loads(evidence.read("gold-stages.json"))["calls"]
        for call in calls:
            if call["qualification"] != "diagnostic" or call["mode"] != "fts":
                continue
            for target in call["targets"]:
                if target["level"] == "entity":
                    key = call["task_id"], target["id"], target["path"], call["repetition"]
                    assert key not in targets
                    coverage = target["coverage"]
                    targets[key] = (coverage["fts"], coverage["actual_top10"])
    print(suite, variant, len(settings), sorted({s["filters"] for s in settings}), flush=True)
    return (suite, variant), (settings, targets)


def write_rows(path, rows):
    with path.open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def combined(inputs, audits, out):
    statuses, cases, transitions, summary = [], [], [], []
    vocabularies = {}
    for suite, n in (CODE | DOCS).items():
        baseline = inputs[suite, "base"][0]
        original, before = audits[suite, "base"]
        for variant in VARIANTS if suite in CODE else ["base", "ABC"]:
            row, artifact = inputs[suite, variant]
            settings, after = audits[suite, variant]
            assert baseline["qa_gold"] == row["qa_gold"] and row["candidate_commit"] == baseline["candidate_commit"]
            assert len(row["rows"]) == len(MODES) * n
            assert {r["mode"] for r in row["rows"]} == set(MODES)
            assert {s["tokenizer"] for s in settings} == {"jieba"}
            for old, new in zip(original, settings, strict=True):
                for key in ("path", "files", "entities"):
                    assert old[key] == new[key], (old, new)
                filters = ["code", "lowercase"] if suite in CODE else ["lowercase"]
                if suite in CODE:
                    for tag, name in [("C","compound"), ("B","ngrams"), ("A","stem")]:
                        if tag in variant:
                            filters.append("code_" + name)
                if "code_compound" in filters:
                    assert new["vocabulary"] > 0
                    assert vocabularies.setdefault((suite, new["path"]), new["vocabulary_sha256"]) == new["vocabulary_sha256"]
                assert new["filters"] == ",".join(filters), new
            statuses.extend(settings)
            for mode, result in row["summary"].items():
                summary.append(dict(suite=suite, variant=variant, mode=mode,
                                    **{level + "_" + k: result[level][k]
                                       for level in ["entity", "file"]
                                       for k in ["scored_tasks", *METRICS]},
                                    p50_ms=result["latency_median_ms"],
                                    index_bytes=row["index"]["bytes"], index_s=row["index"]["seconds"],
                                    artifact=artifact["id"]))
            base = {(r["task_id"], r["mode"]): r for r in baseline["rows"]}
            for obs in row["rows"]:
                task, mode = obs["task_id"], obs["mode"]
                old = base[task, mode]
                assert old["qualification"] == obs["qualification"]
                cases.append(dict(suite=suite, task=task, mode=mode, variant=variant,
                                  status=obs["qualification"], control=obs["lookup_control"],
                                  **{level + "_" + k: (obs[level] or {}).get(k)
                                     for level in ["entity", "file"] for k in METRICS}))
            assert before.keys() == after.keys()
            for (task, target, path, rep), (recalled, top) in before.items():
                now, selected = after[task, target, path, rep]
                if (recalled, top) != (now, selected):
                    transitions.append(dict(suite=suite, task=task, variant=variant, target=target,
                                            path=path, repeat=rep, base_fts=recalled,
                                            variant_fts=now, base_top=top, variant_top=selected))
    out.mkdir(parents=True)
    for name, rows in [("settings", statuses), ("questions", cases),
                       ("changes", transitions), ("summary", summary)]:
        write_rows(out / (name + ".csv"), rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("runs", nargs="+", type=int)
    args = parser.parse_args()
    inputs = dict(item for run in args.runs for item in load(run))
    assert len(inputs) == len(CODE) * len(VARIANTS) + len(DOCS) * 2
    with ThreadPoolExecutor(max_workers=4) as pool:
        audits = dict(pool.map(inspect, inputs.items()))
    combined(inputs, audits, args.output)
