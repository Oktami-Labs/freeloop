"""`freeloop rpc` as the TUI runs it: a subprocess speaking JSON lines."""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_openrouter import Fake, text, tool_call  # noqa: E402


PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a0uUAAAAASUVORK5CYII='


class Core:
    def __init__(self, fake: Fake, tmp: Path, *, argv: list[str] | None = None, **settings: Any) -> None:
        self.home, self.work = tmp / "home", tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        (self.home / "config.json").write_text(json.dumps({"api_base": fake.url, "model": "test/model",
                                                           "retry_base_s": 0.01, "login_shell": False, **settings}))
        env = {**os.environ, "FREELOOP_HOME": str(self.home), "OPENROUTER_API_KEY": "sk-test"}
        self.p = subprocess.Popen(argv or [sys.executable, "-m", "freeloop", "rpc"], cwd=self.work, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.seen: list[dict[str, Any]] = []
        self.raw: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        self.n = 0

    def _read(self) -> None:
        assert self.p.stdout
        for line in self.p.stdout:
            self.raw.append(line)
            self.q.put(json.loads(line))

    def send(self, kind: str, **fields: Any) -> int:
        self.n += 1
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"type": kind, "id": self.n, **fields}) + "\n")
        self.p.stdin.flush()
        return self.n

    def wait(self, pred: Callable[[dict[str, Any]], bool], timeout: float = 15) -> dict[str, Any]:
        end = time.monotonic() + timeout
        for m in self.seen:
            if pred(m):
                self.seen.remove(m)
                return m
        while time.monotonic() < end:
            try:
                m = self.q.get(timeout=0.1)
            except queue.Empty:
                continue
            if pred(m):
                return m
            self.seen.append(m)
        raise AssertionError(f"timed out; saw {[x.get('event') or x.get('command') for x in self.seen]}")

    def call(self, kind: str, timeout: float = 15, **fields: Any) -> dict[str, Any]:
        n = self.send(kind, **fields)
        return self.wait(lambda m: m.get("type") == "response" and m.get("id") == n, timeout)

    def event(self, name: str, timeout: float = 15) -> dict[str, Any]:
        return self.wait(lambda m: m.get("type") == "event" and m.get("event") == name, timeout)["data"]

    def close(self) -> None:
        if self.p.poll() is None:
            self.p.kill()
            self.p.wait()


@pytest.fixture
def core(tmp_path):
    made: list[tuple[Fake, Core]] = []

    def make(script: list[Any], **settings: Any) -> tuple[Fake, Core]:
        f = Fake(script)
        c = Core(f, tmp_path, **settings)
        made.append((f, c))
        return f, c

    yield make
    for f, c in made:
        c.close()
        f.close()


def test_hello_prompt_history_and_quit(core):
    fake, c = core([tool_call("echo hi"), text("All done.")])
    hello = c.event("hello")
    assert hello["protocol"] == 1 and hello["state"]["model"] == "test/model" and hello["state"]["session"] is None
    res = c.call("prompt", text="say hi")
    assert res["ok"] and res["data"] == {"status": "done", "summary": "All done."}
    start = c.event("tool_start")
    assert start["command"] == "echo hi" and start["output"].endswith(".txt")
    assert c.event("tool_end")["exit_code"] == 0
    end = c.event("run_end")
    assert end["status"] == "done" and end["state"]["turn"] == 2 and end["state"]["session"]
    hist = c.call("history")["data"]
    assert [h["role"] for h in hist][:4] == ["user", "assistant", "tool", "user"]
    assert hist[1]["tool_calls"][0]["command"] == "echo hi" and "hi" in hist[2]["content"]
    sessions = c.call("sessions")["data"]
    assert len(sessions) == 1 and sessions[0]["task"] == "say hi"
    assert c.call("quit")["ok"]
    assert c.p.wait(timeout=10) == 0
    assert all(json.loads(line) for line in c.raw)                # stdout carries nothing but the protocol


