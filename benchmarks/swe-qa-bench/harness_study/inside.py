"""Launch one real client against an indexed repository in a fresh trial container."""
import importlib
import json
import socket
import subprocess
import sys
import time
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


def main():
    harness, model, api_base = sys.argv[1:]
    workspace, trace = Path("/app"), Path("/out")
    prompt = (trace / "prompt.txt").read_text()
    adapter = importlib.import_module("harness_study." + harness)
    remote = urlsplit(api_base)
    relay = subprocess.Popen(["socat", "TCP-LISTEN:8790,bind=127.0.0.1,reuseaddr,fork",
                              f"TCP:{remote.hostname}:{remote.port}"])
    api_base = "http://127.0.0.1:8790/v1"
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
                start = time.monotonic()
                info = {"harness": harness, "version": adapter.VERSION, "model": model, "setup_catalog": catalog}
                (trace / "agent.json").write_text(json.dumps(info))
                try:
                    answer = adapter.run(model, prompt, workspace, trace, api_base, recorder.url)
                    if not isinstance(answer, str) or not answer.strip():
                        raise ValueError("client returned no answer")
                    (trace / "answer.txt").write_text(answer)
                finally:
                    info.update(agent_seconds=time.monotonic() - start, mcp_events=len(recorder.events))
                    (trace / "agent.json").write_text(json.dumps(info))
        finally:
            relay.terminate()
            relay.wait(timeout=5)
            daemon.terminate()
            try:
                daemon.wait(timeout=8)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.wait()
if __name__ == "__main__":
    main()
