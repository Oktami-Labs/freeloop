from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fake_openrouter import Fake, text, tool_call  # noqa: E402

from freeloop import cli, config  # noqa: E402
from freeloop import transcript as tx  # noqa: E402
from freeloop.openrouter import error_message, retry_after  # noqa: E402

CALL = {"id": "a", "type": "function", "function": {"name": "bash", "arguments": "{}"}}


@pytest.mark.parametrize("items,problem", [
    ([{"role": "user", "content": "x"}], None),
    ([{"role": "system", "content": "x"}], "role must be"),
    ([{"role": "tool", "tool_call_id": "a", "content": "x"}], "does not answer"),
    ([{"role": "assistant", "content": "", "tool_calls": [CALL]}], "have no tool message"),
    ([{"role": "assistant", "content": "", "tool_calls": [CALL]}, {"role": "user", "content": "x"}],
     "must each be followed"),
    ([{"role": "assistant", "content": "", "tool_calls": [CALL]}, {"role": "tool", "tool_call_id": "a", "content": ""}],
     None),
    ([{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}], None),
    ([{"role": "user", "content": [{"type": "image_url"}]}], "needs"),
    ([{"role": "user", "content": [{"type": "video"}]}], "unknown type"),
    ("nope", "expected a list"),
])
def test_validate(items, problem):
    got = tx.validate(items)
    assert (got is None) if problem is None else (problem in got)


def test_outgoing_normalizes_images_and_drops_empty_assistant():
    items = [{"role": "user", "content": [{"type": "input_text", "text": "see"},
                                          {"type": "image_url", "image_url": "data:image/png;base64,AA"},
                                          {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                       "data": "BB"}}]},
             {"role": "assistant", "content": None, "reasoning": "r"},
             {"role": "assistant", "content": "x", "reasoning": "r", "reasoning_details": [{"type": "t"}]}]
    out = tx.outgoing(items, send_reasoning=False)
    assert out[0]["content"] == [{"type": "text", "text": "see"},
                                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
                                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,BB"}}]
    assert out[1:] == [{"role": "assistant", "content": "x"}]
    assert tx.outgoing(items, send_reasoning=True)[-1]["reasoning_details"] == [{"type": "t"}]


def test_estimate_tokens():
    before = [{"role": "user", "content": "x" * 1000}]
    after = [{"role": "user", "content": "x" * 100}]
    assert tx.estimate_tokens(1000, before, after) < 200


def test_error_message_and_retry_after():
    assert error_message('{"error": {"message": "m", "metadata": {"raw": "r", "provider_name": "P"}}}') == "m (provider P: r)"
    assert retry_after({"Retry-After": "3"}) == 3.0
    assert retry_after({}) is None


def test_config_rejects_typos_and_bad_values(tmp_path: Path):
    (tmp_path / "config.json").write_text('{"modle": "x"}')
    with pytest.raises(config.ConfigError, match="unknown setting"):
        config.load(tmp_path)
    (tmp_path / "config.json").write_text('{"bash_timeout_s": 0}')
    with pytest.raises(config.ConfigError, match="bash_timeout_s"):
        config.load(tmp_path)
    (tmp_path / "config.json").write_text('{"stream_idle_timeout_s": 0}')
    with pytest.raises(config.ConfigError, match="greater than 0"):
        config.load(tmp_path)
    (tmp_path / "config.json").write_text('{"model": ')
    with pytest.raises(config.ConfigError, match="line 1"):
        config.load(tmp_path)


def test_cli_headless_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    fake = Fake([tool_call("echo 2+2"), text("The answer is 4.")])
    try:
        home = tmp_path / "home"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"api_base": fake.url, "model": "test/model"}))
        monkeypatch.setenv("FREELOOP_HOME", str(home))
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--json", "what is 2+2"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "done" and result["summary"] == "The answer is 4."
        # the plain UI showed the command, and the command really ran (no display error passed off as a tool error)
        tool_result = [m for m in fake.requests[1]["messages"] if m["role"] == "tool"][0]["content"]
        assert "2+2" in tool_result and "tool call failed" not in tool_result
        # resuming a finished session without a message is refused, with a message it continues
        assert cli.main(["-r"]) == 2
        assert cli.main(["-m", "nope/model", "x"]) == 2
    finally:
        fake.close()


def test_cli_needs_a_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FREELOOP_HOME", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(cli.backends, "openrouter_catalog", lambda *_: None)  # no live catalog lookup
    assert cli.main(["task"]) == 2


def test_plain_ui_takes_every_agent_event(capsys: pytest.CaptureFixture[str]):
    """Each event the agent sends, with every field it sends, displays without error (and unknown fields are fine)."""
    from freeloop.ui import UI
    for ui in (UI(interactive=False, verbose=True), UI(interactive=True)):
        ui("model_start", turn=1)
        ui("stream_start")
        ui("reasoning", delta="hmm")
        ui("text", delta="hi")
        ui("reset")
        ui("retry", error="503", wait_s=1.0, attempt=1, max_retries=3)
        ui("message_done", text="hi", tool_calls=1)
        ui("tool_start", command="ls", description="list", timeout_s=120, call_id="c1", output="/tmp/o.txt")
        ui("tool_end", exit_code=0, killed=False, duration_s=0.1, chars=3, call_id="c1", result="a\n")
        ui("edit", ok=True, before=4, after=2, tokens_before=100, tokens_after=50)
        ui("edit", ok=False, reason="bad json")
        ui("edit_reverted", error="400")
        ui("status", line="[harness] turn 1")
        ui("warning", text="careful")
        ui("steered", text="also this")
        ui("tool_start", command="ls", description=None, timeout_s=5, some_future_field=1)
        assert not ui.display_failed
    assert "could not display" not in capsys.readouterr().err


def test_headless_resume_rejects_busy_session_without_writing_its_metadata(tmp_path, monkeypatch, capsys):
    from freeloop.session import Session

    monkeypatch.setenv('FREELOOP_HOME', str(tmp_path))
    monkeypatch.setenv('OPENROUTER_API_KEY', 'sk-test')
    monkeypatch.setattr(cli.backends, 'openrouter_catalog', lambda *_: None)
    s = Session.create(tmp_path, tmp_path, 'saved/model', 'low')
    initial = s.meta_path.read_bytes()
    with s.lock():
        assert cli.main(['-r', s.id, '-m', 'another/model', '-e', 'high', 'continue']) == 2
        assert 'already running' in capsys.readouterr().err
        assert s.meta_path.read_bytes() == initial


def test_concurrent_model_catalog_refreshes_do_not_share_a_temp_file(tmp_path, monkeypatch):
    import io
    import os
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from freeloop import openrouter

    cache = tmp_path / 'models.json'
    monkeypatch.setattr(openrouter.urllib.request, 'urlopen', lambda *args, **kw: io.BytesIO(b'{"data":[{"id":"model"}]}'))
    # Stall both publishers just before rename, as can happen on a cold multi-worker startup.
    barrier = threading.Barrier(2)
    replace = os.replace
    staged = []

    def synchronized_replace(src, dest, **kw):
        if Path(dest) == cache:
            staged.append(src)
            barrier.wait(timeout=3)
        replace(src, dest, **kw)

    monkeypatch.setattr(os, 'replace', synchronized_replace)
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(openrouter.Client('http://localhost', None).models, cache, True) for _ in range(2)]
        assert [c.result(timeout=5) for c in calls] == [[{'id': 'model'}]] * 2
    assert len(set(staged)) == 2
    assert json.loads(cache.read_bytes())['data'] == [{'id': 'model'}]
