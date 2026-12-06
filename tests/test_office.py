"""Office mail crosses real session boundaries. No live model, real home or GUI is needed."""
import json
import os
import shlex
import sys
import time
from pathlib import Path

from freeloop import mailbox
from freeloop.cli import tui_entry
import pytest
from fake_openrouter import text
from test_rpc import core, decision_call  # noqa: F401 -- the subprocess RPC fixture

HELPER = Path(__file__).resolve().parents[1] / 'skills/office/bin/office'
INIT = shlex.join([sys.executable, str(HELPER), 'init', 'demo', '--min', '1', '--max', '2'])


def test_idle_delivery_offers_a_decision_and_waits_for_real_answer(core):
    fake, c = core([decision_call(), text('Relayed.'), text('Noted.')])
    assert c.call('bash', command=INIT, decisions='forms')['data']['exit_code'] == 0
    box = c.home / 'office/demo/inbox'
    mailbox.post(box, 'demo-w1', 'Need a color. Recommend Blue.')
    assert c.event('office_message')['sender'] == 'demo-w1'
    q = c.event('question')
    assert '[Office · demo-w1]' in fake.requests[0]['messages'][-1]['content']
    mailbox.post(box, 'demo-w2', 'Independent task is done.')
    time.sleep(.4)
    assert len(fake.requests) == 1   # worker mail is not an implicit answer
    assert c.call('answer', token=q['token'], option=1)['ok']
    assert c.event('office_message')['sender'] == 'demo-w2'
    assert c.event('run_end')['summary'] == 'Relayed.'
    assert len(fake.requests) == 2
    messages = fake.requests[-1]['messages']
    assert any(m['role'] == 'tool' and 'Gray' in m['content'] for m in messages)
    assert not list(box.glob('*.json'))


def test_replacement_coordinator_inherits_unread_not_old_conversation(core):
    fake, c = core([text('Received.')])
    first = c.call('bash', command=INIT, decisions='forms')['data']['state']['session']
    assert c.call('new')['ok']
    box = c.home / 'office/demo/inbox'
    mailbox.post(box, 'demo-w1', 'handoff written')
    time.sleep(.4)
    assert not fake.requests   # no agent on a fresh page; never leak into another conversation
    second = c.call('bash', command=INIT, decisions='forms')['data']['state']['session']
    assert first != second and c.event('run_end')['state']['session'] == second
    assert 'handoff written' in fake.requests[0]['messages'][-1]['content']
    assert 'handoff written' not in (c.home / 'sessions' / first / 'transcript.json').read_text()
    assert not list(box.glob('*.json'))


def test_attached_pane_input_and_detach(tmp_path):
    fcntl = pytest.importorskip('fcntl')
    import pty
    import select
    import shutil
    import struct
    import subprocess
    import termios

    from fake_openrouter import Fake
    from freeloop import office_terminal

    if not tui_entry() or not (shutil.which('screen') or shutil.which('tmux')):
        pytest.skip('needs a built TUI and GNU screen or tmux')
    fake = Fake([text('first report'), text('pane report'), text('still running')])
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'config.json').write_text(json.dumps({'model': 'test/model', 'api_base': fake.url, 'request_max_retries': 0}))
    env = {**os.environ, 'TERM': 'xterm-256color', 'FREELOOP_HOME': str(home), 'OPENROUTER_API_KEY': 'test'}
    for key in ('FREELOOP_SESSION', 'TMUX', 'STY', 'FREELOOP_OFFICE_WORKER'):
        env.pop(key, None)
    def ctl(cmd, *args):
        return subprocess.check_output([sys.executable, str(HELPER), cmd, 'demo', *args], env=env, cwd=tmp_path, text=True, timeout=40)

    pane = None
    rec = None
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 110, 0, 0))
    screen = bytearray()

    def until(check):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if check():
                return
            if select.select([master], [], [], .08)[0]:
                screen.extend(os.read(master, 16384))
        raise AssertionError(f'panel interaction timed out: {bytes(screen[-1000:])!r}')

    try:
        ctl('init', '--min', '1', '--max', '1')
        ctl('start', '1', '--task', 'first brief')
        rec = json.loads((home / 'office/demo/1.json').read_text())
        # A separate controlling terminal just like a Warp/tmux pane. No live desktop involved.
        pane = subprocess.Popen([sys.executable, '-c', 'import os,sys,termios,fcntl; os.setsid(); '
                                 'fcntl.ioctl(0,termios.TIOCSCTTY,0); os.execv(sys.executable,sys.argv)',
                                 str(HELPER), 'watch', 'demo', '1'], stdin=slave, stdout=slave, stderr=slave, env=env,
                                cwd=tmp_path)
        until(lambda: b'first report' in screen)
        os.write(master, b'direct from pane\r')
        until(lambda: b'pane report' in screen)
        assert any(m['content'] == 'direct from pane' for m in fake.requests[1]['messages'])
        os.write(master, b'\x04'); time.sleep(.15); os.write(master, b'\x04')
        until(lambda: b'Enter to reattach' in screen)
        ctl('send', '1', '--task', 'after detach')
        os.write(master, b'\n')
        until(lambda: b'still running' in screen)
        assert len(fake.requests) == 3
        assert (home / 'sessions' / rec['session'] / 'result.md').is_file()
        ctl('stop', 'all')
        # Match the watcher's actual free-slot label, not "freeloop" in the outgoing TUI.
        until(lambda: 'demo-w1  ·  free'.encode() in screen[screen.rfind(b'still running'):])
    finally:
        if rec:
            office_terminal.stop(rec, home)
        os.close(slave); os.close(master)
        if pane and pane.poll() is None:
            pane.kill(); pane.wait(timeout=5)
        fake.close()


def test_warp_grid_writes_interactive_slot_commands(tmp_path, monkeypatch):
    import runpy
    from types import SimpleNamespace
    from unittest.mock import patch

    monkeypatch.setenv('FREELOOP_HOME', str(tmp_path / 'fl home'))
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('TERM_PROGRAM', 'WarpTerminal')
    monkeypatch.delenv('TMUX', raising=False)
    code = runpy.run_path(str(HELPER))
    a = SimpleNamespace(office='demo', state=tmp_path / 'office', slots=None)
    a.state.mkdir()
    (a.state / 'office.json').write_text(json.dumps({'min': 2, 'max': 4, 'cwd': str(tmp_path / 'project dir')}))
    with patch('subprocess.run') as run:
        code['cmd_panes'](a)
        run.assert_called_once_with(['open', 'warp://tab_config/freeloop-office-demo'], check=True)
    grid = (tmp_path / '.warp/tab_configs/freeloop-office-demo.toml').read_text()
    assert 'children = ["row1", "row2"]' in grid
    commands = [json.loads(line.split(' = ', 1)[1])[0] for line in grid.splitlines() if line.startswith('commands = ')]
    assert len(commands) == 4
    for slot, cmd in enumerate(commands, 1):
        assert shlex.split(cmd) == ['env', f'FREELOOP_HOME={tmp_path / "fl home"}', sys.executable,
                                    str(HELPER), 'watch', 'demo', str(slot)]
