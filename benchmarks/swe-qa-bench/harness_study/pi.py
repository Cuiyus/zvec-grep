"""Run the stock Pi CLI, including its native MCP codemode discovery."""

import json
import os
import subprocess
import tempfile
from pathlib import Path

VERSION = "1.7.0"


def install():
    subprocess.run(
        ["npm", "install", "--global", "--no-audit", "--no-fund",
         f"@earendil-works/pi-coding-agent@{VERSION}"],
        check=True,
    )


def run(model: str, prompt: str, workspace: Path, trace_dir: Path,
        base_url: str, mcp_url: str | None) -> str:
    trace_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pi-study-") as temp:
        agent = Path(temp) / "agent"
        agent.mkdir()
        route = {
            "api": "openai-completions", "apiKey": "study-local", "baseUrl": base_url,
            "compat": {"supportsDeveloperRole": False, "supportsStore": False,
                       "maxTokensField": "max_tokens"},
            "models": [{"id": model, "input": ["text"], "contextWindow": 131072,
                        "maxTokens": 32000, "reasoning": True}],
        }
        (agent / "models.json").write_text(json.dumps({"providers": {"study": route}}))
        if mcp_url is not None:
            (agent / "mcp.json").write_text(json.dumps({"mcpServers": {"zg": {"url": mcp_url}}}))
        # Session events contain all completed model messages and tool calls. Streaming
        # updates repeat partial messages and may be many orders of magnitude larger.
        env = {**os.environ, "PI_CODING_AGENT_DIR": str(agent), "PI_OFFLINE": "1"}
        args = ["pi", "--provider", "study", "--model", model, "--no-session",
                "--mode", "json"]
        if mcp_url is None:
            args.append("--no-mcp")
        args.extend(["--print", prompt])
        answer = None
        with ((trace_dir / "pi.jsonl").open("w") as trace,
              (trace_dir / "pi.stderr").open("w") as stderr,
              subprocess.Popen(args, cwd=workspace, env=env, stdout=subprocess.PIPE,
                               stderr=stderr, text=True) as process):
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = event.get("type")
                if kind in {"message_end", "tool_execution_start", "tool_execution_end", "agent_settled"}:
                    trace.write(line)
                if kind == "message_end":
                    message = event.get("message", {})
                    if message.get("role") == "assistant":
                        answer = None
                        if message.get("stopReason") == "stop":
                            answer = "".join(b["text"] for b in message.get("content", [])
                                             if b.get("type") == "text")
            if process.wait() or not answer or not answer.strip():
                raise RuntimeError("Pi did not return a completed answer; see pi.jsonl and pi.stderr")
    return answer
