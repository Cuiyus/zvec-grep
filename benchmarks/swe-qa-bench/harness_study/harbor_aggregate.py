"""Audit locally downloaded Harbor study artifacts and report paired results."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from statistics import mean

from harness_study.harbor_evidence import audit_trial

HARNESSES = ("qwen", "codex", "claude", "deepseek", "opencode")
MODELS = ("glm-5.2", "qwen3.7-max", "qwen3.8-max", "qwen4-max")
ARMS = ("baseline", "zg")
CLIENTS = {
    "qwen": ("@qwen-code/qwen-code", "0.29.0"),
    "codex": ("@openai/codex", "0.172.0"),
    "claude": ("@anthropic-ai/claude-code", "2.1.332"),
    "deepseek": ("@deepseek-ai/dsh", "0.2.2-rc.5"),
    "opencode": ("opencode-ai", "1.18.4"),
}
SELECTION = Path(__file__).resolve().parents[1] / "zg_bench/swe_qa/data/selection.json"
TASKS = {
    t["task_slug"]: t
    for t in json.loads(SELECTION.read_text())["tasks"]
    if t["task_id"] != "astropy:38"
}
MODEL_NAMES = "|".join(re.escape(model) for model in MODELS)
ARTIFACT = re.compile(
    rf"harbor-(pilot|full)-([a-z]+)-({MODEL_NAMES})-(\d+)-(\d+)(?:-(\d+))?"
)
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
ENDPOINT_SHA256 = hashlib.sha256(
    b"https://ws-kscp58arcjkb10fm.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
).hexdigest()


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def discover(inputs):
    """Stop at each artifact root so client outputs are never scanned for archives."""
    found = set()
    for given in inputs:
        path = given.resolve()
        if path.is_file() and zipfile.is_zipfile(path):
            found.add(path)
        elif path.is_dir():
            for current, subdirs, files in os.walk(path):
                root = Path(current)
                if "image-manifest.json" in files or ARTIFACT.fullmatch(root.name):
                    subdirs.clear()
                    if "images.tar.zst" not in files:
                        found.add(root)
                else:
                    found.update(
                        root / name for name in files if name.lower().endswith(".zip")
                    )
        else:
            raise ValueError(f"Expected an artifact directory or zip: {given}")
    return sorted(found)


def folder_arms(root):
    for model in MODELS:
        path = root / model
        if path.is_dir():
            for task in path.iterdir():
                if task.is_dir():
                    for repeat in task.iterdir():
                        if repeat.is_dir():
                            for arm in repeat.iterdir():
                                if arm.is_dir():
                                    yield model, task.name, repeat.name, arm.name


def valid_manifest(manifest, candidate, pilot_run):
    harness = manifest["harness"]
    if (
        harness not in CLIENTS
        or (manifest["native_package"], manifest["native_version"]) != CLIENTS[harness]
    ):
        raise ValueError("Unexpected native client or version")
    package = manifest["candidate"]
    if (
        manifest["revision"] != candidate
        or package["candidate_commit"] != candidate
        or not re.fullmatch(r"[0-9a-f]{64}", package["tarball_sha256"])
    ):
        raise ValueError("Wrong candidate commit or missing tarball identity")
    if manifest["harbor_version"] != "0.18.0":
        raise ValueError("Wrong Harbor version")
    run = manifest["pilot_run"]
    if (
        not isinstance(run, str)
        or not run.isdecimal()
        or (pilot_run and run != pilot_run)
    ):
        raise ValueError("Wrong pilot run")
    images = manifest["images"]
    if (
        set(images) != set(ARMS)
        or not all(IMAGE.fullmatch(images[a]) for a in ARMS)
        or images["baseline"] == images["zg"]
    ):
        raise ValueError("Invalid pair of client image IDs")


@dataclass
class Evidence:
    stage: str
    candidate: str
    pilot_run: str | None
    records: dict = field(default_factory=lambda: defaultdict(list))
    manifests: list = field(default_factory=list)
    issues: list = field(default_factory=list)

    def collect(self, root, label):
        # gh uses this name by default. A renamed zip can still be audited by its contents.
        artifact = ARTIFACT.fullmatch(PurePosixPath(label).name.removesuffix(".zip"))
        if artifact and artifact[1] != self.stage:
            return
        arms = list(folder_arms(root))
        if not any(
            (task == "pilot") == (self.stage == "pilot") for _, task, _, _ in arms
        ):
            if artifact:
                self.issues.append(f"{label}: no trial evidence")
            return
        manifest = load_json(root / "image-manifest.json")
        valid_manifest(manifest, self.candidate, self.pilot_run)
        harness = manifest["harness"]
        self.manifests.append(manifest)
        slugs = list(TASKS)
        for model, task, number, arm in arms:
            if (task == "pilot") != (self.stage == "pilot"):
                continue
            if (
                arm not in ARMS
                or (self.stage == "full" and task not in TASKS)
                or number not in (("1",) if self.stage == "pilot" else ("1", "2", "3"))
            ):
                self.issues.append(
                    f"{label}: unexpected trial path {model}/{task}/{number}/{arm}"
                )
                continue
            trial_dir = root / model / task / number / arm
            record = {
                "source": label,
                "status": "invalid",
                "reason": None,
                "adopted": None,
            }
            if artifact and artifact[6]:
                record["artifact_id"] = int(artifact[6])
            self.records[harness, model, task, int(number), arm].append(record)
            try:
                report = load_json(trial_dir / "report.json")
                if artifact:
                    shard = 0 if self.stage == "pilot" else slugs.index(task)
                    if (artifact[2], artifact[3], artifact[4], artifact[5]) != (
                        harness,
                        model,
                        str(shard),
                        str(report["attempt"]),
                    ):
                        raise ValueError(
                            "Artifact name conflicts with the report coordinates"
                        )
                required = {
                    "stage": self.stage,
                    "candidate": self.candidate,
                    "harness": harness,
                    "version": CLIENTS[harness][1],
                    "model": model,
                    "task": task,
                    "trial": int(number),
                    "profile": arm,
                    "harbor_version": "0.18.0",
                    "client_image": manifest["images"][arm],
                }
                required["endpoint_sha256"] = ENDPOINT_SHA256
                if any(report.get(k) != v for k, v in required.items()):
                    raise ValueError(
                        "Report identity conflicts with the path or pilot image"
                    )
                if not re.fullmatch(r"[0-9]+", str(report["run"])) or not re.fullmatch(
                    r"[1-9][0-9]*", str(report["attempt"])
                ):
                    raise ValueError("Invalid GitHub run or attempt")
                if self.stage == "pilot":
                    if str(report["run"]) != manifest["pilot_run"]:
                        raise ValueError("Probe did not use its own pilot image")
                else:
                    t = TASKS[task]
                    if (
                        report["repository_commit"] != t["repository_commit"]
                        or report["question_sha256"]
                        != hashlib.sha256(t["question"].encode()).hexdigest()
                    ):
                        raise ValueError("Wrong task prompt or repository revision")
                if not IMAGE.fullmatch(report["task_image"]):
                    raise ValueError("Missing repository image ID")
                record.update(
                    run=str(report["run"]),
                    attempt=int(report["attempt"]),
                    task_image=report["task_image"],
                )
                record.update(
                    audit_trial(
                        trial_dir, report, manifest, pilot=self.stage == "pilot"
                    )
                )
            except (
                KeyError,
                TypeError,
                ValueError,
                OSError,
                zipfile.BadZipFile,
            ) as exc:
                record["reason"] = str(exc)

    def read(self, path):
        try:
            if path.is_dir():
                self.collect(path, str(path))
            else:
                with zipfile.ZipFile(path) as archive:
                    members = archive.namelist()
                    if len(members) != len(set(members)):
                        raise ValueError("Duplicate ZIP member")
                    named = ARTIFACT.fullmatch(path.stem)
                    if (
                        named
                        and named[1] == self.stage
                        and not any(
                            PurePosixPath(f).name == "image-manifest.json"
                            for f in members
                        )
                    ):
                        raise ValueError("Missing image-manifest.json")
                    for f in members:
                        parts = PurePosixPath(f)
                        if (
                            parts.name != "image-manifest.json"
                            or ".." in parts.parts
                            or parts.is_absolute()
                        ):
                            continue
                        root = zipfile.Path(archive)
                        label = str(path)
                        if str(parts.parent) != ".":
                            root = root.joinpath(*parts.parent.parts)
                            label += "/" + str(parts.parent)
                        if not (root / "images.tar.zst").is_file():
                            self.collect(root, label)
        except (KeyError, TypeError, ValueError, OSError, zipfile.BadZipFile) as exc:
            self.issues.append(f"{path}: {exc}")

    def conflicts(self):
        """A different pilot, package or per-client image pair cannot enter the same report."""
        incompatible = set()
        provenance = {
            (m["pilot_run"], m["candidate"]["tarball_sha256"]) for m in self.manifests
        }
        if len(provenance) > 1:
            self.issues.append(
                "Conflicting pilot run or candidate tarball across artifacts"
            )
            incompatible.update(HARNESSES)
        for h in HARNESSES:
            pairs = {
                tuple(m["images"][a] for a in ARMS)
                for m in self.manifests
                if m["harness"] == h
            }
            if len(pairs) > 1:
                self.issues.append(f"Conflicting client image pairs: {h}")
                incompatible.add(h)
        ids = Counter(
            r["harbor_trial_id"]
            for rows in self.records.values()
            for r in rows
            if r.get("harbor_trial_id")
        )
        return incompatible, {i for i, n in ids.items() if n > 1}


def select_record(rows, incompatible, duplicate_ids):
    if not rows:
        return {"status": "missing", "adopted": None}
    if len(rows) > 1:
        return {
            "status": "duplicate",
            "adopted": None,
            "attempts": [
                {k: r[k] for k in ("source", "run", "attempt", "status") if k in r}
                for r in rows
            ],
        }
    r = rows[0]
    if incompatible or r.get("harbor_trial_id") in duplicate_ids:
        return {
            **r,
            "status": "invalid",
            "reason": "Conflicting provenance or reused Harbor trial ID",
            "adopted": None,
        }
    return r


def paired_mean(pairs, metric):
    known = [p for p in pairs if all(p[a].get(metric) is not None for a in ARMS)]
    result = {
        "n": len(known),
        "baseline": None,
        "zg": None,
        "delta": None,
        "change_percent": None,
    }
    if known:
        base, zg = (mean(p[a][metric] for p in known) for a in ARMS)
        result.update(
            baseline=base,
            zg=zg,
            delta=zg - base,
            change_percent=(zg / base - 1) * 100 if base else None,
        )
    return result


def summarize(evidence):
    pilot = evidence.stage == "pilot"
    incompatible, duplicate_ids = evidence.conflicts()
    groups, trials = [], []
    all_counts = Counter()
    for model in MODELS:
        for harness in HARNESSES:
            counts = {a: Counter() for a in ARMS}
            paired, adoption = [], []
            for task in ("pilot",) if pilot else TASKS:
                for n in (1,) if pilot else (1, 2, 3):
                    pair = {}
                    for arm in ARMS:
                        row = select_record(
                            evidence.records.get((harness, model, task, n, arm), []),
                            harness in incompatible,
                            duplicate_ids,
                        )
                        pair[arm] = row
                        counts[arm][row["status"]] += 1
                        all_counts[row["status"]] += 1
                        trials.append(
                            {
                                "harness": harness,
                                "model": model,
                                "task": task,
                                "trial": n,
                                "profile": arm,
                                **row,
                            }
                        )
                    if pair["zg"]["status"] in ("success", "failed") and isinstance(
                        pair["zg"].get("adopted"), bool
                    ):
                        adoption.append(pair["zg"]["adopted"])
                    if all(pair[arm]["status"] == "success" for arm in ARMS):
                        paired.append(pair)
            total_per_arm = sum(counts["zg"].values())
            groups.append(
                {
                    "harness": harness,
                    "model": model,
                    "planned_per_arm": total_per_arm,
                    "counts": counts,
                    "successful_pairs": len(paired),
                    "adoption": {
                        "adopted": sum(adoption),
                        "known": len(adoption),
                        "unknown": total_per_arm - len(adoption),
                        "percent": 100 * sum(adoption) / len(adoption)
                        if adoption
                        else None,
                    },
                    "metrics": {
                        k: paired_mean(paired, k)
                        for k in ("score", "agent_seconds", "input_tokens")
                    },
                }
            )
    expected = sum(all_counts.values())
    complete = not evidence.issues and not any(
        all_counts[k] for k in ("invalid", "duplicate", "missing")
    )
    passed = complete and (not pilot or all_counts["success"] == expected)
    images = {
        m["harness"]: m["images"]
        for m in evidence.manifests
        if m["harness"] not in incompatible
    }
    return {
        "stage": evidence.stage,
        "candidate": evidence.candidate,
        "expected": expected,
        "pilot_runs": sorted({m["pilot_run"] for m in evidence.manifests}),
        "tarball_sha256": sorted(
            {m["candidate"]["tarball_sha256"] for m in evidence.manifests}
        ),
        "images": images,
        "endpoint_sha256": ENDPOINT_SHA256,
        "counts": all_counts,
        "coverage_complete": complete,
        "check_passed": passed,
        "issues": evidence.issues,
        "groups": groups,
        "trials": trials,
    }


def display_pair(metric, score=False):
    if not metric["n"]:
        return "—"
    base, zg = metric["baseline"], metric["zg"]
    change = (
        f"{metric['delta']:+.2f} 分"
        if score
        else (
            f"{metric['change_percent']:+.1f}%"
            if metric["change_percent"] is not None
            else "—"
        )
    )
    return f"{base:,.2f} → {zg:,.2f}（{change}）"


def markdown(report):
    pilot = report["stage"] == "pilot"
    counts = report["counts"]
    title = "Harbor pilot 核验" if pilot else "Harbor 正式配对实验"
    lines = [
        f"# {title}",
        "",
        (
            f"候选提交 `{report['candidate']}`。计划 {report['expected']} 次，"
            f"成功 {counts.get('success', 0)} 次，运行失败 {counts.get('failed', 0)} 次，"
            f"缺失 {counts.get('missing', 0)} 次，证据无效 {counts.get('invalid', 0)} 次，"
            f"身份重复 {counts.get('duplicate', 0)} 组。"
        ),
        "",
    ]
    if pilot:
        lines += [
            "40 个探针全部通过。"
            if report["check_passed"]
            else "Pilot 尚未通过全部 40 个探针。",
            "",
        ]
    lines += [
        "采用率按有可核实 MCP 记录的 zg 试次计算。成功调用并返回命中或明确无匹配计一次采用。缺失记录和未完成安装的试次列为未知。",
        "",
    ]
    if not pilot:
        lines += [
            "只在同题、同一重复编号的两臂均成功时计算均值。输入 token 另要求两臂用量完整。变化以 baseline 为基数，评分差按分数计算。",
            "",
        ]
    for model in MODELS:
        lines += [f"## {model}", ""]
        header = [
            "客户端",
            "每臂计划",
            "baseline 成功",
            "zg 成功",
            "配对成功",
            "zg 采用 / 可判断",
            "采用未知",
        ]
        if not pilot:
            header += [
                "评分 baseline → zg",
                "输入 token baseline → zg",
                "token 配对数",
                "秒 baseline → zg",
                "时间配对数",
            ]
        lines += [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(["---"] + ["---:"] * (len(header) - 1)) + " |",
        ]
        for g in (g for g in report["groups"] if g["model"] == model):
            a = g["adoption"]
            rate = f"（{a['percent']:.1f}%）" if a["percent"] is not None else ""
            values = [
                g["harness"],
                g["planned_per_arm"],
                g["counts"]["baseline"].get("success", 0),
                g["counts"]["zg"].get("success", 0),
                g["successful_pairs"],
                f"{a['adopted']}/{a['known']}{rate}",
                a["unknown"],
            ]
            if not pilot:
                m = g["metrics"]
                values += [
                    display_pair(m["score"], score=True),
                    display_pair(m["input_tokens"]),
                    m["input_tokens"]["n"],
                    display_pair(m["agent_seconds"]),
                    m["agent_seconds"]["n"],
                ]
            lines.append("| " + " | ".join(map(str, values)) + " |")
        lines.append("")
    if report["issues"]:
        lines += ["## 归档完整性问题", "", *(f"- {s}" for s in report["issues"]), ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("pilot", "full"))
    parser.add_argument(
        "paths",
        nargs="+",
        type=Path,
        help="GitHub artifact zips, extracted roots or their parent directories",
    )
    parser.add_argument(
        "--candidate", required=True, help="Expected full candidate / workflow commit"
    )
    parser.add_argument("--pilot-run", help="Expected qualified pilot run ID")
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    if len(TASKS) != 19:
        parser.error("Expected 19 distinct tasks in the pinned study selection")
    if not re.fullmatch(r"[0-9a-f]{40}", args.candidate):
        parser.error("--candidate must be a full lowercase Git commit")
    evidence = Evidence(args.stage, args.candidate, args.pilot_run)
    for path in discover(args.paths):
        evidence.read(path)
    report = summarize(evidence)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "comparison.md").write_text(markdown(report), encoding="utf-8")
    (args.output_dir / "comparison.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {k: report[k] for k in ("stage", "expected", "counts", "check_passed")},
            ensure_ascii=False,
        )
    )
    return 0 if report["check_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
