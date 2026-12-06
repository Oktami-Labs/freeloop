# freeloop field guide

[Quick start and philosophy](../README.md) · [Release notes](https://github.com/Oktami-Labs/freeloop/releases)

| FreeHand element | In freeloop |
|---|---|
| ~200-word prompt with no rules | `src/freeloop/prompt.md`: FreeHand's prompt, with the Chat Completions image format |
| One tool, `bash(command, timeout_s?)` | The same, plus an optional `description` shown to you. Each command runs in its own process group, and the whole group is killed on timeout. |
| The model sets its own timeouts and can detach jobs | `timeout_s` from 1 s to 24 h; the default is 120 s. Output goes to a file, so `nohup … &` returns immediately. |
| Editable context in `transcript.json` | The model edits it with bash. Each edit is validated, archived, then adopted. A broken edit is refused with the reason. If the API rejects an edited conversation, the unedited one is restored. |
| A one-line meter each turn | `[harness] turn N \| context X / window tokens \| total in … (cached …) out … \| $cost \| min elapsed` |
| Stop when a reply has no tool call | The same, with `max_turns` and `max_cost_usd` budgets |
| Native images | The model adds an `image_url` part to the transcript and sees it on the next turn. This is offered only if the model takes images. |

## Setup

For the prebuilt package, follow the [quick start](../README.md#first-loop). To develop or enable optional Python dependencies from source:

```sh
cd freeloop
uv tool install --editable .                 # puts `freeloop` on PATH (or prefix commands with `uv run`)
npm --prefix tui ci && npm --prefix tui run build   # the TUI; needs Node 22.19+

export OPENROUTER_API_KEY=sk-or-...          # https://openrouter.ai/keys, and/or:
freeloop login                               # Sign in with ChatGPT to use your plan's models
freeloop
```

The default agent uses only the Python standard library (3.10+). The TUI is TypeScript on
[pi-tui](https://github.com/earendil-works/pi). Without a built TUI, or with `--plain`, `freeloop` falls back to a
plain line prompt.

## Models and sign-in

A model is named by a reference:

| Reference | Billed to | Example |
|---|---|---|
| an OpenRouter id | your OpenRouter credits, per token | `anthropic/claude-opus-5.5`, `google/gemini-4-neon`, `openai/gpt-6.2-astra` |
| `chatgpt:<slug>` | your ChatGPT plan, no per-token cost | `chatgpt:gpt-6.2-astra` |

`freeloop models` lists both kinds: the ChatGPT models your plan offers come first once you are signed in. The
model in use comes from `-m`, else the last one you picked in the TUI (`~/.freeloop/state.json`), else `model` in
the config.

**ChatGPT plan.** `freeloop login` uses OpenAI's
[Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) for open-source
local apps. It opens your browser and listens on `127.0.0.1:1455` for the redirect. If the browser can't reach
it (over SSH, say), paste the URL the browser ended on. The first sign-in registers freeloop as an app on your
account. Tokens are stored in `~/.freeloop/auth.json` (mode 0600) and renewed automatically; `freeloop logout`
revokes them. Usage counts against the same limits as ChatGPT and Codex; check it at
<https://chatgpt.com/settings/usage>. When you hit the limit, freeloop stops the run and says so instead of
retrying. Requests go to OpenAI with `store: false`.

**Claude and Gemini subscriptions** are not supported. Anthropic's terms allow Claude Pro/Max sign-in only in
Claude's own apps, and Google's terms for Gemini CLI forbid using its sign-in from other tools. Both families are
available through OpenRouter.

### Web search

In the TUI, type `/web on`, then ask a question that needs current sources. `/web` shows the setting;
`/web off` turns it off. From the shell:

```sh
freeloop --web-search "Check the latest Python release against python.org and cite the release notes."
```

This enables the provider's **on-demand** tool, not a search on every turn. No separate search key, scraper or
browser is needed. It is off by default. Set `"web_search": true` in `config.json` for a persistent default;
`--web-search`, `--no-web-search` and the TUI switch apply only to this launch.

- **ChatGPT:** the Responses API's hosted `web_search` tool. Availability depends on your model, account and
  workspace policy ([OpenAI limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations/)).
- **OpenRouter:** [`openrouter:web_search`](https://openrouter.ai/docs/guides/features/server-tools/web-search),
  alongside the usual local tools. Searches can incur **additional OpenRouter charges**. Freeloop requests a
  three-step server-tool limit per request. Provider-reported costs include search; if no cost is reported
  with search enabled, the meter marks it unknown rather than guessing from token prices.

Queries may go to the provider's search partners. Don't put secrets in them. Returned HTTP(S) citation links
are kept with the answer in the TUI, headless output and resumed history. If a provider rejects search,
Freeloop reports the error; it doesn't silently switch accounts or billing routes.

### Image input

Drag a local file into the composer, type a question, and press Enter. freeloop includes the **absolute path** in the user message on every model. Models with vision also receive pixels as native input (`image_url` on OpenRouter, `input_image` on ChatGPT). Known text-only models receive only paths. When capabilities are unknown, freeloop tries native input; if the provider rejects the image it warns and retries without pixels.

Quoted paths, shell-escaped spaces and local `file://` URLs work. If the terminal types the drop as ordinary text, submit the path(s) *alone* to stage them first; a second Enter sends. Filenames mentioned in a sentence aren't automatically uploaded. Ctrl+V attaches clipboard pixels and saves them privately in the session on send, so the model still gets a real path. Ctrl+X removes the last staged attachment; Ctrl+C clears the draft. A busy run won't silently consume an image as a text steer.

Up to four images per draft, 4 MiB each. Native formats are PNG, JPEG, GIF and WebP. An unsupported, oversized, unreadable or symlinked dropped file falls back to its path with a warning. Nothing fetches a remote URL. Native pixels and captions are retained in the session transcript: only attach images you intend to share with your selected provider.

### Image generation

OpenAI’s [ChatGPT token-sharing route](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
accepts image **input**, but does not support the hosted image-generation tool. To let a model generate pictures,
opt into Freeloop’s `generate_image` function with a separate **OpenAI Platform API key** before starting Freeloop:

```sh
export FREELOOP_IMAGE_API_KEY="$OPENAI_API_KEY"  # if your Platform key is already in OPENAI_API_KEY
```

This works with ChatGPT and OpenRouter tool-calling models. It sends the image prompt (not your conversation or
ChatGPT token) to OpenAI’s Images API, requests one PNG, and returns a local link in the session’s `out/` directory.
Image requests incur **separate Platform charges** not included in the plan or session cost meter. The tool is off
without the dedicated variable, is disabled when `max_cost_usd` is set, and does not automatically retry image requests.
Unset `FREELOOP_IMAGE_API_KEY` to opt out. Set secrets in your launch environment, not in chat or `AGENTS.md`.

## The TUI

`freeloop` in a terminal opens it. `freeloop -r -i [SESSION]` opens it on an earlier session, and
`freeloop -i "TASK"` starts with a task. The conversation fills the terminal from the first frame;
only history scrolls, so the activity line, editor and footer stay put while output streams.
In Warp (and other terminals with application titles), the tab shows the project and session ID,
not your prompt. Freeloop saves/restores the previous title when the terminal supports a title stack.

- The footer uses little typeset expressions: `(•‿•)` ready, `(·_·)?` thinking, `(ง•̀_•́)ง` working, and `(ᵔ‿ᵔ)✧` finished. They stay still between state changes and give up space on a narrow terminal. Read the activity line for the actual status; no face stands for an approval or a charge.
- Your messages have a blue-gray background, and `▌ Reply` marks the newest completed assistant reply in live
  and resumed history. Older text keeps its contrast; live tool steps still show as they happen.
- A **Decision needed** card means the model is waiting for you. For single choice (including yes/no),
  the recommended option or first option is highlighted; use ↑/↓ or click to move, Enter to confirm.
  For **select all that apply**, Space or a click toggles a checkbox; Enter sends the checked options and any
  additional text you typed. No boxes start checked. You can **just type or paste** a different answer in
  either mode, and a text-only question opens directly on the answer line. Moving focus never submits.
  Esc lets you inspect chat without answering; Ctrl+R reopens the card with your choices and draft intact.
  Ctrl+C in the card stops the run. There are no model calls while waiting. The confirmed answer stays in
  history. Headless runs, the plain prompt and coordinator-dispatched workers can still ask in ordinary text.
- Type and press Enter. While the agent works, Enter **steers** it: the message is read before its next step. Esc
  stops the current step; a message queued for a stopped run comes back into the editor.
- **F1** or `/help` opens a searchable field guide to commands, shortcuts and installed skills. Enter can stage a command in an empty editor; it does not execute it or replace a draft. In pickers, **Ctrl+U** clears the filter.
- **Ctrl+↑ / Ctrl+↓** jumps to the previous or next user message. Scroll with the wheel or PgUp/PgDn. Ctrl+End follows the latest output again; Ctrl+Shift+F searches history.
- Click in the draft to move the caret, including on wrapped lines. Drag to select and copy text;
  double-click selects a word and triple-click selects a line. Esc dismisses a selection without stopping a run.
- Click a Markdown document link or standalone image caption to open it. For Warp’s native Cmd-click, relative
  paths are rendered as absolute `file://` links based on the **session’s** working directory (also on resume).
  If your terminal doesn't handle clicks, use `/open site/public/mark.svg`. Web links and common document/image
  formats are supported; scripts and arbitrary URI schemes are not.
- Each agent step (a thought or a tool call) takes one line while the agent works. A failure shows its status and last
  diagnostic. When a run finishes, each stretch of steps between two messages folds into a single line such as
  `✓ 14 steps  inspect files · run tests · …`, with a failure count if any failed. On resume, finished runs come
  back folded and an unfinished run keeps its last steps open. Ctrl+O unfolds everything and shows commands and output.
  `!command` runs a command yourself. Its output goes to the agent with your next message.
- `@path` mentions a file (Tab completes). Drop a local image to attach it. Ctrl+V attaches clipboard pixels; Ctrl+X removes the last attachment. See [image input](#image-input). Ctrl+G writes the message
  in `$EDITOR`.
- `/model` (Ctrl+L) shows available frontier suggestions (Astra on your plan first, then OpenRouter
  Astra, Opus 5.5 and Gemini 4 Neon). Type to search the **whole** tool-capable catalog, or use `/model REF`.
  After switching, choose the reasoning effort; Esc keeps the current setting. Models known not to support
  effort skip this step. `/effort` reopens it and Shift+Tab cycles levels.
- `/login`, `/logout`, `/new`, `/resume`, `/copy`, `/export`,
  `/transcript` (edit the transcript yourself; the agent picks up your edits), `/thinking` (Ctrl+T), `/tools`
  (Ctrl+O expands command output), `/help`, `/quit` (Ctrl+D, or Ctrl+C twice).
- The footer shows the directory and git branch, the session, the model and effort, context use, and the cost
  (or "plan"). Runs longer than 30 seconds ring the terminal bell when they finish.

The TUI runs the agent as a child process (`freeloop rpc`, JSON lines on stdin/stdout, documented in
`src/freeloop/rpc.py`) and logs that process's stderr to `~/.freeloop/tui.log`. If the TUI dies, the agent stops
the running command and saves the session.

## Use

```sh
freeloop "TASK"                 # headless: activity on stderr, the final reply on stdout
freeloop -p - < task.md         # the task from stdin
freeloop --json "TASK"          # a JSON result: status, summary, session, turns, cost, tokens
freeloop                        # the TUI (in a terminal); --plain for a line prompt
freeloop -i "TASK"              # start with TASK, then keep talking
freeloop -r                     # continue the latest unfinished run (interrupted, error, budget)
freeloop -r 3f9a "next step"    # continue a given session with a new message
freeloop sessions               # list sessions
freeloop timeline               # show the latest session’s activity, in order
freeloop timeline 3f9a -f       # follow a session from a second terminal
freeloop mcp list               # discover configured MCP tools without contacting a model provider
freeloop models claude          # models you can use (ChatGPT plan, then OpenRouter), with context and prices
freeloop login | logout | whoami
```

Options: `-m MODEL`, `-e low|medium|high|xhigh|max`, `-C WORKDIR`, `--max-turns N`, `--max-cost USD`,
`--bash-timeout S`, `-v` (show each command).

Exit codes: 0 done, 1 error, 2 usage or setup problem, 3 budget or context full (resumable), 4 refused by the
provider's content filter, 130 interrupted (resumable).

## Settings

Settings go in `~/.freeloop/config.json` (or `$FREELOOP_HOME/config.json`). Every key is optional. A misspelled
key or a bad value stops freeloop with a message; it never falls back to a guess.

```json
{
  "model": "anthropic/claude-opus-5.5",
  "reasoning_effort": "high",
  "provider": {"order": ["anthropic"], "allow_fallbacks": true},
  "max_cost_usd": 20,
  "bash_timeout_s": 120,
  "tool_output_max_chars": 40000
}
```

All keys and their defaults are in `src/freeloop/config.py`. The ones you are most likely to change:

- `model`, `reasoning_effort`: a model reference (see Models and sign-in). The effort is sent only if the model
  supports that level.
- `provider`, `request_extra`: OpenRouter provider routing, and any extra request fields. Fields in
  `request_extra` override what freeloop sets.
- `max_turns`, `max_cost_usd`: `max_turns` is counted per run, and headless runs default to 1000. `max_cost_usd`
  covers the whole session and is checked before each metered model call. If prior billed usage has unknown
  cost, an explicit cap stops the next metered call, including after resume. Check the provider's usage
  before continuing. ChatGPT plan calls do not add metered spend and can still run.
- `request_max_retries`, `retry_budget_s`, `stream_idle_timeout_s`: control retries (see Failure handling).
- `pass_api_key_to_shell`: false by default, so commands never see your OpenRouter key.
- `login_shell`: true runs commands with `bash -lc`.

Optional files:

- At the start of each run, Freeloop adds `$FREELOOP_HOME/AGENTS.md` (normally `~/.freeloop/AGENTS.md`), then
  instructions from the nearest Git root through the session working directory, to the system prompt. In a non-Git
  directory it loads the working directory’s file. `agents.md` is a fallback when `AGENTS.md` is absent. More
  specific project instructions take precedence. The agent is told to check deeper scopes before working there;
  unrelated subtrees are not preloaded. This is model guidance, not shell enforcement.
- `~/.freeloop/prompt.md` replaces the built-in prompt. Keep the `{transcript_path}` and `{image_sentence}`
  placeholders. `{tools_sentence}` describes the available tools.

## Interactive startup

`--max-turns`, `--max-cost`, `--bash-timeout`, and `-e` are forwarded to the TUI core as launch settings, without changing your saved preferences. A startup task isn't sent if its requested model or session can't be opened. Resuming never silently switches providers: sign in to the saved provider or explicitly choose a model with `freeloop -i -r SESSION -m MODEL`.

## Skills

A skill is a directory containing `SKILL.md` and optionally scripts, references or templates. Install a trusted
skill under `$FREELOOP_HOME/skills/<name>/` (default `~/.freeloop/skills/`). Project skills live under
`.freeloop/skills/<name>/`, searched from the nearest Git root through the session working directory, or just
that directory outside Git. The most specific valid definition of a name wins; built-in commands are reserved.

```markdown
---
name: review
description: Review a change against the project's release checklist.
argument-hint: "[branch]"
---
Read checklist.md beside this file, then review the branch the user named.
```

FreeLoop reads a small frontmatter subset: top-level `name` (lowercase slug matching the folder), `description`,
optional `argument-hint` and `disable-model-invocation: true|false`. Plain or quoted strings and indented
continuations (including folded descriptions) are accepted; the header must fit in 16 KiB. No YAML runtime,
hooks, shell interpolation or automatic script execution. A malformed skill is skipped with a diagnostic in the
listing. Only names, descriptions and file paths for model-invocable skills enter the normal system prompt.
The model can read the relevant file with bash. A manual-only skill stays out of that index.

`/skills` lists skills in the TUI and plain prompt; in the TUI it also refreshes slash completion. From a shell,
`freeloop skills list [-C DIR]` works offline, without opening a session. Type `/review main` (or run
`freeloop '/review main'`) to load the full file for that request. Arguments stay in your literal message;
the skill text and its source path are separate transcript context, not part of your visible message.
Definitions are rediscovered at run start. Only install/use skills from projects and authors you trust: their
instructions go to your model provider, and their scripts, if run, have normal shell access.

### Office

`skills/office/` is the optional freeloop team workflow. From a source checkout, install in a new home as follows. For an npm global installation, use `$(npm root -g)/@oktami-labs/freeloop/skills/office` as the copy source instead. Do not overwrite an existing adaptation:

```sh
dest="${FREELOOP_HOME:-$HOME/.freeloop}/skills"
mkdir -p "$dest" && test ! -e "$dest/office" && cp -R skills/office "$dest/office"
freeloop skills list
```

Start **a new FreeLoop TUI** and type `/office 2-4` with a task. The coordinator opens a tiled Warp tab or tmux window,
assigns briefs, collects decisions and sequences landings. `/office status` inspects; `/office stop` winds down.
Each slot hosts the actual FreeLoop TUI on a detached terminal, not a read-only timeline. Click into a worker and
type normally, even while it works. Ctrl+D twice in an empty editor detaches; Enter reattaches. Closing the pane
doesn't kill the worker. Elsewhere, `panes` prints one `watch` command per slot.

Office needs Unix, the built FreeLoop TUI, and **tmux or GNU screen** to host the workers (including in Warp).
Workers use normal FreeLoop auth and separate session budgets. The helper doesn't bypass the shell API-key policy.
Worker mail is local, durable and attributed. It reaches a busy session between model calls and wakes an idle TUI;
there are no model requests just to check for mail. Plain/headless coordinators read mail on their next run.
A new coordinator can `init` the same office and collect unread messages. `reopen` brings an idle worker from
the old headless port into a native pane without changing its session ID or running a new task. No Claude Code
runtime is used. Stopping a native worker waits for its terminal and session lock before freeing the
slot; it does not forcibly unlock a session held by another writer. Installing/listing the skill does not start anything.

## MCP tool servers

Freeloop can **use tools from** [Model Context Protocol](https://modelcontextprotocol.io/) servers. This is a
client, not a way to expose freeloop's shell as a server. MCP is off by default. To enable it, install the
optional SDK (`uv tool install --editable '.[mcp]'`, or use `uv run --extra mcp freeloop …` from this checkout)
and add `mcp_servers` to your freeloop config. Choose either transport, or use both; replace the example paths
and URL with servers you trust:

```json
{
  "mcp_servers": {
    "local_docs": {
      "command": "/absolute/path/to/docs-server",
      "args": ["--stdio"],
      "env": {"DOCS_DIR": "/absolute/path/to/docs"}
    },
    "catalog": {
      "url": "https://catalog.example.org/mcp",
      "headers": {"Authorization": "Bearer ${CATALOG_TOKEN}"},
      "timeout_s": 30
    }
  }
}
```

- **stdio:** `command` is an executable, not a shell command line. Each `args` entry is one literal argument.
  The process runs in the session's working directory, with the SDK's minimal inherited environment (on Unix:
  `HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `USER`) plus explicit `env` values. It does not get the whole shell
  environment or freeloop's provider credentials automatically. Stdout is the MCP channel; server logs go to stderr.
- **Streamable HTTP:** `url` is the MCP endpoint, not a legacy SSE endpoint. Use HTTPS for remote credentials.
  `headers` and stdio `env` values support `${VARIABLE}` references; a missing variable is an error. Arguments,
  executable names and URLs are not interpolated. No automatic OAuth login or forwarding of model-provider tokens.
- **Scope and lifetime:** At the first model call of each run, freeloop connects to each configured server and lists
  all pages of tools. OpenRouter and ChatGPT receive the same tool names, descriptions and input schemas. Names
  normally look like `mcp__local_docs__search`; names incompatible with provider limits get a stable hashed suffix.
  Connections are shared across turns, then closed at run end, including on interrupt. The catalog is a snapshot
  until the next run. Restart freeloop after editing `config.json`.
- **Failures:** `timeout_s` (1–86400, default 60 per server) bounds startup/discovery and each call. If discovery
  fails, the run stops before sending a model request. A failed call instead returns a paired tool error to the
  model. Freeloop does not blindly replay calls after timeouts or disconnects: the action may already have taken
  effect on the server. Interrupting a remote call is not a rollback.
- **Results:** Text and structured results are returned in the transcript. Long output follows `tool_output_max_chars`;
  the rendered result is saved in `out/`. Image, audio and embedded blob payloads are saved as JSON content-block
  files there and referenced by path, not pasted into context as base64. MCP resources and prompts are not
  separately discovered. Sampling, elicitation and roots are not provided to servers.

Run `freeloop mcp list` (optionally `-C WORKDIR`) to check discovery without a model key, session, or model call.
**Listing starts the configured servers.** Only user-level config is loaded; a repository cannot opt itself in.
Local servers execute as you, and a model can invoke advertised tools without a confirmation step. Remote servers
receive tool arguments; results are stored locally and sent on to the model provider. Use scoped credentials,
protect your config and session files, and enable only tools whose side effects you accept. The usual [sandbox
advice](#safety) still applies: an environment reference is not secret isolation from a shell running as you.

## Sessions

Each session lives in `~/.freeloop/sessions/<id>/`:

- `transcript.json`: the conversation after the system prompt, which the model may edit (`$FREELOOP_TRANSCRIPT`)
- `meta.json`: status, counters, tokens, cost, model, working directory
- `events.jsonl`: every model call (usage, cost, generation id), command, result, edit and error
- `out/`: the full output of every command
- `edits/`: the transcript as it was before each edit
- `result.md`: the last run's status and reply

A session runs in one process at a time; a lock enforces this. Its state is saved after every turn. A run that
was stopped, killed or ran out of budget continues with `freeloop -r`. If a run died mid-command, each call left
without a result gets an error result, and the model is told.

### Talk to another session

In an open conversation, type **`/send`**. The picker shows other sessions in the same `FREELOOP_HOME`, open
ones first. Search by task, directory or ID, select a recipient, then type the message and press Enter. This
doesn't switch conversations. With a known ID, `/send 3f9a Which branch should I use?` works directly, even
while the TUI agent is busy. The plain prompt also supports `/send ID MESSAGE`.

From a terminal, use `freeloop sessions`, then `freeloop send ID 'message'`, or pipe multiline text to
`freeloop send ID -`. Use a full ID or a unique prefix/suffix; ambiguous addresses, `latest` and self-sends
are refused. Messages are literal text, up to 16,000 characters. An agent uses the same command through bash;
it sees the sender's full session ID and can send a reply there. A standalone terminal sender is labelled
`terminal` and has no return address. Only explicit sends go to peers, not the whole transcript or final answer.

| Recipient | When mail is read |
|---|---|
| Working | Between model calls, never in the middle of a tool call or as the answer to a decision card. |
| Idle TUI with an open session | Wakes for queued mail. Checking the inbox makes **no** model requests; acting on delivered mail uses the recipient's normal model and budget. |
| Plain prompt or closed session | On the next run. `freeloop -r ID` picks up unread mail even after a completed task. No worker is launched by the sender. |

“Queued” is not a read receipt. Envelopes in `session-inbox/` are written atomically; the recipient's own loop
records them in its transcript before removing them. `[Session mail · ID]` is peer input, **not** user approval.
Stopping a run or hitting an error/budget pauses idle delivery until you prompt again or reopen the session.
Use separate homes for unrelated trust boundaries: these local queues are not an authentication mechanism
against other code running as you. Managed Office workers keep the [Office](#office) slot-based `send`/`tell`
routing, decision checks and coordinator reports.

`freeloop timeline [SESSION]` reads the event journal without taking the session lock, running commands, or
contacting a provider. Each row shows local time, turn (when recorded), and a short preview: messages, model
usage, commands, exit codes, transcript edits, and the final status. Add `-f` to print the history and keep
watching the same session, including later resumes. Ctrl-C stops only the viewer.

## Failure handling

| Situation | What happens |
|---|---|
| 408 / 409 / 425 / 429 / 5xx, dropped connection, stream that stalls for `stream_idle_timeout_s`, stream cut off, provider error inside the stream | The call is retried with exponential backoff and jitter, honoring Retry-After. The limits are `request_max_retries` and `retry_budget_s`. |
| 401 / 403 / 402 | The run stops with a clear message (key or credits). These are not retried. On a ChatGPT plan, a 401 first renews the token once. |
| ChatGPT plan usage limit | The run stops and points to the usage page. It is not retried. |
| Edited transcript that is not JSON or breaks tool-call pairing | The edit is refused, and the model gets the exact reason in its next message. |
| API rejects an edited conversation | The unedited conversation is restored, including the current turn, and the model is told why. |
| API rejects an image or earlier reasoning data | The offending parts are removed, the model is told, and the call is retried. |
| Context window exceeded | The call is retried once with a smaller output limit. If it still doesn't fit, the run stops with `context_full`: shorten `transcript.json` and run `freeloop -r`. |
| Empty reply | It is retried up to 3 times. |
| Reply cut off at max_tokens | The loop continues and the model is told. |
| Tool call with bad JSON, a missing command or an unknown tool | Nothing runs, and the model gets an error result. |
| Ctrl-C, SIGTERM or SIGHUP | The command's process group is killed, its calls are closed with an "interrupted" result, and the state is saved, including any edit the model made earlier in the turn. Ctrl-C in an interactive session returns to the prompt; SIGTERM and SIGHUP exit. |
| Reply cut off inside a tool call | The partial arguments are not stored in the transcript, so later requests stay valid. The model sees what arrived in the tool result. |
| Stream with no usage data | The cost is marked as unknown instead of being counted as $0. |

## Safety

Like FreeHand, freeloop has no sandbox: commands run as you, with your files and network. For tasks or
repositories you don't trust, run it inside a container or VM. Mount only the working directory, and pass in
only `OPENROUTER_API_KEY`. The same goes for your ChatGPT sign-in: the agent's commands can read
`~/.freeloop/auth.json` like any file of yours, so don't sign in on a machine where you run untrusted tasks.

## Tests

```sh
uv run --extra dev --extra mcp pytest -q   # omit --extra mcp to exercise the stdlib-only installation
```

The tests drive the full loop against a scripted fake server (`tests/fake_openrouter.py`) that also speaks the
Responses API and OAuth. They cover retries, stalls, cut-off streams, mid-stream errors, transcript edits
(adopted, refused and reverted), timeouts that kill a process group, detached jobs, truncation, budgets,
interrupts, crash recovery, cost accounting, sign-in (state, nonce, scope, pasted redirect), token renewal and
rotation, logout, plan usage limits, switching models mid-session, and the RPC protocol as the TUI uses it.
MCP tests use local scripted stdio and HTTP peers; no external servers or live credentials are needed.

```sh
npm --prefix tui test     # build and test viewport, mouse, components, catalog and core lifecycle
```

## Credit

The prompt and the overall design follow FreeHand by Microsoft (MIT license). The TUI is built on pi-tui and
adapts parts of pi's interactive mode, by Earendil (MIT license). See `THIRD_PARTY_NOTICES.md`.
