"""Run dsh's headless profile with its bundled gateway provider and MCP client."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

VERSION = "0.2.2-rc.5"


def install():
    subprocess.run(
        ["npm", "install", "--global", "--no-audit", "--no-fund",
         f"@deepseek-ai/dsh@{VERSION}"],
        check=True,
    )


def run(model: str, prompt: str, workspace: Path, trace_dir: Path,
        base_url: str, mcp_url: str | None) -> str:
    trace_dir.mkdir(parents=True, exist_ok=True)
    route = {"apiKeyEnv": "STUDY_DEEPSEEK_KEY", "api": "openai-completions",
             "baseURL": base_url,
             "models": [{"id": model, "input": ["text"], "contextWindow": 131072,
                         "maxTokens": 32000}],
             "compat": {"maxTokensField": "max_tokens", "supportsDeveloperRole": False,
                        "supportsStore": False}}
    patch = [
        {"id": "llm-pi-ai", "config": {"providers": {"study": route}}},
        {"id": "agent-default-model", "config": {"provider": "study", "model": model}},
    ]
    if mcp_url is not None:
        patch.append({"insert": [{"id": "mcp-zg", "name": "@deepseek-ai/dsh-mcp-client",
                                  "config": {"serverName": "zg", "transport": "streamable-http",
                                             "url": mcp_url, "failOnStartupError": True}}]})
    with tempfile.TemporaryDirectory(prefix="dsh-study-") as temp:
        overlay = Path(temp) / "study.yml"
        overlay.write_text(json.dumps(patch))
        env = {**os.environ, "DSH_HOME": str(Path(temp) / "dsh"), "STUDY_DEEPSEEK_KEY": "study-local"}
        # Only the unprivileged process in the benchmark's isolated container owns
        # these permissions. The Docker filesystem and network boundary stays active.
        args = ["dsh", "headless", "--patch", str(overlay), "--json",
                "--permission-mode", "danger-full-access", "--approval-policy", "never", "-"]
        log_path = trace_dir / "deepseek.jsonl"
        with log_path.open("w") as trace, (trace_dir / "deepseek.stderr").open("w") as stderr:
            proc = subprocess.run(args, input=prompt, text=True, cwd=workspace, env=env,
                                  stdout=trace, stderr=stderr)
        if proc.returncode:
            raise RuntimeError(f"dsh exited with {proc.returncode}; see deepseek.jsonl and deepseek.stderr")
        final = None
        with log_path.open() as stream:
            for line in stream:
                if line.startswith("{"):
                    event = json.loads(line)
                    if event.get("type") == "final":
                        final = event
        if not final or (final.get("reason") or {}).get("kind") != "completed" or not final.get("text", "").strip():
            raise RuntimeError("dsh did not emit a completed final answer; see deepseek.jsonl")
        return final["text"]
