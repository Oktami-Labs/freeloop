"""freeloop: a FreeHand-style agent (one loop, bash and optional MCP tools, an editable context, a meter) on OpenRouter.

    freeloop "TASK"              run headless: activity on stderr, the final reply on stdout
    freeloop -p - < task.md      the task from stdin
    freeloop                     interactive: the TUI in a terminal (--plain for a simple prompt)
    freeloop -i "TASK"           start with TASK, then keep talking
    freeloop -r [SESSION] [MSG]  resume the latest (or a given) session, optionally with a new message
    freeloop sessions            list sessions
    freeloop send SESSION TEXT   queue a local message (use - for stdin)
    freeloop timeline [SESSION] [-f]   show (or follow) recorded activity
    freeloop models [FILTER]     list the models you can use (OpenRouter, and your ChatGPT plan once signed in)
    freeloop login | logout | whoami   Sign in with ChatGPT to use the models on your plan
    freeloop skills list         list installed skills without contacting a model
    freeloop mcp list            discover configured MCP tools without calling a model
    freeloop rpc                 the JSON-lines protocol the TUI speaks (stdin/stdout)
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from . import __version__, backends, config, mailbox, skills
from .agent import Agent, Stopped
from .auth import USAGE_URL, AuthError, ChatGPTAuth
from .session import Session, SessionError
from .ui import UI

EXIT = {"done": 0, "error": 1, "stopped_max_turns": 3, "stopped_max_cost": 3, "context_full": 3,
        "refused": 4, "interrupted": 130}


def _stop(_signo: int, _frame: Any) -> None:
    raise Stopped


def die(msg: str, code: int = 2) -> int:
    print(f"freeloop: {msg}", file=sys.stderr)
    return code


def cmd_sessions(root: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="freeloop sessions", description="List recent local sessions.")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="include sessions older than the latest 50")
    group.add_argument("--open", action="store_true", help="only sessions held by a process (requires flock)")
    args = ap.parse_args(argv)
    sessions = Session.all(root)
    if not sessions:
        print(f"no sessions in {root / 'sessions'}")
        return 0
    shown = 0
    for s in sessions if args.all or args.open else sessions[-50:]:
        live = s.is_open()
        if args.open and not live:
            continue
        try:
            m = s.read_meta()
        except (OSError, ValueError):
            continue
        shown += 1
        cost = f"${m.get('cost_usd', 0):.2f}" if m.get("cost_known", True) else "$?"
        task = " ".join(str(m.get("task") or "").split())[:70]
        marker = " · open" if live else ""
        print(f"{s.id}{marker}  {m.get('status', '?'):<17} {m.get('turn', 0):>4} turns {cost:>8}  {m.get('model', '')}  {task}")
    if not shown:
        print("No matching sessions.")
    return 0


def cmd_send(root: Path, argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="freeloop send", description="Queue a message for another local session.")
    ap.add_argument("session", help="session ID or unique prefix/suffix (see `freeloop sessions`)")
    ap.add_argument("message", nargs="+", help="message text, or '-' to read stdin")
    args = ap.parse_args(argv)
    try:
        text = sys.stdin.read(mailbox.MAX_MESSAGE + 1) if args.message == ["-"] else " ".join(args.message)
        origin = os.environ.get("FREELOOP_SESSION")
        target = mailbox.send(root, args.session, text, sender=Path(origin) if origin else None)
    except (ValueError, OSError, SessionError) as exc:
        return die(str(exc))
    print(f"Message queued for {target}.")
    return 0


def cmd_models(root: Path, cfg: dict[str, Any], query: list[str]) -> int:
    q = " ".join(query).lower()
    auth = ChatGPTAuth(root)
    if auth.account():
        try:
            for m in backends.chatgpt_models(auth, root, refresh=True):
                ref = f"chatgpt:{m['slug']}"
                if not q or q in ref.lower():
                    print(f"{ref:<48} {'':>9}      ChatGPT plan  ({m['display_name']})")
        except Exception as exc:  # noqa: BLE001
            print(f"(could not list your ChatGPT models: {exc})", file=sys.stderr)
    data = backends.openrouter_catalog(cfg, root, refresh=True)
    if data is None:
        return die("could not load the OpenRouter model list", 1)
    for m in sorted(data, key=lambda m: m.get("id", "")):
        if "tools" not in (m.get("supported_parameters") or []) or (q and q not in m.get("id", "").lower()):
            continue
        p = m.get("pricing") or {}
        try:
            price = f"${float(p['prompt']) * 1e6:.2f}/${float(p['completion']) * 1e6:.2f} per M"
        except (KeyError, TypeError, ValueError):
            price = ""
        img = "img" if "image" in ((m.get("architecture") or {}).get("input_modalities") or []) else "   "
        print(f"{m['id']:<48} {int(m.get('context_length') or 0):>9,} ctx  {img}  {price}")
    return 0


def cmd_mcp(cfg: dict[str, Any], argv: list[str]) -> int:
    from . import mcp
    ap = argparse.ArgumentParser(prog="freeloop mcp", description="Inspect configured MCP servers.")
    ap.add_argument("action", choices=["list"])
    ap.add_argument("-C", "--workdir", type=Path, default=Path.cwd())
    args = ap.parse_args(argv)
    if not cfg["mcp_servers"]:
        print("No MCP servers configured (mcp_servers in config.json).")
        return 0
    previous = {sig: signal.signal(sig, _stop) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        with mcp.connect(cfg["mcp_servers"], args.workdir.resolve()) as tools:
            for server in cfg["mcp_servers"]:
                names = [name for name, tool in tools.items() if tool.server == server]
                print(f"{server}: {', '.join(names) or '(no tools)'}")
    except mcp.MCPError as exc:
        return die(str(exc), 1)
    except (KeyboardInterrupt, Stopped):
        return 130
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return 0


def cmd_login(root: Path) -> int:
    import threading
    import webbrowser
    auth = ChatGPTAuth(root)
    try:
        login = auth.begin()
    except AuthError as exc:
        return die(str(exc), 1)
    print("Sign in with ChatGPT to use the models on your plan. Opening your browser…", file=sys.stderr)
    print(f"\n  {login.url}\n", file=sys.stderr)
    print("If the browser cannot reach this machine, paste the address it ends on here and press Enter.",
          file=sys.stderr)
    webbrowser.open(login.url)
    if sys.stdin.isatty():
        threading.Thread(target=lambda: login.submit(sys.stdin.readline()), daemon=True).start()
    try:
        acct = login.wait()
    except AuthError as exc:
        return die(str(exc), 1)
    except KeyboardInterrupt:
        login.close()
        return die("sign-in cancelled", 130)
    print(f"(◕‿◕) signed in as {acct.get('email') or 'your ChatGPT account'}. Models: `freeloop models chatgpt`. "
          f"Usage: {USAGE_URL}", file=sys.stderr)
    return 0


def cmd_logout(root: Path) -> int:
    if not ChatGPTAuth(root).account():
        print("not signed in to ChatGPT", file=sys.stderr)
        return 0
    confirmed = ChatGPTAuth(root).logout()
    print("signed out" + ("" if confirmed else "; the service did not confirm revoking the sign-in, so you can also "
                          "disconnect freeloop in ChatGPT settings"), file=sys.stderr)
    return 0


def cmd_whoami(root: Path, cfg: dict[str, Any]) -> int:
    acct = ChatGPTAuth(root).account()
    print(f"ChatGPT:    {('signed in as ' + str(acct.get('email'))) if acct else 'not signed in (freeloop login)'}")
    print(f"OpenRouter: {cfg['api_key_env']} is {'set' if os.environ.get(cfg['api_key_env']) else 'not set'}")
    print(f"default model: {default_model(root, cfg)}")
    return 0


def default_model(root: Path, cfg: dict[str, Any]) -> str:
    """The model of new sessions: the last one picked with /model, else config.json's."""
    return str(config.remembered(root).get("model") or cfg["model"])


