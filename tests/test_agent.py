from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_openrouter import Fake, chunk, text, tool_call, usage_chunk  # noqa: E402

from freeloop import agent as agent_mod  # noqa: E402
from freeloop import backends  # noqa: E402
from freeloop import config  # noqa: E402
from freeloop import transcript as tx  # noqa: E402
from freeloop.agent import Agent  # noqa: E402
from freeloop.openrouter import Client  # noqa: E402
from freeloop.session import Session  # noqa: E402

agent_mod.EMPTY_RETRY_S = 0.0
EDIT = ("python3 -c \"import json,os;p=os.environ['FREELOOP_TRANSCRIPT'];d=json.load(open(p));"
        "d['items'][0]['content']='SHORT';json.dump(d,open(p,'w'))\"")


class Run:
    def __init__(self, tmp: Path, script: list[Any], **over: Any) -> None:
        self.fake = Fake(script)
        self.home, self.work = tmp / "home", tmp / "work"
        self.work.mkdir(exist_ok=True)
        cfg = {**config.DEFAULTS, "model": "test/model", "api_base": self.fake.url, "retry_base_s": 0.01,
               "stream_idle_timeout_s": 1, "login_shell": False, **over}
        self.cfg = config.check(cfg)
        self.session = Session.create(self.home, self.work, cfg["model"], cfg["reasoning_effort"])
        self.events: list[tuple[str, dict[str, Any]]] = []

    def agent(self) -> Agent:
        meta = self.session.read_meta()
        catalog = Client(self.fake.url, None).models(self.home / "models.json")
        backend = backends.make(self.cfg, self.home, self.cfg["model"], catalog, meta["uuid"],
                                env={"OPENROUTER_API_KEY": "sk-test"}, check_model=False)
        return Agent(self.cfg, self.session, backend, self.home, lambda k, **d: self.events.append((k, d)))

    def items(self) -> list[dict[str, Any]]:
        return json.loads(self.session.transcript.read_text())["items"]

    def msgs(self, n: int) -> list[dict[str, Any]]:
        return self.fake.requests[n]["messages"]


@pytest.fixture
def mk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    runs: list[Run] = []

    def make(script: list[Any], **over: Any) -> Run:
        r = Run(tmp_path, script, **over)
        runs.append(r)
        return r

    yield make
    for r in runs:
        r.fake.close()


def tool_contents(msgs: list[dict[str, Any]]) -> list[str]:
    return [m["content"] for m in msgs if m.get("role") == "tool"]


# ---- the loop --------------------------------------------------------------------------------------------------- #
def test_tool_call_then_final_reply(mk):
    r = mk([tool_call("echo hello; echo ${OPENROUTER_API_KEY:-no-key}"), text("All done.")])
    status, summary = r.agent().run("say hello")
    assert (status, summary) == ("done", "All done.")
    req = r.fake.requests[0]
    assert req["model"] == "test/model" and req["stream"] is True
    assert req["reasoning"] == {"effort": "high"} and req["max_tokens"] == 32000
    assert req["tools"][0]["function"]["name"] == "bash"
    assert str(r.session.transcript) in req["messages"][0]["content"]
    assert req["messages"][1] == {"role": "user", "content": "say hello"}
    out = tool_contents(r.msgs(1))[0]
    assert "hello" in out and "no-key" in out and "[exit 0," in out      # the API key is not passed to commands
    assert r.msgs(1)[-1]["content"].startswith("[harness] turn 1 | context 120 / 200,000 tokens")
    items = r.items()
    assert items[-2] == {"role": "assistant", "content": "All done.", "model": "test/model"}
    assert "model" not in r.msgs(1)[2]                              # transcript-only fields are not sent
    assert items[-1]["content"].startswith("[harness] turn 2")
    meta = r.session.read_meta()
    assert meta["status"] == "done" and meta["model_calls"] == 2 and meta["cost_usd"] == pytest.approx(0.002)
    assert (r.session.out / "t0001_c0.txt").exists()
    assert {k.lower(): v for k, v in r.fake.headers[0].items()}["x-session-id"] == meta["uuid"]
    kinds = [json.loads(line)["kind"] for line in r.session.events.read_text().splitlines()]
    assert kinds == ["user", "model_call", "tool_call", "tool_result", "model_call", "finish"]


