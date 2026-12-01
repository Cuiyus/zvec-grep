"""The pilot qualifies one image pair per client for the paired 19-task study."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[3]
BENCHMARK = ROOT / "benchmarks/swe-qa-bench"
WORKFLOW = ROOT / ".github/workflows/swe-qa-bench.yml"
OFFLINE_WORKFLOW = ROOT / ".github/workflows/swe-qa-offline.yml"


class BenchmarkWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)

        spec = importlib.util.spec_from_file_location(
            "study_plan", ROOT / ".github/scripts/harbor-study-plan.py"
        )
        cls.planner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.planner)

    def test_successful_pilot_builds_the_pair_once_from_the_workflow_source(
        self,
    ) -> None:
        jobs = self.workflow["jobs"]
        package = jobs["package-candidate"]
        build = next(
            s
            for s in package["steps"]
            if s.get("uses") == "./.github/actions/rust-candidate-package"
        )
        self.assertEqual(build["with"]["candidate_ref"], "${{ github.sha }}")
        self.assertEqual(package["if"], "inputs.stage == 'pilot'")
        image = jobs["image"]
        self.assertEqual(image["needs"], "package-candidate")
        self.assertEqual(
            set(image["strategy"]["matrix"]["harness"]), set(self.planner.HARNESSES)
        )
        commands = "\n".join(s.get("run", "") for s in image["steps"])
        self.assertIn("rust-package-cache.mjs verify", commands)
        self.assertIn("BASE_IMAGE=$tag:baseline", commands)
        self.assertIn('docker save "$tag:baseline" "$tag:zg"', commands)
        measure = jobs["measure"]
        download = next(
            s
            for s in measure["steps"]
            if s.get("uses", "").startswith("actions/download-artifact@")
        )
        self.assertEqual(
            download["with"]["name"], "harbor-client-${{ matrix.harness }}"
        )
        self.assertEqual(download["with"]["run-id"], "${{ env.IMAGE_RUN }}")

    def test_all_formal_trial_identities_occur_once(self) -> None:
        config = {
            "STAGE": "pilot",
            "HARNESS": "all",
            "ONE_MODEL": "",
            "SHARDS": "all",
            "TRIALS": "1,2,3",
            "IMAGE_RUN": "",
            "GITHUB_SHA": "revision",
            "GITHUB_REPOSITORY": "repo",
        }
        rows, trials = self.planner.plan(config)
        clients_and_models = {(r["harness"], r["model"]) for r in rows}
        self.assertEqual(len(rows), len(clients_and_models))
        self.assertEqual(len(rows), 20)
        self.assertEqual(trials, "1")
        identities = []
        with patch.object(self.planner, "verify_pilot"):
            for harness in self.planner.HARNESSES:
                rows, trials = self.planner.plan(
                    dict(config, STAGE="full", HARNESS=harness, IMAGE_RUN="123")
                )
                self.assertEqual(len(rows), 76)
                self.assertEqual({r["shard"] for r in rows}, set(range(19)))
                for row in rows:
                    for number in trials.split(","):
                        for arm in ("baseline", "zg"):
                            identities.append(
                                (harness, row["model"], row["shard"], number, arm)
                            )
        self.assertEqual(len(identities), 2280)
        self.assertEqual(len(set(identities)), len(identities))

    def test_pilot_identity_and_recovery_selections(self) -> None:
        config = {
            "STAGE": "full",
            "HARNESS": "codex",
            "ONE_MODEL": "qwen4-max",
            "SHARDS": "0-1,18",
            "TRIALS": "2",
            "IMAGE_RUN": "123",
            "GITHUB_SHA": "rev",
            "GITHUB_REPOSITORY": "repo",
        }
        pilot = {
            "head_sha": "rev",
            "path": ".github/workflows/swe-qa-bench.yml",
            "display_title": "Harbor study / pilot / all",
            "event": "workflow_dispatch",
            "conclusion": "success",
        }
        with patch.object(subprocess, "check_output", return_value=json.dumps(pilot)):
            rows, trials = self.planner.plan(config)
            self.assertEqual([row["shard"] for row in rows], [0, 1, 18])
            self.assertEqual({r["model"] for r in rows}, {"qwen4-max"})
            self.assertEqual(trials, "2")
            for changes in (
                {"TRIALS": "2,2"},
                {"SHARDS": "1,1"},
                {"SHARDS": "18-19"},
                {"SHARDS": "3-0"},
                {"ONE_MODEL": "other"},
                {"HARNESS": "all"},
                {"STAGE": "pilot"},
                {"IMAGE_RUN": "invalid"},
            ):
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    self.planner.plan({**config, **changes})
        for mismatch in (
            {"head_sha": "other"},
            {"conclusion": "failure"},
            {"event": "push"},
            {"display_title": "Harbor study / full / codex"},
            {"path": "wrong.yml"},
        ):
            with (
                patch.object(
                    subprocess,
                    "check_output",
                    return_value=json.dumps({**pilot, **mismatch}),
                ),
                self.subTest(mismatch=mismatch),
                self.assertRaises(ValueError),
            ):
                self.planner.plan(config)

    def test_archives_scanned_evidence_after_measurement_failures(self) -> None:
        steps = self.workflow["jobs"]["measure"]["steps"]
        scan = next(s for s in steps if s.get("id") == "scan")
        upload = next(
            s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")
        )
        self.assertIn("always()", scan["if"])
        self.assertIn("python3 -m zg_bench.ci.secret_scan", scan["run"])
        self.assertIn("steps.scan.outcome == 'success'", upload["if"])
        self.assertIn("github.run_attempt", upload["with"]["name"])

    def test_versioned_task_scopes(self) -> None:
        selection_path = BENCHMARK / "zg_bench/swe_qa/data/selection.json"
        selection = json.loads(selection_path.read_text())
        slugs_by_id = {
            task["task_id"]: task["task_slug"] for task in selection["tasks"]
        }
        all_ids = list(slugs_by_id)
        scopes = {
            "repro-3": ["reflex:6", "requests:16", "conan:39"],
            "smoke": selection["gate"]["auto_tasks"],
            "all-full": all_ids,
            "gate-20": all_ids,
            "tool-name-19": [key for key in all_ids if key != "astropy:38"],
        }
        for scope, expected_ids in scopes.items():
            with self.subTest(scope=scope):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "zg_bench.swe_qa",
                        "matrix",
                        "--selection",
                        str(selection_path),
                        "--scope",
                        scope,
                    ],
                    cwd=ROOT,
                    env={**os.environ, "PYTHONPATH": str(BENCHMARK)},
                    check=True,
                    capture_output=True,
                    text=True,
                )
                outputs = dict(
                    line.split("=", 1) for line in result.stdout.splitlines()
                )
                self.assertEqual(json.loads(outputs["task_ids_json"]), expected_ids)
                self.assertEqual(int(outputs["count"]), len(expected_ids))
                self.assertEqual(
                    json.loads(outputs["tasks"]),
                    [slugs_by_id[task_id] for task_id in expected_ids],
                )


class OfflineWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = OFFLINE_WORKFLOW.read_text()
        cls.workflow = yaml.load(cls.text, Loader=yaml.BaseLoader)

    def test_pr_check_is_path_scoped_and_credential_free(self) -> None:
        triggers = self.workflow["on"]
        self.assertIn("pull_request", triggers)
        self.assertIn("workflow_dispatch", triggers)
        self.assertIn("benchmarks/swe-qa-bench/**", triggers["pull_request"]["paths"])
        self.assertNotIn("secrets.", self.text)
        self.assertNotIn("rust-candidate-package", self.text)

    def test_runs_python_and_shared_node_tests_without_building_candidate(self) -> None:
        commands = "\n".join(
            step.get("run", "") for step in self.workflow["jobs"]["test"]["steps"]
        )
        self.assertIn("python -m unittest discover", commands)
        self.assertIn("rust-package-cache.test.mjs", commands)
