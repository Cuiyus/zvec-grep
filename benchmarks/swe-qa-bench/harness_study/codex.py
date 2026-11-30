"""Codex CLI against a local Responses-to-Chat endpoint and a real HTTP MCP server."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

from .native_bridge import native_endpoint

VERSION = "0.172.0"


def install():
    subprocess.run(
        ["npm", "install", "--global", f"@openai/codex@{VERSION}"], check=True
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
    with (
        tempfile.TemporaryDirectory(prefix="codex-trial-") as home,
        native_endpoint("responses", model, base_url) as endpoint,
    ):
        codex_home = Path(home) / ".codex"
        codex_home.mkdir()
        config = f"""
model_provider = "study"
model = {json.dumps(model)}
web_search = "disabled"
[model_providers.study]
name = "Study"
base_url = {json.dumps(endpoint + "/v1")}
wire_api = "responses"
supports_websockets = false
env_key = "STUDY_LOCAL_KEY"
[projects.{json.dumps(str(workspace))}]
trust_level = "trusted"
"""
        if mcp_url is not None:
            config += f"""
[mcp_servers.zg]
url = {json.dumps(mcp_url)}
startup_timeout_sec = 30
tool_timeout_sec = 180
"""
        (codex_home / "config.toml").write_text(config)
        env = {
            "HOME": home,
            "CODEX_HOME": str(codex_home),
            "PATH": os.environ["PATH"],
            "STUDY_LOCAL_KEY": "study-local",
            "LANG": "C.UTF-8",
        }
        answer = Path(home) / "final.txt"
        with (
            (trace_dir / "codex.jsonl").open("w") as out,
            (trace_dir / "codex.stderr").open("w") as err,
        ):
            p = subprocess.run(
                [
                    "codex",
                    "exec",
                    "--json",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "--sandbox",
                    "danger-full-access",
                    "--output-last-message",
                    str(answer),
                    "-",
                ],
                cwd=workspace,
                env=env,
                input=prompt,
                text=True,
                stdout=out,
                stderr=err,
            )
        if p.returncode or not answer.exists():
            raise RuntimeError(
                f"Codex CLI exited {p.returncode}; see codex.jsonl and codex.stderr"
            )
        return answer.read_text().strip()
