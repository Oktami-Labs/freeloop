import json

from freeloop import cli, timeline
from freeloop.session import Session


def test_timeline_reads_running_session_without_modifying_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREELOOP_HOME", str(tmp_path))
    session = Session.create(tmp_path, tmp_path, "test/model", None)
    session.journal("user", text="first\nmessage")
    session.journal("model_call", turn=1, model="test/model", usage={"input": 42, "output": 8})
    session.journal("tool_call", turn=1, args={"command": "echo \x1b[31mred"})
    session.journal("tool_result", turn=1, exit_code=7, duration_s=0.1, output="/session/out/t0001_c1.txt")
    session.journal("edit", items_before=8, items_after=2)
    session.journal("user", text="try again", steered=True)
    session.journal("finish", status="done", summary="z" * 1000)
    with session.lock():
        before = {p: p.read_bytes() for p in session.dir.iterdir()}
        assert cli.main(["timeline", session.id[-4:]]) == 0
        assert before == {p: p.read_bytes() for p in session.dir.iterdir()}
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 8
    for line, marker in zip(lines, [session.id, "first message", "42 in / 8 out", "echo", "exit 7 · 0.1s",
                                    "8 → 2", "steer", "done ·"]):
        assert marker in line
    assert "#1" in lines[2] and "\x1b" not in lines[3] and lines[-1].endswith("…")


def test_timeline_handles_empty_missing_and_damaged_journals(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FREELOOP_HOME", str(tmp_path))
    assert cli.main(["timeline"]) == 2
    assert "no sessions" in capsys.readouterr().err
    session = Session.create(tmp_path, tmp_path, "test/model", None)
    assert cli.main(["timeline"]) == 0
    assert "no events" in capsys.readouterr().out
    assert not session.events.exists()
    session.events.write_bytes(b'null\n\xff\n{"kind":"future_event"}\n{"kind"')
    assert cli.main(["timeline"]) == 0
    captured = capsys.readouterr()
    assert "future_event" in captured.out and "--:--:--" in captured.out
    assert "line 1" in captured.err and "line 2" in captured.err and "line 4" in captured.err


def test_follow_waits_for_creation_and_partial_utf8_line(tmp_path, monkeypatch):
    path = tmp_path / "events.jsonl"
    line = (json.dumps({"kind": "user", "text": "hé"}, ensure_ascii=False) + "\n").encode()
    split = line.index(b"\xc3") + 1
    writes = iter([line[:split], line[split:], b'{"kind":"finish"}\n'])

    def append(_delay):
        with path.open("ab") as f:
            f.write(next(writes))

    monkeypatch.setattr(timeline.time, "sleep", append)
    with_stream = timeline.journal_lines(path, follow=True)
    try:
        assert next(with_stream) == line
        assert next(with_stream) == b'{"kind":"finish"}\n'
    finally:
        with_stream.close()
