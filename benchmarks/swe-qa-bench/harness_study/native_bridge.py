"""Trial-local native protocol endpoints backed by the instrumented Chat Completions URL."""

import contextlib
import json
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def text_content(value):
    if isinstance(value, str):
        return value
    parts = []
    for block in value:
        if block.get("type") not in ("text", "input_text", "output_text"):
            raise ValueError(
                f"unsupported nontext message content: {block.get('type')}"
            )
        parts.append(block["text"])
    return "\n".join(parts)


def chat_tool(name, description, schema):
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": schema},
    }


def chat_call(call_id, name, arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def claude_chat(request):
    messages = []
    referenced_tools = set()
    if request.get("system"):
        messages.append({"role": "system", "content": text_content(request["system"])})
    for message in request["messages"]:
        content = message["content"]
        if isinstance(content, str):
            messages.append({"role": message["role"], "content": content})
            continue
        text, calls, reasoning = [], [], []
        for block in content:
            kind = block["type"]
            if kind == "text":
                text.append(block["text"])
            elif kind == "thinking":
                reasoning.append(block["thinking"])
            elif kind == "tool_use":
                calls.append(
                    chat_call(block["id"], block["name"], json.dumps(block["input"]))
                )
            elif kind == "tool_result":
                # Claude's native ToolSearch returns references, with the newly
                # unlocked schemas in the same request's deferred tool catalog.
                content = block.get("content", "")
                if isinstance(content, list):
                    blocks = []
                    for item in content:
                        if item.get("type") == "tool_reference":
                            referenced_tools.add(item["tool_name"])
                            blocks.append({"type": "text", "text": json.dumps(item)})
                        else:
                            blocks.append(item)
                    content = blocks
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": block["tool_use_id"],
                        "content": text_content(content),
                    }
                )
            else:
                raise ValueError(f"unsupported Messages content: {kind}")
        if text or reasoning or calls:
            m = {"role": message["role"], "content": "\n".join(text)}
            if calls:
                m["tool_calls"] = calls
            if reasoning:
                m["reasoning_content"] = "\n".join(reasoning)
            messages.append(m)
    tools = [
        chat_tool(t["name"], t.get("description", ""), t["input_schema"])
        for t in request.get("tools", [])
        if not t.get("defer_loading") or t["name"] in referenced_tools
    ]
    return messages, tools, {}


def codex_chat(request):
    tools, lookup = [], {}
    for group in request.get("tools", []):
        namespace = group["name"] if group["type"] == "namespace" else None
        for t in group["tools"] if namespace else [group]:
            name = t["name"]
            wire = f"{namespace}__{name}" if namespace else name
            if wire in lookup:
                raise ValueError(f"duplicate function: {wire}")
            lookup[wire] = (namespace, name, t["type"])
            if t["type"] == "custom":
                schema = {
                    "type": "object",
                    "properties": {"input": {"type": "string"}},
                    "required": ["input"],
                }
            elif t["type"] == "function":
                schema = t["parameters"]
            else:
                raise ValueError(f"unsupported Responses tool: {t['type']}")
            desc = t.get("description", "")
            if namespace and group.get("description"):
                desc = group["description"] + "\n" + desc
            tools.append(chat_tool(wire, desc, schema))

    messages = []
    if request.get("instructions"):
        messages.append({"role": "system", "content": request["instructions"]})
    if request.get("previous_response_id"):
        raise ValueError("expected Codex to include the full stateless message history")
    for item in request["input"]:
        kind = item["type"]
        if kind == "message":
            role = item["role"]
            messages.append(
                {
                    "role": "system" if role == "developer" else role,
                    "content": text_content(item["content"]),
                }
            )
        elif kind in ("function_call", "custom_tool_call"):
            nm = item["name"]
            if item.get("namespace"):
                nm = item["namespace"] + "__" + nm
            args = (
                item["arguments"]
                if kind == "function_call"
                else json.dumps({"input": item["input"]})
            )
            call = chat_call(item["call_id"], nm, args)
            if messages and messages[-1]["role"] == "assistant":
                messages[-1].setdefault("tool_calls", []).append(call)
            else:
                messages.append(
                    {"role": "assistant", "content": "", "tool_calls": [call]}
                )
        elif kind in ("function_call_output", "custom_tool_call_output"):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item["call_id"],
                    "content": text_content(item["output"]),
                }
            )
        elif kind != "reasoning":
            raise ValueError(f"unsupported Responses item: {kind}")
    return messages, tools, lookup


