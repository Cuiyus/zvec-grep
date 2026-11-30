"""Run pinned Qwen Code headlessly with its own OpenAI provider and HTTP MCP client."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

VERSION = "0.29.0"


def install():
    subprocess.run(["npm", "install", "--global", f"@qwen-code/qwen-code@{VERSION}"], check=True)


def run(model: str, prompt: str, workspace: Path, trace_dir: Path, base_url: str, mcp_url: str | None) -> str:
    trace_dir.mkdir(parents=True, exist_ok=True)
    events = trace_dir / "qwen.jsonl"
    settings = {
        "security": {"auth": {"selectedType": "openai"}},
        "model": {"name": model},
        "modelProviders": {
            "openai": [{"id": model, "name": model, "baseUrl": base_url, "envKey": "OPENAI_API_KEY"}]
        },
        "telemetry": {"enabled": False},
    }
    if mcp_url is not None:
        settings["mcpServers"] = {"zg": {"httpUrl": mcp_url, "trust": True}}
    else:
        settings["mcp"] = {"allowed": []}
    with tempfile.TemporaryDirectory(prefix="qwen-study-") as home:
        config = Path(home) / ".qwen"
        config.mkdir()
        (config / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        env = {
            "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "HOME": home,
            "OPENAI_API_KEY": "study-local", "OPENAI_BASE_URL": base_url,
            "OPENAI_MODEL": model,
        }
        with events.open("w", encoding="utf-8") as out, (trace_dir / "qwen.stderr").open("w", encoding="utf-8") as err:
            result = subprocess.run(
                ["qwen", "--model", model, "--approval-mode", "yolo", "--output-format", "stream-json", "-p", prompt],
                env=env, cwd=workspace, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
            )
        if result.returncode:
            raise RuntimeError(f"Qwen Code exited {result.returncode}; see qwen.jsonl and qwen.stderr")
    with events.open(encoding="utf-8") as f:
        for line in f:
            if not line.lstrip().startswith("{"):
                continue
            ev = json.loads(line)
            if ev.get("type") == "result" and ev.get("subtype") == "success" and not ev.get("is_error"):
                answer = ev.get("result")
                if isinstance(answer, str) and answer.strip():
                    return answer
    raise RuntimeError("Qwen Code produced no successful answer in qwen.jsonl")
