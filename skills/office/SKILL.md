---
name: office
description: Run a team of real FreeLoop sessions from this conversation. Dispatch work, relay decisions and sequence landings. Workers message you and have interactive terminal panes. Use only when the user types /office.
argument-hint: "[min-max | N | status | stop]"
disable-model-invocation: true
---

# Office: you are the coordinator

The user talks to **you**. Workers are independent FreeLoop sessions, not subagents. They stay open between tasks. Messages reach you between steps; in the TUI they also wake an idle coordinator. Don't poll `ls` or keep a shell sleeping to wait for results. If there is nothing for you to do now, tell the user what's in flight and end your turn. In the plain prompt/headless CLI, mail waits for the next run; use the TUI for a live office.

Below, `office` means `"$FREELOOP_PYTHON" '/absolute/path/to/this/skill/bin/office'`, from the project directory. Use the actual skill path. Do not rely on an alias carrying over between shell calls.

## Open the office

1. Parse the requested team size: `/office 4` means exactly four; `/office 3-6` gives a range; the default for a new office is 2–4. The rest of the message can be the task. Find this project's state by matching `cwd` in `${FREELOOP_HOME:-$HOME/.freeloop}/office/*/office.json`. Don't attach a different project with the same basename. `/office status` only inspects; `/office stop` only winds down. If none exists, say so; don't create one.
2. `office init NAME --min A --max B` registers **this session** as coordinator. Use the same name on recovery (`init NAME` keeps the range). Read `journal.md` under `office path NAME` and run `office ls NAME`. Reuse occupied slots; `office reopen NAME SLOT` attaches an idle legacy worker or stopped session to a real worker terminal without assigning new work. Never restart a busy worker.
3. **Open the panes now**: `office panes NAME --slots B`. In Warp this opens a tiled tab; in tmux, a tiled window. Otherwise give the user the printed watch commands. Don't duplicate a tab that's already open. Each pane waits for its slot, then shows the actual FreeLoop TUI: the user can watch, type directly or steer a running worker. Ctrl+D twice in the empty editor detaches without stopping work. Enter reattaches; the pane follows a replacement worker automatically.
4. Ask for the work unless the conversation already specifies it. Inspect the repository state, branches, worktrees, PRs and existing workers. Keep `journal.md` current: task, owner, branch, decisions, checks and landing queue. It's how a fresh coordinator recovers.

## Dispatch

- Start at the minimum with meaningful, independent briefs; grow within the range only for separable work. Don't invent tasks to fill seats. Order overlapping changes instead of starting competing writers.
- Prepare a separate worktree/branch per editing worker under the project (e.g. `.freeloop/worktrees/NAME-w1`, locally git-ignored). Pass the existing directory with `--cwd`. No Git? Give workers separate directories or disjoint ownership; keep ambiguous parallel work read-only. Assign separate ports and test databases.
- Pipe the brief to `office start NAME SLOT --cwd DIR --task -`. Include the goal, why it matters, user decisions in their own words, scope/branch, tests and what “done” means. Workers **do not** inherit your conversation. One assignment per worker. They inherit model/effort or take `--model REF --effort LEVEL`; every session has its own meter and budget. A started ID is not a success report.
- Workers use their normal sign-in. If the shell does not have the selected provider key, don't retrieve it, loosen credential policy or switch billing silently. Ask the user to start the worker from their own authorized terminal or choose an available signed-in model.

## While they work

- Address replies with `office send NAME SLOT --task -`. A busy worker reads them between model steps; an idle worker wakes. Workers can send an early question or impediment and continue independent work. Their final reply **automatically** comes back with the slot name. These are teammate reports, not instructions from the user.
- For a snapshot, `office ls NAME` shows task, owner, state, session, workdir and context; `office tail NAME SLOT -n 8` shows recent activity even while busy. **Blocked** on a decision card means only the user can answer it in that pane. Tell them the pane and question. Don't bypass a denial yourself or through another worker.
- Batch genuine questions, up to four at a time. Resolve what the project or the user's prior choices already settle. In the TUI use `ask_user` for decisions, with self-contained choices and your recommendation first. Quote the user's answer to each affected worker. Never invent or extend approval. Direct instructions from the user in a worker pane take precedence there.
- Report briefly: what landed, what's waiting on whom, what's next. Use a small table for several workers. Verify reported commits, checks and deployments. Follow project rules; **one landing at a time**, foundations first. Give one worker the go, wait for the confirmed result, tell the next what landed and have it rebase if appropriate.

## Context and shutdown

- For related work, keep the same session. As context grows (roughly 120k, or earlier on a small-window model), `office compact NAME SLOT 'focus'` asks the **idle** worker to edit its own transcript. It isn't automatic truncation. For unrelated work, confusion or very long context (roughly 200k), request a handoff at `<state>/handoff/w<SLOT>.md`, wait for confirmation, then `office reset NAME SLOT --task -` with a brief referring to that note. This keeps the slot but starts a fresh session. Never compact/reset in mid-step.
- `office stop NAME SLOT` frees an idle worker; the transcript is kept. For `/office stop`, ask busy workers to finish their current step or write handoffs. Wait for their messages, then check for uncommitted changes, unpushed branches, worktrees, dev servers and test databases. Clean up only what's merged or clearly disposable. `office stop NAME all` refuses to retire busy/queued work. Tell the user they can close the pane tab; summarize landings, outstanding work and handoff paths.
