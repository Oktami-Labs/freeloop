"""A session directory: the editable transcript, run state, an event journal, and every command's full output.

    ~/.freeloop/sessions/<id>/
        transcript.json              the conversation after the system prompt; the model may edit it
        transcript.before_edit.json  the transcript before the latest edit the API has not accepted yet
        meta.json                    counters, cost, status, model, working directory
        events.jsonl                 one line per event: model calls, tool calls and results, edits, errors
        out/tNNNN_cK.txt             full output of each command
        edits/                       the transcript as it was before each edit, for review
        result.md                    the last run's status and final reply
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:                     # Windows: no advisory lock
    fcntl = None  # type: ignore[assignment]


class SessionError(Exception):
    pass


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_json(path: Path, data: Any, indent: int | None = 1) -> bytes:
    """Write atomically: a crash leaves the old file or the new one, never half of one."""
    raw = (json.dumps(data, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")
    # Stage in the same directory for atomic rename; unique even for concurrent callers in one process.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return raw


class Session:
    def __init__(self, path: Path) -> None:
        self.dir = path
        self.id = path.name
        self.transcript = path / "transcript.json"
        self.before_edit = path / "transcript.before_edit.json"
        self.meta_path = path / "meta.json"
        self.events = path / "events.jsonl"
        self.out = path / "out"
        self.edits = path / "edits"

    # ---- create / find ------------------------------------------------------------------------------------------- #
    @classmethod
    def create(cls, root: Path, workdir: Path, model: str, effort: str | None) -> Session:
        sessions = root / "sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        while True:
            path = sessions / (time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2))
            try:
                path.mkdir()
                break
            except FileExistsError:
                continue
        s = cls(path)
        s.write_meta({
            "id": s.id, "uuid": str(uuid.uuid4()), "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "workdir": str(workdir), "model": model, "reasoning_effort": effort, "task": "",
            "status": "new", "summary": "", "turn": 0, "model_calls": 0, "tool_calls": 0, "transcript_edits": 0,
            "edit_pending": False, "input_tokens": 0, "cached_tokens": 0, "cache_write_tokens": 0,
            "output_tokens": 0, "reasoning_tokens": 0, "cost_usd": 0.0, "cost_known": True,
            "last_context_tokens": 0, "active_s": 0.0,
        })
        write_json(s.transcript, {"items": []})
        return s

    @classmethod
    def all(cls, root: Path) -> list[Session]:
        d = root / "sessions"
        found = [cls(p) for p in d.iterdir() if (p / "meta.json").is_file()] if d.is_dir() else []
        return sorted(found, key=lambda s: s.meta_path.stat().st_mtime)

    @classmethod
    def open(cls, root: Path, ident: str | None) -> Session:
        sessions = cls.all(root)
        if not sessions:
            raise SessionError(f"no sessions in {root / 'sessions'}")
        if ident in (None, "latest", "last"):
            return sessions[-1]
        exact = [s for s in sessions if s.id == ident]
        matches = exact or [s for s in sessions if s.id.startswith(ident) or s.id.endswith(ident)]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise SessionError(f"no session matches {ident!r}; see `freeloop sessions`")
        raise SessionError(f"{ident!r} matches {len(matches)} sessions: {', '.join(s.id for s in matches[:5])}")

    # ---- state --------------------------------------------------------------------------------------------------- #
    def read_meta(self) -> dict[str, Any]:
        return json.loads(self.meta_path.read_text(encoding="utf-8"))

    def write_meta(self, meta: dict[str, Any]) -> None:
        write_json(self.meta_path, meta)

    def journal(self, kind: str, **fields: Any) -> None:
        line = json.dumps({"t": round(time.time(), 3), "kind": kind, **fields}, ensure_ascii=False, default=str)
        with open(self.events, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def is_open(self) -> bool | None:
        """Whether another process holds this session, without modifying its files."""
        if fcntl is None:
            return None
        try:
            with (self.dir / "session.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except FileNotFoundError:
            pass
        return False

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """One process per session: two loops writing one transcript would corrupt it."""
        if fcntl is None:
            yield
            return
        with open(self.dir / "session.lock", "a+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SessionError(f"session {self.id} is already running in another freeloop process") from None
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