def claude_output(model, msg, usage):
    blocks = []
    if msg.get("reasoning_content"):
        blocks.append(
            {
                "type": "thinking",
                "thinking": msg["reasoning_content"],
                "signature": "study-local",
            }
        )
    if msg.get("content"):
        blocks.append({"type": "text", "text": msg["content"]})
    for call in msg.get("tool_calls") or []:
        fn = call["function"]
        blocks.append(
            {
                "type": "tool_use",
                "id": call["id"],
                "name": fn["name"],
                "input": json.loads(fn["arguments"]),
            }
        )
    return {
        "id": "msg_" + uuid.uuid4().hex,
        "type": "message",
        "model": model,
        "role": "assistant",
        "content": blocks,
        "stop_reason": "tool_use" if msg.get("tool_calls") else "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


def claude_events(output):
    yield {
        "type": "message_start",
        "message": {**output, "content": [], "stop_reason": None},
    }
    for i, b in enumerate(output["content"]):
        if b["type"] == "tool_use":
            initial = {**b, "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(b["input"])}
        elif b["type"] == "thinking":
            initial = {"type": "thinking", "thinking": ""}
            delta = {"type": "thinking_delta", "thinking": b["thinking"]}
        else:
            initial = {"type": "text", "text": ""}
            delta = {"type": "text_delta", "text": b["text"]}
        yield {"type": "content_block_start", "index": i, "content_block": initial}
        yield {"type": "content_block_delta", "index": i, "delta": delta}
        if b["type"] == "thinking":
            yield {
                "type": "content_block_delta",
                "index": i,
                "delta": {"type": "signature_delta", "signature": b["signature"]},
            }
        yield {"type": "content_block_stop", "index": i}
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": output["stop_reason"], "stop_sequence": None},
        "usage": output["usage"],
    }
    yield {"type": "message_stop"}


def codex_events(model, msg, usage, lookup):
    items = []
    if msg.get("content"):
        items.append(
            {
                "id": "msg_" + uuid.uuid4().hex,
                "type": "message",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": msg["content"], "annotations": []}
                ],
                "status": "completed",
            }
        )
    for call in msg.get("tool_calls") or []:
        fn = call["function"]
        namespace, name, kind = lookup.get(fn["name"], (None, fn["name"], "function"))
        out = {
            "id": "fc_" + uuid.uuid4().hex,
            "call_id": call["id"],
            "name": name,
            "status": "completed",
        }
        if namespace:
            out["namespace"] = namespace
        if kind == "custom":
            out.update(
                type="custom_tool_call", input=json.loads(fn["arguments"])["input"]
            )
        else:
            out.update(type="function_call", arguments=fn["arguments"])
        items.append(out)
    resp = {
        "id": "resp_" + uuid.uuid4().hex,
        "object": "response",
        "model": model,
        "output": [],
        "status": "in_progress",
    }
    yield {"type": "response.created", "response": resp}
    for i, out in enumerate(items):
        added = {**out, "status": "in_progress"}
        if out["type"] == "message":
            added["content"] = []
        yield {"type": "response.output_item.added", "output_index": i, "item": added}
        if out["type"] == "message":
            yield {
                "type": "response.output_text.delta",
                "item_id": out["id"],
                "output_index": i,
                "content_index": 0,
                "delta": out["content"][0]["text"],
            }
        yield {"type": "response.output_item.done", "output_index": i, "item": out}
    resp_usage = {
        "input_tokens": usage.get("prompt_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
        "total_tokens": usage.get("total_tokens", 0),
    }
    yield {
        "type": "response.completed",
        "response": {
            **resp,
            "status": "completed",
            "output": items,
            "usage": resp_usage,
        },
    }


@contextlib.contextmanager
def native_endpoint(protocol, model, base_url):
    # Preserve the upstream assistant's reasoning across tool turns, including
    # Codex Responses conversations where the client cannot replay that field.
    by_call, by_text = {}, {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                path = self.path.split("?")[0]
                if path not in ("/v1/messages", "/v1/responses"):
                    self.send_error(404)
                    return
                if req.get("model") != model:
                    raise ValueError("unexpected model " + str(req.get("model")))
                messages, tools, lookup = (
                    claude_chat if protocol == "messages" else codex_chat
                )(req)
                for m in messages:
                    if m["role"] == "assistant" and "reasoning_content" not in m:
                        calls = m.get("tool_calls") or []
                        reason = (
                            by_call.get(calls[0]["id"])
                            if calls
                            else by_text.get(m.get("content", ""))
                        )
                        if reason:
                            m["reasoning_content"] = reason
                data = {"model": model, "messages": messages, "stream": False}
                if tools:
                    data["tools"] = tools
                upstream = Request(
                    base_url.rstrip("/") + "/chat/completions",
                    data=json.dumps(data).encode(),
                    headers={
                        "Authorization": "Bearer study-local",
                        "Content-Type": "application/json",
                    },
                )
                with urlopen(upstream, timeout=360) as response:
                    result = json.load(response)
                msg = result["choices"][0]["message"]
                reason = msg.get("reasoning_content")
                if reason:
                    for c in msg.get("tool_calls") or []:
                        by_call[c["id"]] = reason
                    if msg.get("content"):
                        by_text[msg["content"]] = reason
                usage = result.get("usage") or {}
                if protocol == "messages":
                    output = claude_output(model, msg, usage)
                    events = claude_events(output) if req.get("stream") else None
                else:
                    events = codex_events(model, msg, usage, lookup)
                if events is not None:
                    payload = b"".join(
                        (
                            f"event: {e['type']}\ndata: " + json.dumps(e) + "\n\n"
                        ).encode()
                        for e in events
                    )
                    content_type = "text/event-stream"
                else:
                    payload = json.dumps(output).encode()
                    content_type = "application/json"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except HTTPError as error:
                self.send_error(error.code, "upstream chat request failed")
            except (ConnectionError, BrokenPipeError):
                return
            except Exception as error:
                self.send_error(
                    400,
                    f"native protocol conversion: {type(error).__name__}: {str(error)[:220]}",
                )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