def test_transient_failures_are_retried(mk):
    partial = [chunk({"role": "assistant", "content": "par"})]
    r = mk([("status", 429, '{"error": {"message": "rate limited"}}', {"Retry-After": "0"}),
            ("status", 502, '{"error": {"message": "bad gateway"}}', {}),
            ("cut", partial),
            ("stall", 3, partial),
            [chunk({"content": "x"}), {"error": {"code": 502, "message": "Provider disconnected"},
                                        "choices": [{"delta": {}, "finish_reason": "error"}]}],
            text("recovered")])
    assert r.agent().run("go") == ("done", "recovered")
    assert len(r.fake.requests) == 6
    retries = [d for k, d in r.events if k == "retry"]
    assert [d["attempt"] for d in retries] == [1, 2, 3, 4, 5]
    assert "no data from the service" in retries[3]["error"]
    assert ("reset", {}) in r.events


@pytest.mark.parametrize("code,expect", [(401, "Check OPENROUTER_API_KEY"), (402, "not enough credits"),
                                         (400, "the model call failed")])
def test_request_errors_are_not_retried(mk, code, expect):
    r = mk([("status", code, '{"error": {"message": "nope", "metadata": {"raw": "upstream says no"}}}', {})])
    status, summary = r.agent().run("go")
    assert status == "error" and expect in summary
    assert len(r.fake.requests) == 1
    if code == 400:
        assert "upstream says no" in summary


def test_retry_gives_up_after_max_retries(mk):
    r = mk([("status", 503, "{}", {})] * 4, request_max_retries=2)
    status, summary = r.agent().run("go")
    assert status == "error" and "after 3 attempts" in summary
    assert len(r.fake.requests) == 3


OVER = ("status", 400, '{"error": {"message": "prompt is too long: 300000 tokens > 200000 maximum"}}', {})


def test_overflow_retries_with_less_output_then_stops(mk):
    r = mk([OVER, text("fits")])
    assert r.agent().run("go") == ("done", "fits")
    assert r.fake.requests[1]["max_tokens"] == agent_mod.OVERFLOW_OUTPUT_CAP
    r2 = mk([OVER, OVER])
    status, summary = r2.agent().run("go")
    assert status == "context_full" and "Shorten" in summary


def test_cut_off_tool_arguments_are_not_stored(mk):
    call = [chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                        "function": {"name": "bash", "arguments": '{"command": "ec'}}]}),
            chunk({}, "length"), usage_chunk()]
    r = mk([call, text("ok")])
    r.agent().run("go")
    assert r.msgs(1)[2]["tool_calls"][0]["function"]["arguments"] == "{}"
    assert '{"command": "ec' in tool_contents(r.msgs(1))[0]


