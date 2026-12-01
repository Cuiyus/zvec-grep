"""Run pinned OpenCode with the trial's user configuration and installed guidance."""

import json
import os
import subprocess
from pathlib import Path

VERSION = "1.18.4"


def install():
    subprocess.run(["npm", "install", "--global", "--no-audit", "--no-fund", f"opencode-ai@{VERSION}"], check=True)


def provider_overlay(model: str, base_url: str) -> dict:
    # Match the historical OpenCode execution settings, including child sessions.
    options = {"enable_thinking": True}
    if model != "qwen3.7-max":
        options["reasoningEffort"] = "high"
    spec = {"temperature": True, "options": options, "limit": {"context": 0, "output": 32000}}
    if model.startswith("qwen"):
        spec["interleaved"] = {"field": "reasoning_content"}
    permission = {"websearch": "deny", "webfetch": "deny"}
    return {
        "model": "custom-openai/" + model,
        "provider": {
            "custom-openai": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Custom OpenAI Compatible",
                "options": {"baseURL": base_url, "apiKey": "{env:OPENAI_API_KEY}"},
                "models": {model: spec},
            }
        },
        "agent": {
            name: {"temperature": 0, "options": {"seed": 42}, "permission": permission}
            for name in ("build", "plan", "general", "explore", "compaction", "title", "summary")
        },
        "permission": permission,
    }


def final_answer(events: Path) -> str:
    session = None
    pieces = []
    answer = ""
    with events.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            if event.get("type") == "error":
                raise RuntimeError("OpenCode reported an error; see opencode.jsonl")
            if session is None and event.get("type") == "step_start":
                session = event["sessionID"]
            if session is None or event.get("sessionID") != session:
                continue
            kind, part = event.get("type"), event.get("part", {})
            if kind == "step_start":
                pieces = []
                answer = ""
            elif kind == "text":
                pieces.append(part["text"])
            elif kind == "step_finish" and part.get("reason") == "stop":
                answer = "\n".join(pieces).strip()
    if not answer:
        raise RuntimeError("OpenCode produced no completed final answer; see opencode.jsonl")
    return answer


def run(model: str, prompt: str, workspace: Path, trace_dir: Path, base_url: str, mcp_url: str | None) -> str:
    # The installer's global opencode.json and AGENTS.md remain in this HOME.
    # The inline overlay supplies the model route and merges with that config.
    env = {
        **os.environ,
        "OPENAI_API_KEY": "study-local",
        "OPENCODE_CONFIG_CONTENT": json.dumps(provider_overlay(model, base_url)),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
    }
    trace_dir.mkdir(parents=True, exist_ok=True)
    events = trace_dir / "opencode.jsonl"
    with events.open("w", encoding="utf-8") as out, (trace_dir / "opencode.stderr").open("w", encoding="utf-8") as err:
        result = subprocess.run(
            ["opencode", "--model=custom-openai/" + model, "run", "--format=json",
             "--thinking", "--dangerously-skip-permissions", "--", prompt],
            cwd=workspace, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
        )
    if result.returncode:
        raise RuntimeError(f"OpenCode exited {result.returncode}; see opencode.jsonl and opencode.stderr")
    return final_answer(events)