def test_abort_stops_a_command_and_the_session_continues(core):
    fake, c = core([tool_call("sleep 30"), text("still here")])
    n = c.send("prompt", text="go")
    c.event("tool_start")
    t0 = time.monotonic()
    c.call("abort")
    res = c.wait(lambda m: m.get("type") == "response" and m.get("id") == n)
    assert res["data"]["status"] == "interrupted" and time.monotonic() - t0 < 5
    assert c.call("prompt", text="again")["data"]["summary"] == "still here"
    msgs = fake.requests[-1]["messages"]
    assert any(m["role"] == "tool" and "interrupted by the user" in m["content"] for m in msgs)


def test_steer_reaches_the_model_mid_run(core):
    fake, c = core([tool_call("sleep 1"), text("noted")])
    n = c.send("prompt", text="go")
    c.event("tool_start")
    assert not c.call("steer", text="busy", images=[{"path": str(c.work / "image.png")}])["ok"]
    assert c.call("steer", text="also check the README")["data"] == {"queued": True}
    c.wait(lambda m: m.get("type") == "response" and m.get("id") == n)
    assert {"role": "user", "content": "also check the README"} in fake.requests[1]["messages"]


def test_bang_command_and_errors(core):
    fake, c = core([])
    out = c.call("bash", command="echo from-me")
    assert out["ok"] and "from-me" in out["data"]["output"]
    hist = c.call("history")["data"]
    assert "I ran a command myself" in hist[-1]["text"]
    bad = c.call("set_model", ref="nope/nothing")
    assert not bad["ok"] and "no model" in bad["error"]
    assert not c.call("frobnicate")["ok"]
    assert not c.call("login_code", text="x")["ok"]


def test_new_and_resume(core):
    fake, c = core([text("one"), text("two")])
    c.call("prompt", text="first")
    first = c.call("state")["data"]["session"]
    assert c.call("new")["data"]["session"] is None
    c.call("prompt", text="second")
    res = c.call("resume", session=first)
    assert res["ok"] and res["data"]["state"]["session"] == first
    assert res["data"]["history"][0]["text"] == "first"


def test_messages_queued_for_an_aborted_run_come_back(core):
    fake, c = core([tool_call("sleep 30"), text("x")])
    n = c.send("prompt", text="go")
    c.event("tool_start")
    c.call("steer", text="never mind")
    c.call("abort")
    c.wait(lambda m: m.get("type") == "response" and m.get("id") == n)
    end = c.event("run_end")
    assert end["status"] == "interrupted" and end["unsent"] == ["never mind"]
    assert len(fake.requests) == 1


def test_the_core_stops_when_the_tui_goes_away(core):
    fake, c = core([tool_call("sleep 30"), text("x")])
    c.send("prompt", text="go")
    start = c.event("tool_start")
    t0 = time.monotonic()
    c.p.stdin.close()
    assert c.p.wait(timeout=10) == 0 and time.monotonic() - t0 < 5
    log = Path(start["output"]).parent.parent / "transcript.json"
    items = json.loads(log.read_text())["items"]
    assert any(i["role"] == "tool" and "interrupted" in i["content"] for i in items)   # paired, so it resumes cleanly


def test_skills_rpc_discovery_activation_history_and_steer(core):
    fake, c = core([text('ok'), tool_call('sleep .5'), text('ok')])
    p = c.work / '.freeloop/skills/manual/SKILL.md'
    p.parent.mkdir(parents=True)
    p.write_text('---\nname: manual\ndescription: hidden-description\ndisable-model-invocation: true\n---\nskill body')
    assert c.call('skills')['data']['skills'][0]['path'] == str(p)
    assert not fake.requests and c.call('state')['data']['session'] is None
    assert c.call('prompt', text='/manual a  b', images=[{'mime': 'image/png', 'data': PNG}])['ok']
    msgs = fake.requests[0]['messages']
    assert 'hidden-description' not in msgs[0]['content']
    caption = msgs[1]['content'][0]['text']
    clip = Path(caption.split('\n')[-1])
    assert caption == f'/manual a  b\n\nImage paths:\n{clip}' and clip.read_bytes() == base64.b64decode(PNG)
    assert clip.parent == c.home / 'sessions' / c.call('state')['data']['session']
    assert clip.stat().st_mode & 0o077 == 0
    assert msgs[1]['content'][1] == {'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{PNG}'}}
    assert 'skill body' in msgs[2]['content'] and str(p) in msgs[2]['content']
    hist = c.call('history')['data']
    assert hist[0]['text'] == caption and hist[0]['images'] == 1 and hist[1]['harness']
    p.write_text(p.read_text().replace('skill body', 'edited-body'))
    n = c.send('prompt', text='continue')
    c.event('tool_start')
    c.call('steer', text='/manual next')
    c.wait(lambda m: m.get('type') == 'response' and m.get('id') == n)
    assert 'edited-body' in fake.requests[2]['messages'][-1]['content']


