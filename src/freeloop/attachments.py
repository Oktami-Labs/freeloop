"""Explicit local prompt attachments. Never scan prompt text, fetch a URL, or ask a shell to resolve a path."""
from __future__ import annotations

import base64
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any

MAX_IMAGES = 4
MAX_BYTES = 4 * 1024 * 1024  # per image; also bounds the total with MAX_IMAGES
CONTROLS = re.compile(r'[\x00-\x1f\x7f-\x9f\ud800-\udfff]')
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp'}


def _mime(header: bytes) -> str | None:
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if header.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if header.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if header[:4] == b'RIFF' and header[8:12] == b'WEBP':
        return 'image/webp'
    return None


def _file(path: Path) -> tuple[str, str]:
    mime = MIME.get(path.suffix.lower())
    if not mime:
        raise ValueError('native input accepts PNG, JPEG, GIF or WebP')
    # Check before opening, then check the open descriptor too. In particular a FIFO must never block the UI.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('not a regular file (symlinks are not followed)')
    flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('not a regular file')
        if info.st_size > MAX_BYTES:
            raise ValueError('larger than 4 MiB')
        header = f.read(12)
        if _mime(header) != mime:
            raise ValueError('file header does not match the image extension')
        raw = header + f.read(MAX_BYTES + 1 - len(header))
    if len(raw) > MAX_BYTES:
        raise ValueError('larger than 4 MiB')
    return mime, base64.b64encode(raw).decode('ascii')


def _clipboard(item: dict, directory: Path) -> tuple[Path, str, str]:
    data = item.get('data')
    if not isinstance(data, str) or len(data) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError('clipboard image missing or larger than 4 MiB')
    raw = base64.b64decode(data, validate=True)
    mime = item.get('mime', 'image/png')
    if len(raw) > MAX_BYTES or mime not in MIME.values() or _mime(raw[:12]) != mime:
        raise ValueError('invalid clipboard image; expected a PNG, JPEG, GIF or WebP of at most 4 MiB')
    suffix = next(k for k, v in MIME.items() if v == mime)
    with tempfile.NamedTemporaryFile(dir=directory, prefix='clipboard-', suffix=suffix, delete=False) as f:
        path = Path(f.name).absolute()
        try:
            f.write(raw)
            f.flush()
        except OSError:
            path.unlink(missing_ok=True)
            raise
    return path, mime, data


def prepare(text: str, images: Any, directory: Path, vision: bool) -> tuple[Any, str, int, list[str]]:
    """Prepare the durable user message once at submission. Unreadable files fall back to their path;
    clipboard bytes have no original path, so failure to save those rejects the draft instead."""
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        raise ValueError('attach at most 4 images per message')
    paths, parts, warnings, created = [], [], [], []
    try:
        for item in images:
            if not isinstance(item, dict):
                raise ValueError('expected an image attachment')
            if 'path' in item:
                name = item['path']
                if (not isinstance(name, str) or not Path(name).is_absolute() or name.startswith(('//', '\\\\'))
                        or len(name) > 4096 or CONTROLS.search(name) or set(item) != {'path'}):
                    raise ValueError('attach an absolute local file path')
                paths.append(name)
                if not vision:
                    continue  # no need to read even a header when only sending a path
                try:
                    mime, data = _file(Path(name))
                except (OSError, ValueError) as exc:
                    paths[-1] += " (path only)"
                    warnings.append(f'{name}: path only ({getattr(exc, "strerror", None) or exc})')
                    continue
            else:
                path, mime, data = _clipboard(item, directory)
                created.append(path)
                paths.append(str(path))
            if vision:
                parts.append({'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}})
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    if not vision:
        warnings.append('This model has text-only input. Sent the image paths, not the pixels.')
    caption = (text + '\n\n' if text else '') + 'Image paths:\n' + '\n'.join(paths)
    return ([{'type': 'text', 'text': caption}, *parts] if parts else caption), caption, len(parts), warnings
