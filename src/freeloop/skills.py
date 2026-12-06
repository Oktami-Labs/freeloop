"""Local SKILL.md directories. Discover metadata, not executable hooks or extra tools."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .instructions import project_dirs

# Built-ins (including aliases) must mean the same thing with and without a skill installed.
RESERVED = set('model effort login logout new resume sessions open copy export transcript thinking tools help '
               'skills send web quit exit q status'.split())
MAX_HEADER = 16 * 1024


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path
    description: str
    hint: str
    manual: bool

    def command(self) -> dict[str, str]:
        return {'name': self.name, 'description': self.description, 'argumentHint': self.hint, 'path': str(self.path)}


def _read(path: Path) -> Skill:
    # Read only a bounded header. The format is deliberately a subset of YAML; no YAML runtime, tags or execution.
    with path.open('rb') as f:
        raw = f.read(MAX_HEADER + 1)
    header = re.match(rb'\A---\r?\n(.*?)^---[ \t]*\r?$(?=\n|\Z)', raw, re.S | re.M)
    if not header:
        raise ValueError('missing or oversized --- frontmatter')
    fields: dict[str, str] = {}
    key = ''
    for line in header[1].decode('utf-8').splitlines():
        if line.startswith((' ', '\t')):
            if key and line.strip():
                fields[key] += ' ' + line.strip()
        elif line and not line.startswith('#'):
            key, sep, value = line.partition(':')
            if not sep or key in fields:
                raise ValueError('invalid or duplicate frontmatter key')
            fields[key] = value.strip()
    for k, v in fields.items():
        v = re.sub(r'^[>|][+-]?(?: |$)', '', v)
        fields[k] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"" else v
    name = fields.get('name', '')
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or len(name) > 64 or name != path.parent.name:
        raise ValueError('name must be a lowercase slug matching its folder')
    if name in RESERVED:
        raise ValueError(f'/{name} is reserved')
    if not fields.get('description'):
        raise ValueError('missing description')
    flag = fields.get('disable-model-invocation', 'false').lower()
    if flag not in ('true', 'false'):
        raise ValueError('disable-model-invocation must be true or false')
    return Skill(name, path.absolute(), fields['description'], fields.get('argument-hint', ''), flag == 'true')


@dataclass
class Catalog:
    entries: dict[str, Skill] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def prompt(self) -> str:
        rows = [f'- {s.name}: {s.description} ({s.path})' for s in self.entries.values() if not s.manual]
        return ('\n\nAvailable skills (read the SKILL.md with bash when relevant):\n' + '\n'.join(rows)) if rows else ''

    def invocation(self, text: str) -> str | None:
        first = text.lstrip().split(None, 1)
        if not first or not first[0].startswith('/'):
            return None
        s = self.entries.get(first[0][1:])
        if not s:
            return None
        # Keep the user's literal message in history. This separate context item survives resume and compaction
        # like any other transcript item. Relative paths in a skill belong to its own directory, not the cwd.
        try:
            body = s.path.read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            return f'[harness] Could not load the requested skill at {s.path}: {exc}. Tell the user.'
        return f'[harness] The user invoked /{s.name}. Skill file: {s.path}\n\n{body}'

    def listing(self) -> str:
        return '\n'.join([*(f'/{s.name}  {s.description}\n  {s.path}' for s in self.entries.values()),
                          *([] if self.entries else ['No skills installed.']), *self.warnings])


def discover(home: Path, workdir: Path) -> Catalog:
    result = Catalog()
    roots = [home / 'skills', *(p / '.freeloop' / 'skills' for p in project_dirs(workdir))]
    for root in roots:
        for path in sorted(root.glob('*/SKILL.md')):
            if not path.is_file():
                continue
            try:
                skill = _read(path)
            except (OSError, ValueError) as exc:
                result.warnings.append(f'{path}: {exc}')
                continue
            result.entries[skill.name] = skill
    return result
