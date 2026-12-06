"""The transcript: Chat Completions messages (without the system prompt), which the model may edit on disk.

validate() checks an edited transcript before it is sent, so a broken edit is caught here with a precise reason
instead of costing a rejected request. outgoing() turns the stored messages into what the API accepts.
"""
from __future__ import annotations

import json
from typing import Any

IMAGE_TOKENS_EST = 1500
IMAGE_TYPES = ("image_url", "input_image", "image")
NO_RESULT = "[harness] this tool call has no result: the run stopped before it returned"


def _image_url(part: dict[str, Any]) -> str | None:
    """The URL (usually a data: URL) of an image part in any of the shapes models tend to write."""
    raw: Any = part.get("image_url")
    if part.get("type") == "image" and isinstance(part.get("source"), dict):
        src = part["source"]
        if src.get("type") == "base64" and src.get("data") and src.get("media_type"):
            return f"data:{src['media_type']};base64,{src['data']}"
        raw = src.get("url")
    while isinstance(raw, dict):
        raw = raw.get("url") if "url" in raw else raw.get("image_url")
    return raw if isinstance(raw, str) and raw else None


def _check_parts(where: str, content: Any, allow_images: bool) -> str | None:
    if content is None or isinstance(content, str):
        return None
    if not isinstance(content, list):
        return f"{where}: content must be a string or a list of parts"
    for j, part in enumerate(content):
        if not isinstance(part, dict):
            return f"{where}: part {j} must be an object"
        kind = part.get("type")
        if kind in ("text", "input_text"):
            if not isinstance(part.get("text"), str):
                return f"{where}: text part {j} needs a string \"text\""
        elif kind in IMAGE_TYPES:
            if not allow_images:
                return f"{where}: part {j}: images belong in user messages"
            if not _image_url(part):
                return (f"{where}: image part {j} needs {{\"type\": \"image_url\", \"image_url\": {{\"url\": "
                        "\"data:image/png;base64,...\"}}")
        else:
            return f"{where}: part {j} has unknown type {json.dumps(kind)}"
    return None


def validate(items: Any) -> str | None:
    """Why *items* cannot be sent as the conversation, or None."""
    if not isinstance(items, list):
        return "expected a list of messages"
    open_calls: list[str] = []                 # ids of the latest assistant message's calls still without a result
    for i, m in enumerate(items):
        where = f"message {i}"
        if not isinstance(m, dict):
            return f"{where} must be an object"
        role = m.get("role")
        if role != "tool" and open_calls:
            return f"{where}: tool call(s) {', '.join(open_calls)} must each be followed by its tool message first"
        if role == "user":
            problem = _check_parts(where, m.get("content"), True)
            if problem:
                return problem
            if m.get("content") is None:
                return f"{where}: a user message needs content"
        elif role == "assistant":
            problem = _check_parts(where, m.get("content"), False)
            if problem:
                return problem
            calls = m.get("tool_calls") or []
            if not isinstance(calls, list):
                return f"{where}: tool_calls must be a list"
            for c in calls:
                if not (isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("function"), dict)
                        and isinstance(c["function"].get("name"), str)
                        and isinstance(c["function"].get("arguments", ""), str)):
                    return f"{where}: each tool call needs an id and a function with a name and string arguments"
            open_calls = [c["id"] for c in calls]
            if len(set(open_calls)) != len(open_calls):
                return f"{where}: duplicate tool call ids"
        elif role == "tool":
            cid = m.get("tool_call_id")
            if cid not in open_calls:
                return f"{where}: tool message for {json.dumps(cid)} does not answer a call of the assistant message before it"
            open_calls.remove(cid)
            problem = _check_parts(where, m.get("content"), False)
            if problem:
                return problem
        else:
            return f"{where}: role must be user, assistant or tool (the system prompt is not part of the transcript)"
    if open_calls:
        return f"the last assistant message's tool call(s) {', '.join(open_calls)} have no tool message"
    return None


def pair_open_calls(items: list[dict[str, Any]]) -> int:
    """Give the trailing assistant message's unanswered calls an error result (a run that stopped mid-turn)."""
    for i in range(len(items) - 1, -1, -1):
        if items[i].get("role") == "assistant":
            answered = {m.get("tool_call_id") for m in items[i + 1:] if m.get("role") == "tool"}
            missing = [c.get("id") for c in items[i].get("tool_calls") or [] if c.get("id") not in answered]
            pos = i + 1
            while pos < len(items) and items[pos].get("role") == "tool":
                pos += 1
            items[pos:pos] = [{"role": "tool", "tool_call_id": cid, "content": NO_RESULT} for cid in missing]
            return len(missing)
    return 0