def decision_call(extra=None, args=None):
    from fake_openrouter import chunk, usage_chunk
    args = args or {'question': 'Which color?', 'options': [{'label': 'Blue'}, {'label': 'Gray'}], 'recommended': 'Blue'}
    calls = [{'index': 0, 'id': 'q1', 'type': 'function', 'function': {'name': 'ask_user', 'arguments': json.dumps(args)}}]
    if extra:
        calls.append({'index': 1, 'id': 'other', 'type': 'function', 'function': extra})
    return [chunk({'role': 'assistant', 'tool_calls': calls}), chunk({}, 'tool_calls'), usage_chunk()]


@pytest.mark.parametrize('fields,expected', [({'option': 1}, 'Gray'), ({'text': 'Instead, orange'}, 'Instead, orange')])
def test_ask_waits_for_explicit_answer(core, fields, expected):
    fake, c = core([decision_call(), text('noted')])
    n = c.send('prompt', text='choose', decisions=True)
    q = c.event('question')
    assert q['recommended'] == 'Blue' and q['options'][1]['label'] == 'Gray'
    assert not c.call('answer', token='old', option=0)['ok']
    for invalid in ({}, {'option': -1}, {'option': True}, {'text': ' '}, {'option': 0, 'text': 'override'}):
        assert not c.call('answer', token=q['token'], **invalid)['ok']
    assert len(fake.requests) == 1
    assert c.call('answer', token=q['token'], **fields)['ok']
    assert c.event('answered')['answer'] == expected
    assert not c.call('answer', token=q['token'], option=0)['ok']
    assert c.wait(lambda m: m.get('id') == n and m['type'] == 'response')['data']['status'] == 'done'
    msgs = fake.requests[-1]['messages']
    assert json.loads(next(m['content'] for m in msgs if m['role'] == 'tool')) == {'answer': expected}
    assert 'ask_user' in [t['function']['name'] for t in fake.requests[0]['tools']]
    hist = c.call('history')['data']
    assert json.loads(next(m['content'] for m in hist if m['role'] == 'tool')) == {'answer': expected}


def test_question_interrupt(core):
    fake, c = core([decision_call(), text('continued')])
    n = c.send('prompt', text='choose', decisions=True)
    q = c.event('question')
    c.call('abort')
    assert c.wait(lambda m: m.get('id') == n and m['type'] == 'response')['data']['status'] == 'interrupted'
    assert not c.call('answer', token=q['token'], option=0)['ok']
    assert c.call('prompt', text='continue without the interactive tool')['data']['status'] == 'done'
    assert 'ask_user' not in [t['function']['name'] for t in fake.requests[-1]['tools']]
    assert any(m['role'] == 'tool' and 'interrupted' in m['content'] for m in fake.requests[-1]['messages'])


def test_question_batch_wont_run_other_calls(core):
    fake, c = core([decision_call({'name': 'bash', 'arguments': '{"command":"touch SHOULD_NOT_EXIST"}'}), text('ok')])
    assert c.call('prompt', text='choose', decisions=True)['data']['status'] == 'done'
    assert not (c.work / 'SHOULD_NOT_EXIST').exists()
    assert sum(m['role'] == 'tool' and 'nothing in this batch was run' in m['content'] for m in fake.requests[1]['messages']) == 2


def test_quit_does_not_wait_behind_a_question(core):
    fake, c = core([decision_call()])
    c.send('prompt', text='choose', decisions=True)
    c.event('question')
    assert c.call('quit')['ok'] and c.p.wait(timeout=5) == 0
    assert len(fake.requests) == 1


