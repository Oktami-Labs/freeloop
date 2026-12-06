"""OpenRouter's Chat Completions API: one streamed call with retries, and the model catalog.

Only the standard library is used. A call is retried, with exponential backoff, jitter and Retry-After, when the
service answers 408/409/425/429/5xx, when the connection fails or drops, when the stream stalls for
stream_idle_timeout_s, when it ends before its final chunk, and when OpenRouter reports an error inside the stream
(the upstream provider failed mid-response). Authentication, credit and request errors are not retried: they are
raised as APIError for the agent to handle.
"""
from __future__ import annotations

import email.utils
import http.client
import itertools
import json
import random
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from .session import write_json
from .citations import Citations

RETRYABLE = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
MAX_BACKOFF_S = 60.0
MAX_RETRY_AFTER_S = 600.0
SSE_START = re.compile(rb"(event|data|id|retry)?:")   # the first line of a server-sent event stream
KEEPALIVE_ONLY_FACTOR = 3                 # a stream with keep-alives but no data for 3x the idle timeout is retried
CATALOG_TTL_S = 24 * 3600

Event = Callable[..., None]


class APIError(Exception):
    """A failed call. status 0: no HTTP answer (network) or a failure inside the stream."""

    def __init__(self, status: int, body: str, retryable: bool = False, retry_after: float | None = None):
        self.status, self.body, self.retryable, self.retry_after = status, body, retryable, retry_after
        self.attempts = 1
        super().__init__(self.describe())

    @property
    def message(self) -> str:
        return error_message(self.body)

    def describe(self) -> str:
        return (f"HTTP {self.status}: " if self.status else "") + self.message


def error_message(body: str) -> str:
    """The readable part of an error body: OpenRouter's message plus the upstream provider's raw error."""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return " ".join(str(body).split())[:1500]
    err = data.get("error", data) if isinstance(data, dict) else data
    if not isinstance(err, dict):
        return str(err)[:1500]
    msg = str(err.get("message") or err.get("code") or body)
    meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
    raw = meta.get("raw")
    if raw:
        msg += f" (provider {meta.get('provider_name') or ''}: {raw if isinstance(raw, str) else json.dumps(raw)})"
    return " ".join(msg.split())[:1500]


def retry_after(headers: Any) -> float | None:
    value = headers.get("Retry-After") if headers is not None else None
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
        return max(0.0, when.timestamp() - time.time())
    except (TypeError, ValueError):
        return None


@dataclass
class Reply:
    message: dict[str, Any]                    # the assistant message, as it is stored in the transcript
    text: str
    tool_calls: list[dict[str, Any]]
    finish_reason: str | None
    usage: dict[str, Any] = field(default_factory=dict)
    model: str | None = None
    generation_id: str | None = None


def _merge_indexed(acc: list[dict[str, Any]], incoming: Any) -> None:
    """Accumulate streamed reasoning_details: pieces of one entry share its index and type."""
    if not isinstance(incoming, list):
        return
    for item in incoming:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if isinstance(idx, int) and 0 <= idx < len(acc) and acc[idx].get("type") == item.get("type"):
            cur = acc[idx]
            for k, v in item.items():
                if k in ("text", "summary", "data", "signature") and isinstance(v, str) and isinstance(cur.get(k), str):
                    cur[k] += v
                elif v is not None:
                    cur[k] = v
        else:
            acc.append(dict(item))


