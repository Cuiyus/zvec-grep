from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

from harness_study import harbor_aggregate as agg

COMMIT = "c" * 40
PILOT = "109"
TASK = next(iter(agg.TASKS))


def fixture(harness, model, stage, task, number, arm):
    manifest = {
        "harness": harness,
        "native_package": agg.CLIENTS[harness][0],
        "native_version": agg.CLIENTS[harness][1],
        "pilot_run": PILOT,
        "revision": COMMIT,
        "harbor_version": "0.18.0",
        "candidate": {"candidate_commit": COMMIT, "tarball_sha256": "a" * 64},
        "images": {"baseline": "sha256:" + "b" * 64, "zg": "sha256:" + "c" * 64},
    }
    report = {
        "harness": harness,
        "model": model,
        "stage": stage,
        "task": task,
        "trial": number,
        "profile": arm,
        "version": agg.CLIENTS[harness][1],
        "harbor_version": "0.18.0",
        "candidate": COMMIT,
        "client_image": manifest["images"][arm],
        "endpoint_sha256": agg.ENDPOINT_SHA256,
        "task_image": "sha256:" + "d" * 64,
        "run": PILOT if stage == "pilot" else "211",
        "attempt": "1",
        "harbor_trial_id": str(uuid.uuid4()),
    }
    if stage == "full":
        record = agg.TASKS[task]
        report.update(
            repository_commit=record["repository_commit"],
            question_sha256=hashlib.sha256(record["question"].encode()).hexdigest(),
        )
    return manifest, report


def fake_audit(path, report, manifest, *, pilot):
    # These tests verify collection/identity and pairing independently of raw log validation.
    assert path.joinpath("report.json").is_file()
    return {
        "status": report.get("fixture_status", "success"),
        "reason": None,
        "adopted": report["profile"] == "zg",
        "input_tokens": report.get("fixture_tokens", 100),
        "score": report.get("fixture_score", 90) if not pilot else None,
        "agent_seconds": 20,
        "harbor_trial_id": report["harbor_trial_id"],
    }


class HarborArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        mock = patch.object(agg, "audit_trial", side_effect=fake_audit)
        mock.start()
        self.addCleanup(mock.stop)

    def archive(self, name, reports, *, zipped=True, manifest_changes=None):
        files = {}
        for manifest, report in reports:
            manifest = {**manifest, **(manifest_changes or {})}
            files["image-manifest.json"] = manifest
            leaf = f"{report['model']}/{report['task']}/{report['trial']}/{report['profile']}/report.json"
            files[leaf] = report
        if zipped:
            path = self.root / (name + ".zip")
            with zipfile.ZipFile(path, "w") as z:
                for f, data in files.items():
                    z.writestr(f, json.dumps(data))
        else:
            path = self.root / name
            for f, data in files.items():
                dest = path / f
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(json.dumps(data))
        return path

    def summary(self, stage="full"):
        ev = agg.Evidence(stage, COMMIT, PILOT)
        for path in agg.discover([self.root]):
            ev.read(path)
        return agg.summarize(ev)

    def test_all_40_pilot_probes_archive_and_directory(self):
        for h in agg.HARNESSES:
            for i, m in enumerate(agg.MODELS):
                self.archive(
                    f"harbor-pilot-{h}-{m}-0-1" + ("-140000" if i % 2 else ""),
                    [fixture(h, m, "pilot", "pilot", 1, a) for a in agg.ARMS],
                    zipped=bool(i % 2),
                )
        result = self.summary("pilot")
        self.assertEqual(result["expected"], 40)
        self.assertEqual(result["counts"], {"success": 40})
        self.assertTrue(result["check_passed"])
        self.assertTrue(all(g["adoption"]["known"] == 1 for g in result["groups"]))
        md = agg.markdown(result)
        self.assertIn("40 个探针全部通过", md)
        self.assertNotIn("评分 baseline", md)

    def test_complete_formal_matrix(self):
        for harness in agg.HARNESSES:
            for model in agg.MODELS:
                reports = [
                    fixture(harness, model, "full", task, n, arm)
                    for task in agg.TASKS
                    for n in (1, 2, 3)
                    for arm in agg.ARMS
                ]
                self.archive(f"{harness}_{model}_batch", reports)
        result = self.summary()
        self.assertEqual(result["counts"], {"success": 2280})
        self.assertTrue(result["check_passed"])
        self.assertTrue(all(g["successful_pairs"] == 57 for g in result["groups"]))

    def test_uses_only_successful_pairs_and_keeps_usage_unknown(self):
        rows = []
        for n in range(1, 4):
            for a in agg.ARMS:
                m, r = fixture("codex", "qwen4-max", "full", TASK, n, a)
                r.update(
                    fixture_score=(10 * n if a == "baseline" else 15 * n),
                    fixture_tokens=None if n == 2 and a == "zg" else 100,
                )
                if n == 3 and a == "baseline":
                    r["fixture_status"] = "failed"
                rows.append((m, r))
        self.archive("harbor-full-codex-qwen4-max-0-1", rows)
        r = self.summary()
        g = next(
            g
            for g in r["groups"]
            if g["harness"] == "codex" and g["model"] == "qwen4-max"
        )
        self.assertEqual(g["successful_pairs"], 2)
        self.assertEqual(
            g["adoption"], {"adopted": 3, "known": 3, "unknown": 54, "percent": 100.0}
        )
        self.assertEqual(g["metrics"]["score"]["baseline"], 15)
        self.assertEqual(g["metrics"]["score"]["zg"], 22.5)
        self.assertEqual(g["metrics"]["input_tokens"]["n"], 1)
        self.assertEqual(r["counts"]["missing"], 2274)
        self.assertFalse(r["check_passed"])

    def test_duplicate_invalid_and_contradictory_artifacts_fail_closed(self):
        rows = [fixture("qwen", "glm-5.2", "full", TASK, 1, a) for a in agg.ARMS]
        self.archive("original", rows)
        m, r = rows[0]
        self.archive(
            "repeated",
            [(m, {**r, "run": "212", "harbor_trial_id": str(uuid.uuid4())})],
            zipped=False,
        )
        m, r = fixture("qwen", "glm-5.2", "full", TASK, 2, "zg")
        self.archive("corrupt-prompt", [(m, {**r, "question_sha256": "x" * 64})])
        m, r = fixture("codex", "glm-5.2", "full", TASK, 1, "zg")
        self.archive(
            "wrong-candidate", [(m, r)], manifest_changes={"revision": "d" * 40}
        )
        r = self.summary()
        self.assertEqual(r["counts"]["duplicate"], 1)
        self.assertEqual(r["counts"]["invalid"], 1)
        self.assertTrue(r["issues"])
        self.assertFalse(r["check_passed"])
        self.assertFalse(any(g["successful_pairs"] for g in r["groups"]))

    def test_reused_harbor_trial_id_cannot_fill_two_positions(self):
        m, r = fixture("opencode", "glm-5.2", "full", TASK, 1, "zg")
        self.archive("copied", [(m, r), (m, {**r, "trial": 2})])
        summary = self.summary()
        self.assertEqual(summary["counts"]["invalid"], 2)

    def test_conflicting_images_or_tarballs_are_not_averaged(self):
        m, r = fixture("deepseek", "glm-5.2", "full", TASK, 1, "zg")
        self.archive("first", [(m, r)])
        for changed in (
            {"images": {**m["images"], "baseline": "sha256:" + "9" * 64}},
            {"candidate": {**m["candidate"], "tarball_sha256": "9" * 64}},
        ):
            with self.subTest(changed=changed):
                path = self.archive(
                    "other",
                    [(m, {**r, "trial": 2, "harbor_trial_id": str(uuid.uuid4())})],
                    manifest_changes=changed,
                )
                summary = self.summary()
                self.assertEqual(summary["counts"]["invalid"], 2)
                self.assertTrue(summary["issues"])
                path.unlink()


if __name__ == "__main__":
    unittest.main()
