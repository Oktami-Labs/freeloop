"""What the person sees. Headless: activity on stderr, the final reply on stdout. Interactive: replies stream to
stdout, activity on stderr."""
from __future__ import annotations

import json
import sys
from typing import Any


class UI:
    def __init__(self, interactive: bool, verbose: bool = False) -> None:
        self.interactive = interactive
        self.verbose = verbose
        self.err = sys.stderr
        self.color = self.err.isatty()
        self.streaming = False
        self.display_failed = False

    def _c(self, code: str, s: str) -> str:
        return f"\x1b[{code}m{s}\x1b[0m" if self.color else s

    def dim(self, s: str) -> str:
        return self._c("2", s)

    def line(self, s: str) -> None:
        self._end_stream()
        print(s, file=self.err, flush=True)

    def _end_stream(self) -> None:
        if self.streaming:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.streaming = False

    def __call__(self, kind: str, **d: Any) -> None:
        try:
            getattr(self, "on_" + kind, lambda **_: None)(**d)
        except Exception as exc:  # noqa: BLE001 -- showing progress must never break a tool call or a turn
            if not self.display_failed:
                self.display_failed = True
                print(f"freeloop: could not display a {kind!r} event ({exc.__class__.__name__}: {exc})", file=sys.stderr)

    def on_text(self, delta: str, **_: Any) -> None:
        if self.interactive:
            if not self.streaming:
                self.streaming = True
            sys.stdout.write(delta)
            sys.stdout.flush()

    def on_reset(self, **_: Any) -> None:
        if self.streaming:
            self.line(self.dim("[response interrupted; retrying]"))

    def on_retry(self, error: str, wait_s: float, attempt: int, max_retries: int, **_: Any) -> None:
        self.line(self._c("33", f"retry {attempt}/{max_retries} in {wait_s:.1f}s: {error[:300]}"))

    def on_message_done(self, text: str, tool_calls: int, **_: Any) -> None:
        if self.interactive:
            self._end_stream()
        elif text.strip() and tool_calls:
            self.line(self.dim(text.strip()))

    def on_tool_start(self, command: str = "", description: str | None = None, tool: str | None = None,
                      arguments: Any = None, **_: Any) -> None:
        if tool:
            args = " " + json.dumps(arguments)[:160] if self.verbose else ""
            self.line(f"{self._c('36', '▸')} {tool}{args}")
            return
        first = command.strip().splitlines()[0] if command.strip() else ""
        shown = description or first
        extra = f"  {self.dim('$ ' + first[:120])}" if description and self.verbose else ""
        self.line(f"{self._c('36', '▸')} {shown[:160]}{extra}")

    def on_tool_end(self, duration_s: float, chars: int, exit_code: int | None = None, killed: bool = False,
                    is_error: bool | None = None, **_: Any) -> None:
        what = "killed (timeout)" if killed else f"exit {exit_code}"
        if is_error is not None:
            what = "error" if is_error else "ok"
        self.line(self.dim(f"  ↳ {what} · {duration_s:.1f}s · {chars:,} chars"))

    def on_edit(self, ok: bool, **d: Any) -> None:
        if ok:
            t0, t1 = d.get("tokens_before"), d.get("tokens_after")
            tok = f", {t0:,} → ≈{t1:,} tokens" if t0 and t1 else ""
            self.line(self._c("35", f"✎ the model edited its context ({d['before']} → {d['after']} items{tok})"))
        else:
            self.line(self._c("33", f"✎ transcript edit refused: {d.get('reason', '')[:200]}"))

    def on_edit_reverted(self, error: str, **_: Any) -> None:
        self.line(self._c("33", f"✎ the API rejected the edited transcript; restored the previous one ({error[:200]})"))

    def on_web_search(self, **_: Any) -> None:
        self.line(self._c("36", "Searching the web…"))

    def on_session_message(self, sender: str, text: str, **_: Any) -> None:
        from .timeline import preview
        self.line(self._c("36", f"Session mail · {preview(sender, 80)}: {preview(text, 300)}"))

    def on_status(self, line: str, **_: Any) -> None:
        self.line(self.dim(line.removeprefix("[harness] ")))

    def on_warning(self, text: str, **_: Any) -> None:
        self.line(self._c("33", f"warning: {text}"))
