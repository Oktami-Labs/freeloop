"""The protocol between the TUI and the agent: JSON lines on stdin (commands) and stdout (responses and events).

Commands  {"type": "...", "id": optional, ...}        handled one at a time, in order
          state | prompt {text, images?: [{path} | {data, mime}], decisions?: true | "forms"} | bash {command} | new | resume {session, model?: ref} | sessions
          send {session, text} | set_web_search {enabled} | history | skills | models | set_model {ref} | set_effort {effort} | login | logout
Control   send/sessions while busy | quit (interrupt and discard queued work) | abort | steer {text} | answer {token, option | text | options: indices with optional text} | login_code {text}     handled at once, even while a prompt runs
Replies   {"type": "response", "id", "command", "ok", "data" | "error"}
Events    {"type": "event", "event": name, "data": {...}}
          hello, state, prompt_images, run_start, run_end, login_url, and everything the agent reports: model_start,
          stream_start, text, reasoning, reset, retry, message_done, tool_start, tool_end, edit, edit_reverted,
          status, warning, steered, session_message, office_message

For MCP tools, tool_start carries tool (the advertised alias) and arguments instead of command/description;
tool_end carries is_error instead of exit_code/killed. History uses the same tool/arguments shape.

abort stops the running prompt the way Ctrl-C does in the terminal: the main thread gets SIGINT (the reader thread
blocks it), so the command's process group is killed and the transcript stays valid.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, TextIO

from . import __version__, attachments, backends, bash, config, decisions, mailbox, skills
from . import transcript as tx
from .agent import Agent, Stopped
from .auth import AuthError, ChatGPTAuth, Login
from .backends import BackendError, parse_ref
from .session import Session, SessionError, write_json

PROTOCOL = 1


class Server:
    def __init__(self, root: Path, cfg: dict[str, Any], workdir: Path, inp: TextIO, out: TextIO,
                 *, effort: str | None = None) -> None:
        self.root, self.cfg, self.workdir, self.inp, self.out = root, cfg, workdir, inp, out
        self.write_lock = threading.Lock()
        self.cmds: queue.Queue[dict[str, Any]] = queue.Queue()
        self.agent: Agent | None = None
        self.stack = contextlib.ExitStack()
        self.busy = False
        self.handling = False  # includes session setup, login and other blocking commands, not just model turns
        self.gone = False
        self.login: Login | None = None
        self.login_cancel = threading.Event()
        self.decision_lock = threading.Lock()
        self.decision: tuple[str, dict[str, Any]] | None = None
        self.decision_ready = threading.Event()
        self.decision_answer: decisions.Answer = ""
        self.closing = threading.Event()
        self.auth = ChatGPTAuth(root)
        self._catalog: list[dict[str, Any]] | None = None
        self._catalog_loaded = False
        self._selected_info: tuple[str, dict | None] | None = None
        prefs = config.remembered(root)
        self.mail_paused = False
        self.mail_decisions: bool | str = False
        self.model_ref = backends.canonical(str(prefs.get("model") or cfg["model"]))
        if effort is not None:
            cfg["reasoning_effort"] = effort
        elif "effort" in prefs and prefs["effort"] in config.EFFORTS:
            cfg["reasoning_effort"] = prefs["effort"]

    # ---- output -------------------------------------------------------------------------------------------------- #
    def send(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str)
        with self.write_lock:
            if self.gone:
                return
            try:
                self.out.write(line + "\n")
                self.out.flush()
            except (BrokenPipeError, OSError, ValueError):   # the TUI went away: finish quietly, never mid-turn
                self.gone = True

    def event(self, name: str, **data: Any) -> None:
        self.send({"type": "event", "event": name, "data": data})

    def reply(self, cmd: dict[str, Any], ok: bool = True, data: Any = None, error: str | None = None) -> None:
        self.send({"type": "response", "id": cmd.get("id"), "command": cmd.get("type"), "ok": ok,
                   **({"data": data} if ok else {"error": error})})

    def on_agent(self, kind: str, **data: Any) -> None:
        self.event(kind, **data)
        if kind in ("status", "edit", "edit_reverted"):
            self.event("state", **self.state())

    # ---- input --------------------------------------------------------------------------------------------------- #
    def reader(self) -> None:
        if hasattr(signal, "pthread_sigmask"):
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})   # abort's SIGINT must reach the main thread
        quit_cmd = {"type": "quit"}
        try:
            quit_cmd = self.read_commands()
        finally:
            # EOF, input failure and explicit quit have the same cancellation semantics.
            # Set the gate before interrupting: no queued work may start after the client leaves.
            self.closing.set()
            if self.handling:
                os.kill(os.getpid(), signal.SIGINT)
            self.cmds.put(quit_cmd)

    def read_commands(self) -> dict[str, Any]:
        for line in self.inp:
            if not line.strip():
                continue
            try:
                cmd = json.loads(line)
                if not isinstance(cmd, dict) or not isinstance(cmd.get("type"), str):
                    raise ValueError("a command is an object with a string \"type\"")
            except ValueError as exc:
                self.event("protocol_error", error=str(exc), line=line[:200])
                continue
            kind = cmd["type"]
            if kind == "quit":
                return cmd
            if kind == "abort":
                self.abort()
                self.reply(cmd)
            elif kind == "steer" and self.busy and self.agent is not None:
                if cmd.get("images"):
                    self.reply(cmd, ok=False, error="image attachments cannot steer a run; submit them after it ends")
                else:
                    self.agent.steer(str(cmd.get("text") or ""))
                    self.reply(cmd, data={"queued": True})
            elif self.busy and kind in ("send", "sessions"):
                # Neither command touches the running transcript or resolves a pending decision.
                try:
                    self.reply(cmd, data=self.cmd_send(cmd) if kind == "send" else self.cmd_sessions(cmd))
                except (ValueError, OSError, SessionError) as exc:
                    self.reply(cmd, ok=False, error=str(exc))
            elif kind == "answer":
                try:
                    self.accept_answer(cmd)
                except ValueError as exc:
                    self.reply(cmd, ok=False, error=str(exc))
                else:
                    self.reply(cmd)
            elif kind == "login_code":
                if self.login is not None:
                    self.login.submit(str(cmd.get("text") or ""))
                    self.reply(cmd)
                else:
                    self.reply(cmd, ok=False, error="no sign-in is waiting")
            else:
                self.cmds.put(cmd)
        return {"type": "quit"}

    def ask_user(self, q: dict[str, Any], call_id: str) -> decisions.Answer:
        # The reader thread handles answer/abort while the run is parked here, with no model requests.
        token = uuid.uuid4().hex
        try:
            with self.decision_lock:
                self.decision_ready.clear()
                self.decision = token, q
            if self.closing.is_set():
                raise KeyboardInterrupt
            if self.agent and self.agent.office_worker:
                w = self.agent.office_worker
                write_json(self.agent.s.dir / 'office-question.json', q)
                mailbox.post(Path(w['state']) / 'inbox', w['name'], f"Blocked on a decision in pane {w['slot']}: {q['question']}")
            self.event("question", token=token, call_id=call_id, **q)
            self.decision_ready.wait()
            if self.closing.is_set():
                raise KeyboardInterrupt
            self.event("answered", token=token, call_id=call_id, answer=self.decision_answer)
            return self.decision_answer
        finally:
            with self.decision_lock:
                self.decision = None
                if self.agent and self.agent.office_worker:
                    (self.agent.s.dir / "office-question.json").unlink(missing_ok=True)

    def accept_answer(self, cmd: dict[str, Any]) -> None:
        with self.decision_lock:
            if not self.decision or self.decision[0] != cmd.get("token") or self.decision_ready.is_set():
                raise ValueError("that decision is no longer waiting for an answer")
            self.decision_answer = decisions.answer(cmd, self.decision[1])
            self.decision_ready.set()

    def abort(self) -> None:
        self.login_cancel.set()
        if self.busy:
            os.kill(os.getpid(), signal.SIGINT)

    # ---- the loop ------------------------------------------------------------------------------------------------ #
    def serve(self) -> int:
        threading.Thread(target=self.reader, name="rpc-reader", daemon=True).start()
        self.event("hello", protocol=PROTOCOL, version=__version__, state=self.state())
        try:
            while True:
                idle_poll = False
                try:
                    a = self.agent
                    if a and a.office_worker and not (a.s.dir / 'office-ready').exists():
                        return 0  # its Office owner is retiring this terminal; do not take another step
                    # Only an open session listens here. The command queue wins over
                    # idle mail; no provider call or background transcript writer to poll.
                    cmd = self.cmds.get(timeout=0.5 if a and (a.office_worker or not self.mail_paused) else None)
                except queue.Empty:
                    idle_poll = True
                    cmd = {"type": "mail"}
                except KeyboardInterrupt:              # an abort that arrived just after a run ended
                    continue
                if cmd["type"] == "quit":
                    self.reply(cmd)
                    return 0
                try:
                    if idle_poll and (self.mail_paused or not a.mailbox.pending()):
                        continue
                    self.handling = True
                    try:
                        if self.closing.is_set():
                            self.reply(cmd, ok=False, error="the RPC server is closing")
                            continue
                        with self.worker_step(cmd):
                            result = self.handle(cmd)
                    finally:
                        self.handling = False
                    if not idle_poll:
                        self.reply(cmd, data=result)
                except KeyboardInterrupt:
                    self.reply(cmd, ok=False, error="aborted")
                except (BackendError, SessionError, AuthError, config.ConfigError, ValueError) as exc:
                    self.command_error(cmd, exc, idle_poll)
                except Stopped:
                    raise
                except Exception as exc:  # noqa: BLE001 -- one failed command must not take the session down
                    traceback.print_exc(file=sys.stderr)
                    self.command_error(cmd, exc, idle_poll)
        except Stopped:
            return 0
        finally:
            self.stack.close()

    def command_error(self, cmd: dict, exc: Exception, idle_poll: bool) -> None:
        if idle_poll:
            self.mail_paused = True
            self.event("warning", text=f"Automatic mail paused: {exc}. Send a prompt or resume to retry.")
        else:
            self.reply(cmd, ok=False, error=str(exc))

    @contextlib.contextmanager
    def worker_step(self, cmd: dict[str, Any]):
        a = self.agent
        worker = a and a.office_worker
        if not worker:
            yield
            return
        if cmd['type'] in ('set_model', 'set_effort'):
            raise ValueError('This pane uses the model and effort assigned to its Office slot.')
        if cmd['type'] in ('new', 'resume'):
            raise ValueError('This pane belongs to an Office slot. Detach to leave it.')
        with mailbox.claim(Path(worker['state']), str(worker['slot']), wait=True):
            record = Path(worker['state']) / f"{worker['slot']}.json"
            if (not (a.s.dir / 'office-ready').exists() or not record.exists()
                    or json.loads(record.read_text())['session'] != a.s.id):
                raise Stopped
            yield

    def cmd_mail(self, cmd: dict[str, Any]) -> Any:
        a = self.agent
        if a and a.mailbox.deliverable():
            # Worker questions normally go via the coordinator. A direct user prompt
            # in an attached pane still has the regular interactive decision form.
            a.decision_forms = self.mail_decisions == "forms" and not a.office_worker
            a.ask_user = self.ask_user if self.mail_decisions and not a.office_worker else None
            return self.run(a, None)

    def handle(self, cmd: dict[str, Any]) -> Any:
        kind = cmd["type"]
        handler = getattr(self, "cmd_" + kind, None)
        if handler is None:
            raise ValueError(f"unknown command {kind!r}")
        result = handler(cmd)
        if kind in ("prompt", "resume", "bash") and "decisions" in cmd:
            self.mail_decisions = "forms" if cmd["decisions"] == "forms" else cmd["decisions"] is True
        return result

    # ---- sessions ------------------------------------------------------------------------------------------------ #
    def catalog(self) -> list[dict[str, Any]] | None:
        if not self._catalog_loaded:
            self._catalog = backends.openrouter_catalog(self.cfg, self.root)
            self._catalog_loaded = True
        return self._catalog

    def backend(self, ref: str, session_uuid: str) -> backends.Backend:
        return backends.make(self.cfg, self.root, ref, self.catalog(), session_uuid, auth=self.auth)

    def close_session(self) -> None:
        self.stack.close()
        self.stack = contextlib.ExitStack()
        self.agent = None

    def open_agent(self, session: Session, model: str | None = None) -> Agent:
        # Stage a switch with both session locks held. A locked/unreadable/unavailable
        # target must leave the visible conversation and its lock exactly as they were.
        worker = os.environ.get("FREELOOP_OFFICE_WORKER")
        if worker and worker != session.id:
            raise SessionError("this Office pane can only resume its assigned session")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise ValueError("resume model must be a non-empty reference")
        same = self.agent is not None and self.agent.s.id == session.id
        with contextlib.ExitStack() as candidate:
            if not same:
                candidate.enter_context(session.lock())
            meta = session.read_meta()
            saved_model = meta.get("model")
            ref = backends.canonical(model or saved_model or self.model_ref)
            if worker and (not saved_model or ref != backends.canonical(saved_model)):
                raise SessionError("this Office pane must use its assigned model")
            # A different default might use a different provider or billing route.
            # Never send this transcript to it merely because the saved model is unavailable.
            b = self.backend(ref, meta["uuid"])
            agent = Agent(self.cfg, session, b, self.root, self.on_agent)
            if b.ref != meta.get("model"):
                agent.set_backend(b)
            if agent.office_worker:
                (session.dir / 'office-question.json').unlink(missing_ok=True)
                (session.dir / 'office-ready').touch()
                self.cfg['reasoning_effort'] = meta.get('reasoning_effort')
            if not same:
                self.stack.close()
                self.stack = candidate.pop_all()
            self.mail_paused = False
            self.agent, self.model_ref = agent, b.ref
            return agent

    def ensure_agent(self) -> Agent:
        if self.agent is None:
            if os.environ.get("FREELOOP_OFFICE_WORKER"):
                raise SessionError("resume the assigned Office session first")
            backend = self.backend(self.model_ref, "")      # check the model and sign-in before making a session
            session = Session.create(self.root, self.workdir, backend.ref, self.cfg["reasoning_effort"])
            self.open_agent(session)
        assert self.agent is not None
        return self.agent

    def state(self) -> dict[str, Any]:
        a = self.agent
        m = a.meta if a else {}
        provider = parse_ref(self.model_ref)[0]
        info = a.info if a else backends.find_model(self._catalog, parse_ref(self.model_ref)[1] if provider ==
                                                    "openrouter" else "openai/" + parse_ref(self.model_ref)[1])
        if not a and self._selected_info and self._selected_info[0] == self.model_ref:
            info = self._selected_info[1]
        # [] means known not adjustable; None means the provider hasn't advertised levels.
        params = (info or {}).get("supported_parameters")
        efforts = [] if params is not None and "reasoning" not in params else (
            (info or {}).get("reasoning") or {}).get("supported_efforts")
        acct = self.auth.account()
        return {
            "session": a.s.id if a else None, "transcript": str(a.s.transcript) if a else None,
            "workdir": str(a.workdir if a else self.workdir), "model": self.model_ref, "provider": provider,
            "billing": "plan" if provider == "chatgpt" else "usd", "effort": self.cfg.get("reasoning_effort"),
            "efforts": efforts,
            "turn": m.get("turn", 0), "input_tokens": m.get("input_tokens", 0),
            "cached_tokens": m.get("cached_tokens", 0), "output_tokens": m.get("output_tokens", 0),
            "cost_usd": m.get("cost_usd", 0.0), "cost_known": m.get("cost_known", True),
            "context_tokens": (a.context_est or m.get("last_context_tokens", 0)) if a else 0,
            "context_window": (info or {}).get("context_length"), "edits": m.get("transcript_edits", 0),
            "chatgpt": (acct.get("email") or "signed in") if acct else None,
            "openrouter_key": bool(os.environ.get(self.cfg["api_key_env"])), "busy": self.busy,
            "web_search": self.cfg["web_search"],
            "images": backends.image_input(info),
        }

    # ---- commands ------------------------------------------------------------------------------------------------ #
    def cmd_state(self, cmd: dict[str, Any]) -> Any:
        return self.state()

    def cmd_prompt(self, cmd: dict[str, Any]) -> Any:
        text = str(cmd.get("text") or "")
        images = cmd.get("images") or []
        if not text.strip() and not images:
            raise ValueError("the message is empty")
        agent = self.ensure_agent()
        agent.decision_forms = cmd.get("decisions") == "forms"
        agent.ask_user = self.ask_user if agent.decision_forms or cmd.get("decisions") is True else None
        content: Any = text
        if images:
            content, caption, count, warnings = attachments.prepare(text, images, agent.s.dir, agent.supports_images())
            self.event("prompt_images", text=caption, images=count)
            for warning in warnings:
                self.event("warning", text=warning)
        return self.run(agent, content)

    def run(self, agent: Agent, content: Any) -> dict[str, Any]:
        self.busy = True
        status, summary, unsent = "error", "", []
        try:
            self.event("run_start", state=self.state())
            status, summary = agent.run(content, interactive=True)
            while agent.pending and status == "done":  # a message that arrived as the run was ending
                status, summary = agent.run(None, interactive=True)
        except KeyboardInterrupt:
            status, summary = "interrupted", "stopped"
        finally:
            self.mail_paused = status != "done"  # Esc/errors/budgets must not immediately restart the model
            self.busy = False
            if status != "done":                       # messages queued for a run that stopped go back to the person
                unsent = agent.take_pending()
            self.event("run_end", status=status, summary=summary, unsent=unsent, state=self.state())
            if agent.office_worker:
                worker = agent.office_worker
                mailbox.post(Path(worker['state']) / 'inbox', worker['name'],
                             f"{status}: {summary or agent.meta.get('summary') or 'no reply'}")
        return {"status": status, "summary": summary}

    def cmd_steer(self, cmd: dict[str, Any]) -> Any:          # steer while idle: just a prompt
        return self.cmd_prompt(cmd)

    def cmd_bash(self, cmd: dict[str, Any]) -> Any:
        """A command the person runs themselves (!cmd): its output joins the conversation for the next message."""
        command = str(cmd.get("command") or "").strip()
        if not command:
            raise ValueError("no command")
        agent = self.ensure_agent()
        out = agent.s.out / f"user_{time.strftime('%Y%m%d-%H%M%S')}.txt"
        self.busy = True
        try:
            res = bash.run(command, cwd=agent.workdir, timeout_s=int(cmd.get("timeout_s") or 600), out_path=out,
                           env=agent.shell_env(), login=bool(self.cfg["login_shell"]),
                           max_chars=int(self.cfg["tool_output_max_chars"]))
        except KeyboardInterrupt:
            res = None
        finally:
            self.busy = False
        if res is None:
            return {"output": "[interrupted]", "exit_code": None, "state": self.state()}
        agent.adopt_edits("between runs")
        agent.append({"role": "user", "content": f"I ran a command myself:\n$ {command}\n{res.output}"})
        agent.save()
        return {"output": res.output, "exit_code": res.exit_code, "killed": res.killed, "state": self.state()}

    def cmd_new(self, cmd: dict[str, Any]) -> Any:
        self.close_session()
        return self.state()

    def cmd_resume(self, cmd: dict[str, Any]) -> Any:
        session = Session.open(self.root, cmd.get("session"))
        try:
            agent = self.open_agent(session, model=cmd.get("model"))
        except Exception as exc:
            if os.environ.get('FREELOOP_OFFICE_WORKER') == session.id:
                (session.dir / 'office-start-error').write_text(str(exc))
            raise
        return {"state": self.state(), "history": self.history(), "status": agent.meta.get("status")}

    def cmd_send(self, cmd: dict[str, Any]) -> Any:
        agent = self.agent
        if agent is None:
            raise ValueError("start or resume a session first so the recipient can reply")
        if "from_session" in cmd and cmd["from_session"] != agent.s.id:
            raise ValueError("session changed before sending; nothing queued")
        return {"session": mailbox.send(self.root, cmd.get("session"), cmd.get("text"), sender=agent.s.dir)}

    def cmd_set_web_search(self, cmd: dict[str, Any]) -> Any:
        if type(cmd.get("enabled")) is not bool:
            raise ValueError("enabled must be true or false")
        self.cfg["web_search"] = cmd["enabled"]
        return self.state()

    def cmd_sessions(self, cmd: dict[str, Any]) -> Any:
        rows = []
        agent = self.agent
        for s in reversed(Session.all(self.root)):
            try:
                m = s.read_meta()
            except (OSError, ValueError):
                continue
            if cmd.get("peers"):
                if (agent and s.id == agent.s.id) or (s.dir / "office-worker.json").exists():
                    continue
            elif m.get("status") == "new" and not m.get("turn"):
                continue
            rows.append({"id": s.id, "open": s.is_open(), "status": m.get("status"), "task": m.get("task", ""), "turns": m.get("turn", 0),
                         "cost_usd": m.get("cost_usd", 0), "billing": m.get("billing", "usd"),
                         "model": m.get("model"), "workdir": m.get("workdir"), "updated": s.meta_path.stat().st_mtime})
        return rows

    def cmd_history(self, cmd: dict[str, Any]) -> Any:
        return self.history()

    def history(self) -> list[dict[str, Any]]:
        if self.agent is None:
            return []
        out: list[dict[str, Any]] = []
        questions: set[str] = set()
        for m in self.agent.items:
            role = m.get("role")
            content = m.get("content")
            text = content if isinstance(content, str) else "".join(
                p.get("text", "") for p in content or [] if isinstance(p, dict))
            if role == "user":
                images = sum(1 for p in content if isinstance(p, dict) and p.get("type") in tx.IMAGE_TYPES) \
                    if isinstance(content, list) else 0
                out.append({"role": "user", "text": text, "images": images, "harness": text.startswith("[harness]"),
                            **({"mail": True} if m.get("mail_channel") else {})})
            elif role == "assistant":
                calls = []
                for c in m.get("tool_calls") or []:
                    try:
                        args = json.loads(c["function"].get("arguments") or "{}")
                    except (ValueError, TypeError):
                        args = {}
                    name = c["function"].get("name")
                    if name == decisions.NAME:
                        questions.add(c.get("id"))
                    if name == "bash":
                        args = args if isinstance(args, dict) else {}
                        calls.append({"id": c.get("id"), "command": args.get("command", ""),
                                      "description": args.get("description")})
                    else:
                        calls.append({"id": c.get("id"), "tool": name, "arguments": args})
                out.append({"role": "assistant", "text": text, "tool_calls": calls,
                            "reasoning": str(m.get("reasoning") or "")[-2000:]})
            elif role == "tool":
                out.append({"role": "tool", "id": m.get("tool_call_id"), "content": text if m.get("tool_call_id") in questions else text[-3000:]})
        return out

    def cmd_skills(self, cmd: dict[str, Any]) -> Any:
        catalog = skills.discover(self.root, self.agent.workdir if self.agent else self.workdir)
        return {"skills": [s.command() for s in catalog.entries.values()], "warnings": catalog.warnings}

    def cmd_models(self, cmd: dict[str, Any]) -> Any:
        rows: list[dict[str, Any]] = []
        catalog = self.catalog() or []
        if self.auth.account():
            try:
                for m in backends.chatgpt_models(self.auth, self.root, refresh=bool(cmd.get("refresh"))):
                    info = backends.find_model(catalog, "openai/" + m["slug"]) or {}
                    rows.append({"ref": "chatgpt:" + m["slug"], "label": m["display_name"], "provider": "chatgpt",
                                 "billing": "plan", "context": info.get("context_length"), "available": True})
            except Exception as exc:  # noqa: BLE001
                self.event("warning", text=f"could not list your ChatGPT models: {exc}")
        has_key = bool(os.environ.get(self.cfg["api_key_env"]))
        for m in catalog:
            if "tools" not in (m.get("supported_parameters") or []) or m.get("id", "").endswith(":batch"):
                continue
            p = m.get("pricing") or {}
            try:
                price = (float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6)
            except (KeyError, TypeError, ValueError):
                price = None
            rows.append({"ref": m["id"], "label": m.get("name") or m["id"], "provider": "openrouter",
                         "billing": "usd", "context": m.get("context_length"), "price": price,
                         "available": has_key})
        return rows

    def cmd_set_model(self, cmd: dict[str, Any]) -> Any:
        ref = backends.canonical(str(cmd.get("ref") or ""))
        if not ref:
            raise ValueError("no model")
        b = self.backend(ref, self.agent.meta["uuid"] if self.agent else "")
        if self.agent is not None:
            self.agent.set_backend(b)
        self.model_ref = b.ref
        self._selected_info = b.ref, b.info
        if cmd.get("persist", True):                  # --model on the command line is for this session only
            config.remember(self.root, model=b.ref)
        return self.state()

    def cmd_set_effort(self, cmd: dict[str, Any]) -> Any:
        effort = cmd.get("effort") or None
        if effort not in config.EFFORTS:
            raise ValueError(f"effort must be one of {', '.join(e for e in config.EFFORTS if e)}")
        self.cfg["reasoning_effort"] = effort
        config.remember(self.root, effort=effort)
        if self.agent is not None:
            self.agent.backend.effort_warned = False
            self.agent.meta["reasoning_effort"] = effort
            self.agent.save_meta()
        return self.state()

    def cmd_login(self, cmd: dict[str, Any]) -> Any:
        self.login_cancel.clear()
        self.login = self.auth.begin()
        try:
            self.event("login_url", url=self.login.url)
            acct = self.login.wait(cancelled=self.login_cancel.is_set)
        finally:
            self.login.close()
            self.login = None
        return {"account": acct, "state": self.state()}

    def cmd_logout(self, cmd: dict[str, Any]) -> Any:
        confirmed = self.auth.logout() if self.auth.account() else True
        return {"revoked": confirmed, "state": self.state()}


def _stop(_signo: int, _frame: Any) -> None:
    raise Stopped


def serve(root: Path, cfg: dict[str, Any], workdir: Path | None = None, *, effort: str | None = None) -> int:
    # The protocol owns the real stdout; anything else that prints (a library, a stray print) goes to stderr.
    proto = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _stop)
    server = Server(root, cfg, (workdir or Path.cwd()).resolve(), sys.stdin, proto, effort=effort)
    return server.serve()