def tui_entry() -> Path | None:
    """The built TUI ($FREELOOP_TUI, or tui/dist/main.js next to the package source), if node can run it."""
    import shutil
    here = Path(os.environ.get("FREELOOP_TUI") or Path(__file__).resolve().parents[2] / "tui" / "dist" / "main.js")
    return here if here.is_file() and shutil.which("node") else None


# These flags apply to the model loop, including when it lives in the TUI's RPC subprocess.
RUN_LIMITS = (("--max-turns", "max_turns", "max_turns"), ("--max-cost", "max_cost", "max_cost_usd"),
              ("--bash-timeout", "bash_timeout", "bash_timeout_s"))


def add_run_options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--max-turns", type=int, help="stop after this many model calls in this run")
    ap.add_argument("--max-cost", type=float, help="stop once the session has cost this many USD")
    ap.add_argument("--bash-timeout", type=int, help="seconds a command runs when the model does not say")
    ap.add_argument("-e", "--effort", choices=[e for e in config.EFFORTS if e], help="reasoning effort")


def apply_run_options(cfg: dict[str, Any], args: argparse.Namespace) -> None:
    if args.web_search is not None:
        cfg["web_search"] = args.web_search
    for _, dest, key in RUN_LIMITS:
        value = getattr(args, dest)
        if value is not None:
            cfg[key] = value
    config.check(cfg)