def _norm_part(part: dict[str, Any]) -> dict[str, Any]:
    if part.get("type") in IMAGE_TYPES:
        url = _image_url(part)
        out: dict[str, Any] = {"type": "image_url", "image_url": {"url": url}} if url else {
            "type": "text", "text": "[harness] image not sent: missing or invalid image URL"}
        iu = part.get("image_url")
        detail = iu.get("detail") if isinstance(iu, dict) and iu.get("detail") else part.get("detail")
        if url and detail in ("auto", "low", "high"):
            out["image_url"]["detail"] = detail
        return out
    if part.get("type") == "input_text":
        return {"type": "text", "text": part.get("text", "")}
    return part


REASONING_KEYS = ("reasoning", "reasoning_details", "reasoning_content", "openai")
CHAT_KEYS = {"user": ("role", "content"), "tool": ("role", "tool_call_id", "content"),
             "assistant": ("role", "content", "tool_calls", "reasoning", "reasoning_details")}


def outgoing(items: list[dict[str, Any]], send_reasoning: bool, model_ref: str | None = None,
             *, send_images: bool = True) -> list[dict[str, Any]]:
    """The stored messages ready for a backend: image parts in the standard shape, reasoning kept only for the model
    that produced it, empty assistant messages (a reply cut off before any output) left out."""
    out: list[dict[str, Any]] = []
    for m in items:
        m = dict(m)
        if isinstance(m.get("content"), list):
            parts = [_norm_part(p) for p in m["content"]]
            if not send_images and any(p["type"] == "image_url" for p in parts):
                # Switching models must not send old pixels or destructively edit the saved transcript.
                m["content"] = "".join(p["text"] for p in parts if p["type"] == "text") or "[Image omitted]"
            else:
                m["content"] = parts
        if m.get("role") == "assistant":
            if not send_reasoning or (m.get("model") and model_ref and m["model"] != model_ref):
                for k in REASONING_KEYS:
                    m.pop(k, None)
            if not m.get("content") and not m.get("tool_calls") and not m.get("reasoning_details"):
                continue
            if m.get("content") is None:
                m["content"] = ""
        out.append(m)
    return out


def chat_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Only the fields Chat Completions knows (the transcript keeps a few of its own, such as the model)."""
    return [{k: m[k] for k in CHAT_KEYS.get(m.get("role", ""), ()) if k in m} for m in messages]


def mark_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Anthropic prompt-cache breakpoints (forwarded by OpenRouter): the system prompt and the last message."""
    out = list(messages)
    for idx in sorted({0, len(out) - 1}):
        m = dict(out[idx])
        c = m.get("content")
        if isinstance(c, str) and c:
            m["content"] = [{"type": "text", "text": c, "cache_control": {"type": "ephemeral"}}]
        elif isinstance(c, list) and c and isinstance(c[-1], dict):
            m["content"] = [*c[:-1], {**c[-1], "cache_control": {"type": "ephemeral"}}]
        else:
            continue
        out[idx] = m
    return out


def strip_images(items: list[dict[str, Any]]) -> int:
    removed = 0
    for m in items:
        if isinstance(m.get("content"), list):
            new = []
            for p in m["content"]:
                if isinstance(p, dict) and p.get("type") in IMAGE_TYPES:
                    removed += 1
                    new.append({"type": "text", "text": "[harness] an image was removed here: the API rejected it"})
                else:
                    new.append(p)
            m["content"] = new
    return removed


def strip_reasoning(items: list[dict[str, Any]]) -> int:
    removed = 0
    for m in items:
        for k in REASONING_KEYS:
            if k in m:
                del m[k]
                removed += 1
    return removed


def text_size(value: Any) -> tuple[int, int]:
    """(characters of JSON without image data, number of images)."""
    images = 0

    def strip(v: Any) -> Any:
        nonlocal images
        if isinstance(v, dict):
            if v.get("type") in IMAGE_TYPES:
                images += 1
                return {}
            return {k: strip(x) for k, x in v.items()}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v

    return len(json.dumps(strip(value), ensure_ascii=False)), images


def estimate_tokens(tokens_before: int, before: list[Any], after: list[Any]) -> int | None:
    """The context after an edit, scaling the text share of the last measured context by the text kept."""
    (b, bi), (a, ai) = text_size(before), text_size(after)
    if not tokens_before or not b:
        return None
    text = max(tokens_before - bi * IMAGE_TOKENS_EST, 0)
    return round(text * a / b + ai * IMAGE_TOKENS_EST)
