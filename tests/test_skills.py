import json
import os
import subprocess
import shutil
import sys
import time
from pathlib import Path

import pytest

from freeloop import skills, office_terminal
from freeloop.cli import tui_entry
from freeloop.session import Session
from fake_openrouter import Fake, text, tool_call


def put(base, name, fields, body='ONLY_IN_BODY'):
    p = base / name / 'SKILL.md'
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f'---\nname: {name}\n{fields}\n---\n{body}\n')
    return p


def test_scope_frontmatter_and_lazy_prompt(tmp_path):
    home, repo = tmp_path / 'home', tmp_path / 'repo'
    work = repo / 'sub'
    work.mkdir(parents=True)
    (repo / '.git').touch()  # worktree gitfile
    put(tmp_path / '.freeloop/skills', 'outside', 'description: no')
    put(repo / 'sibling/.freeloop/skills', 'elsewhere', 'description: no')
    for base in (home / 'skills', repo / '.freeloop/skills', work / '.freeloop/skills'):
        most_specific = put(base, 'review', "description: >-\n  A folded\n  description.\nargument-hint: '[file]'")
    put(home / 'skills', 'manual', 'description: HIDDEN\ndisable-model-invocation: true')
    put(home / 'skills', 'bad', 'description: bad\ndisable-model-invocation: not-a-bool')
    put(home / 'skills', 'quit', 'description: reserved')
    put(home / 'skills', 'large', 'description: ' + 'x'*17000)
    c = skills.discover(home, work)
    assert set(c.entries) == {'manual', 'review'} and len(c.warnings) == 3
    r = c.entries['review']
    assert (r.path, r.description, r.hint) == (most_specific, 'A folded description.', '[file]')
    assert 'HIDDEN' not in c.prompt() and 'ONLY_IN_BODY' not in c.prompt() and str(most_specific) in c.prompt()
    assert 'ONLY_IN_BODY' in c.invocation('/manual 2-4')
    assert all(c.invocation(s) is None for s in ('', '/manualish', '//manual', 'try /manual', '/../../manual'))
    # Isolate the empty project even if pytest's basetemp itself is under a worktree.
    plain = tmp_path / 'plain'
    plain.mkdir(); (plain / '.git').touch()
    assert not skills.discover(home / 'empty', plain).prompt()


@pytest.mark.skipif(not tui_entry() or not (shutil.which('tmux') or shutil.which('screen')),
                    reason='needs built TUI and tmux or GNU screen')
def test_office_worker_lifecycle(tmp_path):
    office = Path(__file__).resolve().parents[1] / 'skills/office/bin/office'
    fake = Fake([tool_call('sleep 1'), text('first report'), text('second report'), text('new report')])
    home, work = tmp_path / 'home', tmp_path / 'worker dir'
    home.mkdir(); work.mkdir()
    (home / 'config.json').write_text(json.dumps({'api_base': fake.url, 'model': 'test/model', 'request_max_retries': 0}))
    env = {**os.environ, 'FREELOOP_HOME': str(home), 'OPENROUTER_API_KEY': 'sk-test', 'TERM_PROGRAM': ''}
    for k in ('FREELOOP_SESSION', 'FREELOOP_TRANSCRIPT', 'TMUX'):
        env.pop(k, None)

    def ctl(cmd, *args, check=True):
        p = subprocess.run([sys.executable, str(office), cmd, 'demo', *args], env=env, cwd=work,
                           text=True, capture_output=True, timeout=10)
        if check:
            assert p.returncode == 0, p.stderr
        return p.stdout if check else p

    def wait():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if 'busy' not in ctl('ls').split():
                return ctl('tail', '1')
            time.sleep(.05)
        raise AssertionError('worker did not finish')

    try:
        ctl('init', '--min', '1', '--max', '2')
        assert 'watch demo 2' in ctl('panes')  # no panes opened in a headless terminal
        sid = ctl('start', '1', '--cwd', str(work), '--task', 'hello').split()[1]
        assert 'busy' in ctl('reset', '1', '--task', 'lost work?', check=False).stderr
        assert 'busy' in ctl('stop', 'all', check=False).stderr
        assert sid in ctl('send', '1', '--task', 'while working')
        assert 'done: first report' in wait()
        assert any('while working' in m['content'] for m in fake.requests[1]['messages'])
        # Simulate an existing headless v3 slot. Adoption must not dispatch a new task or change session.
        slot = home / 'office/demo/1.json'
        rec = json.loads(slot.read_text())
        office_terminal.stop(rec, home)
        assert not office_terminal.alive(rec)
        with Session.open(home, sid).lock():  # stopping the terminal must release its core, not just its PTY
            pass
        slot.write_text(json.dumps({'session': sid, 'result': str(work / 'old-result.json')}))
        assert 'legacy' in ctl('ls')
        with Session.open(home, sid).lock():  # a genuinely independent writer must still be left alone
            refused = ctl('reopen', '1', check=False)
            assert refused.returncode and 'busy in another' in refused.stderr
        assert sid in ctl('reopen', '1')
        assert 'idle' in ctl('ls') and len(fake.requests) == 2
        assert sid in ctl('send', '1', '--task', 'follow-up')
        assert 'done: second report' in wait()
        assert sid not in ctl('reset', '1', '--task', 'new task')
        assert 'done: new report' in wait()
        assert sid not in ctl('stop', 'all') and 'ctx' not in ctl('ls')
        assert (home / 'sessions' / sid / 'transcript.json').is_file()
        assert len(fake.requests) == 4
    finally:
        for path in (home / 'office/demo').glob('[0-9]*.json'):
            office_terminal.stop(json.loads(path.read_text()), home)
        fake.close()
