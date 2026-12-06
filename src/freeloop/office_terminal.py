"""A named PTY per native Office worker. Reattach to the TUI; never replay keystrokes or open a second agent."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config
from .cli import tui_entry
from .session import Session, SessionError


def choose() -> str:
    if not tui_entry():
        raise ValueError('worker panes need the FreeLoop TUI: install Node and build tui/ first')
    for program in ('tmux', 'screen'):
        if shutil.which(program):
            return program
    raise ValueError('install tmux or GNU screen to host detachable worker terminals')


def args(rec, action, command=()):
    # Unique to this incarnation, never a project/slot name that might have been recycled.
    name = 'fl-' + rec['session']
    if rec['terminal'] == 'tmux':
        base = ['tmux', '-L', name]
        return base + {'start': ['-f', os.devnull, 'new-session', '-d', '-s', name, shlex.join(command)],
                       'attach': ['attach-session', '-t', '=' + name], 'alive': ['has-session', '-t', '=' + name],
                       'stop': ['kill-session', '-t', '=' + name]}[action]
    return ['screen'] + {'start': ['-c', os.devnull, '-U', '-dmS', name, *command], 'attach': ['-A', '-x', name],
                         'alive': ['-ls', name], 'stop': ['-S', name, '-X', 'quit']}[action]


def environment():
    env = os.environ.copy()
    for k in ('TMUX', 'TMUX_PANE', 'STY', 'FREELOOP_TRANSCRIPT', 'FREELOOP_SESSION'):
        env.pop(k, None)
    return env


def start(rec, cwd: Path, root: Path):
    cmd = [sys.executable, '-m', 'freeloop', '-i', '-r', rec['session']]
    env = {**environment(), 'FREELOOP_HOME': str(root), 'FREELOOP_OFFICE_WORKER': rec['session'],
           'FREELOOP_OFFICE_NAME': rec['name'], 'FREELOOP_OFFICE_TERMINAL': rec['terminal']}
    # Never fetch stripped shell credentials or pass keys in argv. A private tmux server
    # also avoids inheriting a different user's launch environment from an existing server.
    subprocess.run(args(rec, 'start', cmd), cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, timeout=10)


def alive(rec):
    r = subprocess.run(args(rec, 'alive'), env=environment(), capture_output=True, text=True, timeout=5)
    if rec['terminal'] == 'screen':
        # BSD screen -ls returns 1 even when it lists one live session.
        return bool(re.search(r'^\s*\d+\.fl-' + re.escape(rec['session']) + r'\s+\((?:Attached|Detached)\)',
                              r.stdout, re.M | re.I))
    return r.returncode == 0


def stop(rec, root: Path | None = None):
    """Stop this native terminal and wait for its writer to release the session. Never signal a PID."""
    if not rec or not rec.get('terminal'):
        return
    session = Session((root or config.home()) / 'sessions' / rec['session'])
    # The slot owner has already excluded active work. Release the ready marker so the idle
    # core can retire even if its detached terminal host takes several seconds to close stdin.
    (session.dir / 'office-ready').unlink(missing_ok=True)
    if alive(rec):
        stopped = subprocess.run(args(rec, 'stop'), env=environment(), capture_output=True, timeout=5)
        if stopped.returncode and alive(rec):  # it may have retired normally between alive() and stop
            stopped.check_returncode()
    # screen -X quit acknowledges submission, NOT process exit. Do not free, recycle or
    # advertise the slot as stopped while the old host/writer is still using the session.
    deadline = time.monotonic() + 8
    while True:
        if not alive(rec):
            try:
                with session.lock():
                    return
            except SessionError:
                pass
        if time.monotonic() >= deadline:
            raise ValueError(f'worker {session.id} has not stopped; check its terminal before retrying')
        time.sleep(.05)


def attach(rec):
    return subprocess.call(args(rec, 'attach'), env=environment())