class _Assembler:
    """Builds one Reply from stream chunks (or from a single non-streamed JSON answer)."""

    def __init__(self, on_event: Event) -> None:
        self.on_event = on_event
        self.content, self.reasoning = "", ""
        self.details: list[dict[str, Any]] = []
        self.citations = Citations()
        self.calls: dict[int, dict[str, Any]] = {}
        self.usage: dict[str, Any] = {}
        self.finish: str | None = None
        self.model = self.gen_id = None
        self.refused = False

    def chunk(self, data: dict[str, Any]) -> None:
        if data.get("error"):
            err = data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])}
            code = err.get("code")
            # A 4xx code inside the stream is a verdict on the request; anything else is the upstream failing.
            retryable = not (isinstance(code, int) and 400 <= code < 500 and code not in RETRYABLE)
            raise APIError(code if isinstance(code, int) else 0, json.dumps({"error": err}), retryable=retryable)
        self.model = data.get("model") or self.model
        self.gen_id = data.get("id") or self.gen_id
        if data.get("usage"):
            self.usage = data["usage"]
        for choice in data.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            self.citations.add(delta.get("annotations") or [])
            if delta.get("refusal"):
                self.refused = True
            if delta.get("reasoning_details"):
                _merge_indexed(self.details, delta["reasoning_details"])
            piece = delta.get("reasoning") or delta.get("reasoning_content")
            if isinstance(piece, str) and piece:
                self.reasoning += piece
                self.on_event("reasoning", delta=piece)
            if isinstance(delta.get("content"), str) and delta["content"]:
                self.content += delta["content"]
                self.on_event("text", delta=delta["content"])
            for n, tc in enumerate(delta.get("tool_calls") or []):
                idx = tc.get("index") if isinstance(tc.get("index"), int) else len(self.calls) + n
                slot = self.calls.setdefault(idx, {"id": None, "type": "function",
                                                   "function": {"name": "", "arguments": ""}})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                args = fn.get("arguments")
                slot["function"]["arguments"] += args if isinstance(args, str) else (json.dumps(args) if args is not None else "")
                for k, v in tc.items():          # keep vendor fields (e.g. Gemini thought signatures)
                    if k not in ("index", "id", "type", "function") and v is not None:
                        slot[k] = v
            if choice.get("finish_reason"):
                self.finish = choice["finish_reason"]
                if self.finish == "error":
                    raise APIError(0, json.dumps({"error": {"message": "the model provider reported an error "
                                                            "mid-response (finish_reason=error)"}}), retryable=True)

    def terminal(self) -> bool:
        return False                                    # Chat Completions streams end with [DONE]

    def complete(self, done: bool) -> bool:
        return done or self.finish is not None

    def whole(self, data: dict[str, Any], status: int) -> None:
        """A service that ignored stream=true and answered with one JSON object."""
        self.chunk(data)
        if not data.get("choices"):
            raise APIError(status, json.dumps(data)[:2000], retryable=True)

    def reply(self, turn: int) -> Reply:
        calls = [self.calls[i] for i in sorted(self.calls)]
        for n, c in enumerate(calls):
            c["id"] = c["id"] or f"call_t{turn}_{n}"
        footer = self.citations.footer(self.content)
        if footer:
            self.content += footer
            self.on_event("text", delta=footer)
        msg: dict[str, Any] = {"role": "assistant", "content": self.content}
        if calls:
            msg["tool_calls"] = calls
        if self.reasoning:
            msg["reasoning"] = self.reasoning
        if self.details:
            msg["reasoning_details"] = self.details
        finish = "content_filter" if self.refused and not calls and not self.content else self.finish
        return Reply(msg, self.content, [{"id": c["id"], "name": c["function"]["name"],
                                          "arguments": c["function"]["arguments"]} for c in calls],
                     finish, usage(self.usage), self.model, self.gen_id)


def usage(u: dict[str, Any]) -> dict[str, Any]:
    pd = u.get("prompt_tokens_details") or {}
    cd = u.get("completion_tokens_details") or {}
    out = {"input": int(u.get("prompt_tokens") or 0), "output": int(u.get("completion_tokens") or 0),
           "cached": int(pd.get("cached_tokens") or 0), "cache_write": int(pd.get("cache_write_tokens") or 0),
           "reasoning": int(cd.get("reasoning_tokens") or 0)}
    if isinstance(u.get("cost"), (int, float)) and not isinstance(u.get("cost"), bool):
        out["cost"] = float(u["cost"])
    return out


