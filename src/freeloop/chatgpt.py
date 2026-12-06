"""ChatGPT plan models through Sign in with ChatGPT: OpenAI's Responses API at api.openai.com/v1.

The transcript stays in its one format (Chat Completions messages) whichever model is used. An assistant message
produced here carries an "openai" field with what a faithful replay needs: the encrypted reasoning items, and the
ids and phases of its output items in their original order. It is replayed exactly only to the same model and only
while its text and tool calls are unedited; otherwise it is sent as plain text and calls.

Rules from the token-sharing docs: store=false and stream=true on every request, the whole context in `input`, the
system prompt as `instructions`, and none of max_output_tokens, temperature, top_p, truncation, metadata, user,
previous_response_id and similar fields.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from .auth import USAGE_URL
from .citations import Citations
from .openrouter import APIError, Reply

API_BASE = "https://api.openai.com/v1"
NO_RETRY = {"subscription_sharing_usage_limit_exceeded", "subscription_sharing_user_not_eligible",
            "subscription_sharing_unsupported_capability", "subscription_sharing_route_not_supported",
            "subscription_sharing_invalid_user", "chatpass_v2_scope_not_authorized",
            "chatpass_v2_invalid_authorization_context", "context_length_exceeded", "invalid_prompt",
            "invalid_request_error"}
RETRY = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable", "server_error",
         "rate_limit_exceeded", "internal_error", "timeout", "overloaded"}

Event = Callable[..., None]


def error_code(body: str) -> str | None:
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    err = data.get("error") or (data.get("response") or {}).get("error") or {}
    if isinstance(err, dict) and err.get("code"):
        return str(err["code"])
    if isinstance(err, dict) and err.get("type"):
        return str(err["type"])
    return None


def classify(status: int, body: str) -> bool | None:
    """Retry decisions the HTTP status alone gets wrong: a plan's usage limit is a 429 that must not be retried."""
    code = error_code(body)
    if code in NO_RETRY:
        return False
    if code in RETRY:
        return True
    return None


def explain(exc: APIError) -> str | None:
    code = error_code(exc.body)
    if code == "subscription_sharing_usage_limit_exceeded":
        return f"your ChatGPT plan's usage limit is reached for now; see {USAGE_URL}"
    if code == "subscription_sharing_user_not_eligible":
        return "this ChatGPT account or workspace cannot use its plan in other apps"
    if code == "subscription_sharing_invalid_user":
        return "the ChatGPT sign-in is no longer valid; run /login again"
    if code in ("chatpass_v2_scope_not_authorized", "chatpass_v2_invalid_authorization_context"):
        return "the ChatGPT sign-in does not allow plan usage; run /login again"
    return None


# ---- the transcript as Responses input ----------------------------------------------------------------------------- #
def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") in ("text", "input_text"))
    return ""


def _user_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    parts = []
    for p in content or []:
        if p.get("type") in ("text", "input_text"):
            parts.append({"type": "input_text", "text": p.get("text", "")})
        elif p.get("type") == "image_url":
            parts.append({"type": "input_image", "image_url": p["image_url"]["url"],
                          "detail": p["image_url"].get("detail", "auto")})
    return parts


def _unedited(m: dict[str, Any], meta: dict[str, Any]) -> bool:
    texts = [e["text"] for e in meta.get("items", []) if e.get("kind") == "message"]
    calls = [(e["call_id"], e["arguments"]) for e in meta.get("items", []) if e.get("kind") == "call"]
    mine = [(c["id"], c["function"]["arguments"]) for c in m.get("tool_calls") or []]
    return "".join(texts) + meta.get("citation_footer", "") == _text(m.get("content")) and calls == mine


def to_input(messages: list[dict[str, Any]], model_ref: str) -> list[dict[str, Any]]:
    """messages: tx.outgoing() output (images normalized, empty assistant messages dropped)."""
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        if role == "user":
            parts = _user_parts(m.get("content"))
            if parts:
                out.append({"type": "message", "role": "user", "content": parts})
        elif role == "tool":
            out.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": _text(m.get("content"))})
        elif role == "assistant":
            meta = m.get("openai")
            if isinstance(meta, dict) and m.get("model") == model_ref and _unedited(m, meta):
                for e in meta.get("items", []):
                    if e["kind"] in ("reasoning", "web_search_call"):
                        out.append(e["item"])
                    elif e["kind"] == "message":
                        item = {"type": "message", "role": "assistant", "id": e["id"], "status": "completed",
                                "content": e.get("content") or [{"type": "output_text", "text": e["text"], "annotations": []}]}
                        if e.get("phase"):
                            item["phase"] = e["phase"]
                        out.append(item)
                    elif e["kind"] == "call":
                        call = {"type": "function_call", "call_id": e["call_id"], "name": e["name"],
                                "arguments": e["arguments"], "status": "completed"}
                        if e.get("id"):
                            call["id"] = e["id"]
                        out.append(call)
                continue
            text = _text(m.get("content"))
            if text:
                out.append({"type": "message", "role": "assistant", "content": text})
            for c in m.get("tool_calls") or []:
                out.append({"type": "function_call", "call_id": c["id"], "name": c["function"]["name"],
                            "arguments": c["function"].get("arguments") or "{}", "status": "completed"})
    return out


def tools(chat_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": "function", "name": t["function"]["name"], "description": t["function"]["description"],
             "parameters": t["function"]["parameters"], "strict": False} for t in chat_tools]


