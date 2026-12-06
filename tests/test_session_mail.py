"""Session mail crosses process, provider-turn and resume boundaries without a second transcript writer."""
import io
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fake_openrouter import text, tool_call
from freeloop import cli, mailbox
from freeloop.session import Session, SessionError
from test_rpc import core, decision_call  # noqa: F401 -- RPC subprocess fixture


def test_send_and_reply_between_sessions(core):
    fake, c = core([])
    peer = Session.create(c.home, c.work, 'test/model', None)
    assert not c.call('send', session=peer.id, text='no sender')['ok']
    origin = c.call('bash', command='true')['data']['state']['session']
    peers = c.call('sessions', peers=True)['data']
    assert [s['id'] for s in peers] == [peer.id]
    body = 'Which branch?\nPlease send the exact name.'
    fake.script.extend([tool_call(f'"$FREELOOP_PYTHON" -m freeloop send {origin} topic/mail'),
                        text('Sent.'), text('Noted.')])
    assert c.call('send', session=peer.id, text=body)['data'] == {'session': peer.id}
    assert not fake.requests and not json.loads(peer.transcript.read_text())['items']
    assert c.call('resume', session=peer.id)['ok']  # unopened until now
    assert c.event('session_message') == {'sender': origin, 'text': body}
    assert c.event('run_end')['summary'] == 'Sent.'
    assert fake.requests[0]['messages'][1] == {'role': 'user', 'content': f'[Session mail · {origin}]\n{body}'}
    assert c.call('history')['data'][0]['mail'] is True
    assert c.call('resume', session=origin)['ok']
    assert c.event('session_message') == {'sender': peer.id, 'text': 'topic/mail'}
    assert c.event('run_end')['summary'] == 'Noted.'
    assert len(fake.requests) == 3  # no implicit forwarding of either final reply


def test_send_while_waiting_does_not_answer_decision(core):
    fake, c = core([decision_call(), text('Done.')])
    b = Session.create(c.home, c.work, 'test/model', None)
    c.send('prompt', text='Pick a color', decisions=True)
    q = c.event('question')
    a = Session.open(c.home, c.event('run_start')['state']['session'])
    assert c.call('send', session=b.id, text='Checking.')['ok']  # returns while main thread is parked
    mailbox.send(c.home, a.id, 'Choose blue', sender=b.dir)
    assert c.call('sessions', peers=True)['ok'] and len(fake.requests) == 1
    assert c.call('answer', token=q['token'], option=1)['ok']
    assert c.event('run_end')['summary'] == 'Done.'
    assert fake.requests[1]['messages'][-1]['content'] == f'[Session mail · {b.id}]\nChoose blue'
    assert any(m['role'] == 'tool' and 'Gray' in m['content'] for m in fake.requests[1]['messages'])


def test_offline_cli_and_headless_resume(core, monkeypatch, capsys):
    fake, c = core([text('first'), text('Got it.')])
    assert c.call('prompt', text='Initial task')['ok']
    sid = c.event('run_end')['state']['session']
    assert c.call('quit')['ok'] and c.p.wait(timeout=5) == 0
    s = Session.open(c.home, sid)
    monkeypatch.setenv('FREELOOP_HOME', str(c.home))
    monkeypatch.delenv('FREELOOP_SESSION', raising=False)
    monkeypatch.delenv('OPENROUTER_API_KEY', raising=False)
    monkeypatch.setattr('sys.stdin', io.StringIO('line 1\nline 2'))
    assert cli.main(['send', sid[-4:], '-']) == 0 and sid in capsys.readouterr().out
    box = s.dir / mailbox.DIRECT_INBOX
    (box / 'bad.json').write_bytes(b'\xff')
    monkeypatch.setenv('OPENROUTER_API_KEY', 'sk-test')
    assert cli.main(['-r', sid]) == 0 and (box / 'bad.invalid').exists()
    assert fake.requests[-1]['messages'][-1]['content'] == '[Session mail · terminal]\nline 1\nline 2'
    assert cli.main(['-r', sid]) == 2 and len(fake.requests) == 2


def test_concurrent_posts_and_duplicate_receipt(core):
    fake, c = core([text('Processed.'), text('Follow-up.')])
    s = Session.create(c.home, c.work, 'test/model', None)
    messages = [str(n) for n in range(12)]
    with ThreadPoolExecutor(4) as threads:
        list(threads.map(lambda m: mailbox.send(c.home, s.id, m, sender=None), messages))
    box = s.dir / mailbox.DIRECT_INBOX
    paths = sorted(box.glob('*.json'))
    assert len(paths) == len(messages)
    replay = paths[3].read_bytes()
    assert c.call('resume', session=s.id)['ok'] and c.event('run_end')['summary'] == 'Processed.'
    assert not list(box.glob('*.json'))
    assert sorted(m['content'].split('\n')[-1] for m in fake.requests[0]['messages'][1:]) == sorted(messages)
    assert c.call('new')['ok']
    paths[3].write_bytes(replay)  # as if killed just after committing the receipt
    mailbox.send(c.home, s.id, 'follow-up', sender=None)
    assert c.call('resume', session=s.id)['ok'] and c.event('run_end')['summary'] == 'Follow-up.'
    assert sum('mail_id' in m for m in json.loads(s.transcript.read_text())['items']) == len(messages) + 1


def test_bad_recipients_and_bodies_never_enqueue(tmp_path):
    sessions = tmp_path / 'sessions'
    for name in ('test-aa', 'test-ab'):
        (sessions / name).mkdir(parents=True)
        (sessions / name / 'meta.json').write_text('{}')
    a, b = sessions / 'test-aa', sessions / 'test-ab'
    for ident, body, origin in [('test-', 'ambiguous', a), ('nope', 'missing', a), ('latest', 'implicit', a),
                                (a.name, 'self', a), (b.name, ' ', a), (b.name, 'x' * 16_001, a),
                                (b.name, 'wrong home', tmp_path), ('../elsewhere', 'escape', a)]:
        with pytest.raises((ValueError, SessionError)):
            mailbox.send(tmp_path, ident, body, sender=origin)
    (b / 'office-worker.json').write_text('{}')
    with pytest.raises(ValueError, match='Office'):
        mailbox.send(tmp_path, b.name, 'bypass slot routing', sender=a)
    assert not list(sessions.glob(f'*/{mailbox.DIRECT_INBOX}'))


def test_invalid_mail_does_not_wake_model(core):
    import time
    fake, c = core([])
    sid = c.call('bash', command='true')['data']['state']['session']
    box = c.home / 'sessions' / sid / mailbox.DIRECT_INBOX
    box.mkdir()
    (box / 'bad.json').write_text(r'{"sender": "terminal", "text": "\ud800"}')
    deadline = time.monotonic() + 5
    while not (box / 'bad.invalid').exists() and time.monotonic() < deadline:
        time.sleep(.05)
    assert (box / 'bad.invalid').exists() and not fake.requests


def test_stopped_run_does_not_immediately_restart_on_mail(core):
    import time
    fake, c = core([tool_call('sleep 30'), text('Got it.')])
    c.send('prompt', text='Working')
    sid = c.event('run_start')['state']['session']
    c.event('tool_start')
    mailbox.send(c.home, sid, 'pending', sender=None)
    assert c.call('abort')['ok'] and c.event('run_end')['status'] == 'interrupted'
    time.sleep(.7)
    assert len(fake.requests) == 1 and mailbox.Mailbox(Session.open(c.home, sid)).pending()
    assert c.call('prompt', text='Continue')['data']['status'] == 'done'
    assert c.event('session_message')['text'] == 'pending'