class Client:
    """One streamed POST with retries. Shared by OpenRouter (Chat Completions) and ChatGPT (Responses): the
    assembler decides what the stream means, `classify` can veto a retry (a plan's usage limit is not transient),
    and an `api_key` that is a function is asked again, with force=True, after a 401."""

    def __init__(self, api_base: str, api_key: str | Callable[[bool], str] | None, *, idle_timeout_s: float = 300,
                 max_retries: int = 10, retry_budget_s: float = 900, retry_base_s: float = 1.0,
                 session_id: str | None = None, sleep: Callable[[float], None] = time.sleep,
                 classify: Callable[[int, str], bool | None] | None = None,
                 extra_headers: dict[str, str] | None = None) -> None:
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.idle_timeout_s = idle_timeout_s
        self.max_retries, self.retry_budget_s, self.retry_base_s = max_retries, retry_budget_s, retry_base_s
        self.session_id = session_id
        self.sleep = sleep
        self.classify = classify
        self.extra_headers = extra_headers or {}

    def token(self, force: bool = False) -> str | None:
        return self.api_key(force) if callable(self.api_key) else self.api_key

    def headers(self, force_token: bool = False) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "text/event-stream", "X-Title": "freeloop",
             **self.extra_headers}
        token = self.token(force_token)
        if token:
            h["Authorization"] = f"Bearer {token}"
        if self.session_id:
            h["x-session-id"] = self.session_id
        return h

    # ---- requests ------------------------------------------------------------------------------------------------ #
    def chat(self, body: dict[str, Any], turn: int = 0, on_event: Event | None = None) -> Reply:
        return self.stream("/chat/completions", body, turn, on_event, _Assembler)

    def stream(self, path: str, body: dict[str, Any], turn: int, on_event: Event | None,
               assembler: Callable[[Event], Any]) -> Reply:
        on_event = on_event or (lambda *a, **k: None)
        attempt, waited, refreshed = 0, 0.0, False
        while True:
            try:
                return self._once(path, body, turn, on_event, assembler)
            except APIError as exc:
                if exc.status == 401 and callable(self.api_key) and not refreshed:
                    refreshed = True                  # an access token that expired early: renew it once, now
                    try:
                        self.token(True)
                    except Exception as auth_exc:  # noqa: BLE001
                        raise APIError(401, json.dumps({"error": {"message": str(auth_exc)}})) from None
                    continue
                decided = self.classify(exc.status, exc.body) if self.classify else None
                if decided is not None:
                    exc.retryable = decided
                if not exc.retryable:
                    exc.attempts = attempt + 1
                    raise
                err = exc
            attempt += 1
            backoff = min(MAX_BACKOFF_S, self.retry_base_s * 2 ** (attempt - 1)) * random.uniform(0.9, 1.1)
            delay = min(err.retry_after, MAX_RETRY_AFTER_S) if err.retry_after is not None else backoff
            if attempt > self.max_retries or waited + delay > self.retry_budget_s:
                err.attempts = attempt
                err.retryable = False
                raise err
            on_event("retry", error=err.describe(), wait_s=delay, attempt=attempt, max_retries=self.max_retries)
            self.sleep(delay)
            waited += delay

    def _once(self, path: str, body: dict[str, Any], turn: int, on_event: Event,
              assembler: Callable[[Event], Any], force_token: bool = False) -> Reply:
        try:
            headers = self.headers(force_token)
        except Exception as exc:  # noqa: BLE001 -- a sign-in that cannot produce a token (auth.AuthError)
            raise APIError(getattr(exc, "status", 0), json.dumps({"error": {"message": str(exc)}}),
                           retryable=bool(getattr(exc, "retryable", False))) from None
        req = urllib.request.Request(self.api_base + path, data=json.dumps(body).encode("utf-8"),
                                     headers=headers, method="POST")
        asm = assembler(on_event)
        started = False
        try:
            resp = urllib.request.urlopen(req, timeout=self.idle_timeout_s)
        except urllib.error.HTTPError as exc:
            try:
                text = exc.read().decode("utf-8", errors="replace")
            except (OSError, http.client.HTTPException, ssl.SSLError):
                text = ""                                    # a cut-off error body: the status still decides
            raise APIError(exc.code, text, retryable=exc.code in RETRYABLE, retry_after=retry_after(exc.headers)) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise APIError(0, f"connection failed: {getattr(exc, 'reason', exc)}", retryable=True) from None
        try:
            with resp:
                lines: Iterator[bytes] = iter(resp)
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "event-stream" not in ctype:
                    # The header is not to be relied on: the ChatGPT Responses endpoint streams with none at all.
                    # Look at the body: an event stream starts with "event:", "data:", "id:" or a ":" comment.
                    first = b""
                    for first in lines:
                        if first.strip():
                            break
                    if "json" not in ctype and SSE_START.match(first.lstrip()):
                        lines = itertools.chain([first], lines)
                        ctype = "text/event-stream"
                if "event-stream" not in ctype:
                    raw = (first + resp.read()).decode("utf-8", errors="replace")
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        raise APIError(resp.status, f"not JSON: {raw[:500]}", retryable=True) from None
                    asm.whole(data, resp.status)
                    return asm.reply(turn)
                done = False
                data_lines: list[str] = []
                last_data = time.monotonic()
                for raw_line in lines:
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line.startswith(":"):                     # keep-alive comments (": OPENROUTER PROCESSING")
                        # they keep the socket alive even when the upstream hangs: give up after a longer limit
                        if time.monotonic() - last_data > KEEPALIVE_ONLY_FACTOR * self.idle_timeout_s:
                            raise APIError(0, "only keep-alive comments for "
                                           f"{KEEPALIVE_ONLY_FACTOR * self.idle_timeout_s:g}s", retryable=True)
                        continue
                    if line.startswith("data:"):
                        last_data = time.monotonic()
                        data_lines.append(line[5:].lstrip(" "))
                        continue
                    if line or not data_lines:
                        continue
                    payload, data_lines = "\n".join(data_lines), []
                    if payload.strip() == "[DONE]":
                        done = True
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if not started:
                        started = True
                        on_event("stream_start")
                    asm.chunk(chunk)
                    if asm.terminal():
                        break
                if data_lines and data_lines[0].strip() == "[DONE]":
                    done = True
                if not asm.complete(done):
                    raise APIError(0, "the response stream ended before its final event", retryable=True)
                return asm.reply(turn)
        except APIError:
            if started:
                on_event("reset")
            raise
        except (TimeoutError, socket.timeout):
            if started:
                on_event("reset")
            raise APIError(0, f"no data from the service for {self.idle_timeout_s:g}s", retryable=True) from None
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            if started:
                on_event("reset")
            raise APIError(0, f"connection dropped: {exc}", retryable=True) from None

    # ---- catalog ------------------------------------------------------------------------------------------------- #
    def models(self, cache: Path | None = None, refresh: bool = False) -> list[dict[str, Any]] | None:
        """The OpenRouter model list, cached for a day. None when it is unavailable and nothing is cached."""
        previous = None
        if cache:
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                rows = cached["data"]
                if isinstance(rows, list) and all(isinstance(m, dict) for m in rows):
                    previous = rows
                    if not refresh and time.time() - float(cached.get("fetched_at", 0)) < CATALOG_TTL_S:
                        return rows
            except (OSError, KeyError, TypeError, ValueError):
                pass
        try:
            req = urllib.request.Request(self.api_base + "/models", headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))["data"]
            if not isinstance(data, list) or not all(isinstance(m, dict) for m in data):
                return previous
        except Exception:  # noqa: BLE001 -- the catalog only improves the meter; it never blocks a run
            return previous
        if cache:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                write_json(cache, {"fetched_at": time.time(), "data": data}, indent=None)
            except OSError:
                pass  # Cache is best effort. Use the fetched catalog even on a read-only/full disk.
        return data


def find_model(catalog: list[dict[str, Any]] | None, model: str) -> dict[str, Any] | None:
    for m in catalog or []:
        if m.get("id") == model or m.get("canonical_slug") == model:
            return m
    return None