def launch_tui(args: argparse.Namespace, task: str | None) -> int:
    entry = tui_entry()
    assert entry is not None
    env = dict(os.environ)
    core = [sys.executable, "-m", "freeloop", "rpc"]
    for flag, dest, _ in RUN_LIMITS:
        if (value := getattr(args, dest)) is not None:
            core.extend([flag, str(value)])
    if args.effort:
        core.extend(["--effort", args.effort])
    if args.web_search is not None:
        core.append("--web-search" if args.web_search else "--no-web-search")
    env["FREELOOP_HOME"] = str(config.home().resolve())
    env["FREELOOP_CORE"] = json.dumps(core)
    argv = ["node", str(entry)]
    if args.resume:
        argv += ["--resume", args.resume]
    if args.model:
        argv += ["--model", args.model]
    if task:
        argv += ["--prompt", task]
    if args.workdir:
        try:
            os.chdir(Path(args.workdir).resolve())
        except OSError as exc:
            return die(f"could not use working directory {args.workdir}: {exc.strerror}")
    os.execvpe("node", argv, env)
    return 0  # not reached


def web_search_option(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--web-search", action=argparse.BooleanOptionalAction, default=None,
                    help="allow provider-hosted web search (OpenRouter search can cost extra)")


def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="freeloop", description="A FreeHand-style agent on OpenRouter: one loop, bash and optional "
                                 "MCP tools, a context the model edits itself, and a meter.",
                                 epilog="Also: `freeloop sessions`, `freeloop send SESSION TEXT`, `freeloop timeline [SESSION] [-f]`, `freeloop models [FILTER]`, `freeloop mcp list`. Settings: "
                                 "~/.freeloop/config.json.")
    ap.add_argument("task", nargs="*", help="the task (headless unless -i); '-' reads it from stdin")
    ap.add_argument("-p", "--print", dest="ptask", metavar="TASK", help="the task, headless ('-' for stdin)")
    ap.add_argument("-i", "--interactive", action="store_true", help="keep the conversation going after the reply")
    ap.add_argument("-r", "--resume", nargs="?", const="latest", metavar="SESSION",
                    help="continue the latest session, or the one given (id or unique prefix/suffix)")
    ap.add_argument("-m", "--model", help="OpenRouter model id (see `freeloop models`)")
    add_run_options(ap)
    ap.add_argument("-C", "--workdir", help="where commands run (default: the current directory)")
    ap.add_argument("--json", action="store_true", help="headless: print a JSON result instead of the reply")
    ap.add_argument("-v", "--verbose", action="store_true", help="show each command next to its description")
    ap.add_argument("--plain", action="store_true", help="interactive without the TUI (a simple line prompt)")
    web_search_option(ap)
    ap.add_argument("--version", action="version", version=f"freeloop {__version__}")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = config.home().resolve()
    if argv[:1] == ["send"]:
        return cmd_send(root, argv[1:])
    if argv[:1] == ["skills"]:
        ap = argparse.ArgumentParser(prog="freeloop skills")
        ap.add_argument("action", choices=["list"], nargs="?", default="list")
        ap.add_argument("-C", "--workdir", type=Path, default=Path.cwd())
        opts = ap.parse_args(argv[1:])
        print(skills.discover(root, opts.workdir).listing())
        return 0
    if argv[:1] == ["timeline"]:
        from . import timeline
        return timeline.run(root, argv[1:])
    try:
        cfg = config.load(root)
    except config.ConfigError as exc:
        return die(str(exc))
    if argv[:1] == ["sessions"]:
        return cmd_sessions(root, argv[1:])
    if argv[:1] == ["mcp"]:
        return cmd_mcp(cfg, argv[1:])
    if argv[:1] == ["models"]:
        return cmd_models(root, cfg, argv[1:])
    if argv[:1] == ["login"]:
        return cmd_login(root)
    if argv[:1] == ["logout"]:
        return cmd_logout(root)
    if argv[:1] == ["whoami"]:
        return cmd_whoami(root, cfg)
    if argv[:1] == ["rpc"]:
        from .rpc import serve
        ap = argparse.ArgumentParser(prog="freeloop rpc")
        add_run_options(ap)
        web_search_option(ap)
        rpc_args = ap.parse_args(argv[1:])
        try:
            apply_run_options(cfg, rpc_args)
        except config.ConfigError as exc:
            return die(str(exc))
        return serve(root, cfg, effort=rpc_args.effort)
    args = parse(argv)
    try:
        apply_run_options(cfg, args)  # validate before replacing the process with a TUI
    except config.ConfigError as exc:
        return die(str(exc))

    task: str | None = args.ptask if args.ptask is not None else (" ".join(args.task) if args.task else None)
    if task == "-":
        task = sys.stdin.read()
    if task is not None and not task.strip():
        return die("the task is empty")
    # `freeloop` alone talks; `freeloop -r` alone continues an unfinished run headless; -i always talks
    interactive = args.interactive or (task is None and not args.resume)
    if interactive and not args.plain and sys.stdin.isatty() and sys.stdout.isatty() and tui_entry():
        return launch_tui(args, task)

    with ExitStack() as locks:
        try:
            return run_local(args, root, cfg, task, interactive, locks)
        except SessionError as exc:
            return die(str(exc))


