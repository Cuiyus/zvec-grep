"""Run one native CLI in its fresh Harbor trial, with the product installer or a clean baseline."""
import argparse
import hashlib
import importlib
import json
import os
import shutil
import socket
import subprocess
import time
import tomllib
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import yaml

from harness_study.mcp_trace import MCPRecorder, NAME


def setup_catalog(port):
    protocol = "2026-07-28"
    data = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
            "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": protocol,
                              "io.modelcontextprotocol/clientInfo": {"name": "sweqa-setup", "version": "1"},
                              "io.modelcontextprotocol/clientCapabilities": {}}}}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": protocol, "Mcp-Method": "tools/list"}
    req = Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(data).encode(), headers=headers)
    with urlopen(req, timeout=20) as response:
        data = response.read().decode().strip()
    if not data.startswith("{"):
        data = next(line[5:].strip() for line in data.splitlines() if line.startswith("data:"))
    names = [tool["name"] for tool in json.loads(data)["result"]["tools"]]
    if NAME not in names:
        raise RuntimeError("zg search missing from the live catalog")
    return names


def installed_files(harness):
    home = Path.home()
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    paths = {
        "codex": (home / ".codex/config.toml", home / ".codex/AGENTS.md"),
        "claude": (home / ".claude.json", home / ".claude/CLAUDE.md"),
        "qwen": (home / ".qwen/settings.json", home / ".qwen/QWEN.md"),
        "opencode": (config_home / "opencode/opencode.json", config_home / "opencode/AGENTS.md"),
        "deepseek": (home / ".dsh/cordis.patch.yml", home / ".dsh/AGENTS.md"),
    }
    return paths[harness]


def integration_evidence(harness, config, guidance, url, trace):
    raw = config.read_bytes()
    if harness == "deepseek":
        entries = yaml.safe_load(raw)
        server = next(plugin["config"] for item in entries for plugin in item.get("insert", [])
                      if plugin.get("name") == "@deepseek-ai/dsh-mcp-client"
                      and plugin.get("config", {}).get("serverName") == "zvec_grep")
    elif harness == "codex":
        server = tomllib.loads(raw.decode())["mcp_servers"]["zvec_grep"]
    else:
        key = "mcp" if harness == "opencode" else "mcpServers"
        server = json.loads(raw)[key]["zvec_grep"]
    if server.get("url", server.get("httpUrl")) != url:
        raise RuntimeError(f"{harness} installer registered a different MCP URL")
    instructions = guidance.read_bytes()
    if b"zvec_grep_search" not in instructions:
        raise RuntimeError(f"{harness} installer did not write zg search guidance")
    (trace / "installer-guidance.md").write_bytes(instructions)
    return {"config_file": str(config), "config_sha256": hashlib.sha256(raw).hexdigest(),
            "guidance_file": str(guidance), "guidance_sha256": hashlib.sha256(instructions).hexdigest(),
            "server_name": "zvec_grep", "server": server}


@contextmanager
def zg_mcp(harness, workspace, trace, info, *, port=7999, backend_port=7998):
    url = f"http://127.0.0.1:{port}/mcp"
    args = ["zg", "--install", "--target", harness, "--yes", "--mcp-transport", "http"]
    config, guidance = installed_files(harness)
    audit = {"ran": True, "argv": args, "target": harness, "transport": "http", "url": url}
    # First let the normal installer start the daemon and select its own guidance version.
    # Then put the recorder at that *same* address. No client MCP configuration is rewritten.
    with (trace / "installer.log").open("w") as log:
        installed = subprocess.run(args, cwd=workspace, stdout=log, stderr=subprocess.STDOUT)
        audit["exit_code"] = installed.returncode
        try:
            installed.check_returncode()
            audit.update(integration_evidence(harness, config, guidance, url, trace))
        finally:
            (trace / "installer.json").write_text(json.dumps(audit, indent=2))
        subprocess.run(["zg", "--server", "off"], cwd=workspace, stdout=log, stderr=subprocess.STDOUT, check=True)
    info["installer"] = audit
    with (trace / "mcp-server.log").open("w") as log:
        daemon = subprocess.Popen(["zg", "--server", "run", "--listen", f"127.0.0.1:{backend_port}"],
                                  cwd=workspace, stdout=log, stderr=log)
        try:
            for _ in range(150):
                if daemon.poll() is not None:
                    raise RuntimeError("zg exited before serving MCP")
                try:
                    with socket.create_connection(("127.0.0.1", backend_port), timeout=.3):
                        break
                except OSError:
                    time.sleep(.2)
            else:
                raise RuntimeError("zg MCP did not start")
            catalog = setup_catalog(backend_port)
            with MCPRecorder(backend_port, trace, listen_port=port) as recorder:
                if recorder.url != url:
                    raise RuntimeError("MCP recorder address differs from the installed URL")
                yield catalog, recorder
        finally:
            daemon.terminate()
            try:
                daemon.wait(timeout=8)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("harness", choices=("codex", "claude", "qwen", "opencode", "deepseek"))
    parser.add_argument("model")
    parser.add_argument("api_base")
    parser.add_argument("profile", choices=("zg", "baseline"))
    args = parser.parse_args()
    if args.harness == "deepseek":
        os.environ["DSH_HOME"] = str(Path.home() / ".dsh")
    workspace, trace = Path("/app"), Path("/out")
    prompt = (trace / "prompt.txt").read_text()
    adapter = importlib.import_module("harness_study." + args.harness)
    info = {"harness": args.harness, "version": adapter.VERSION, "model": args.model, "profile": args.profile,
            "setup_catalog": [], "first_client_catalog": [], "mcp_events": 0}
    agent_file = trace / "agent.json"
    agent_file.write_text(json.dumps(info))
    (trace / "mcp.jsonl").write_text("")
    if args.profile == "baseline":
        config, guidance = installed_files(args.harness)
        info.update(zg_cli_absent=shutil.which("zg") is None,
                    zg_index_absent=not any(os.path.lexists(workspace / n) for n in (".zg", ".zvec-grep")))
        if not info["zg_cli_absent"] or not info["zg_index_absent"] or config.exists() or guidance.exists():
            raise RuntimeError("baseline contains zg, an index, or existing client configuration")
        info["installer"] = {"ran": False, "target": args.harness}
        (trace / "installer.json").write_text(json.dumps(info["installer"]))
        session = nullcontext(([], None))
    else:
        session = zg_mcp(args.harness, workspace, trace, info)

    remote = urlsplit(args.api_base)
    relay = subprocess.Popen(["socat", "TCP-LISTEN:8790,bind=127.0.0.1,reuseaddr,fork",
                              f"TCP:{remote.hostname}:{remote.port}"])
    try:
        with session as (catalog, recorder):
            start = time.monotonic()
            info["setup_catalog"] = catalog
            agent_file.write_text(json.dumps(info))
            try:
                answer = adapter.run(args.model, prompt, workspace, trace, "http://127.0.0.1:8790/v1",
                                     recorder.url if recorder else None)
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("client returned no answer")
                (trace / "answer.txt").write_text(answer)
            finally:
                events = recorder.events if recorder else []
                info.update(agent_seconds=time.monotonic() - start, mcp_events=len(events),
                            first_client_catalog=next((e["catalog"] for e in events if e["method"] == "tools/list"), []))
                agent_file.write_text(json.dumps(info))
    finally:
        relay.terminate()
        relay.wait(timeout=5)


if __name__ == "__main__":
    main()
