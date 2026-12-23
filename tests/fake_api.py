"""A local stand-in for the Messages API. It plays scripted steps to the real `claude` command and costs nothing.

A step is a text reply, a (tool name, input) pair, or a Step with its own token counts.
"""
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@dataclass
class Step:
    do: str | tuple[str, dict]
    prompt: int = 1000
    output: int = 100


@dataclass
class FakeApi:
    steps: list | Callable[[dict], list] = field(default_factory=list)  # or one list per request body
    seen: list[dict] = field(default_factory=list)  # the requests of the main conversation

    def __post_init__(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, kind, body, code=200):
                try:
                    self.send_response(code)
                    self.send_header("content-type", kind)
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the worker was stopped

            def do_HEAD(self):
                self.send("text/plain", b"")

            def do_GET(self):
                self.send("text/plain", b"", 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
                if "count_tokens" in self.path:
                    return self.send("application/json", b'{"input_tokens": 10}')
                if not self.path.startswith("/v1/messages"):
                    return self.send("text/plain", b"", 404)
                k = sum(m["role"] == "assistant" for m in body["messages"])
                step = Step("ok")
                if body.get("tools"):
                    api.seen.append(body)
                    steps = api.steps(body) if callable(api.steps) else api.steps
                    step = steps[k] if k < len(steps) else Step("Done.")
                    step = step if isinstance(step, Step) else Step(step)
                self.send("text/event-stream" if body.get("stream") else "application/json",
                          answer(step, body["model"], f"{len(api.seen)}_{k}", bool(body.get("stream"))))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def results(self) -> list[tuple[bool, str]]:
        """(refused or failed, text) of each tool result the worker got back."""
        out = []
        for m in self.seen[-1]["messages"]:
            for b in m["content"] if isinstance(m["content"], list) else []:
                if b.get("type") == "tool_result":
                    c = b["content"]
                    text = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c)
                    out.append((bool(b.get("is_error")), text))
        return out


def answer(step: Step, model: str, n: str, stream: bool) -> bytes:
    usage = {"input_tokens": step.prompt, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    text = isinstance(step.do, str)
    stop = "end_turn" if text else "tool_use"
    msg = {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": model, "content": [],
           "stop_reason": None, "stop_sequence": None, "usage": {**usage, "output_tokens": 1}}
    if not stream:
        return json.dumps({**msg, "content": [{"type": "text", "text": step.do if text else ""}],
                           "stop_reason": stop}).encode()
    if text:
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": step.do}
    else:
        block = {"type": "tool_use", "id": f"toolu_{n}", "name": step.do[0], "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(step.do[1])}
    events = [("message_start", {"message": msg}), ("content_block_start", {"index": 0, "content_block": block}),
              ("content_block_delta", {"index": 0, "delta": delta}), ("content_block_stop", {"index": 0}),
              ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                 "usage": {**usage, "output_tokens": step.output}}), ("message_stop", {})]
    return "".join(f"event: {k}\ndata: {json.dumps({'type': k, **d})}\n\n" for k, d in events).encode()