@pytest.mark.parametrize('args,fields,invalid,expected', [
    ({'mode': 'multi', 'question': 'Which targets?', 'options': [{'label': 'TUI'}, {'label': 'CLI'}]},
     {'options': [0, 1], 'text': 'SDK'}, [{'option': 0}, {'options': []}, {'options': [1, 1]},
                                           {'options': [True]}, {'options': [2]}, {'options': '0'}], ['TUI', 'CLI', 'SDK']),
    ({'mode': 'text', 'question': 'What is the release name?'}, {'text': 'Violet'},
     [{'options': [0]}, {'option': 0}, {'text': '  '}], 'Violet'),
])
def test_decision_forms_round_trip(core, args, fields, invalid, expected):
    fake, c = core([decision_call(args=args), text('noted')])
    n = c.send('prompt', text='choose', decisions='forms')
    q = c.event('question')
    assert q['mode'] == args['mode'] and q['options'] == args.get('options', [])
    for bad in invalid:
        assert not c.call('answer', token=q['token'], **bad)['ok']
    assert c.call('answer', token=q['token'], **fields)['ok']
    assert c.event('answered')['answer'] == expected
    assert c.wait(lambda m: m.get('id') == n and m['type'] == 'response')['data']['status'] == 'done'
    assert json.loads(next(m['content'] for m in fake.requests[-1]['messages'] if m['role'] == 'tool')) == {'answer': expected}
    sid = c.call('state')['data']['session']
    c.call('new')
    history = c.call('resume', session=sid)['data']['history']
    assert json.loads(next(m['content'] for m in history if m['role'] == 'tool')) == {'answer': expected}


def test_legacy_client_never_waits_for_unsupported_form(core):
    fake, c = core([decision_call(args={'mode': 'text', 'question': 'Name?'}), text('ok')])
    assert c.call('prompt', text='go', decisions=True)['data']['status'] == 'done'
    assert 'unsupported question mode' in next(m['content'] for m in fake.requests[-1]['messages'] if m['role'] == 'tool')


@pytest.mark.parametrize('explicit_quit', [False, True], ids=['EOF', 'quit'])
def test_shutdown_does_not_dispatch_queued_work(core, explicit_quit):
    fake, c = core([decision_call()])
    c.send('prompt', text='choose', decisions=True)
    c.event('question')   # keep the command parked until the shutdown request is read
    c.send('bash', command='touch ran-after-close')
    if explicit_quit:
        assert c.call('quit', timeout=4)['ok']
    else:
        c.p.stdin.close()
    assert c.p.wait(timeout=4) == 0
    assert not (c.work / 'ran-after-close').exists()
    assert len(fake.requests) == 1


def test_quit_interrupts_a_running_model_request(core):
    entered, release = threading.Event(), threading.Event()

    def stalled(_req):
        entered.set()
        release.wait(timeout=10)
        return text('late')

    fake, c = core([stalled])
    c.send('prompt', text='go')
    try:
        assert entered.wait(timeout=5)
        assert c.call('quit', timeout=3)['ok']
        assert c.p.wait(timeout=3) == 0
        meta, = (c.home / 'sessions').glob('*/meta.json')
        assert json.loads(meta.read_text())['status'] == 'interrupted'
    finally:
        release.set()


def test_failed_resume_keeps_session_and_does_not_switch_provider(core):
    from freeloop.session import Session

    fake, c = core([text('first'), text('continued')])
    assert c.call('prompt', text='original')['ok']
    first = c.call('state')['data']['session']
    # This chat used the subscription route. A different, metered model is available,
    # but it must not receive this transcript simply because the sign-in is missing.
    plan = Session.create(c.home, c.work, 'chatgpt:plan-model', None)
    res = c.call('resume', session=plan.id)
    assert not res['ok'] and 'not signed in' in res['error']
    assert plan.read_meta()['model'] == 'chatgpt:plan-model'
    assert c.call('state')['data']['session'] == first
    assert c.call('prompt', text='again')['ok']
    assert any(m.get('content') == 'original' for m in fake.requests[-1]['messages'])
    with plan.lock():  # the failed candidate's lock was released
        pass
    # Refreshing the already-open session must not conflict with its own lock.
    assert c.call('resume', session=first)['ok']


