"""Claude Code with a local Anthropic Messages endpoint and a fixed MCP configuration."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

from .native_bridge import native_endpoint

VERSION = "2.1.332"


def install():
    subprocess.run(
        ["npm", "install", "--global", f"@anthropic-ai/claude-code@{VERSION}"],
        check=True,
    )


def run(
    model: str,
    prompt: str,
    workspace: Path,
    trace_dir: Path,
    base_url: str,
    mcp_url: str | None,
) -> str:
    trace_dir.mkdir(parents=True, exist_ok=True)
    events = trace_dir / "claude.jsonl"
    with (
        tempfile.TemporaryDirectory(prefix="claude-trial-") as home,
        native_endpoint("messages", model, base_url) as endpoint,
    ):
        env = {
            "HOME": home,
            "PATH": os.environ["PATH"],
            "LANG": "C.UTF-8",
            "CLAUDE_CONFIG_DIR": str(Path(home) / ".claude"),
            "ANTHROPIC_BASE_URL": endpoint,
            "ANTHROPIC_AUTH_TOKEN": "study-local",
            "ANTHROPIC_MODEL": model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
            "CLAUDE_CODE_SUBAGENT_MODEL": model,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
        }
        servers = {} if mcp_url is None else {"zg": {"type": "http", "url": mcp_url}}
        mcp = json.dumps({"mcpServers": servers})
        with events.open("w") as out, (trace_dir / "claude.stderr").open("w") as err:
            p = subprocess.run(
                [
                    "claude",
                    "--print",
                    "--verbose",
                    "--output-format",
                    "stream-json",
                    "--model",
                    model,
                    "--permission-mode",
                    "bypassPermissions",
                    "--strict-mcp-config",
                    "--mcp-config",
                    mcp,
                    "--disallowedTools",
                    "WebFetch",
                    "WebSearch",
                    "--",
                    prompt,
                ],
                cwd=workspace,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
            )
        if p.returncode:
            raise RuntimeError(
                f"Claude Code exited {p.returncode}; see claude.jsonl and claude.stderr"
            )
    for line in events.read_text().splitlines():
        if line.startswith("{"):
            obj = json.loads(line)
            if (
                obj.get("type") == "result"
                and obj.get("subtype") == "success"
                and not obj.get("is_error")
            ):
                return obj["result"]
    raise RuntimeError("Claude Code did not produce a successful result")