def run_local(args: argparse.Namespace, root: Path, cfg: dict[str, Any], task: str | None,
              interactive: bool, locks: ExitStack) -> int:
    # ---- the session and its settings ---------------------------------------------------------------------------- #
    try:
        if args.resume:
            session = Session.open(root, None if args.resume == "latest" else args.resume)
            locks.enter_context(session.lock())  # from the first metadata read through the last write
            meta = session.read_meta()
            if args.workdir and Path(args.workdir).resolve() != Path(meta["workdir"]):
                return die(f"session {session.id} works in {meta['workdir']}; --workdir cannot change it")
            cfg["model"] = args.model or meta.get("model") or default_model(root, cfg)
            cfg["reasoning_effort"] = args.effort or meta.get("reasoning_effort", cfg["reasoning_effort"])
        else:
            workdir = Path(args.workdir or os.getcwd()).resolve()
            if not workdir.is_dir():
                return die(f"working directory {workdir} does not exist")
            cfg["model"] = args.model or default_model(root, cfg)
            cfg["reasoning_effort"] = args.effort or config.remembered(root).get("effort") or cfg["reasoning_effort"]
            session = None
        config.check(cfg)
    except config.ConfigError as exc:
        return die(str(exc))

    catalog = backends.openrouter_catalog(cfg, root)
    try:
        backend = backends.make(cfg, root, cfg["model"], catalog, "")
    except backends.BackendError as exc:
        return die(str(exc))
    cfg["model"] = backend.ref

    if session is None:
        session = Session.create(root, workdir, cfg["model"], cfg["reasoning_effort"])
        locks.enter_context(session.lock())
    meta = session.read_meta()
    if (args.resume and task is None and not interactive and meta.get("status") in ("done", "new")
            and not mailbox.Mailbox(session).deliverable()):
        return die(f"session {session.id} has nothing left to do; give a message to continue it")
    if (meta.get("model"), meta.get("reasoning_effort")) != (cfg["model"], cfg["reasoning_effort"]):
        meta["model"], meta["reasoning_effort"] = cfg["model"], cfg["reasoning_effort"]
        session.write_meta(meta)

    if backend.provider == "openrouter":
        backend.client.session_id = meta["uuid"]
    ui = UI(interactive, args.verbose)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _stop)
    ui.line(ui.dim(f"freeloop · session {session.id} · {cfg['model']}"
                   f"{' · effort ' + cfg['reasoning_effort'] if cfg['reasoning_effort'] else ''} · {meta['workdir']}"))
    ui.line(ui.dim(f"transcript: {session.transcript}"))

    try:
        agent = Agent(cfg, session, backend, root, ui)
        if interactive:
            if args.resume and meta.get("status") not in ("done", "new"):
                ui.line(f"the previous run ended: {meta.get('status')} ({meta.get('summary', '')[:200]}); "
                        "say 'continue' to pick it up")
            return interact(agent, ui, task)
        try:
            status, summary = agent.run(task, interactive=False)
        except (KeyboardInterrupt, Stopped):
            ui.line(f"interrupted; resume with: freeloop -r {session.id}")
            return EXIT["interrupted"]
        report(ui, agent, status, summary, args.json)
        return EXIT.get(status, 1)
    except Stopped:
        ui.line(f"stopped; resume with: freeloop -r {session.id}")
        return EXIT["interrupted"]


