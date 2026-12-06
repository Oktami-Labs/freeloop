<p align="center"><a href="https://freeloop.oktami.com/"><img src="site/public/banner.svg" alt="freeloop — Little faces. Real work. Three typographic expressions on pastel keys." width="900"></a></p>

# freeloop

A small, steerable coding agent for your terminal. It gives the model a shell, a notebook it can edit, and a meter. Follow what it read, what it ran, and what it cost. The little expressions in the footer change with the work: `(•‿•)` ready, `(·_·)?` thinking, `(ᵔ‿ᵔ)✧` done.

[Try the expression pad](https://freeloop.oktami.com/) · [Field guide](docs/guide.md) · [Releases](https://github.com/Oktami-Labs/freeloop/releases)

## First loop

On **macOS or Linux**, with **Node 22.19+**, **Python 3.10+** (`python3` on `PATH`) and Bash:

```sh
npm i -g https://freeloop.oktami.com/cli.tgz
freeloop --version
freeloop login                 # use your ChatGPT plan; opens a browser
cd path/to/your/project
freeloop
```

Or set `OPENROUTER_API_KEY` in your launch environment instead of signing in. Use `/model` to choose the provider you intend to use: `chatgpt:…` is your plan; OpenRouter models use your OpenRouter credits. Don't paste credentials into chat. Try **“Find the tests for the editor and tell me how to run them.”**

The install URL redirects to the **prebuilt npm tarball on GitHub Releases**, not an npm registry listing. For a pinned install, use a specific release's `freeloop.tgz` URL. No TypeScript build or Python dependency download is needed at runtime for the default agent. See [source setup and optional MCP dependencies](docs/guide.md#setup).

## How to work with it

| When you want to… | Do this |
|---|---|
| Understand a change before making it | Ask for a read-only investigation first. The model can explain the plan or offer a decision card. |
| Change direction mid-run | Type and press **Enter** to steer before the next step. **Esc** stops the current one. |
| Check the evidence | Expand tools with **Ctrl+O**. `freeloop timeline` shows the recorded steps without calling a model. |
| Bound a job | `freeloop --max-turns 8 --max-cost 1 "Review the changes"`. Limits are checked **between calls**, not hard provider spending caps. |
| Pick up tomorrow | `freeloop sessions`, then `freeloop -i -r SESSION`. `/help` shows commands and keys. |
| Split independent work | Install the optional [Office skill](docs/guide.md#office). Each worker is a real session, with its own terminal and meter. |

## Why a little loop?

**Keep the machinery legible.** The default tool is Bash. Tool output and session state live in ordinary files rather than a hidden workflow. Read them, diff them, or take the work elsewhere.

**Let the model tend its notebook.** Inspired by Microsoft's [FreeHand](https://github.com/microsoft/FreeHand), freeloop gives the agent an editable transcript instead of silently truncating context. Edits are checked and archived.

**Leave the human a steering wheel.** A long run shouldn't be a black box. The TUI folds routine steps but keeps the details available; sign-in, model choice, interruptions and decisions belong to you. Project `AGENTS.md` files, [skills](docs/guide.md#skills) and [MCP tools](docs/guide.md#mcp-tool-servers) are explicit extensions, not mandatory layers.

## Trust boundary

**This is a local tool, not a sandbox or a multi-tenant service.** Shell commands have your filesystem and network access. The selected model provider receives the conversation, including attached images; session files retain it locally. Use a disposable container or VM with narrowly scoped credentials for untrusted repositories. A cost meter is not a security boundary. [More on safety](docs/guide.md#safety).

## Build and contribute

```sh
uv sync --extra dev --extra mcp
npm --prefix tui ci
npm --prefix tui test
uv run pytest -q
sh scripts/check-package.sh
```

See [AGENTS.md](AGENTS.md) for the architecture and working agreement, and the [field guide](docs/guide.md) for the CLI, configuration, session format, failure handling and optional tools. See the [expression and color sheet](docs/brand.md) for the visual language. **MIT** — [license](LICENSE). FreeHand and pi-tui acknowledgments and licenses are in [third-party notices](THIRD_PARTY_NOTICES.md).