def test_interrupt_keeps_an_edit_made_earlier_in_the_turn(mk):
    two = [chunk({"role": "assistant", "tool_calls": [
        {"index": 0, "id": "a", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": EDIT})}},
        {"index": 1, "id": "b", "type": "function", "function": {"name": "bash", "arguments": '{"command":"sleep 30"}'}}]}),
        chunk({}, "tool_calls"), usage_chunk()]
    r = mk([two])
    a = r.agent()
    threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
    with pytest.raises(KeyboardInterrupt):
        a.run("original")
    items = r.items()
    assert items[0]["content"] == "SHORT" and tx.validate(items) is None
    assert len(list(r.session.edits.glob("*.json"))) == 1


# ---- the editable context --------------------------------------------------------------------------------------- #
def test_model_edits_its_transcript_mid_turn(mk):
    r = mk([tool_call(EDIT), text("ok")])
    assert r.agent().run("a very long original task") == ("done", "ok")
    msgs = r.msgs(1)
    assert msgs[1] == {"role": "user", "content": "SHORT"}
    assert msgs[2]["tool_calls"][0]["id"] == "call_1"              # this turn's items were kept after the edit
    assert msgs[3]["role"] == "tool"
    assert "loaded your edited transcript.json (1 -> 1 items; this turn's 2 new items" in msgs[4]["content"]
    archived = list(r.session.edits.glob("*.json"))
    assert len(archived) == 1
    assert json.loads(archived[0].read_text())["items"][0]["content"] == "a very long original task"
    meta = r.session.read_meta()
    assert meta["transcript_edits"] == 1 and meta["edit_pending"] is False
    assert not r.session.before_edit.exists()


def test_invalid_json_edit_is_refused(mk):
    r = mk([tool_call('echo "{broken" > "$FREELOOP_TRANSCRIPT"'), text("ok")])
    assert r.agent().run("task") == ("done", "ok")
    msgs = r.msgs(1)
    assert msgs[1]["content"] == "task"
    assert "is not valid" in msgs[-1]["content"]
    assert r.items()[0]["content"] == "task"                       # written back


def test_edit_that_breaks_tool_pairing_is_refused(mk):
    bad = ("python3 -c \"import json,os;p=os.environ['FREELOOP_TRANSCRIPT'];d=json.load(open(p));"
           "d['items'].append({'role':'assistant','content':'','tool_calls':[{'id':'x','type':'function',"
           "'function':{'name':'bash','arguments':'{}'}}]});json.dump(d,open(p,'w'))\"")
    r = mk([tool_call(bad), text("ok")])
    assert r.agent().run("task") == ("done", "ok")
    assert "cannot be sent" in r.msgs(1)[-1]["content"]
    assert [c["id"] for m in r.msgs(1) for c in m.get("tool_calls") or []] == ["call_1"]


def test_rejected_edit_is_reverted(mk):
    r = mk([tool_call(EDIT), ("status", 400, '{"error": {"message": "messages: invalid"}}', {}), text("ok")])
    assert r.agent().run("original") == ("done", "ok")
    assert r.msgs(1)[1]["content"] == "SHORT"
    restored = r.msgs(2)
    assert restored[1]["content"] == "original"
    assert any("the transcript before the edit was restored" in str(m["content"]) for m in restored)
    assert restored[2]["role"] == "assistant" and restored[3]["role"] == "tool"   # the turn itself was not lost


def test_edit_between_runs_is_adopted(mk):
    r = mk([text("first"), text("second")])
    a = r.agent()
    a.run("one")
    data = json.loads(r.session.transcript.read_text())
    data["items"] = data["items"][1:]                               # the person drops the first message
    r.session.transcript.write_text(json.dumps(data))
    a.run("two")
    msgs = r.msgs(1)
    assert msgs[1] == {"role": "assistant", "content": "first"}
    assert any("loaded your edited transcript" in str(m["content"]) for m in msgs)


# ---- the tool --------------------------------------------------------------------------------------------------- #
def test_timeout_kills_the_whole_process_group(mk):
    r = mk([tool_call("sleep 300 & echo $! > child.pid; wait", timeout_s=1), text("ok")])
    t0 = time.monotonic()
    r.agent().run("go")
    assert time.monotonic() - t0 < 10
    assert "[killed after 1s timeout]" in tool_contents(r.msgs(1))[0]
    pid = int((r.work / "child.pid").read_text())
    time.sleep(0.3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_detached_job_does_not_block(mk):
    r = mk([tool_call("nohup sleep 30 > job.log 2>&1 & echo $! > job.pid; echo started"), text("ok")])
    t0 = time.monotonic()
    try:
        r.agent().run("go")
        assert time.monotonic() - t0 < 5
        assert "started" in tool_contents(r.msgs(1))[0]
    finally:
        try:
            os.kill(int((r.work / "job.pid").read_text()), signal.SIGKILL)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            pass


def test_long_output_is_cut_in_the_middle(mk):
    r = mk([tool_call("python3 -c \"print('A'*50000 + 'END')\""), text("ok")], tool_output_max_chars=2000)
    r.agent().run("go")
    out = tool_contents(r.msgs(1))[0]
    assert len(out) < 2300 and "chars truncated; full output:" in out and "END" in out


@pytest.mark.parametrize("arguments,expect", [
    ("{not json", "not valid JSON"),
    ('{"cmd": "ls"}', "non-empty string"),
    ('{"command": "ls", "timeout_s": 0}', "between 1 and 86400"),
])
def test_bad_tool_arguments_run_nothing(mk, arguments, expect):
    call = [chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                        "function": {"name": "bash", "arguments": arguments}}]}),
            chunk({}, "tool_calls"), usage_chunk()]
    r = mk([call, text("ok")])
    r.agent().run("go")
    assert expect in tool_contents(r.msgs(1))[0]
    assert r.session.read_meta()["tool_calls"] == 0


