"""Optional SDK integration: real stdio + Streamable HTTP, with no external server or credentials."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from freeloop import cli, config, mcp, timeline
from freeloop import transcript as tx

from fake_mcp import SCHEMA, reply
from fake_openrouter import chunk, r_call, r_text, text, usage_chunk
from test_agent import mk, tool_contents  # noqa: F401 -- pytest fixture
from test_chatgpt import Run as ChatRun, fake  # noqa: F401
from test_rpc import core  # noqa: F401

PEER = str(Path(__file__).with_name("fake_mcp.py").resolve())
needs_sdk = pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="install freeloop[mcp]")


def servers(**env):
    return {"docs": {"command": sys.executable, "args": [PEER], "env": env, "timeout_s": 5}}


def call(alias, raw):
    return [chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "mc", "type": "function",
                   "function": {"name": alias, "arguments": raw}}]}), chunk({}, "tool_calls"), usage_chunk()]


def gone(work, tag="fixture"):
    with pytest.raises(ProcessLookupError):
        os.kill(int((work / f"{tag}.pid").read_text()), 0)


@pytest.mark.parametrize("spec", [None, [], {"foo": None}, {"a.b": {"command": "ok"}}, {"a": {}},
    {"a": {"command": "x", "url": "https://bad"}}, {"a": {"command": " "}}, {"a": {"command": "x", "args": "foo"}},
    {"a": {"command": "x", "arg": []}}, {"a": {"command": "x", "env": {"=oops": "1"}}},
    {"a": {"command": "x", "timeout_s": True}}, {"a": {"url": "file:///x"}}, {"a": {"url": "http://a:99999"}},
    {"a": {"url": "https://u:pw@test"}}, {"a": {"url": {}, "headers": {}}},
    {"a": {"url": "https://docs.test", "headers": {"Authorization": 1}}}])
def test_invalid_config(spec):
    with pytest.raises(config.ConfigError, match="mcp_servers"):
        config.check({**config.DEFAULTS, "mcp_servers": spec})


def test_tool_names_are_stable_distinct_and_provider_safe():
    pairs = [("a", "hello"), ("b", "hello"), ("a", "hello.world"), ("a", "hello_world"), ("a", "x" * 80),
             ("a__b", "c"), ("a", "b__c"), ("a_", "b"), ("a", "_b"), ("a", "è!")]
    names = [mcp.tool_name(*p) for p in pairs]
    assert names[0] == "mcp__a__hello" and len(names) == len(set(names))
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n) for n in names)
    assert list(reversed(names)) == [mcp.tool_name(*p) for p in reversed(pairs)]


@needs_sdk
def test_discover_and_route_in_full_loop(mk, monkeypatch):
    alias = mcp.tool_name("docs", "other.tool")
    r = mk([call(alias, '{"query":"binary"}'), text("ok"), text("again")],
           mcp_servers={**servers(LABEL="${LABEL_SOURCE}"), "other": servers(TAG="second")["docs"]})
    monkeypatch.setenv("LABEL_SOURCE", "a value with spaces")
    a = r.agent()
    assert a.run("go") == ("done", "ok")
    tools = {t["function"]["name"]: t["function"] for t in r.fake.requests[0]["tools"]}
    assert len(tools) == 5 and tools[alias]["parameters"] == SCHEMA and tools[alias]["description"] == "Look up a value"
    assert "MCP" in r.msgs(0)[0]["content"] and "LABEL_SOURCE" not in str(r.fake.requests)
    out = tool_contents(r.msgs(1))[0]
    assert '"name": "other.tool"' in out and '"hasKey": false' in out and "a value with spaces" in out
    assert "QUJD" not in out and "[MCP ok," in out
    artifact = r.session.out / "t0001_c0.block1.json"
    assert str(artifact) in out and json.loads(artifact.read_text())["data"] == "QUJD"
    assert tx.validate(r.items()) is None and r.session.read_meta()["tool_calls"] == 1
    assert [d["tool"] for k, d in r.events if k in ("tool_start", "tool_end")] == [alias, alias]
    events = [json.loads(line) for line in r.session.events.read_text().splitlines()]
    assert alias in timeline.render(next(e for e in events if e["kind"] == "tool_call"))
    assert "ok ·" in timeline.render(next(e for e in events if e["kind"] == "tool_result"))
    assert '"tools/call"' not in (r.work / "second.requests").read_text()
    gone(r.work)
    gone(r.work, "second")
    assert a.run("next") == ("done", "again")
    assert (r.work / "fixture.requests").read_text().count('"method":"initialize"') == 2
    gone(r.work)


@needs_sdk
def test_chatgpt_mcp_replay(fake, tmp_path):
    alias = "mcp__docs__lookup"
    stream = r_call("unused")
    item = stream[-2]["item"]
    item.update(name=alias, arguments='{"query":"hello"}')
    r = ChatRun(fake, tmp_path, [stream, r_text("ok")], mcp_servers=servers())
    assert r.agent.run("go") == ("done", "ok")
    assert any(t["name"] == alias and t["parameters"] == SCHEMA for t in r.body(0)["tools"])
    result = next(i for i in r.body(1)["input"] if i["type"] == "function_call_output")
    assert result["call_id"] == item["call_id"] and "hello" in result["output"] and "[MCP ok," in result["output"]


@needs_sdk
def test_errors_and_truncation(mk):
    alias = "mcp__docs__lookup"
    raw = ["{cut", "[]", '{"query":"rpc-error"}', '{"query":"error"}', json.dumps({"query": "z" * 5000})]
    r = mk([*(call(alias, v) for v in raw), text("done")], mcp_servers=servers(), tool_output_max_chars=1000)
    assert r.agent().run("go")[0] == "done"
    out = tool_contents(r.msgs(-1))
    assert "not valid JSON" in out[0] and "JSON object" in out[1]
    assert "bad query" in out[2] and all("[MCP error," in o for o in out[2:4])
    assert len(out[-1]) < 1400 and "truncated; full output" in out[-1]
    assert "z" * 5000 in (r.session.out / "t0005_c0.txt").read_text()
    assert r.session.read_meta()["tool_calls"] == 3 and tx.validate(r.items()) is None


@needs_sdk
@pytest.mark.parametrize("mode,error", [("duplicate", "duplicate tool"), ("cycle", "pagination cursor")])
def test_discovery_fails_before_model_call_and_cleans_up(mk, mode, error):
    r = mk([], mcp_servers={**servers(), "broken": servers(MODE=mode, TAG="bad")["docs"]})
    status, summary = r.agent().run("go")
    assert status == "error" and "broken" in summary and error in summary and not r.fake.requests
    gone(r.work)
    gone(r.work, "bad")


@needs_sdk
@pytest.mark.parametrize("discovery", [True, False])
def test_deadlines_and_cleanup(mk, discovery):
    spec = servers(MODE="stall" if discovery else "normal")
    spec["docs"]["timeout_s"] = 1
    r = mk([call("mcp__docs__lookup", '{"query":"slow"}'), text("ok")], mcp_servers=spec)
    start = time.monotonic()
    status, summary = r.agent().run("go")
    assert time.monotonic() - start < 10
    if discovery:
        assert status == "error" and "timed out" in summary and not r.fake.requests
    else:
        assert status == "done" and "timed out" in tool_contents(r.msgs(1))[0]
    gone(r.work)


@needs_sdk
def test_interrupt_preserves_pairing_and_closes_server(mk):
    r = mk([call("mcp__docs__lookup", '{"query":"slow"}')], mcp_servers=servers())
    a = r.agent()
    a.ui = lambda event, **_: threading.Timer(0.2, lambda: os.kill(os.getpid(), signal.SIGINT)).start() \
        if event == "tool_start" else None
    with pytest.raises(KeyboardInterrupt):
        a.run("go")
    assert tx.validate(r.items()) is None and r.session.read_meta()["status"] == "interrupted"
    gone(r.work)


@needs_sdk
def test_rpc_mcp_history_and_stdin_close(core):
    alias = "mcp__docs__lookup"
    _, rpc = core([call(alias, '{"query":"one"}'), text("ok"), call(alias, '{"query":"slow"}')], mcp_servers=servers())
    assert rpc.call("prompt", text="first")["data"]["status"] == "done"
    start = rpc.event("tool_start")
    assert start["tool"] == alias and start["arguments"] == {"query": "one"} and "command" not in start
    assert rpc.event("tool_end")["is_error"] is False
    history = rpc.call("history")["data"]
    assert history[1]["tool_calls"] == [{"id": "mc", "tool": alias, "arguments": {"query": "one"}}]
    assert "[MCP ok," in history[2]["content"]
    rpc.send("prompt", text="second")
    rpc.event("tool_start")
    rpc.p.stdin.close()
    assert rpc.p.wait(timeout=10) == 0
    gone(rpc.work)


def test_empty_config_never_requires_sdk(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "mcp", None)
    monkeypatch.setenv("FREELOOP_HOME", str(tmp_path))
    assert cli.main(["mcp", "list"]) == 0 and "No MCP servers" in capsys.readouterr().out
    (tmp_path / "config.json").write_text(json.dumps({"mcp_servers": servers()}))
    assert cli.main(["mcp", "list"]) == 1 and "freeloop[mcp]" in capsys.readouterr().err


@needs_sdk
def test_failed_server_setup_has_diagnostic_without_spawning(mk, monkeypatch):
    monkeypatch.delenv("FREELOOP_UNSET_TEST_VAR", raising=False)
    r = mk([], mcp_servers=servers(LABEL="not-a-literal-secret-${FREELOOP_UNSET_TEST_VAR}"))
    status, summary = r.agent().run("go")
    assert status == "error" and "FREELOOP_UNSET_TEST_VAR is not set" in summary
    assert "not-a-literal-secret" not in summary and not (r.work / "fixture.pid").exists()


@needs_sdk
def test_streamable_http_and_model_free_list(tmp_path, monkeypatch, capsys):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((msg["method"], self.headers))
            response = reply(msg)
            self.send_response(200 if response else 202)
            if msg["method"] == "initialize":
                self.send_header("Mcp-Session-Id", "test-session")
            sse = msg["method"] == "tools/call"
            self.send_header("Content-Type", "text/event-stream" if sse else "application/json")
            self.end_headers()
            if response:
                body = json.dumps(response)
                self.wfile.write((f"event: message\ndata: {body}\n\n" if sse else body).encode())

        def do_GET(self):
            self.send_error(405)

        def do_DELETE(self):
            seen.append(("delete", self.headers))
            self.send_response(204)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    spec = {"remote": {"url": f"http://127.0.0.1:{srv.server_port}/mcp", "timeout_s": 5,
                       "headers": {"Authorization": "Bearer ${MCP_TOKEN}"}}}
    monkeypatch.setenv("FREELOOP_HOME", str(tmp_path))
    monkeypatch.setenv("MCP_TOKEN", "secret-header-value")
    (tmp_path / "config.json").write_text(json.dumps({"mcp_servers": spec}))
    try:
        assert cli.main(["mcp", "list"]) == 0
        shown = capsys.readouterr().out
        assert "mcp__remote__lookup" in shown and "secret-header" not in shown
        assert not (tmp_path / "sessions").exists()
        with mcp.connect(spec, tmp_path) as registry:
            output, error = registry.call("mcp__remote__lookup", {"query": "hello"}, tmp_path / "out.txt")
            assert not error and "hello" in output and "secret-header" not in output
        assert seen[-1][0] == "delete" and all(h["Authorization"] == "Bearer secret-header-value" for _, h in seen)
        assert all(h["Mcp-Session-Id"] == "test-session" for method, h in seen if method in ("tools/call", "delete"))
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join()
