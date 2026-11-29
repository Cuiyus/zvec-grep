"""Launch one real client against an indexed repository in a fresh trial container."""
import importlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from harness_study.mcp_trace import MCPRecorder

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
            with MCPRecorder(7999, trace) as recorder:
                start = time.monotonic()
                answer = adapter.run(model, prompt, workspace, trace, api_base, recorder.url)
                elapsed = time.monotonic() - start
                if not isinstance(answer, str) or not answer.strip():
                    raise ValueError("client returned no answer")
                (trace / "answer.txt").write_text(answer)
                (trace / "agent.json").write_text(json.dumps({
                    "agent_seconds": elapsed, "harness": harness, "version": adapter.VERSION, "model": model,
                    "mcp_events": len(recorder.events),
                }))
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