def test_unknown_tool(mk):
    call = [chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                                        "function": {"name": "python", "arguments": "{}"}}]}),
            chunk({}, "tool_calls"), usage_chunk()]
    r = mk([call, text("ok")])
    r.agent().run("go")
    assert "unknown tool 'python'" in tool_contents(r.msgs(1))[0]


def test_parallel_calls_and_repeated_ids(mk):
    two = [chunk({"role": "assistant", "tool_calls": [
        {"index": 0, "id": "call_0", "type": "function", "function": {"name": "bash", "arguments": '{"command":"echo a"}'}},
        {"index": 1, "id": "call_1", "type": "function", "function": {"name": "bash", "arguments": '{"command":"echo b"}'}}]}),
        chunk({}, "tool_calls"), usage_chunk()]
    r = mk([two, two, text("ok")])
    r.agent().run("go")
    msgs = r.msgs(2)
    assert tx.validate(msgs[1:]) is None
    ids = [c["id"] for m in msgs if m.get("tool_calls") for c in m["tool_calls"]]
    assert ids == ["call_0", "call_1", "call_0_t2", "call_1_t2"]


# ---- stopping --------------------------------------------------------------------------------------------------- #
def test_max_turns(mk):
    r = mk([tool_call("true", call_id=f"c{i}") for i in range(5)], max_turns=2)
    assert r.agent().run("go")[0] == "stopped_max_turns"
    assert len(r.fake.requests) == 2


def test_max_cost(mk):
    expensive = lambda i: tool_call("true", call_id=f"c{i}")[:-1] + [usage_chunk(cost=1.0)]  # noqa: E731
    r = mk([expensive(i) for i in range(5)], max_cost_usd=1.5)
    status, summary = r.agent().run("go")
    assert status == "stopped_max_cost" and len(r.fake.requests) == 2 and "$2.00" in summary


def test_empty_replies_are_retried_then_fail(mk):
    empty = [chunk({"role": "assistant", "content": ""}), chunk({}, "stop"), usage_chunk()]
    r = mk([empty, text("ok")])
    assert r.agent().run("go") == ("done", "ok")
    r2 = mk([empty, empty, empty])
    assert r2.agent().run("go")[0] == "error"


def test_cut_off_reply_continues(mk):
    r = mk([[chunk({"role": "assistant", "content": "half an ans"}), chunk({}, "length"), usage_chunk()], text("done")])
    assert r.agent().run("go") == ("done", "done")
    assert "cut off at the output token limit" in r.msgs(1)[-1]["content"]


def test_content_filter_stops(mk):
    r = mk([[chunk({"role": "assistant", "content": ""}), chunk({}, "content_filter"), usage_chunk()]])
    assert r.agent().run("go")[0] == "refused"


