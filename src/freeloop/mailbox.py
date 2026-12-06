"""Local session and Office mail. Atomic envelopes, consumed by the session's single transcript writer.

Direct messages belong to one stable session ID, whether its process is running or not.
Office workers receive slot mail in their session folder. Replies go to an office (not a process or a
PID), so a replacement coordinator can pick up unread messages. No sockets or key injection.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from .session import Session, write_json

DIRECT_INBOX = 'session-inbox'
MAX_MESSAGE = 16_000  # characters, including newlines


def _check_text(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE:
        raise ValueError(f'message must contain text and be at most {MAX_MESSAGE:,} characters')
    text.encode('utf-8')  # reject lone surrogates before trying to save the recipient's transcript


def send(root: Path, ident: str, text: str, *, sender: Path | None) -> str:
    """Queue literal text, never write the recipient's transcript or start a process."""
    if not isinstance(ident, str) or not ident.strip() or ident in ('latest', 'last'):
        raise ValueError('send needs an explicit session ID or unique prefix/suffix; see `freeloop sessions`')
    _check_text(text)
    target = Session.open(root, ident)
    sessions = (root / 'sessions').resolve()
    if target.dir.is_symlink() or target.dir.resolve().parent != sessions:
        raise ValueError('recipient is not a local session')
    if sender is not None:
        sender = sender.resolve()
        if sender.parent != sessions or not (sender / 'meta.json').is_file():
            raise ValueError('sender is not a session in this FREELOOP_HOME')
        if sender.name == target.id:
            raise ValueError('cannot send a message to the same session')
    # Office slots have their own peer checks, decision routing and automatic final replies.
    if (target.dir / 'office-worker.json').exists() or (sender and (sender / 'office-worker.json').exists()):
        raise ValueError('use Office send/tell for an Office worker')
    if (target.dir / DIRECT_INBOX).is_symlink():
        raise ValueError('recipient inbox cannot be a symbolic link')
    post(target.dir / DIRECT_INBOX, sender.name if sender else 'terminal', text)
    return target.id


def post(folder: Path, sender: str, text: str) -> None:
    if not text.strip():
        raise ValueError('empty office message')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json(folder / f'{time.time_ns()}-{uuid.uuid4().hex}.json', {'sender': sender, 'text': text})


@contextmanager
def claim(folder: Path, name: str, *, wait: bool = False):
    # Lazy import: regular FreeLoop sessions also run on hosts without flock.
    import fcntl

    with (folder / f'{name}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


class Mailbox:
    def __init__(self, session: Session):
        self.session = session
        self.addresses = session.dir / 'office-addresses'

    def folders(self):
        direct = self.session.dir / DIRECT_INBOX
        if not direct.is_symlink():
            yield direct
        if os.environ.get('FREELOOP_OFFICE_WORKER') == self.session.id:
            yield self.session.dir / 'office-inbox'
        if not self.addresses.is_dir():
            return
        for link in sorted(self.addresses.glob('*.json')):
            office = self.session.dir.parents[1] / 'office' / link.stem
            try:
                cfg = json.loads((office / 'office.json').read_text())
            except FileNotFoundError:
                continue
            if cfg.get('coordinator') == self.session.id:
                yield office / 'inbox'

    def pending(self) -> bool:
        return any(next(folder.glob('*.json'), None) for folder in self.folders())

    def deliverable(self) -> bool:
        """Peek under the normal delivery rules; quarantine bad mail without waking a model."""
        with closing(self.receive()) as messages:
            return next(messages, None) is not None

    def receive(self):
        for folder in self.folders():
            paths = sorted(folder.glob('*.json'))[:32]
            if not paths:
                continue
            shared = folder.name == 'inbox'
            with claim(folder.parent, 'delivery', wait=True) if shared else nullcontext():
                if shared and json.loads((folder.parent / 'office.json').read_text()).get('coordinator') != self.session.id:
                    continue  # init handed this address to another session
                for path in paths:
                    try:
                        if path.is_symlink() or not path.is_file():
                            raise ValueError('not a regular envelope')
                        if folder.name == DIRECT_INBOX and path.stat().st_size > 12 * MAX_MESSAGE + 1024:
                            raise ValueError('oversized envelope')
                        msg = json.loads(path.read_text(encoding='utf-8'))
                        if not all(isinstance(msg[k], str) for k in ('sender', 'text')):
                            raise ValueError('invalid envelope')
                        if folder.name == DIRECT_INBOX:
                            _check_text(msg['text'])
                            if not msg['sender'].isprintable() or not 1 <= len(msg['sender']) <= 100:
                                raise ValueError('invalid sender')
                    except FileNotFoundError:
                        continue
                    except (ValueError, KeyError, TypeError):
                        path.rename(path.with_suffix('.invalid'))
                        kind = 'session_mail_error' if folder.name == DIRECT_INBOX else 'office_error'
                        self.session.journal(kind, error=f'Unreadable message: {path.name}')
                        continue
                    yield path, msg