def test_explicit_resume_model_is_atomic_and_does_not_change_defaults(core):
    from freeloop.session import Session, SessionError

    _, c = core([text('first')])
    assert c.call('prompt', text='original')['ok']
    original = Session.open(c.home, c.call('state')['data']['session'])
    target = Session.create(c.home, c.work, 'chatgpt:other', None)
    with target.lock():
        refused = c.call('resume', session=target.id, model='test/model')
        assert not refused['ok'] and 'already running' in refused['error']
        assert c.call('state')['data']['session'] == original.id
        with pytest.raises(SessionError, match='already running'), original.lock():
            pass
        assert target.read_meta()['model'] == 'chatgpt:other'
    res = c.call('resume', session=target.id, model='test/model')
    assert res['ok'] and res['data']['state']['session'] == target.id
    assert target.read_meta()['model'] == 'test/model'
    assert not (c.home / 'state.json').exists()  # one-session override, not a preference
    with original.lock():
        pass


def test_office_worker_rejects_resume_model_override(tmp_path, monkeypatch):
    from io import StringIO
    from freeloop import config
    from freeloop.rpc import Server
    from freeloop.session import Session, SessionError

    cfg = dict(config.DEFAULTS)
    s = Session.create(tmp_path, tmp_path, 'chatgpt:worker-model', None)
    monkeypatch.setenv('FREELOOP_OFFICE_WORKER', s.id)
    server = Server(tmp_path, cfg, tmp_path, StringIO(), StringIO())
    # Refuse before contacting either provider.
    monkeypatch.setattr(server, 'backend', lambda *args: pytest.fail('must not fetch a backend'))
    with pytest.raises(SessionError, match='assigned model'):
        server.cmd_resume({'session': s.id, 'model': 'test/model'})
    assert s.read_meta()['model'] == 'chatgpt:worker-model'
    assert (s.dir / 'office-start-error').is_file()
    assert server.agent is None
    with s.lock():
        pass


def test_image_drop_switch_model_and_replay(core):
    fake, c = core([text('first'), text('second'), text('third')])
    fake.models.append({**fake.models[0], 'id': 'test/text', 'architecture': {'input_modalities': ['text']}})
    png = c.work / 'Screenshot at 4.34\u202fPM.png'
    png.write_bytes(base64.b64decode(PNG))
    assert c.call('prompt', text='describe  this!', images=[{'path': str(png)}])['ok']
    caption = f'describe  this!\n\nImage paths:\n{png}'
    assert c.event('prompt_images') == {'text': caption, 'images': 1}
    native = [{'type': 'text', 'text': caption}, {'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{PNG}'}}]
    assert fake.requests[0]['messages'][1]['content'] == native
    state = c.call('set_model', ref='test/text')['data']
    assert state['images'] is False
    assert c.call('prompt', text='second', images=[{'path': str(png)}, {'data': PNG}])['ok']
    out = c.event('prompt_images')
    copied = Path(out['text'].splitlines()[-1])
    assert out == {'text': f'second\n\nImage paths:\n{png}\n{copied}', 'images': 0}
    assert copied.read_bytes() == png.read_bytes() and 'paths' in c.event('warning')['text']
    assert PNG not in json.dumps(fake.requests[1]) and fake.requests[1]['messages'][1]['content'] == caption
    assert fake.requests[1]['messages'][-1]['content'] == out['text']
    assert c.call('set_model', ref='test/model')['data']['images'] is True
    assert c.call('prompt', text='now?')['ok'] and fake.requests[2]['messages'][1]['content'] == native


def test_api_rejects_image_and_retries_with_path(core):
    fake, c = core([('status', 400, '{"error":{"message":"image input unsupported"}}', {}), text('ok')])
    assert c.call('prompt', images=[{'data': PNG}])['data']['summary'] == 'ok'
    path = c.event('prompt_images')['text'].splitlines()[-1]
    retried = json.dumps(fake.requests[1]['messages'][1])
    assert path in retried and PNG not in retried and 'retrying with text' in c.event('warning')['text']