def test_interrupt_during_command_leaves_a_valid_transcript(mk):
    r = mk([tool_call("sleep 30")])
    a = r.agent()
    threading.Timer(0.7, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
    with pytest.raises(KeyboardInterrupt):
        a.run("go")
    items = r.items()
    assert tx.validate(items) is None
    assert "interrupted by the user" in items[2]["content"]
    assert r.session.read_meta()["status"] == "interrupted"


def test_resume_after_crash_pairs_open_calls(mk):
    r = mk([text("resumed")])
    items = [{"role": "user", "content": "go"},
             {"role": "assistant", "content": "", "tool_calls": [
                 {"id": "c9", "type": "function", "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]}]
    r.session.transcript.write_text(json.dumps({"items": items}))
    assert r.agent().run(None) == ("done", "resumed")
    msgs = r.msgs(0)
    assert msgs[3]["role"] == "tool" and msgs[3]["content"] == tx.NO_RESULT
    assert "stopped before some tool calls returned" in msgs[4]["content"]


def test_cost_from_catalog_when_usage_has_none(mk):
    r = mk([[*text("ok")[:-1], usage_chunk(inp=1000, out=100, cached=400, cost=None)]])
    r.agent().run("go")
    # 600 fresh * 1e-6 + 400 cached * 1e-7 + 100 out * 2e-6
    assert r.session.read_meta()["cost_usd"] == pytest.approx(600e-6 + 400e-7 + 100 * 2e-6)


def test_unsupported_effort_is_not_sent(mk):
    r = mk([text("ok")], reasoning_effort="max")
    r.agent().run("go")
    assert "reasoning" not in r.fake.requests[0]
    assert any(k == "warning" for k, _ in r.events)


def test_anthropic_models_get_cache_breakpoints(mk):
    r = mk([], model="anthropic/claude-test")
    a = r.agent()
    a.items = [{"role": "user", "content": "hi"}]
    body = a.backend.body(a)
    assert body["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["messages"][-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert a.items == [{"role": "user", "content": "hi"}]          # the transcript itself is untouched


def test_session_lock(mk):
    r = mk([])
    with r.session.lock():
        with pytest.raises(Exception, match="already running"):
            with Session(r.session.dir).lock():
                pass


def test_prompt_instruction_scope_and_reload(mk):
    r = mk([text('ok'), text('ok')])
    (r.work / '.git').write_text('gitdir: ../elsewhere')
    sub = r.work / 'pkg' / 'tests'
    sub.mkdir(parents=True)
    meta = r.session.read_meta()
    meta['workdir'] = str(sub)
    r.session.write_meta(meta)
    (r.home / 'AGENTS.md').write_text('User defaults.')
    (r.work.parent / 'AGENTS.md').write_text('Above repository.')
    (r.work / 'AGENTS.md').write_text('Project defaults.')
    (sub.parent / 'agents.md').write_text('Package rules.')
    a = r.agent()
    a.run('first')
    (sub / 'AGENTS.md').write_text('New local rule.')
    a.run('second')
    prompt = r.msgs(1)[0]['content']
    assert 'New local rule.' not in r.msgs(0)[0]['content']
    assert 'Above repository.' not in prompt
    assert prompt.index('User defaults.') < prompt.index('Project defaults.') < prompt.index('Package rules.') < prompt.index('New local rule.')


def test_rollback_after_restarting_keeps_messages_sent_since_the_edit(mk):
    r = mk([text('first'), ('status', 503, '{}', {}), ('status', 422, '{}', {}), text('ok')], request_max_retries=0)
    a = r.agent()
    assert a.run('original')[0] == 'done'
    edited = r.items()
    edited[0]['content'] = 'edited'
    r.session.transcript.write_text(json.dumps({'items': edited}))
    assert a.run('Only review; do not make changes')[0] == 'error'
    assert r.session.read_meta()['edit_pending']
    # A fresh process resumes the session and the API rejects the pending edit.
    assert r.agent().run('continue')[0] == 'done'
    messages = [m.get('content') for m in r.msgs(-1)]
    assert 'original' in messages and 'edited' not in messages
    assert 'Only review; do not make changes' in messages and 'continue' in messages


def test_unclean_restart_warns_before_repeating_tool_actions(mk):
    r = mk([text('checked')])
    # The disk state when the writer dies after journaling a call but before saving its turn.
    meta = r.session.read_meta()
    r.session.write_meta({**meta, 'status': 'running'})
    r.session.transcript.write_text(json.dumps({'items': [{'role': 'user', 'content': 'apply the change'}]}))
    r.session.journal('tool_call', turn=1, call_id='old', args={'command': 'example'})
    assert r.agent().run(None) == ('done', 'checked')
    warning = r.msgs(0)[-1]['content']
    assert 'Before repeating any tool actions' in warning and str(r.session.events) in warning


@pytest.mark.parametrize('limit,expected_calls', [(1.0, 1), (None, 2)])
def test_unknown_cost_only_blocks_follow_up_metered_calls_when_capped(mk, limit, expected_calls):
    r = mk([tool_call('echo first')[:-1], text('done')], max_cost_usd=limit)  # no usage chunk
    status, summary = r.agent().run('go')
    assert len(r.fake.requests) == expected_calls and not r.session.read_meta()['cost_known']
    if limit is not None:
        assert status == 'stopped_max_cost' and 'unknown cost' in summary
        assert r.agent().run('continue')[0] == 'stopped_max_cost'  # same cap across process restarts
        assert len(r.fake.requests) == 1 and tx.validate(r.items()) is None
    else:
        assert status == 'done'


def test_invalid_price_is_unknown_not_spendable_credit(mk):
    r = mk([tool_call('true')[:-1] + [usage_chunk(cost=-1)]], max_cost_usd=1)
    assert r.agent().run('go')[0] == 'stopped_max_cost'
    meta = r.session.read_meta()
    assert not meta['cost_known'] and meta['cost_usd'] == 0 and len(r.fake.requests) == 1
