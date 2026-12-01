"""Record search outcomes at the MCP transport, independently of client tool naming."""
from __future__ import annotations

import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

NAME = "zvec_grep_search"
HOP = {"connection", "keep-alive", "transfer-encoding", "content-length", "host", "proxy-connection"}


class MCPRecorder:
    def __init__(self, backend_port: int, trace_dir: Path, *, listen_port: int = 0):
        self.events = []
        self.lock = threading.Lock()
        self.path = trace_dir / "mcp.jsonl"
        recorder = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def forward(self):
                if self.path.split("?")[0] != "/mcp":
                    self.send_error(404)
                    return
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length) if length else None
                msg = json.loads(body) if body else {}
                conn = http.client.HTTPConnection("127.0.0.1", backend_port, timeout=600)
                try:
                    hdr = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
                    conn.request(self.command, self.path, body, hdr)
                    resp = conn.getresponse()
                    self.send_response(resp.status)
                    for k, v in resp.getheaders():
                        if k.lower() not in HOP:
                            self.send_header(k, v)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    is_sse = "text/event-stream" in str(resp.getheader("Content-Type"))
                    capture = self.command == "POST" and msg.get("method") in ("tools/list", "tools/call")
                    if is_sse:
                        while line := resp.readline():
                            if capture and line.startswith(b"data:"):
                                recorder.observe(msg, line[5:])
                            self.wfile.write(line)
                            if line.strip() == b"":
                                self.wfile.flush()
                    else:
                        raw = resp.read()
                        if capture:
                            recorder.observe(msg, raw)
                        self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    conn.close()

            do_POST = do_GET = do_DELETE = forward

        self.server = ThreadingHTTPServer(("127.0.0.1", listen_port), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/mcp"

    def observe(self, req, raw):
        try:
            msg = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return
        if msg.get("id") != req.get("id") or not ("result" in msg or "error" in msg):
            return
        result = msg.get("result") or {}
        event = {"method": req["method"], "id": req.get("id")}
        if req["method"] == "tools/list":
            event["catalog"] = [x["name"] for x in result.get("tools", [])]
        else:
            event["name"] = (req.get("params") or {}).get("name")
            content = "\n".join(str(x.get("text", "")) for x in result.get("content", []))
            if msg.get("error") or result.get("isError"):
                event["outcome"] = "error"
            elif any(line.startswith("#1 ") for line in content.splitlines()):
                event["outcome"] = "hits"
            elif "No matches." in content:
                event["outcome"] = "no_matches"
            else:
                event["outcome"] = "other"
            event["arguments"] = (req.get("params") or {}).get("arguments", {})
        with self.lock:
            self.events.append(event)
            with self.path.open("a") as f:
                f.write(json.dumps(event) + "\n")

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
