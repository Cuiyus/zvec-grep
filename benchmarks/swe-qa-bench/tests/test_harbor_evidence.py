import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from harness_study.harbor_evidence import RUBRIC, SEARCH, audit_trial


class EvidenceTests(unittest.TestCase):
    def write(self, name, value):
        self.path.joinpath(name).write_text(json.dumps(value))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        (self.path / "client").mkdir()
        (self.path / "harbor").mkdir()
        model, version, target, task = "glm-5.2", "0.172.0", "codex", "requests-16"
        name, url = "codex-requests-16-zg-1", "http://127.0.0.1:7999/mcp"
        prompt, guidance, self.marker = (
            "find the function",
            "Search with " + SEARCH,
            "repo-probe",
        )
        self.manifest = {
            "harness": target,
            "revision": "rev",
            "candidate": {"candidate_commit": "rev"},
            "native_version": version,
            "harbor_version": "0.18.0",
            "images": {"zg": "image", "baseline": "base"},
        }
        self.events = [
            {"method": "tools/list", "catalog": [SEARCH], "id": 1},
            {
                "method": "tools/call",
                "name": SEARCH,
                "id": 2,
                "outcome": "hits",
                "arguments": {},
            },
        ]
        self.messages = [
            {
                "start_time": 1,
                "status": 200,
                "error": None,
                "prompt_tokens": 20,
                "request_model": model,
                "installer_guidance_present": True,
                "catalog": [SEARCH],
                "response_models": [model],
                "generation": {
                    "temperature": 0,
                    "seed": 42,
                    "enable_thinking": True,
                    "max_tokens": 32000,
                    "reasoning_effort": "high",
                },
                "calls": [{"name": SEARCH, "id": "id"}],
                "observed_results": [],
            }
        ]
        self.audit = {
            "ran": True,
            "argv": [
                "zg",
                "--install",
                "--target",
                target,
                "--yes",
                "--mcp-transport",
                "http",
            ],
            "target": target,
            "exit_code": 0,
            "server_name": "zvec_grep",
            "url": url,
            "transport": "http",
            "server": {"url": url},
            "guidance_sha256": hashlib.sha256(guidance.encode()).hexdigest(),
        }
        self.info = {
            "harness": target,
            "version": version,
            "profile": "zg",
            "model": model,
            "agent_seconds": 8.5,
            "mcp_events": 2,
            "first_client_catalog": [SEARCH],
            "setup_catalog": [SEARCH],
            "installer": self.audit,
        }
        self.harbor = {
            "id": "harbor-id",
            "trial_name": name,
            "exception_info": None,
            "agent_execution": {"started_at": "T"},
            "agent_info": {
                "name": target,
                "version": version,
                "model_info": {"name": model},
            },
            "config": {
                "agent": {
                    "import_path": "harness_study.harbor_job:NativeAgent",
                    "model_name": model,
                    "kwargs": {"harness": target, "profile": "zg"},
                },
                "verifier": {
                    "import_path": "harness_study.harbor_job:SelfJudge",
                    "kwargs": {
                        "model": model,
                        "pilot": False,
                        "task_record": {"marker": self.marker},
                    },
                },
            },
            "verifier_result": {"rewards": {"score": 85}},
        }
        self.report = {
            "harness": target,
            "model": model,
            "profile": "zg",
            "stage": "full",
            "task": task,
            "trial": 1,
            "version": version,
            "harbor_version": "0.18.0",
            "candidate": "rev",
            "client_image": "image",
            "harbor_trial_name": name,
            "harbor_trial_id": "harbor-id",
            "harbor_error": None,
            "error": None,
            "score": 85,
            "agent_seconds": 8.5,
            "question_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "adopted": True,
            "search_calls": self.events[1:],
            "usage_complete": True,
            "input_tokens": 20,
            "request_count": 1,
            "request_models": [model],
            "response_models": [model],
            "errors": [],
            "tools_advertised": [SEARCH],
            "tool_calls": self.messages[0]["calls"],
            "tool_results": [],
            "first_request_catalog": [SEARCH],
            "first_tool_catalog": [SEARCH],
        }
        self.write("client/installer.json", self.audit)
        (self.path / "client/installer-guidance.md").write_text(guidance)
        (self.path / "client/prompt.txt").write_text(prompt)
        (self.path / "client/answer.txt").write_text("Answer: " + self.marker)
        self.write(
            "judge.json",
            {
                "scores": {k: 17 for k in RUBRIC},
                "model": model,
                "label": model + "-self-judge-v1",
                "total": 85,
            },
        )
        self.persist()

    def persist(self):
        self.report["installer_guidance_present"] = any(
            r["installer_guidance_present"] for r in self.messages
        )
        self.write("harbor/result.json", self.harbor)
        self.write("client/agent.json", self.info)
        for name, rows in (
            ("client/mcp.jsonl", self.events),
            ("gateway.jsonl", self.messages),
        ):
            (self.path / name).write_text("".join(json.dumps(x) + "\n" for x in rows))

    def audit_trial(self, pilot=False):
        return audit_trial(self.path, self.report, self.manifest, pilot=pilot)

    def test_formal_success_and_pilot(self):
        actual = self.audit_trial()
        self.assertEqual(
            actual,
            {
                "status": "success",
                "reason": None,
                "adopted": True,
                "input_tokens": 20,
                "score": 85,
                "agent_seconds": 8.5,
                "harbor_trial_id": "harbor-id",
            },
        )
        self.report.update(stage="pilot", score=None)
        self.harbor["config"]["verifier"]["kwargs"]["pilot"] = True
        self.harbor["verifier_result"] = {"rewards": {"marker_found": 1}}
        self.persist()
        self.assertEqual(self.audit_trial(pilot=True)["status"], "success")
        (self.path / "client/answer.txt").write_text("different marker")
        self.assertEqual(self.audit_trial(pilot=True)["status"], "invalid")

    def test_pilot_finds_zg_without_using_it(self):
        self.report.update(stage="pilot", score=None, adopted=False, search_calls=[])
        self.harbor["config"]["verifier"]["kwargs"]["pilot"] = True
        self.harbor["verifier_result"] = {"rewards": {"marker_found": 1}}
        self.events = self.events[:1]
        self.info["mcp_events"] = 1
        self.messages[0]["calls"] = [{"name": "read", "id": "id"}]
        self.report["tool_calls"] = self.messages[0]["calls"]
        for discovery in (
            SEARCH,
            "ToolSearch",
            "tool_search",
            "functions__tool_search",
            "read",
        ):
            with self.subTest(discovery=discovery):
                tools = sorted({discovery, "read"})
                self.messages[0]["catalog"] = tools
                self.report.update(
                    first_request_catalog=tools,
                    tools_advertised=tools,
                    first_tool_catalog=tools,
                    error="pilot could not verify client discovery of zg search"
                    if discovery == "read"
                    else None,
                )
                self.persist()
                result = self.audit_trial(pilot=True)
                self.assertEqual(
                    result["status"], "failed" if discovery == "read" else "success"
                )
                self.assertIs(result["adopted"], False)

    def test_pilot_using_zg_still_needs_guidance_and_live_catalog(self):
        reason = "pilot could not verify client discovery of zg search"
        self.report.update(stage="pilot", score=None, error=reason)
        self.harbor["config"]["verifier"]["kwargs"]["pilot"] = True
        self.harbor["verifier_result"] = {"rewards": {"marker_found": 1}}
        for present in (False, True):
            self.messages[0]["installer_guidance_present"] = present
            self.events[0]["catalog"] = [] if present else [SEARCH]
            self.info["first_client_catalog"] = self.events[0]["catalog"]
            self.persist()
            result = self.audit_trial(pilot=True)
            self.assertEqual(
                (result["status"], result["reason"], result["adopted"]),
                ("failed", reason, True),
            )

    def test_reject_forged_judge_guidance_usage_and_prompt(self):
        for name, value in [
            ("judge.json", "{}"),
            ("client/installer-guidance.md", "different"),
            ("gateway.jsonl", ""),
            ("client/prompt.txt", "different"),
            ("client/mcp.jsonl", ""),
        ]:
            with self.subTest(name=name):
                file = self.path / name
                original = file.read_text()
                file.write_text(value)
                self.assertEqual(self.audit_trial()["status"], "invalid")
                file.write_text(original)

    def timeout(self):
        self.harbor["exception_info"] = {"exception_type": "AgentTimeoutError"}
        self.report.update(
            error="AgentTimeoutError",
            harbor_error="AgentTimeoutError",
            agent_seconds=None,
        )
        self.info.pop("agent_seconds")
        self.persist()

    def test_timeout_before_after_search_or_without_recorder(self):
        self.timeout()
        row = self.audit_trial()
        self.assertEqual(
            (row["status"], row["adopted"], row["input_tokens"]), ("failed", True, None)
        )
        self.report.update(adopted=False, search_calls=[])
        self.events = self.events[:1]
        self.persist()
        self.assertIs(self.audit_trial()["adopted"], False)
        (self.path / "client/mcp.jsonl").unlink()
        self.assertIsNone(self.audit_trial()["adopted"])
        self.info.pop("installer")
        self.info["setup_catalog"] = []
        self.events = []
        self.persist()
        (self.path / "client/installer.json").unlink()
        row = self.audit_trial()
        self.assertEqual((row["status"], row["adopted"]), ("failed", None))

    def test_missing_usage_keeps_completed_answer(self):
        self.messages[0]["prompt_tokens"] = None
        self.report.update(usage_complete=False, input_tokens=None)
        self.persist()
        self.assertEqual(
            (self.audit_trial()["status"], self.audit_trial()["input_tokens"]),
            ("success", None),
        )

    def test_baseline_guidance_leak_and_valid_empty_trace(self):
        arm = "baseline"
        name = "codex-requests-16-baseline-1"
        self.info.update(
            profile=arm,
            setup_catalog=[],
            first_client_catalog=[],
            mcp_events=0,
            zg_index_absent=True,
            zg_cli_absent=True,
            installer={"ran": False, "target": "codex"},
        )
        self.write("client/installer.json", self.info["installer"])
        (self.path / "client/installer-guidance.md").unlink()
        self.events = []
        self.messages[0].update(catalog=["read"], calls=[{"name": "read", "id": "r"}])
        self.report.update(
            profile=arm,
            client_image="base",
            adopted=False,
            search_calls=[],
            first_request_catalog=["read"],
            first_tool_catalog=["read"],
            tools_advertised=["read"],
            tool_calls=self.messages[0]["calls"],
            harbor_trial_name=name,
        )
        self.harbor["trial_name"] = name
        self.harbor["config"]["agent"]["kwargs"]["profile"] = arm
        self.persist()
        self.assertEqual(self.audit_trial()["status"], "invalid")
        self.messages[0]["installer_guidance_present"] = False
        self.persist()
        self.assertEqual(
            (self.audit_trial()["status"], self.audit_trial()["adopted"]),
            ("success", False),
        )
