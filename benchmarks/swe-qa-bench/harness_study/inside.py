"""Launch one real client in a fresh baseline or indexed trial container."""
import argparse
import importlib
import json
import os
import shutil
import socket
import subprocess
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from harness_study.mcp_trace import MCPRecorder


def setup_catalog():
    protocol = "2026-07-28"
    data = {"jsonrpc": "2.0", "id": 1, "method": "tools/list",
            "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": protocol,
                              "io.modelcontextprotocol/clientInfo": {"name": "sweqa-setup", "version": "1"},
                              "io.modelcontextprotocol/clientCapabilities": {}}}}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": protocol, "Mcp-Method": "tools/list"}
    req = Request("http://127.0.0.1:7999/mcp", data=json.dumps(data).encode(), headers=headers)
    with urlopen(req, timeout=20) as response:
        data = response.read().decode().strip()
    if not data.startswith("{"):
        data = next(line[5:].strip() for line in data.splitlines() if line.startswith("data:"))
    names = [tool["name"] for tool in json.loads(data)["result"]["tools"]]
    if "zvec_grep_search" not in names:
        raise RuntimeError("search missing from live zg catalog")
    return names


@contextmanager
def zg_mcp(workspace, trace):
    with (trace / "mcp-server.log").open("w") as log:
        daemon = subprocess.Popen(["zg", "--server", "run", "--listen", "127.0.0.1:7999"], cwd=workspace, stdout=log, stderr=log)
        try:
            for _ in range(150):
                if daemon.poll() is not None:
                    raise RuntimeError("zg exited before serving MCP")
                try:
                    with socket.create_connection(("127.0.0.1", 7999), timeout=.3):
                        break
                except OSError:
                    time.sleep(.2)
            else:
                raise RuntimeError("zg MCP did not start")
            catalog = setup_catalog()
            with MCPRecorder(7999, trace) as recorder:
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
    parser.add_argument("harness")
    parser.add_argument("model")
    parser.add_argument("api_base")
    parser.add_argument("profile", nargs="?", choices=("zg", "baseline"), default="zg")
    args = parser.parse_args()
    workspace, trace = Path("/app"), Path("/out")
    prompt = (trace / "prompt.txt").read_text()
    adapter = importlib.import_module("harness_study." + args.harness)
    info = {"harness": args.harness, "version": adapter.VERSION, "model": args.model}
    agent_file = trace / "agent.json"

    if args.profile == "baseline":
        info.update(profile="baseline", setup_catalog=[], mcp_events=0,
                    zg_cli_absent=shutil.which("zg") is None,
                    zg_index_absent=not os.path.lexists(workspace / ".zg"))
        agent_file.write_text(json.dumps(info))
        if not info["zg_cli_absent"] or not info["zg_index_absent"]:
            raise RuntimeError("baseline requires both zg and /app/.zg to be absent")
        session = nullcontext(([], None))
    else:
        session = zg_mcp(workspace, trace)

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
                info.update(agent_seconds=time.monotonic() - start, mcp_events=len(recorder.events) if recorder else 0)
                agent_file.write_text(json.dumps(info))
    finally:
        relay.terminate()
        relay.wait(timeout=5)


if __name__ == "__main__":
    main()