# ---- the streamed response ---------------------------------------------------------------------------------------- #
class ResponsesAssembler:
    def __init__(self, on_event: Event) -> None:
        self.on_event = on_event
        self.items: list[dict[str, Any]] = []
        self.final: dict[str, Any] | None = None
        self.citations = Citations()
        self.streamed_text = False
        self.reasoning = ""
        self.done = False

    def _fail(self, err: dict[str, Any]) -> None:
        code = err.get("code") or err.get("type")
        body = json.dumps({"error": err})
        retryable = code in RETRY or (code is None and not err.get("message"))
        raise APIError(0 if retryable else 400, body, retryable=retryable)

    def chunk(self, data: dict[str, Any]) -> None:
        kind = data.get("type")
        if kind == "response.web_search_call.in_progress":
            self.on_event("web_search")
        elif kind == "response.output_text.annotation.added":
            self.citations.add([data.get("annotation")])
        elif kind == "response.output_text.delta":
            self.streamed_text = True
            self.on_event("text", delta=str(data.get("delta") or ""))
        elif kind == "response.reasoning_summary_text.delta":
            piece = str(data.get("delta") or "")
            self.reasoning += piece
            self.on_event("reasoning", delta=piece)
        elif kind == "response.reasoning_summary_part.added" and self.reasoning:
            self.reasoning += "\n\n"
            self.on_event("reasoning", delta="\n\n")
        elif kind == "response.output_item.done" and isinstance(data.get("item"), dict):
            self.items.append(data["item"])
        elif kind in ("response.completed", "response.incomplete"):
            self.final = data.get("response") or {}
            self.done = True
        elif kind == "response.failed":
            self._fail(((data.get("response") or {}).get("error")) or {"message": "the response failed"})
        elif kind == "error":
            self._fail({k: v for k, v in data.items() if k != "type"} or {"message": "stream error"})

    def terminal(self) -> bool:
        return self.done

    def complete(self, done: bool) -> bool:
        return self.done

    def whole(self, data: dict[str, Any], status: int) -> None:
        if data.get("error"):
            self._fail(data["error"] if isinstance(data["error"], dict) else {"message": str(data["error"])})
        if not isinstance(data.get("output"), list):
            raise APIError(status, json.dumps(data)[:2000], retryable=True)
        self.final, self.done = data, True

    def reply(self, turn: int) -> Reply:
        final = self.final or {}
        output = final.get("output") if isinstance(final.get("output"), list) and final.get("output") else self.items
        texts, calls, entries, refused, summaries = [], [], [], False, []
        for item in output:
            kind = item.get("type")
            if kind == "reasoning":
                entries.append({"kind": "reasoning", "item": item})
                for s in item.get("summary") or []:
                    if isinstance(s, dict) and s.get("text"):
                        summaries.append(s["text"])
            elif kind == "web_search_call":
                entries.append({"kind": kind, "item": item})  # stateless Responses replay, not a local tool call
            elif kind == "message":
                text = "".join(p.get("text", "") for p in item.get("content") or [] if p.get("type") == "output_text")
                refused = refused or any(p.get("type") == "refusal" for p in item.get("content") or [])
                texts.append(text)
                entry = {"kind": "message", "id": item.get("id"), "phase": item.get("phase"), "text": text}
                for part in item.get("content") or []:
                    if part.get("annotations"):
                        self.citations.add(part["annotations"])
                        entry["content"] = item["content"]  # keep annotation offsets paired with their original part
                entries.append(entry)
            elif kind == "function_call":
                call_id = item.get("call_id") or item.get("id") or f"call_t{turn}_{len(calls)}"
                args = item.get("arguments")
                args = args if isinstance(args, str) else (json.dumps(args) if args is not None else "")
                calls.append({"id": call_id, "type": "function",
                              "function": {"name": item.get("name") or "", "arguments": args}})
                entries.append({"kind": "call", "id": item.get("id"), "call_id": call_id, "name": item.get("name") or "",
                                "arguments": args})
        text = "".join(texts)
        footer = self.citations.footer(text)
        if text and not self.streamed_text:
            self.on_event("text", delta=text)
        if footer:
            self.on_event("text", delta=footer)
            text += footer
        msg: dict[str, Any] = {"role": "assistant", "content": text}
        if calls:
            msg["tool_calls"] = calls
        reasoning = self.reasoning or "\n\n".join(summaries)
        if reasoning:
            msg["reasoning"] = reasoning
        msg["openai"] = {"items": entries}
        if footer:
            msg["openai"]["citation_footer"] = footer
        details = final.get("incomplete_details") or {}
        if final.get("status") == "incomplete":
            finish = "content_filter" if details.get("reason") == "content_filter" else "length"
        elif refused and not calls and not text:
            finish = "content_filter"
        else:
            finish = "tool_calls" if calls else "stop"
        u = final.get("usage") or {}
        usage = {"input": int(u.get("input_tokens") or 0), "output": int(u.get("output_tokens") or 0),
                 "cached": int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0), "cache_write": 0,
                 "reasoning": int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or 0)}
        return Reply(msg, text, [{"id": c["id"], "name": c["function"]["name"], "arguments": c["function"]["arguments"]}
                                 for c in calls], finish, usage, final.get("model"), final.get("id"))


def list_models(api_base: str, token: str) -> list[dict[str, Any]]:
    """The models this ChatGPT account may use: [{"slug", "display_name"}]."""
    req = urllib.request.Request(api_base.rstrip("/") + "/models", headers={"Authorization": f"Bearer {token}",
                                                                             "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    rows = data.get("models") if isinstance(data.get("models"), list) else data.get("data") or []
    out = []
    for m in rows:
        if not isinstance(m, dict) or m.get("visibility", "list") != "list":
            continue
        slug = m.get("slug") or m.get("id")
        if slug:
            modes = m.get("input_modalities", (m.get("architecture") or {}).get("input_modalities"))
            out.append({"slug": slug, "display_name": m.get("display_name") or slug,
                        **({"input_modalities": modes} if isinstance(modes, list) else {})})
    return out
