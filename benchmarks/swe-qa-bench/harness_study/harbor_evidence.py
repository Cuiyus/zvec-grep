"""Audit a published paired Harbor trial using its raw client, MCP, gateway, and verifier files."""

from __future__ import annotations

import hashlib
import json
import math

SEARCH = "zvec_grep_search"
RUBRIC = {"correctness", "completeness", "relevance", "clarity", "coherence"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def json_file(path, name):
    return json.loads(path.joinpath(name).read_text(encoding="utf-8"))


def records(path):
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def audit_gateway(rows, report):
    model = report["model"]
    generation = {
        "temperature": 0,
        "seed": 42,
        "enable_thinking": True,
        "max_tokens": 32000,
    }
    if model != "qwen3.7-max":
        generation["reasoning_effort"] = "high"
    ok = []
    for row in rows:
        require(
            type(row["installer_guidance_present"]) is bool,
            "missing guidance observation",
        )
        if row.get("error") != "wrong_requested_model":
            require(
                row["request_model"] == model and row["generation"] == generation,
                "wrong upstream request settings",
            )
        if row["status"] is not None and 200 <= row["status"] < 300:
            ok.append(row)
    complete = bool(ok) and all(
        type(r["prompt_tokens"]) is int and r["prompt_tokens"] > 0 and not r["error"]
        for r in ok
    )
    complete = complete and all(r["status"] is not None for r in rows)
    bill = sum(r["prompt_tokens"] for r in ok) if complete else None
    ordered = sorted(rows, key=lambda r: r["start_time"])
    expected = {
        "request_count": len(rows),
        "usage_complete": complete,
        "input_tokens": bill,
        "request_models": sorted(
            {r["request_model"] for r in rows if isinstance(r["request_model"], str)}
        ),
        "response_models": sorted({m for r in rows for m in r["response_models"]}),
        "tools_advertised": sorted({t for r in rows for t in r["catalog"]}),
        "tool_calls": [c for r in rows for c in r["calls"]],
        "tool_results": sorted(
            {i for r in rows for i in r["observed_results"] if isinstance(i, str)}
        ),
        "errors": [r["error"] for r in rows if r["error"]],
        "installer_guidance_present": any(
            r["installer_guidance_present"] for r in rows
        ),
        "first_request_catalog": ordered[0]["catalog"] if rows else [],
        "first_tool_catalog": next((r["catalog"] for r in ordered if r["catalog"]), []),
    }
    for key, value in expected.items():
        require(value == report[key], "gateway ledger disagrees with " + key)
    if report["profile"] == "baseline":
        names = expected["tools_advertised"] + [
            c["name"] for c in expected["tool_calls"]
        ]
        require(
            not any("zvec_grep" in n.lower() for n in names),
            "zg advertised or called in baseline",
        )
        require(
            not any(r["installer_guidance_present"] for r in rows),
            "zg guidance in baseline",
        )
    return bill


def audit_client(client, report, info, interrupted, events):
    arm, harness = report["profile"], report["harness"]
    path = client.joinpath("mcp.jsonl")
    for event in events:
        require(event["method"] in ("tools/call", "tools/list"), "unknown MCP event")
        if event["method"] == "tools/call":
            require(
                isinstance(event["name"], str)
                and event["outcome"] in ("hits", "no_matches", "error", "other"),
                "invalid MCP call",
            )
    calls = [e for e in events if e["method"] == "tools/call" and e["name"] == SEARCH]
    used = any(e["outcome"] in ("hits", "no_matches") for e in calls)
    require(
        report["search_calls"] == calls and report["adopted"] is used,
        "search report differs from MCP events",
    )
    if info:
        for key in ("model", "harness", "profile", "version"):
            require(info[key] == report[key], "wrong client " + key)
    require(
        report["agent_seconds"] == info.get("agent_seconds"), "client duration mismatch"
    )
    if info.get("agent_seconds") is not None:
        seconds = info["agent_seconds"]
        require(
            type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0,
            "invalid client duration",
        )
        if path.is_file():
            first = next(
                (e["catalog"] for e in events if e["method"] == "tools/list"), []
            )
            require(
                info["mcp_events"] == len(events)
                and info["first_client_catalog"] == first,
                "client MCP counts or catalog disagree",
            )

    stamp = client.joinpath("installer.json")
    if not stamp.is_file():
        require(interrupted and not events, "missing installer evidence")
        return None
    audit = json.loads(stamp.read_text(encoding="utf-8"))
    require(audit["target"] == harness, "installer target mismatch")
    if arm == "baseline":
        require(
            audit["ran"] is False
            and not events
            and not client.joinpath("installer-guidance.md").is_file(),
            "baseline installer or MCP contamination",
        )
        setup = (
            info.get("zg_cli_absent") is True and info.get("zg_index_absent") is True
        )
    else:
        require(
            audit["ran"] is True
            and audit["argv"]
            == [
                "zg",
                "--install",
                "--target",
                harness,
                "--yes",
                "--mcp-transport",
                "http",
            ],
            "incorrect installer command",
        )
        if "installer" not in info and interrupted and not events:
            return None  # e.g. installer/setup failure before a CLI could run
        require(
            audit == info.get("installer")
            and audit["exit_code"] == 0
            and audit["transport"] == "http",
            "incomplete installer evidence",
        )
        server = audit["server"]
        require(
            audit["server_name"] == "zvec_grep"
            and audit["url"] == "http://127.0.0.1:7999/mcp"
            and server.get("url", server.get("httpUrl")) == audit["url"],
            "incorrect installed MCP server",
        )
        require(
            harness != "qwen" or server.get("alwaysLoadTools") is True,
            "Qwen alwaysLoadTools missing",
        )
        text = client.joinpath("installer-guidance.md").read_text(encoding="utf-8")
        require(
            SEARCH in text
            and hashlib.sha256(text.encode()).hexdigest() == audit["guidance_sha256"],
            "installer guidance differs from artifact",
        )
        setup = SEARCH in info.get("setup_catalog", [])
    if not interrupted:
        require(setup and path.is_file(), "missing completed setup or MCP record")
    if used:
        require(setup, "search without verified setup")
        return True
    return False if setup and path.is_file() else None


def audit_trial(path, report, manifest, *, pilot):
    result = {
        "status": "invalid",
        "reason": None,
        "adopted": None,
        "input_tokens": None,
        "score": None,
        "agent_seconds": None,
        "harbor_trial_id": None,
    }
    try:
        harbor = json_file(path, "harbor/result.json")
        harness, arm, model = report["harness"], report["profile"], report["model"]
        require(
            arm in ("zg", "baseline")
            and report["stage"] == ("pilot" if pilot else "full"),
            "wrong profile/stage",
        )
        require(
            report["candidate"]
            == manifest["revision"]
            == manifest["candidate"]["candidate_commit"]
            and harness == manifest["harness"]
            and report["client_image"] == manifest["images"][arm]
            and report["version"] == manifest["native_version"]
            and report["harbor_version"] == manifest["harbor_version"],
            "candidate, image or harness version mismatch",
        )
        name = f"{harness}-{report['task']}-{arm}-{report['trial']}"
        require(
            harbor["id"] == report["harbor_trial_id"]
            and harbor["trial_name"] == report["harbor_trial_name"] == name,
            "Harbor trial identity mismatch",
        )
        result["harbor_trial_id"] = harbor["id"]
        who = harbor["agent_info"]
        require(
            who["name"] == harness
            and who["version"] == report["version"]
            and who["model_info"]["name"] == model,
            "wrong Harbor agent or model",
        )
        error = (harbor.get("exception_info") or {}).get("exception_type")
        require(report["harbor_error"] == error, "Harbor exception mismatch")
        cfg = harbor["config"]
        agent, verifier = cfg["agent"], cfg["verifier"]
        require(
            agent.get("import_path") == "harness_study.harbor_job:NativeAgent"
            and agent["model_name"] == model
            and agent["kwargs"]["harness"] == harness
            and agent["kwargs"]["profile"] == arm
            and verifier.get("import_path") == "harness_study.harbor_job:SelfJudge"
            and verifier["kwargs"]["model"] == model
            and verifier["kwargs"]["pilot"] is pilot,
            "wrong task agent/verifier configuration",
        )
        client = path.joinpath("client")
        prompt = client.joinpath("prompt.txt")
        if prompt.is_file():
            require(
                hashlib.sha256(prompt.read_text(encoding="utf-8").encode()).hexdigest()
                == report["question_sha256"],
                "question digest differs from actual client prompt",
            )
        else:
            require(error, "missing client prompt")
        info = (
            json_file(client, "agent.json")
            if client.joinpath("agent.json").is_file()
            else {}
        )
        mcp_path = client.joinpath("mcp.jsonl")
        mcp_events = records(mcp_path) if mcp_path.is_file() else []
        adopted = audit_client(client, report, info, bool(error), mcp_events)
        gateway_path = path.joinpath("gateway.jsonl")
        gateway_rows = records(gateway_path) if gateway_path.is_file() else []
        if gateway_path.is_file():
            tokens = audit_gateway(gateway_rows, report)
        else:
            require(
                error
                and not report["request_count"]
                and report["input_tokens"] is None,
                "missing gateway record",
            )
            tokens = None
        if error:
            require(report["error"] == error, "failure summary disagrees with Harbor")
            result.update(status="failed", reason=error, adopted=adopted)
            return result
        require(
            harbor.get("agent_execution") and harbor.get("verifier_result"),
            "missing Harbor execution or verifier",
        )
        require(info.get("agent_seconds") is not None, "missing client duration")
        answer = client.joinpath("answer.txt").read_text(encoding="utf-8").strip()
        require(answer, "empty final answer")
        rewards = harbor["verifier_result"]["rewards"]
        failure = None
        if report["request_models"] != [model] or not report["response_models"]:
            failure = "missing model evidence"
        elif any(m.casefold() != model.casefold() for m in report["response_models"]):
            failure = "unexpected provider model"
        if pilot:
            marker = verifier["kwargs"]["task_record"]["marker"]
            require(
                isinstance(marker, str)
                and marker
                and int(marker in answer) == rewards["marker_found"]
                and report["score"] is None,
                "pilot marker differs from the actual answer",
            )
            if (
                not rewards["marker_found"]
                or not report["tool_calls"]
                or tokens is None
            ):
                failure = (
                    failure
                    or "pilot failed native repository marker or token accounting"
                )
            elif arm == "zg" and not (
                SEARCH
                in next(
                    (e["catalog"] for e in mcp_events if e["method"] == "tools/list"),
                    [],
                )
                and report["installer_guidance_present"]
                and (
                    adopted
                    or any(
                        SEARCH in name or "toolsearch" in name.replace("_", "").lower()
                        for name in report["tools_advertised"]
                    )
                )
            ):
                failure = (
                    failure or "pilot could not verify client discovery of zg search"
                )
            elif (
                arm == "zg"
                and harness == "qwen"
                and not any(SEARCH in n for n in report["first_tool_catalog"])
            ):
                failure = (
                    failure
                    or "Qwen installer failed to expose zg in the first tool-bearing request"
                )
        else:
            judge = json_file(path, "judge.json")
            scores = judge["scores"]
            require(
                judge["model"] == model
                and judge["label"] == model + "-self-judge-v1"
                and set(scores) == RUBRIC
                and all(type(v) is int and 1 <= v <= 20 for v in scores.values()),
                "invalid self-judge rubric or model",
            )
            require(
                sum(scores.values())
                == judge["total"]
                == rewards["score"]
                == report["score"],
                "judge total differs from Harbor reward or report",
            )
        require(
            report["error"] == failure, "computed outcome differs from trial report"
        )
        if failure:
            result.update(status="failed", reason=failure, adopted=adopted)
            return result
        result.update(
            status="success",
            adopted=adopted,
            input_tokens=tokens,
            score=report["score"],
            agent_seconds=info["agent_seconds"],
        )
    except (
        OSError,
        UnicodeError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
    ) as exc:
        result["reason"] = str(exc)
    return result
