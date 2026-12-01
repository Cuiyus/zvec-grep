"""Record provider-side Chat Completions usage without putting a model key in the harness."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from zg_bench.core.protocol import model_request_spec
from zg_bench.settings import BENCHMARK_SEED


def has_installer_guidance(messages):
    phrases = (
        "Choose the evidence source before the retrieval mode.",
        "Follow the connected zvec-grep MCP server instructions and the zvec_grep_search tool description",
    )
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("system", "developer", "user"):
            continue
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(part["text"] for part in content
                              if isinstance(part, dict) and part.get("type") in ("text", "input_text")
                              and isinstance(part.get("text"), str))
        if isinstance(content, str) and any(phrase in content for phrase in phrases):
            return True
    return False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Gateway:
    def __init__(self, model: str, upstream_base_url: str, api_key: str, trace_dir: Path, *, bind_host="127.0.0.1"):
        self.model = model
        self.bind_host = bind_host
        self.spec = model_request_spec(model)
        self.upstream = upstream_base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.trace_path = Path(trace_dir) / "gateway.jsonl"
        self.records = []
        self.lock = threading.Lock()

    def __enter__(self):
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self.trace_path.write_text("", encoding="utf-8")
        gate = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                gate.handle(self)

        self.server = ThreadingHTTPServer((self.bind_host, 0), Handler)
        # Join request handlers on exit, including upstream requests that outlive a
        # cancelled client. The final usage ledger then covers the whole trial.
        self.server.daemon_threads = False
        self.base_url = f"http://{self.bind_host}:{self.server.server_port}/v1"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def record(self, row):
        with self.lock:
            self.records.append(row)
            with self.trace_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def handle(self, h):
        if h.path != "/v1/chat/completions":
            h.send_error(404)
            return
        if h.headers.get("Authorization") != "Bearer study-local":
            h.send_error(401)
            return
        try:
            data = json.loads(h.rfile.read(int(h.headers.get("Content-Length", "0"))))
            if not isinstance(data, dict):
                raise ValueError("expected object")
        except (ValueError, TypeError):
            h.send_error(400, "Invalid request body")
            return
        row = {
            "start_time": time.time(),
            "request_model": data.get("model"),
            "installer_guidance_present": has_installer_guidance(data.get("messages") or []),
            "response_models": [],
            "catalog": [t["function"]["name"] for t in data.get("tools") or [] if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name")],
            "observed_results": [m.get("tool_call_id") for m in data.get("messages", []) if m.get("role") == "tool"],
            "calls": [],
            "prompt_tokens": None,
            "status": None,
            "error": None,
        }
        if data.get("model") != self.model:
            row.update(status=400, error="wrong_requested_model")
            self.record(row)
            h.send_error(400, "The benchmark only serves the selected model")
            return

        # Use the same sampling and output limits as the fixed reference E2E run.
        # Retain the harness's own messages, tool catalog and tool choices.
        data.update(temperature=self.spec.temperature, seed=BENCHMARK_SEED,
                    enable_thinking=self.spec.enable_thinking, max_tokens=self.spec.max_tokens)
        data.pop("max_completion_tokens", None)
        if self.spec.reasoning_effort is None:
            data.pop("reasoning_effort", None)
        else:
            data["reasoning_effort"] = self.spec.reasoning_effort
        if data.get("stream"):
            data["stream_options"] = {**(data.get("stream_options") or {}), "include_usage": True}
        row["generation"] = {
            key: data[key] for key in ("temperature", "seed", "enable_thinking", "max_tokens", "reasoning_effort")
            if key in data
        }
        req = Request(self.upstream, data=json.dumps(data).encode(), headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + self.api_key,
            "Accept": "text/event-stream" if data.get("stream") else "application/json",
            "Accept-Encoding": "identity",
        })
        calls = {}
        sent_headers = False
        can_write = True

        def write(chunk):
            nonlocal can_write
            if can_write:
                try:
                    h.wfile.write(chunk)
                    h.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    can_write = False

        def observe(part):
            if not isinstance(part, dict):
                return
            if part.get("model") and part["model"] not in row["response_models"]:
                row["response_models"].append(part["model"])
            usage = part.get("usage") or {}
            if type(usage.get("prompt_tokens")) is int:
                # Some providers repeat cumulative request usage on every SSE delta.
                row["prompt_tokens"] = usage["prompt_tokens"]
            if part.get("error"):
                row["error"] = "provider_stream_error"
            for choice in part.get("choices") or []:
                msg = choice.get("message") or choice.get("delta") or {}
                for i, call in enumerate(msg.get("tool_calls") or []):
                    key = (choice.get("index", 0), call.get("index", i))
                    item = calls.setdefault(key, {"id": "", "name": ""})
                    if call.get("id"):
                        item["id"] = call["id"]
                    name = (call.get("function") or {}).get("name")
                    if name:
                        item["name"] += name

        try:
            try:
                upstream = build_opener(NoRedirect).open(req, timeout=600)
            except HTTPError as err:
                upstream = err
            with upstream as res:
                row["status"] = res.code
                ct = res.headers.get("Content-Type", "application/json")
                h.send_response(res.code)
                h.send_header("Content-Type", ct)
                if res.headers.get("Retry-After"):
                    h.send_header("Retry-After", res.headers["Retry-After"])
                h.end_headers()
                sent_headers = True
                if not 200 <= res.code < 300:
                    row["error"] = f"provider_http_{res.code}"
                    error_body = res.read().replace(self.api_key.encode(), b"[redacted]")
                    write(error_body)
                elif "event-stream" in ct:
                    event = []
                    done = False
                    for line in res:
                        write(line)
                        s = line.rstrip(b"\r\n")
                        if s.startswith(b"data:"):
                            event.append(s[5:].lstrip(b" "))
                        elif not s and event:
                            payload = b"\n".join(event)
                            event.clear()
                            if payload == b"[DONE]":
                                done = True
                            else:
                                observe(json.loads(payload))
                    if not done:
                        row["error"] = row["error"] or "incomplete_sse_stream"
                else:
                    payload = res.read()
                    observe(json.loads(payload))
                    write(payload)
        except Exception as exc:
            row["error"] = "upstream_" + type(exc).__name__
            if not sent_headers:
                h.send_error(502, "Provider transport failure")
        finally:
            row["calls"] = list(calls.values())
            row["end_time"] = time.time()
            # Capture prior to EOF where possible so caller can query metrics immediately.
            self.record(row)

    def metrics(self):
        with self.lock:
            rows = list(self.records)
        successful = [r for r in rows if r["status"] is not None and 200 <= r["status"] < 300]
        complete = bool(successful) and all(r["prompt_tokens"] is not None and r["prompt_tokens"] > 0 and not r["error"] for r in successful)
        # No successful model response is inferred from local tokenizers or CLI displays.
        # If upstream transmission was interrupted before headers, metering is unknown.
        complete = complete and all(r["status"] is not None for r in rows)
        return {
            "request_count": len(rows),
            "input_tokens": sum(r["prompt_tokens"] for r in successful) if complete else None,
            "usage_complete": complete,
            "request_models": sorted({r["request_model"] for r in rows if isinstance(r["request_model"], str)}),
            "response_models": sorted({m for r in rows for m in r["response_models"]}),
            "tools_advertised": sorted({n for r in rows for n in r["catalog"]}),
            "tool_calls": [c for r in rows for c in r["calls"]],
            "tool_results": sorted({i for r in rows for i in r["observed_results"] if isinstance(i, str)}),
            "errors": [r["error"] for r in rows if r["error"]],
        }
