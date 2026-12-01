"""Codex CLI against a local Responses-to-Chat endpoint and a real HTTP MCP server."""

import json
import os
from pathlib import Path
import subprocess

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
    with native_endpoint("responses", model, base_url) as endpoint:
        codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        codex_home.mkdir(parents=True, exist_ok=True)
        provider = (
            '{name="Study",wire_api="responses",supports_websockets=false,'
            'env_key="STUDY_LOCAL_KEY",base_url=' + json.dumps(endpoint + "/v1") + '}'
        )
        env = {
            **os.environ,
            "CODEX_HOME": str(codex_home),
            "STUDY_LOCAL_KEY": "study-local",
        }
        answer = trace_dir / "codex-answer.txt"
        with (
            (trace_dir / "codex.jsonl").open("w") as out,
            (trace_dir / "codex.stderr").open("w") as err,
        ):
            p = subprocess.run(
                [
                    "codex",
                    "-c", 'model_provider="study"',
                    "-c", "model_providers.study=" + provider,
                    "-c", 'web_search="disabled"',
                    "-c", f'projects.{json.dumps(str(workspace))}.trust_level="trusted"',
                    "exec", "--model", model,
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