def report(ui: UI, agent: Agent, status: str, summary: str, as_json: bool) -> None:
    m = agent.meta
    if as_json:
        print(json.dumps({"status": status, "summary": summary, "session": agent.s.id, "session_dir": str(agent.s.dir),
                          "turns": m["turn"], "cost_usd": m["cost_usd"] if m.get("cost_known", True) else None,
                          "input_tokens": m["input_tokens"], "output_tokens": m["output_tokens"]}, ensure_ascii=False))
        return
    cost = f"${m['cost_usd']:.2f}" if m.get("cost_known", True) else "cost unknown"
    if agent.backend.billing == "plan":
        cost = f"{agent.backend.provider} plan"
    if status == "done":
        print(summary)
        ui.line(ui.dim(f"done · {m['turn']} turns · {cost} · session {agent.s.id}"))
    else:
        ui.line(f"{status}: {summary}")
        ui.line(ui.dim(f"{m['turn']} turns · {cost} · resume with: freeloop -r {agent.s.id}"))


def interact(agent: Agent, ui: UI, first: str | None) -> int:
    try:
        import readline  # noqa: F401 -- line editing and history for input()
    except ImportError:
        pass
    ui.line(ui.dim("type a message; /exit to quit, /status for the meter; Ctrl-C stops the model's turn"))
    pending: str | None = first
    while True:
        if pending is None:
            try:
                text = input("\n› ")
            except (EOFError, KeyboardInterrupt):
                print(file=sys.stderr)
                return 0
            if not text.strip():
                continue
            if text.strip() in ("/exit", "/quit"):
                return 0
            if text.split(maxsplit=1)[0] == "/send":
                parts = text.split(maxsplit=2)
                if len(parts) != 3:
                    ui.line("usage: /send SESSION MESSAGE (find IDs with freeloop sessions)")
                    continue
                try:
                    sid = mailbox.send(agent.root, parts[1], parts[2], sender=agent.s.dir)
                    ui.line(f"Message queued for {sid}.")
                except (ValueError, OSError, SessionError) as exc:
                    ui.line(str(exc))
                continue
            if text.strip() == "/skills":
                ui.line(skills.discover(agent.root, agent.workdir).listing())
                continue
            if text.strip() == "/status":
                ui.line(agent.status_line().removeprefix("[harness] "))
                continue
            pending = text
        try:
            status, summary = agent.run(pending, interactive=True)
        except KeyboardInterrupt:
            ui.line(ui.dim("[interrupted]"))
            pending = None
            continue
        pending = None
        if status != "done":
            ui.line(f"{status}: {summary}")