def test_tui_drop_composer_to_native_request(tmp_path):
    """One focused real composer → JSONL core → offline provider test, including an in-flight turn."""
    import select
    from freeloop.cli import tui_entry

    entry = tui_entry()
    if not entry or os.name != 'posix':
        pytest.skip('requires a built TUI and POSIX pipes')
    release = threading.Event()
    def first_reply(_):
        release.wait(15)
        return text('First complete')

    fake = Fake([first_reply, text('Second complete')])
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'config.json').write_text(json.dumps({'model': 'test/model', 'api_base': fake.url, 'request_max_retries': 0}))
    env = {**os.environ, 'FREELOOP_HOME': str(home), 'OPENROUTER_API_KEY': 'offline', 'COLUMNS': '150', 'LINES': '35',
           'FREELOOP_CORE': json.dumps([sys.executable, '-m', 'freeloop', 'rpc']), 'FREELOOP_NO_BROWSER': '1'}
    # Pin the child to this checkout even if the tests were launched from a relative PYTHONPATH.
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1] / 'src')
    p = subprocess.Popen(['node', str(entry)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         cwd=tmp_path, env=env)
    screen = bytearray()

    def until(token):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if token.encode() in screen:
                screen.clear()
                return
            if select.select([p.stdout], [], [], .1)[0]:
                chunk = os.read(p.stdout.fileno(), 16384)
                if not chunk:
                    break
                screen.extend(chunk)
        raise AssertionError(f'no {token!r}: {screen[-2000:]!r}')

    def keys(s):
        p.stdin.write(s.encode()); p.stdin.flush()

    pic, other = tmp_path / 'drop image.png', tmp_path / 'other.png'
    pic.write_bytes(base64.b64decode(PNG)); other.write_bytes(pic.read_bytes())
    try:
        until('test/model')
        keys(f"keep  my text\x1b[200~'{pic}' {other.as_uri()}\x1b[201~\x18\r")
        # Ctrl+X removed only the second attachment; the text and the first path were preserved.
        until('1 image')
        keys(f'{other.as_uri()}\rnext\r')  # unbracketed drop: Enter stages it, never sends silently
        until('wait for this run')
        release.set()
        until('image draft ready')  # run_end, not merely streamed answer text
        keys('\r')  # the refused busy submission is still a draft, not a steer
        until('Second complete')
        first = fake.requests[0]['messages'][1]['content']
        second = fake.requests[1]['messages'][-1]['content']
        assert len(fake.requests) == 2 and len(first) == len(second) == 2
        assert first[0]['text'] == f'keep  my text\n\nImage paths:\n{pic}'
        assert second[0]['text'] == f'next\n\nImage paths:\n{other}'
        assert first[1] == second[1] == {'type': 'image_url', 'image_url': {'url': f'data:image/png;base64,{PNG}'}}
    finally:
        release.set(); p.terminate(); p.wait(timeout=8); fake.close()


def test_opt_in_hosted_search_on_openrouter(core):
    from fake_openrouter import chunk, usage_chunk
    cite = {'type': 'url_citation', 'url_citation': {'url': 'https://example.org', 'content': 'private excerpt'}}
    bad = {'type': 'url_citation', 'url_citation': {'url': 'file:///local'}}
    fake, c = core([text('plain'), [chunk({'content': 'Latest'}), chunk({'annotations': [cite, cite, bad]}),
                                     chunk({}, 'stop'), usage_chunk()]])
    assert not c.call('set_web_search', enabled='false')['ok']
    assert c.call('prompt', text='Start')['ok'] and not c.event('run_end')['state']['web_search']
    assert c.call('set_web_search', enabled=True)['data']['web_search']
    assert c.call('prompt', text='Look it up')['data']['summary'] == 'Latest\n\nSources:\n- <https://example.org>'
    assert all(t['type'] != 'openrouter:web_search' for t in fake.requests[0]['tools'])
    assert fake.requests[1]['tools'][-1] == {'type': 'openrouter:web_search'}
    assert fake.requests[1]['max_tool_calls'] == 3
    assert 'private excerpt' not in str(c.call('history'))
