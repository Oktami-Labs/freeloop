"""Read-only session timeline, reconstructed from the append-only event journal."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Iterator

from .session import Session, SessionError


def journal_lines(path: Path, follow: bool) -> Iterator[bytes]:
    # A new session has no journal until its first event. Never create it on the writer's behalf.
    while True:
        try:
            stream = path.open("rb")
            break
        except FileNotFoundError:
            if not follow:
                return
            time.sleep(0.25)
    with stream:
        pending = bytearray()
        while True:
            chunk = stream.readline()
            pending.extend(chunk)
            if chunk.endswith(b"\n"):
                yield bytes(pending)
                pending.clear()
            elif not follow:
                if pending:
                    yield bytes(pending)
                return
            else:
                # Wait for the rest, even if the split falls inside a UTF-8 character.
                time.sleep(0.25)


def preview(value: Any, limit: int = 160) -> str:
    """One short line of inert terminal text (journal fields may contain shell/ANSI output)."""
    line = " ".join(str(value).split())
    line = "".join(c if c.isprintable() else "�" for c in line)
    return line if len(line) <= limit else line[:limit - 1] + "…"


def render(event: dict[str, Any]) -> str:
    get = event.get
    kind = get("kind")
    try:
        stamp = time.strftime("%H:%M:%S", time.localtime(float(event["t"])))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        stamp = "--:--:--"
    label = kind
    if kind == "user":
        label = "steer" if get("steered") else "user"
        detail = get("text") or "(no text)"
    elif kind == "session_message":
        label = "mail"
        detail = f"from {get('sender')}: {get('text')}"
    elif kind == "model_call":
        usage = get("usage") if isinstance(get("usage"), dict) else {}
        detail = f"{get('model') or '?'} · {usage.get('input', '?')} in / {usage.get('output', '?')} out"
        if get("text"):
            detail += " · " + preview(get("text"))
    elif kind == "tool_call":
        args = get("args") if isinstance(get("args"), dict) else {}
        detail = (f"{get('tool')} {json.dumps(args, ensure_ascii=False)}" if get("tool")
                  else "$ " + preview(args.get("command", "?")))
    elif kind == "tool_result":
        status = ("error" if get("is_error") else "ok") if get("tool") else f"exit {get('exit_code', '?')}"
        detail = f"{status} · {get('duration_s', '?')}s"
        if get("killed"):
            detail += " · killed"
        if get("output"):
            detail += f" · {get('output')}"
    elif kind == "edit":
        detail = f"{get('items_before', '?')} → {get('items_after', '?')} transcript items"
    elif kind == "finish":
        detail = f"{get('status', '?')} · {get('summary', '')}"
    elif kind == "empty_reply":
        detail = f"count {get('count', '?')}"
    elif kind == "output_cap":
        detail = f"{get('max_tokens', '?')} tokens"
    else:
        # Includes tool/model errors and refused/reverted edits. Future event kinds still appear in order.
        detail = get("error", "")
    turn = "#" + preview(get("turn"), 8) if get("turn") is not None else ""
    return f"{stamp}  {turn:>5}  {preview(label, 24):<14} {preview(detail)}".rstrip()


def run(root: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="freeloop timeline", description="Show a session's recorded activity.")
    ap.add_argument("session", nargs="?", help="session id or unique prefix/suffix (default: latest)")
    ap.add_argument("-f", "--follow", action="store_true", help="keep watching this session until Ctrl-C")
    args = ap.parse_args(argv)
    try:
        session = Session.open(root, args.session)
        print(f"session {preview(session.id)}" + (" · following (Ctrl-C to stop)" if args.follow else ""), flush=True)
        seen = False
        for number, line in enumerate(journal_lines(session.events, args.follow), 1):
            seen = True
            try:
                event = json.loads(line)
                if not isinstance(event, dict) or not isinstance(event.get("kind"), str):
                    raise ValueError("missing event kind")
            except (ValueError, UnicodeError):
                print(f"freeloop: skipping unreadable journal line {number}", file=sys.stderr)
                continue
            print(render(event), flush=args.follow)
        if not seen:
            print("no events recorded yet")
    except KeyboardInterrupt:
        return 130
    except SessionError as exc:
        print(f"freeloop: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"freeloop: cannot read timeline: {exc}", file=sys.stderr)
        return 1
    return 0
