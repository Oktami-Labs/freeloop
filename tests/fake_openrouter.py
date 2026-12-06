"""A scripted stand-in for OpenRouter's /chat/completions and /models, for tests."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL = {"id": "test/model", "context_length": 200000, "architecture": {"input_modalities": ["text", "image"]},
         "pricing": {"prompt": "0.000001", "completion": "0.000002", "input_cache_read": "0.0000001"},
         "top_provider": {"max_completion_tokens": 32000},
         "supported_parameters": ["tools", "reasoning", "max_tokens"],
         "reasoning": {"supported_efforts": ["low", "medium", "high"]}}


def chunk(delta: dict[str, Any] | None = None, finish: str | None = None, **extra: Any) -> dict[str, Any]:
    c: dict[str, Any] = {"id": "gen-1", "model": "test/model", **extra}
    c["choices"] = [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if delta is not None or finish else []
    return c


def usage_chunk(inp: int = 100, out: int = 20, cached: int = 0, cost: float | None = 0.001) -> dict[str, Any]:
    u: dict[str, Any] = {"prompt_tokens": inp, "completion_tokens": out,
                         "prompt_tokens_details": {"cached_tokens": cached}}
    if cost is not None:
        u["cost"] = cost
    return {"id": "gen-1", "model": "test/model", "choices": [], "usage": u}


def tool_call(command: str, call_id: str = "call_1", **args: Any) -> list[dict[str, Any]]:
    """A streamed tool call, its arguments split over two chunks the way real streams arrive."""
    raw = json.dumps({"command": command, **args})
    return [chunk({"role": "assistant", "content": None,
                   "tool_calls": [{"index": 0, "id": call_id, "type": "function",
                                   "function": {"name": "bash", "arguments": raw[:7]}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": raw[7:]}}]}),
            chunk({}, "tool_calls"), usage_chunk()]


def text(content: str) -> list[dict[str, Any]]:
    return [chunk({"role": "assistant", "content": content[:3]}), chunk({"content": content[3:]}),
            chunk({}, "stop"), usage_chunk()]


def r_event(kind: str, **data: Any) -> dict[str, Any]:
    return {"type": kind, **data}


def r_done(output: list[dict[str, Any]], status: str = "completed", usage: dict[str, Any] | None = None,
           **extra: Any) -> dict[str, Any]:
    return r_event("response.completed" if status == "completed" else "response.incomplete",
                   response={"id": "resp_1", "model": "gpt-test", "status": status, "output": output,
                             "usage": usage or {"input_tokens": 100, "output_tokens": 20,
                                                "input_tokens_details": {"cached_tokens": 40},
                                                "output_tokens_details": {"reasoning_tokens": 5}}, **extra})


REASONING = {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "thinking"}],
             "encrypted_content": "ENC=="}


def r_call(command: str, call_id: str = "call_a", fc: str = "fc_1") -> list[dict[str, Any]]:
    item = {"type": "function_call", "id": fc, "call_id": call_id, "name": "bash",
            "arguments": json.dumps({"command": command}), "status": "completed"}
    return [r_event("response.reasoning_summary_text.delta", delta="thinking"),
            r_event("response.output_item.done", item=REASONING),
            r_event("response.output_item.done", item=item), r_done([REASONING, item])]


def r_text(text: str, msg_id: str = "msg_1", phase: str | None = "final_answer") -> list[dict[str, Any]]:
    item = {"type": "message", "id": msg_id, "role": "assistant", "status": "completed", "phase": phase,
            "content": [{"type": "output_text", "text": text, "annotations": []}]}
    return [r_event("response.output_text.delta", delta=text), r_event("response.output_item.done", item=item),
            r_done([item])]


def jwt(claims: dict[str, Any]) -> str:
    import base64
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


class Fake:
    """script: a list of steps, one per /chat/completions request:
       list of chunks        -> an SSE stream ending in [DONE]
       ("cut", chunks)       -> an SSE stream that stops without [DONE] or a finish_reason
       ("bare", chunks)      -> an SSE stream sent without a Content-Type header
       ("status", code, body, headers)
       ("stall", seconds, chunks) -> sends the first chunk, then waits
       callable(body)        -> returns one of the above, after looking at the request
    """

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.headers: list[dict[str, str]] = []
        self.forms: list[dict[str, str]] = []           # OAuth form posts (token, revoke)
        self.token_script: list[tuple[int, dict[str, Any]]] = []
        self.models = [MODEL]
        self.chatgpt_models = [{"slug": "gpt-test", "display_name": "GPT Test", "visibility": "list"},
                               {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"}]
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def _json(self, code: int, obj: Any) -> None:
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if self.path == "/.well-known/openid-configuration":
                    return self._json(200, {"revocation_endpoint": fake.url.replace("/api/v1", "") + "/oauth/revoke"})
                if self.path.startswith("/v1/models"):
                    fake.headers.append(dict(self.headers))
                    return self._json(200, {"models": fake.chatgpt_models})
                body = json.dumps({"data": fake.models}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                if self.path in ("/api/accounts/oauth/token", "/oauth/revoke"):
                    import urllib.parse
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                    form["_path"] = self.path
                    fake.forms.append(form)
                    if self.path == "/oauth/revoke":
                        return self._json(200, {})
                    code, obj = fake.token_script.pop(0) if fake.token_script else (400, {"error": "invalid_grant"})
                    return self._json(code, obj)
                req = json.loads(raw)
                fake.requests.append(req)
                fake.headers.append(dict(self.headers))
                if not fake.script:
                    step: Any = ("status", 500, '{"error": {"message": "script exhausted"}}', {})
                else:
                    step = fake.script.pop(0)
                if callable(step):
                    step = step(req)
                if isinstance(step, tuple) and step[0] == "status":
                    _, code, body, headers = step
                    data = body.encode()
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    for k, v in headers.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data)
                    return
                bare = isinstance(step, tuple) and step[0] == "bare"     # no Content-Type, as api.openai.com does
                if bare:
                    step = step[1]
                self.send_response(200)
                if not bare:
                    self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                if isinstance(step, tuple) and step[0] == "stall":
                    _, secs, chunks = step
                    self.wfile.write(b": OPENROUTER PROCESSING\n\n")
                    self.wfile.write(f"data: {json.dumps(chunks[0])}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(secs)
                    return
                cut = isinstance(step, tuple) and step[0] == "cut"
                chunks = step[1] if cut else step
                if bare:                                      # OpenAI's own framing: named events, no [DONE]
                    for c in chunks:
                        self.wfile.write(f"event: {c.get('type', 'message')}\ndata: {json.dumps(c)}\n\n".encode())
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(b": OPENROUTER PROCESSING\n\n")
                for c in chunks:
                    self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                if not cut:
                    self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.url = self.base + "/api/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
