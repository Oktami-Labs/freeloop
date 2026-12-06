"""The built-in tool: run a bash command in its own process group, output to a file, killed as a group on timeout.

Output goes to a file, not a pipe, so a command that leaves a background job running (nohup CMD > LOG 2>&1 &)
returns as soon as the command itself exits. The full output stays on disk; the model gets the head and tail.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

READ_CAP = 4_000_000                    # bytes of output read back at most (head and tail halves)


@dataclass
class Result:
    output: str                          # what the model sees, already shortened
    exit_code: int | None
    killed: bool
    duration_s: float
    chars: int                           # length of the full output


def truncate_middle(text: str, limit: int, full_path: str | None) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head, tail = limit // 2, limit - limit // 2
    where = f"; full output: {full_path}" if full_path else ""
    return text[:head] + f"\n…[{len(text) - head - tail} chars truncated{where}]…\n" + text[-tail:]


def _kill_group(p: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def run(command: str, *, cwd: Path, timeout_s: int, out_path: Path, env: dict[str, str], login: bool,
        max_chars: int) -> Result:
    shell = shutil.which("bash") or "/bin/bash"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    killed = False
    with open(out_path, "wb") as f:
        p = subprocess.Popen([shell, "-lc" if login else "-c", command], cwd=cwd, stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, env=env)
        try:
            rc: int | None = p.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            killed = True
            _kill_group(p)
            rc = p.wait()
        except BaseException:              # Ctrl-C / SIGTERM: the command's session never sees it, so stop it here
            _kill_group(p)
            p.wait()
            raise
    duration = time.monotonic() - t0
    size = out_path.stat().st_size
    with open(out_path, "rb") as f:
        if size <= READ_CAP:
            raw = f.read()
        else:
            raw = f.read(READ_CAP // 2) + f"\n…[{size - READ_CAP} bytes omitted]…\n".encode()
            f.seek(size - READ_CAP // 2)
            raw += f.read()
    text = raw.decode("utf-8", errors="replace")
    shown = truncate_middle(text, max_chars, str(out_path))
    if killed:
        tail = f"[killed after {timeout_s}s timeout]"
    elif rc is not None and rc < 0:
        tail = f"[killed by signal {-rc}, {duration:.1f}s]"
    else:
        tail = f"[exit {rc}, {duration:.1f}s]"
    body = shown.rstrip("\n") + "\n" if shown.strip() else ""
    return Result(body + tail, rc, killed, duration, len(text))
