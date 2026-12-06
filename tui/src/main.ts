#!/usr/bin/env node
// freeloop's terminal UI: pi-tui on top, the Python agent (`freeloop rpc`) underneath.
import { execFile, spawn, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { basename, join } from "node:path";
import {
	CombinedAutocompleteProvider,
	type Component,
	Container,
	getNativeClipboard,
	Key,
	matchesKey,
	type OverlayHandle,
	type SlashCommand,
	truncateToWidth,
	TuiAltScreen,
	visibleWidth,
} from "@earendil-works/pi-tui";
import {
	AssistantMessage,
	clean,
	fmtDuration,
	fmtTokens,
	LoginDialog,
	Notice,
	type PickItem,
	Picker,
	spread,
	Steps,
	Thought,
	ToolBlock,
	UserMessage,
} from "./components.js";
import { DecisionCard, receiptText, type Question, type Answer } from "./decision.js";
import { commandGuide } from "./guide.js";
import { imagePaths, pastedImages, MAX_IMAGES, MAX_IMAGE_BYTES, type ImageAttachment } from "./attachments.js";
import { FreeEditor } from "./editor.js";
import { suggestedModels } from "./catalog.js";
import { Core, type CoreEvent } from "./core.js";
import { face, READY, type Mood, SPINNER, say, verb } from "./personality.js";
import { SessionTerminal } from "./session-terminal.js";
import { openTarget } from "./links.js";
import { screenLayout } from "./screen.js";
import { editorTheme, expressionInk, paint, t } from "./theme.js";

type State = {
	session: string | null;
	transcript: string | null;
	workdir: string;
	model: string;
	provider: "openrouter" | "chatgpt";
	billing: "usd" | "plan";
	effort: string | null;
	efforts: string[] | null;
	turn: number;
	cost_usd: number;
	cost_known: boolean;
	context_tokens: number;
	context_window: number | null;
	chatgpt: string | null;
	openrouter_key: boolean;
	images: boolean | null;
	web_search: boolean;
};

const ALL_EFFORTS = ["minimal", "low", "medium", "high", "xhigh"];
const LONG_RUN_S = 30;
// Only the TUI inside a detached Office PTY gets this environment.
const workerName = process.env.FREELOOP_OFFICE_NAME;


/** A component drawn by a function, for the bits that are just a few computed lines. */
class Live implements Component {
	constructor(private draw: (width: number) => string[]) {}
	render(width: number): string[] {
		return this.draw(width).map((l) => truncateToWidth(l, width));
	}
	invalidate(): void {}
}

function parseArgs(argv: string[]): { resume?: string; model?: string; prompt?: string } {
	const out: { resume?: string; model?: string; prompt?: string } = {};
	for (let i = 0; i < argv.length; i++) {
		const a = argv[i];
		if (a === "--resume") out.resume = argv[++i];
		else if (a === "--model") out.model = argv[++i];
		else if (a === "--prompt") out.prompt = argv[++i];
	}
	return out;
}

function tildify(p: string): string {
	const h = homedir();
	return p === h ? "~" : p.startsWith(h + "/") ? "~" + p.slice(h.length) : p;
}

function openInBrowser(url: string): void {
	if (process.env.FREELOOP_NO_BROWSER || !/^https?:\/\//i.test(url)) return;
	const cmd = process.platform === "darwin" ? "open" : process.platform === "win32" ? "explorer" : "xdg-open";
	try {
		spawn(cmd, [url], { stdio: "ignore", detached: true }).on("error", () => {}).unref();
	} catch {
		/* the dialog shows the link anyway */
	}
}

/** Copy to the system clipboard; without a clipboard tool (e.g. over SSH), ask the terminal (OSC 52). */
function copyText(text: string): boolean {
	const cmd = process.platform === "darwin" ? ["pbcopy"] : process.env.WAYLAND_DISPLAY ? ["wl-copy"] : ["xclip", "-selection", "clipboard"];
	const r = spawnSync(cmd[0], cmd.slice(1), { input: text, stdio: ["pipe", "ignore", "ignore"], timeout: 1000 });
	if (r.status === 0) return true;
	process.stdout.write(`\x1b]52;c;${Buffer.from(text).toString("base64")}\x07`);
	return false;
}

class App {
	private terminal = new SessionTerminal();
	private tui = new TuiAltScreen(this.terminal, undefined, undefined, {
		openUrl: (url) => this.openLink(url),
		copySelection: async (text) => {
			try {
				const clipboard = getNativeClipboard();
				if (clipboard?.setText) { await clipboard.setText(text); return true; }
			} catch { /* no native clipboard in this environment */ }
			return copyText(text) || "Copy requested via terminal";
		},
		scrollToEndIndicator: () => t.accent(" ↓ latest · ctrl+end "),
	});
	private core = new Core();
	private chat = new Container();
	private editor = new FreeEditor(this.tui, editorTheme("periwinkle"), { paddingX: 1 });
	private view = { showThinking: false, expandTools: false, tick: 0 };
	private latestReply: AssistantMessage | null = null;
	private composer = new Container();
	private decision: DecisionCard | null = null;
	private sessionState: State | null = null;
	private get state(): State | null { return this.sessionState; }
	private set state(value: State | null) {
		this.sessionState = value;
		if (value) this.terminal.updateSession(value.workdir, value.session);
	}
	private busy = false;
	private stopping = false;
	private phase: "thinking" | "writing" | "working" | "searching" | "retrying" = "thinking";
	private retry: { error: string; wait_s: number; attempt: number; max_retries: number; at: number } | null = null;
	private runStarted = 0;
	private turnSeed = 0;
	private current: AssistantMessage | null = null;
	private thought: Thought | null = null;
	private tools = new Map<string, ToolBlock>();
	private running: ToolBlock[] = [];
	private queued: string[] = [];
	private attachments: ImageAttachment[] = [];
	private preparingImages = false;
	private clipboardRead?: symbol;
	private transient: { text: string; until: number } | null = null;
	private celebrate: { mood: Mood; text: string; until: number } | null = null;
	private lastAnswer = "";
	private lastCtrlC = 0;
	private lastDetach = 0;
	private lastActivity = Date.now();
	private branch = "";
	private overlay: OverlayHandle | null = null;
	private login: LoginDialog | null = null;
	private models: PickItem[] | null = null;
	private skills: (SlashCommand & { path: string })[] = [];
	private coreStopped = false;
	private shellBusy = false;
	private quitting = false;

	constructor(private args: ReturnType<typeof parseArgs>) {}

	// ---- layout -------------------------------------------------------------------------------------------------- //
	start(): void {
		this.composer.addChild(this.editor);
		this.tui.setLayoutRoot(screenLayout(
			new Live((w) => this.header(w)), this.chat, new Live((w) => this.statusLines(w)),
			this.composer, new Live((w) => this.footer(w)),
		));
		this.tui.setSuspendSignalHandler(() => this.suspend());

		this.editor.onSubmit = (text) => this.submit(text);
		this.editor.onKey = (data) => this.key(data);
		this.editor.onChange = () => (this.lastActivity = Date.now());
		this.editor.setAutocompleteProvider(new CombinedAutocompleteProvider(this.commands(), process.cwd()));
		this.tui.setFocus(this.editor);
		this.tui.start();

		this.core.onEvent = (e) => this.onEvent(e);
		this.core.onExit = (code, signal) => {
			if (workerName) return void this.quit(); // retire the worker PTY with its session core
			this.busy = false;
			this.coreStopped = true;
			this.clearDecision();
			for (const block of this.running) block.stopInterrupted();
			this.running = [];
			this.restoreQueued(this.queued.splice(0));
			this.chat.addChild(new Notice(`the agent core stopped (${signal ?? (code === null ? "startup failed" : `exit ${code}`)}). details: ${tildify(this.core.logPath)}\nrestart freeloop to carry on.`, "error", "oops"));
			this.tui.requestRender();
		};
		this.core.start();
		setInterval(() => this.tick(), 100);
		this.refreshBranch();
	}

	private async startup(): Promise<void> {
		// Do not send the CLI task on a different model or into a fresh session after a failed resume.
		let ready: boolean;
		if (this.args.resume) ready = await this.resume(this.args.resume, this.args.model);
		else {
			ready = !this.args.model || await this.setModel(this.args.model, false);
			await this.refreshSkills();
		}
		if (this.args.prompt) {
			if (ready) this.send(this.args.prompt);
			else {
				this.editor.setText([this.args.prompt, this.editor.getExpandedText()].filter(Boolean).join("\n\n"));
				this.notice("Startup task not sent. Check the session and model before submitting.", "warn");
			}
		}
	}

	private header(width: number): string[] {
		const s = this.state;
		const hello = expressionInk(READY, "idle") + "  " + t.accentBold(workerName ? clean(workerName) : "freeloop") + t.faint(workerName ? "  office worker · ctrl+d twice to detach" : "  little faces. real work.");
		const lines = ["", truncateToWidth("  " + hello, width)];
		if (s) {
			const tips: string[] = [];
			if (!s.chatgpt && !s.openrouter_key) tips.push(t.butter("/login") + t.dim(" to use your ChatGPT plan, or set OPENROUTER_API_KEY"));
			tips.push(t.dim("F1 or /help") + t.faint(" commands & keys · ") + t.dim("esc") + t.faint(" stops me · ") + t.dim("!cmd") + t.faint(" runs a command yourself"));
			for (const tip of tips) lines.push(truncateToWidth("         " + tip, width));
		}
		return lines;
	}

	private moodNow(): Mood {
		if (this.coreStopped) return "oops";
		if (this.stopping) return "stopping";
		if (!this.busy && this.celebrate && Date.now() < this.celebrate.until) return this.celebrate.mood;
		if (this.login || this.decision) return "waiting";
		if (!this.busy) return Date.now() - this.lastActivity > 10 * 60_000 ? "sleepy" : "idle";
		if (this.phase === "retrying") return "shy";
		if (this.phase === "working") return "working";
		return this.phase === "writing" ? "writing" : "thinking";
	}

	private statusLines(width: number): string[] {
		// This strip has exactly one row in every phase. Neither a steer nor an attachment
		// should move the editor or take another row away from the scrolling conversation.
		const now = Date.now();
		if (this.decision && !this.stopping) return [this.composer.children[0] === this.editor
			? "  " + t.decisionBadge(" DECISION PENDING ") + "  Ctrl+R to answer · Esc to stop" : ""];
		let left = t.faint(this.coreStopped ? "offline" : this.state ? "ready" : "starting…");
		if (this.busy) {
			let what: string;
			if (this.stopping) what = t.coral("stopping…");
			else if (this.phase === "retrying" && this.retry) {
				const left = Math.max(0, Math.ceil(this.retry.wait_s - (now - this.retry.at) / 1000));
				what = t.butter(`retry ${this.retry.attempt}/${this.retry.max_retries} in ${left}s`) + t.dim(`: ${clean(this.retry.error).split("\n")[0]}`);
			} else what = t.lilac(this.phase === "searching" ? "searching the web…" : this.phase === "writing" ? "writing…" : `${verb(this.phase, this.turnSeed)}…`);
			left = `${t.accent(SPINNER[this.view.tick % SPINNER.length])} ${what} ${t.dim(fmtDuration((now - this.runStarted) / 1000))}`;
		} else if (this.celebrate && now < this.celebrate.until) left = (this.celebrate.mood === "oops" ? t.coral : t.mint)(this.celebrate.text);
		if (this.transient && now < this.transient.until && !this.stopping) left = t.dim(this.transient.text);
		const badges = [];
		if (this.attachments.length) badges.push(`⧉ ${this.attachments.length} ${this.state?.images === false ? "path only" : "attached"}${width >= 60 ? " · ctrl+x removes last" : ""}`);
		if (this.queued.length) badges.push(`${this.queued.length} queued`);
		if (this.busy && width >= 55) badges.push(this.shellBusy || this.attachments.length ? "esc to stop" : "enter to steer · esc to stop");
		return [spread(`  ${left}`, t.faint(badges.join(" · ")), width)];
	}

	private footer(width: number): string[] {
		const s = this.state;
		if (this.coreStopped) return ["", t.coral("  core offline · restart to reconnect")];
		if (!s) return ["", t.faint("  waking up…")];
		const where = clean(tildify(s.workdir)).replace(/\n/g, " ") + (this.branch ? t.faint(" (") + t.lilac(this.branch) + t.faint(")") : "");
		const line1 = spread("  " + t.dim(where), t.faint(s.session ? s.session : "new session"), width);
		const model = (s.provider === "chatgpt" ? t.mint("◆ ") : t.blue("◆ ")) + t.accent(clean(s.model).replace(/\n/g, " ")) + (s.effort ? t.dim(` · ${s.effort}`) : "");
		const parts: string[] = [];
		if (s.context_window && s.context_tokens) {
			const pct = (100 * s.context_tokens) / s.context_window;
			const tone = pct < 50 ? t.mint : pct < 80 ? t.butter : t.coral;
			parts.push(tone(fmtTokens(s.context_tokens)) + t.faint(`/${fmtTokens(s.context_window)}`) + (pct >= 1 ? tone(` ${Math.round(pct)}%`) : ""));
		} else if (s.context_tokens) parts.push(t.dim(`${fmtTokens(s.context_tokens)} ctx`));
		if (s.billing === "plan") parts.push(t.mint("plan"));
		else parts.push(t.dim(`$${s.cost_usd.toFixed(s.cost_usd < 1 ? 3 : 2)}${s.cost_known ? "" : "+"}`));
		if (s.turn) parts.push(t.faint(`turn ${s.turn}`));
		const mood = this.moodNow();
		const mark = face(mood);
		const expression = width < 40 ? "" : expressionInk(mark, mood) + " ".repeat(Math.max(1, 8 - visibleWidth(mark)));
		const line2 = spread(`  ${expression}${model}`, parts.join(t.faint(" · ")), width);
		return [line1, line2];
	}

	private tick(): void {
		this.view.tick++;
		let dirty = this.busy;
		if (this.view.expandTools) for (const block of this.running) if (block.poll()) dirty = true;
		if (this.celebrate && Date.now() > this.celebrate.until) {
			this.celebrate = null;
			dirty = true;
		}
		if (this.transient && Date.now() > this.transient.until) {
			this.transient = null;
			dirty = true;
		}
		if (this.view.tick % 600 === 0) dirty = true; // the sleepy face
		if (dirty) this.tui.requestRender();
	}

	private say(text: string, ms = 2500): void {
		this.transient = { text: clean(text).replace(/\n/g, " "), until: Date.now() + ms };
		this.tui.requestRender();
	}

	private notice(text: string, tone: "info" | "warn" | "error" | "good" | "faint" = "info", mood?: Mood): void {
		this.chat.addChild(new Notice(text, tone, mood));
		this.tui.requestRender();
	}

	private refreshBranch(): void {
		execFile("git", ["rev-parse", "--abbrev-ref", "HEAD"], { cwd: process.cwd(), timeout: 2000 }, (err, out) => {
			const b = err ? "" : out.trim();
			if (b !== this.branch) {
				this.branch = b;
				this.tui.requestRender();
			}
		});
	}

	// ---- events from the core ------------------------------------------------------------------------------------ //
	private onEvent({ event, data }: CoreEvent): void {
		switch (event) {
			case "hello":
				this.state = data.state;
				void this.startup();
				break;
			case "state":
				this.state = data as State;
				break;
			case "prompt_images":
				this.preparingImages = false;
				this.chat.addChild(new UserMessage(data.text, data.images));
				break;
			case "run_start":
				this.busy = true;
				if (this.stopping) this.core.control("abort");
				this.runStarted = Date.now();
				this.phase = "thinking";
				for (const q of this.queued.splice(0)) this.chat.addChild(new UserMessage(q)); // a steer that became a prompt
				this.state = data.state;
				break;
			case "model_start":
				this.phase = "thinking";
				this.retry = null;
				this.turnSeed = Math.floor(Math.random() * 1000);
				this.current = null;
				this.thought = null;
				break;
			case "web_search":
				this.phase = "searching";
				break;
			case "reasoning":
				if (!this.thought) this.steps().add(this.thought = new Thought(this.view));
				this.thought.add(String(data.delta ?? ""));
				break;
			case "text":
				this.phase = "writing";
				this.assistant().addText(String(data.delta ?? ""));
				break;
			case "reset":
				this.current?.reset();
				this.thought?.reset();
				break;
			case "retry":
				this.phase = "retrying";
				this.retry = { ...(data as any), at: Date.now() };
				break;
			case "message_done":
				if (this.current?.empty && !data.text) this.chat.removeChild(this.current);
				if (data.text) this.lastAnswer = String(data.text);
				if (!data.tool_calls && data.text) {
					const reply = this.assistant();
					if (reply.empty) reply.addText(String(data.text));
					this.markReply(reply);
				}
				this.current = null;
				break;
			case "tool_start": {
				this.phase = "working";
				const block = new ToolBlock(data.call_id, data.tool ? JSON.stringify(data.arguments) : String(data.command ?? ""),
					data.description, data.output, this.view, false, data.tool);
				if (data.call_id) this.tools.set(data.call_id, block);
				this.running.push(block);
				this.steps().add(block);
				break;
			}
			case "tool_end": {
				const block = (data.call_id && this.tools.get(data.call_id)) || this.running[this.running.length - 1];
				if (block) {
					block.finish(data as any);
					this.running = this.running.filter((b) => b !== block);
				}
				this.phase = "thinking";
				break;
			}
			case "question": {
				const q = data as Question;
				this.decision = new DecisionCard(q, () => Math.max(1, Math.floor(this.terminal.rows * 0.6)),
					a => void this.answer(q.token, a), () => this.setComposer(this.editor), () => this.abort());
				this.setComposer(this.decision);
				break;
			}
			case "answered":
				if (data.token === this.decision?.q.token) {
					this.receipt(this.decision!.q.question, data.answer);
					this.clearDecision();
				}
				break;
			case "office_message":
			case "session_message":
				this.notice(`${event === "office_message" ? "Office" : "Session mail"} · ${data.sender}\n${data.text}`, "info");
				break;
			case "steered": {
				const i = this.queued.indexOf(String(data.text));
				if (i >= 0) this.queued.splice(i, 1);
				this.chat.addChild(new UserMessage(String(data.text), 0, "steer"));
				break;
			}
			case "edit":
				if (data.ok) {
					const saved = (data.tokens_before ?? 0) - (data.tokens_after ?? 0);
					this.notice(`tidied my memory: ${data.before} → ${data.after} items${saved > 0 ? `, ~${fmtTokens(saved)} tokens lighter` : ""}`, "faint", "tidying");
					this.celebrate = { mood: "tidying", text: "ahh, much better", until: Date.now() + 2500 };
				} else this.notice(`a transcript edit didn't take: ${data.reason}`, "warn", "shy");
				break;
			case "edit_reverted":
				this.notice(`I undid a transcript edit the model couldn't use: ${data.error}`, "warn", "shy");
				break;
			case "warning":
				this.notice(String(data.text), "warn");
				break;
			case "run_end":
				this.runEnded(data);
				break;
			case "login_url":
				if (this.login) {
					this.login.url = String(data.url);
					openInBrowser(this.login.url);
				}
				break;
		}
		this.tui.requestRender();
	}

	private markReply(reply: AssistantMessage): void {
		this.latestReply?.setLatest(false);
		reply.setLatest(true);
		this.latestReply = reply;
	}

	private setComposer(component: Component): void {
		this.composer.clear();
		this.composer.addChild(component);
		if (!this.overlay) this.tui.setFocus(component);
		this.tui.requestRender();
	}

	private clearDecision(): void {
		if (!this.decision) return;
		this.decision = null;
		this.setComposer(this.editor);
	}

	private async answer(token: string, answer: Answer): Promise<void> {
		const r = await this.core.request("answer", { token, ...answer });
		if (!r.ok && this.decision?.q.token === token) {
			this.decision.rejected(r.error ?? "could not send answer");
			this.tui.requestRender();
		}
	}

	private receipt(question: string, answer?: unknown): void {
		this.notice(`${question}\n${receiptText(answer)}`, answer === undefined ? "faint" : "info");
	}

	private assistant(): AssistantMessage {
		if (!this.current) {
			this.current = new AssistantMessage(this.state?.workdir);
			this.chat.addChild(this.current);
		}
		return this.current;
	}

	/** The step group at the end of the conversation; a message or notice in between starts a new one. */
	private steps(fresh = false): Steps {
		const last = this.chat.children[this.chat.children.length - 1];
		if (!fresh && last instanceof Steps && !last.collapsed) return last;
		const group = new Steps(this.view);
		this.chat.addChild(group);
		return group;
	}

	/** Fold every step group into one line, now that its run is over. */
	private foldSteps(keepLast = false): void {
		const groups = this.chat.children.filter((c): c is Steps => c instanceof Steps);
		const last = this.chat.children[this.chat.children.length - 1];
		for (const g of groups) if (!(keepLast && g === last)) g.collapsed = true;
	}

	private runEnded(data: Record<string, any>): void {
		if (this.decision) this.receipt(this.decision.q.question);
		this.clearDecision();
		const secs = (Date.now() - this.runStarted) / 1000;
		this.busy = false;
		this.stopping = false;
		this.state = data.state;
		this.queued = [];
		const unsent: string[] = data.unsent ?? [];
		this.restoreQueued(unsent);
		for (const b of this.running) b.stopInterrupted();
		this.running = [];
		if (this.current?.empty) this.chat.removeChild(this.current);
		this.current = null;
		this.thought = null;
		if (data.status === "done") this.foldSteps();
		const seed = Math.floor(Math.random() * 1000);
		switch (data.status) {
			case "done":
				this.celebrate = { mood: "happy", text: `${say.done(seed)}  ${t.faint(fmtDuration(secs))}`, until: Date.now() + 5000 };
				break;
			case "interrupted":
				this.notice(say.interrupted, "faint");
				break;
			case "error":
				this.notice(`run failed: ${data.summary}`, "error", "oops");
				break;
			default:
				this.notice(String(data.summary || data.status), "warn", "shy");
		}
		if (data.status === "error") this.celebrate = { mood: "oops", text: "run failed", until: Date.now() + 3000 };
		if (secs > LONG_RUN_S && data.status !== "interrupted") process.stdout.write("\x07");
		this.lastActivity = Date.now();
		if (this.attachments.length) this.say("image draft ready · enter to send");
		this.refreshBranch();
	}

	// ---- input --------------------------------------------------------------------------------------------------- //
	private key(data: string): boolean {
		this.lastActivity = Date.now();
		if (matchesKey(data, Key.f1)) { this.help(); return true; }
		if (this.decision && matchesKey(data, Key.ctrl("r"))) { this.setComposer(this.decision); return true; }
		if (matchesKey(data, Key.escape)) {
			if (this.editor.isShowingAutocomplete()) return false;
			if (this.busy) {
				this.abort();
				return true;
			}
			return false;
		}
		if (matchesKey(data, Key.ctrl("c"))) {
			if (this.editor.getText() || this.attachments.length || this.clipboardRead) {
				this.clipboardRead = undefined;
				this.editor.setText("");
				this.attachments = [];
			} else if (this.busy) this.abort();
			else if (Date.now() - this.lastCtrlC < 1500) workerName ? this.detach() : void this.quit();
			else {
				this.lastCtrlC = Date.now();
				this.say("press ctrl+c again to leave", 1500);
			}
			return true;
		}
		if (matchesKey(data, Key.ctrl("d")) && !this.editor.getText()) {
			if (workerName) {
				if (Date.now() - this.lastDetach < 1800) this.detach();
				else this.say("press ctrl+d again to detach · worker stays running", 1800);
				this.lastDetach = Date.now();
			} else void this.quit();
			return true;
		}
		if (matchesKey(data, Key.ctrl("o"))) {
			this.view.expandTools = !this.view.expandTools;
			this.tui.requestRender();
			return true;
		}
		if (matchesKey(data, Key.ctrl("t"))) {
			this.view.showThinking = !this.view.showThinking;
			this.tui.requestRender();
			return true;
		}
		if (matchesKey(data, Key.ctrl("l"))) {
			void this.pickModel();
			return true;
		}
		if (matchesKey(data, Key.ctrl("g"))) {
			this.externalEditor();
			return true;
		}
		if (matchesKey(data, Key.ctrl("z"))) {
			this.suspend();
			return true;
		}
		if (matchesKey(data, Key.ctrl("x")) && (this.clipboardRead || this.attachments.length)) {
			if (this.clipboardRead) this.clipboardRead = undefined;
			else this.attachments.pop();
			this.say("image removed from draft");
			return true;
		}
		// Don't turn a path argument to a command (or part of a pasted sentence) into a file read.
		const dropped = pastedImages(data);
		if (dropped) {
			const draft = this.editor.getText().trimStart();
			const { line, col } = this.editor.getCursor();
			const mention = this.editor.getLines()[line]?.[col - 1] === "@";
			if (!mention && !draft.startsWith("!") && !this.isCommand(draft)) return this.stagePaths(dropped);
		}
		if (matchesKey(data, Key.ctrl("v"))) {
			void this.pasteImage();
			return true;
		}
		if (matchesKey(data, Key.shift("tab"))) {
			void this.cycleEffort();
			return true;
		}
		return false;
	}

	private restoreQueued(messages: string[]): void {
		if (!messages.length) return;
		this.editor.setText([...messages, this.editor.getExpandedText()].filter(Boolean).join("\n\n"));
		this.say("your queued message is back in the editor", 3000);
	}

	private isCommand(text: string): boolean {
		const name = /^\/([\w-]+)(?:\s|$)/.exec(text)?.[1];
		return !!name && !this.skills.some(s => s.name === name);
	}

	private submit(raw: string): void {
		const text = raw.trim();
		if (this.decision) {
			this.editor.setText(raw); // a chat draft is never an implicit answer
			this.setComposer(this.decision);
			return;
		}
		if (this.clipboardRead || this.preparingImages) {
			this.editor.setText(raw);
			return this.say(this.clipboardRead ? "reading clipboard image… ctrl+x cancels" : "still preparing the last message");
		}
		// Some terminals type a drop as ordinary keys. Only consume a whole path list;
		// stage it first, so Enter never silently uploads a filename the user merely typed.
		const paths = imagePaths(raw);
		if (paths) {
			if (!this.stagePaths(paths)) this.editor.setText(raw);
			return;
		}
		if (!text && !this.attachments.length) return;
		// Editor clears itself before onSubmit. Restore drafts that cannot be sent.
		const command = this.isCommand(text) && !this.attachments.length;
		if (!command && (this.coreStopped || !this.state || this.shellBusy || (this.busy && (this.attachments.length || text.startsWith("!"))))) {
			this.editor.setText(raw);
			return this.say(this.coreStopped ? "the core is offline; restart to send" : !this.state ? "still waking up…" : "wait for this run to finish, or esc to stop it");
		}
		if (text) this.editor.addToHistory(raw);
		if (command) return void this.command(text);
		if (!this.attachments.length && text.startsWith("!")) return void this.bang(text.slice(1).trim());
		if (this.busy) {
			this.transient = null;
			this.queued.push(text);
			this.core.control("steer", { text, decisions: "forms" });
			this.tui.requestRender();
			return;
		}
		this.send(text, this.attachments.splice(0));
	}

	private send(text: string, images: ImageAttachment[] = []): void {
		this.tui.scrollToBottom();
		if (images.length) this.preparingImages = true;
		else this.chat.addChild(new UserMessage(text));
		this.busy = true;
		this.runStarted = Date.now();
		this.phase = "thinking";
		this.transient = this.celebrate = null;
		this.tui.requestRender();
		void this.core.request("prompt", { text, images, decisions: "forms" }).then((r) => {
			if (!r.ok) {
				if (images.length && this.preparingImages) {
					// No prompt_images acknowledgement: the core never accepted this attachment draft.
					this.preparingImages = false;
					this.attachments.unshift(...images);
					this.editor.setText([text, this.editor.getExpandedText()].filter(Boolean).join("\n\n"));
				}
				this.busy = this.stopping = false;
				this.notice(r.error ?? "that didn't work", "error", "oops");
			}
		});
	}

	private abort(): void {
		if (this.stopping) return;
		this.stopping = true;
		this.core.control("abort");
		this.tui.requestRender();
	}

	private async bang(command: string): Promise<void> {
		if (!command) return;
		if (this.busy) return this.say("I'm busy; run it when I'm done (or esc to stop me)");
		const block = new ToolBlock(undefined, command, undefined, undefined, this.view, true);
		this.steps(true).add(block);
		this.busy = this.shellBusy = true;
		this.tui.scrollToBottom();
		this.phase = "working";
		this.runStarted = Date.now();
		this.transient = this.celebrate = null;
		this.tui.requestRender();
		const r = await this.core.request("bash", { command, decisions: "forms" });
		this.busy = this.shellBusy = false;
		this.stopping = false;
		if (r.ok && r.data.state) this.state = r.data.state;
		if (r.ok && r.data.output === "[interrupted]") {
			block.stopInterrupted();
		} else if (r.ok) {
			block.settle(r.data.output);
			this.say("the output goes along with your next message", 3000);
		} else {
			block.stopInterrupted();
			this.notice(r.error ?? "could not run it", "error");
		}
		this.tui.requestRender();
	}

	private roomForImages(count: number): boolean {
		if (this.preparingImages || this.coreStopped) {
			this.say(this.coreStopped ? "core offline; cannot attach an image" : "still preparing the last message");
			return false;
		}
		if (this.attachments.length + count > MAX_IMAGES) {
			this.say(`at most ${MAX_IMAGES} images per draft · ctrl+x removes last`);
			return false;
		}
		return true;
	}

	private stagePaths(paths: string[]): boolean {
		if (!this.roomForImages(paths.length)) return false;
		this.attachments.push(...paths.map(path => ({ path })));
		this.say(`${paths.map(p => basename(p)).join(", ")} · ${this.busy ? "send after this run" : "enter to send"}`);
		return true;
	}

	private async pasteImage(): Promise<void> {
		if (this.clipboardRead || !this.roomForImages(1)) return;
		const token = this.clipboardRead = Symbol();
		let image: Uint8Array | null | undefined;
		try {
			image = await getNativeClipboard()?.getImage();
		} catch { /* unsupported or unavailable */ }
		if (token !== this.clipboardRead) return; // cleared draft or switched session during async read
		this.clipboardRead = undefined;
		if (!image?.length) return this.say("no clipboard image available; try dropping a local file");
		if (image.byteLength > MAX_IMAGE_BYTES) return this.say("clipboard image is larger than 4 MiB; drop the file for its path instead");
		if (!this.roomForImages(1)) return;
		this.attachments.push({ data: Buffer.from(image).toString("base64"), mime: "image/png" });
		this.say(`clipboard image · saved with the session on send${this.busy ? " · wait for this run" : ""}`);
	}

	private withTerminal(fn: () => void): void {
		this.tui.stop({ preserveScreen: true });
		try {
			fn();
		} finally {
			this.tui.start();
		}
	}

	private externalEditor(file?: string): boolean {
		const editor = process.env.VISUAL || process.env.EDITOR || "vi";
		let dir: string | undefined;
		try {
			if (!file) dir = mkdtempSync(join(tmpdir(), "freeloop-"));
			const path = file ?? join(dir!, "message.md");
			if (!file) writeFileSync(path, this.editor.getExpandedText());
			let ok = false;
			this.withTerminal(() => {
				// $EDITOR may contain arguments. Keep the filename out of shell syntax.
				const shell = process.platform !== "win32" && /\s/.test(editor);
				const r = shell ? spawnSync("sh", ["-c", `exec ${editor} "$1"`, "editor", path], { stdio: "inherit" })
					: spawnSync(editor, [path], { stdio: "inherit" });
				ok = r.status === 0;
			});
			if (!file && ok) this.editor.setText(readFileSync(path, "utf8").replace(/\n$/, ""));
			if (!ok && !file) this.say("the editor did not finish; your draft is unchanged");
			return ok;
		} catch (error) {
			this.notice(`could not edit: ${(error as Error).message}`, "error");
			return false;
		} finally {
			if (dir) rmSync(dir, { recursive: true, force: true });
		}
	}

	private suspend(): void {
		if (process.platform === "win32") return;
		process.once("SIGCONT", () => {
			this.tui.start();
		});
		this.tui.stop({ preserveScreen: true });
		process.kill(0, "SIGTSTP");
	}

	// ---- commands ------------------------------------------------------------------------------------------------ //
	private commands(): SlashCommand[] {
		const efforts = () => ["default", ...(this.state?.efforts ?? ALL_EFFORTS)].map((e) => ({ value: e, label: e }));
		return [
			{ name: "model", description: "pick a model (ctrl+l)", argumentHint: "[ref]",
				getArgumentCompletions: async (prefix) => {
					const all = await this.modelItems().catch(() => []);
					return (prefix ? all.filter((m) => (m.search ?? m.value).toLowerCase().includes(prefix.toLowerCase())) : suggestedModels(all)).slice(0, 30);
				} },
			{ name: "effort", description: "how hard to think (shift+tab cycles)", argumentHint: "[level]",
				getArgumentCompletions: (prefix) => efforts().filter((e) => e.value.startsWith(prefix)) },
			{ name: "login", description: "sign in with ChatGPT to use your plan" },
			{ name: "logout", description: "sign out of ChatGPT" },
			{ name: "new", description: "start a fresh session" },
			{ name: "resume", description: "pick up an earlier session", argumentHint: "[id]" },
			{ name: "send", description: "message a peer (no argument: pick a session)", argumentHint: "[id message]" },
			{ name: "web", description: "provider web search for this launch (OpenRouter may charge extra)", argumentHint: "[on|off]" },
			{ name: "open", description: "open a document or web link", argumentHint: "PATH or URL" },
			{ name: "copy", description: "copy my last answer" },
			{ name: "export", description: "save this conversation as markdown" },
			{ name: "transcript", description: "edit the transcript yourself (opens $EDITOR)" },
			{ name: "thinking", description: "show or hide my thinking (ctrl+t)" },
			{ name: "tools", description: "expand or collapse command output (ctrl+o)" },
			{ name: "skills", description: "refresh and list installed skills" },
			...this.skills,
			{ name: "help", description: "search commands and keys (F1)" },
			{ name: "quit", description: workerName ? "detach from this worker" : "leave (ctrl+d)" },
		];
	}

	private async refreshSkills(show = false): Promise<void> {
		const r = await this.core.request("skills");
		if (!r.ok) return this.notice(r.error ?? "could not load skills", "warn");
		this.skills = r.data.skills;
		this.editor.setAutocompleteProvider(new CombinedAutocompleteProvider(this.commands(), this.state?.workdir ?? process.cwd()));
		if (show) this.notice(this.skills.map(s => `/${s.name}  ${s.description}\n  ${s.path}`).join("\n") || "No skills installed.");
		if (r.data.warnings.length) this.notice(r.data.warnings.join("\n"), "warn");
	}

	private async command(text: string): Promise<void> {
		const [name, ...rest] = text.slice(1).split(/\s+/);
		const arg = rest.join(" ").trim();
		const idle = (what: string) => {
			if (this.busy) this.say(`I can't ${what} while I'm working; esc stops me`);
			return !this.busy;
		};
		switch (name) {
			case "skills":
				return void (idle("refresh skills") && this.refreshSkills(true));
			case "help":
				return this.help();
			case "model":
				return void (arg ? this.setModel(arg) : this.pickModel());
			case "effort":
				if (!idle("change effort")) return;
				return void (arg ? this.setEffort(arg) : this.pickEffort());
			case "login":
				return void (idle("sign in") && this.doLogin());
			case "logout": {
				if (!idle("sign out")) return;
				const r = await this.core.request("logout");
				if (!r.ok) return this.notice(r.error ?? "sign-out failed", "error");
				this.state = r.data.state;
				this.models = null;
				return this.notice(r.data.revoked ? "signed out of ChatGPT. see you!" : "signed out here; ChatGPT didn't confirm revoking the token (it expires on its own).", "info", "idle");
			}
			case "new": {
				if (!idle("start over")) return;
				const r = await this.core.request("new");
				if (!r.ok) return this.notice(r.error ?? "could not start a new session", "error");
				this.state = r.data;
				this.resetChat();
				await this.refreshSkills();
				return this.notice("fresh page. what's next?", "faint", "idle");
			}
			case "resume":
			case "sessions":
				return void (idle("switch sessions") && (arg ? this.resume(arg) : this.pickSession()));
			case "send": {
				if (workerName) return this.notice("Use Office send/tell in a worker pane.", "warn");
				if (!this.state?.session) return this.notice("Start or resume a session first so the recipient can reply.", "warn");
				if (!arg) return void this.pickSession(true);
				const match = /^\/send\s+(\S+)\s+([\s\S]+)$/.exec(text);
				if (!match) return this.notice("Use /send ID message, or /send to choose a recipient.", "warn");
				const r = await this.core.request("send", { session: match[1], text: match[2], from_session: this.state.session });
				if (!r.ok) {
					if (!this.editor.getExpandedText()) this.editor.setText(text);
					return this.notice(r.error ?? "could not send", "error");
				}
				return this.notice(`Queued for ${r.data.session}: ${match[2]}`, "info");
			}
			case "web": {
				if (!arg) return this.notice(`Web search is ${this.state?.web_search ? "on" : "off"}. Use /web on or /web off. OpenRouter searches can cost extra.`);
				if (!idle("change web search")) return;
				if (!["on", "off"].includes(arg)) return this.notice("Use /web on or /web off.", "warn");
				const r = await this.core.request("set_web_search", { enabled: arg === "on" });
				if (!r.ok) return this.notice(r.error ?? "could not set web search", "error");
				this.state = r.data;
				return this.notice(`Web search ${arg} for this launch.`);
			}
			case "open":
				return this.openLink(arg);
			case "copy":
				return this.copy();
			case "export":
				return void this.export(arg);
			case "transcript":
				return void (idle("hand over the transcript") && this.editTranscript());
			case "thinking":
				this.view.showThinking = !this.view.showThinking;
				return this.tui.requestRender();
			case "tools":
				this.view.expandTools = !this.view.expandTools;
				return this.tui.requestRender();
			case "quit":
			case "exit":
			case "q":
				return workerName ? this.detach() : void this.quit();
			default:
				this.say(`I don't know /${name}. /help lists what I do know`);
		}
	}

	private openLink(href: string): void {
		openTarget(href, this.state?.workdir ?? process.cwd(), message => this.notice(message, "warn"));
	}

	private help(): void {
		this.showPicker(commandGuide(this.commands(), Boolean(workerName),
			() => !this.editor.getText() && !this.attachments.length && !this.clipboardRead && !this.preparingImages && !this.decision,
			text => this.editor.setText(text), () => this.closeOverlay()));
	}

	private resetChat(): void {
		this.chat.clear();
		this.latestReply = null;
		this.clearDecision();
		this.tools.clear();
		this.running = [];
		this.current = null;
		this.thought = null;
		this.lastAnswer = "";
		this.celebrate = this.transient = null;
		this.clipboardRead = undefined;
		this.attachments = [];
		this.tui.resetTextSelection();
		this.tui.scrollToBottom();
		this.tui.requestRender();
	}

	private closeOverlay(): void {
		this.overlay?.hide();
		this.overlay = null;
		this.tui.setFocus(this.composer.children[0] ?? this.editor);
		this.tui.requestRender();
	}

	private showPicker(picker: Picker): void {
		picker.height = () => Math.max(1, Math.floor(this.tui.terminal.rows * 0.8));
		this.overlay?.hide();
		this.overlay = this.tui.showOverlay(picker, { width: "80%", minWidth: 62, maxHeight: "80%", anchor: "center" });
		this.tui.setFocus(picker);
		this.tui.requestRender();
	}

	private async modelItems(refresh = false): Promise<PickItem[]> {
		if (this.models && !refresh) return this.models;
		const r = await this.core.request("models", { refresh });
		if (!r.ok) throw new Error(r.error);
		const rows = r.data as any[];
		this.models = rows.map((m) => {
			const ctx = m.context ? `${fmtTokens(m.context)} ctx` : "";
			const price = m.billing === "plan" ? "your ChatGPT plan" : m.price ? `$${m.price[0].toFixed(2)} / $${m.price[1].toFixed(2)} per M` : "";
			const desc = [price, ctx, m.available ? "" : "needs OPENROUTER_API_KEY"].filter(Boolean).join(" · ");
			return { value: m.ref, label: m.ref, description: desc, search: `${m.ref} ${m.label}` };
		});
		return this.models;
	}

	private async pickModel(): Promise<void> {
		if (this.busy) return this.say("pick a model once I'm done (esc stops me)");
		this.say("fetching the model list…", 4000);
		let items: PickItem[];
		try {
			items = await this.modelItems();
		} catch (e) {
			return this.notice(`couldn't list models: ${(e as Error).message}`, "error");
		}
		if (this.busy || this.overlay || this.quitting) return;
		if (!this.state?.chatgpt) items = [{ value: "__login", label: "✦ sign in with ChatGPT", description: "use your plan's models" }, ...items];
		this.transient = null;
		this.showPicker(new Picker("pick a model · type to search all", items, (item) => {
			this.closeOverlay();
			if (item.value === "__login") void this.doLogin();
			else void this.setModel(item.value);
		}, () => this.closeOverlay(), { initial: suggestedModels(items) }));
	}

	private async setModel(ref: string, persist = true): Promise<boolean> {
		if (this.busy) {
			this.say("change model once I'm done");
			return false;
		}
		const r = await this.core.request("set_model", { ref, persist });
		if (!r.ok) {
			this.notice(r.error ?? "could not switch", "error", "shy");
			return false;
		}
		this.state = r.data;
		if (persist && this.state?.efforts?.length !== 0 && !this.busy && !this.overlay && !this.quitting) await this.pickEffort(true);
		else this.say(`now talking to ${this.state!.model}${this.state!.billing === "plan" ? " on your plan" : ""}`, 3000);
		return true;
	}

	private async pickEffort(afterModel = false): Promise<void> {
		const list = this.state?.efforts ?? ALL_EFFORTS;
		if (!list.length) return this.say("this model has no adjustable effort");
		const items = ["default", ...list].map((e) => ({ value: e, label: e === "default" ? "model default" : e, description: e === (this.state?.effort ?? "default") ? "current" : "" }));
		this.showPicker(new Picker(afterModel ? `effort · ${this.state?.model}` : "how hard should I think?", items, (item) => {
			this.closeOverlay();
			void this.setEffort(item.value);
		}, () => this.closeOverlay(), { hint: afterModel ? "Esc keep current · Enter set effort" : undefined, selected: this.state?.effort ?? "default" }));
	}

	private async cycleEffort(): Promise<void> {
		if (this.busy) return this.say("change effort once I'm done");
		const list = this.state?.efforts ?? ALL_EFFORTS;
		if (!list.length) return this.say("this model has no adjustable effort");
		const next = list[(list.indexOf(this.state?.effort ?? "") + 1) % list.length];
		await this.setEffort(next);
	}

	private async setEffort(effort: string): Promise<void> {
		if (this.busy) return this.say("change effort once I'm done");
		if (effort !== "default" && this.state?.efforts && !this.state.efforts.includes(effort)) return this.say("that effort is not available for this model");
		const r = await this.core.request("set_effort", { effort: effort === "default" ? null : effort });
		if (!r.ok) return this.notice(r.error ?? "could not change effort", "error");
		this.state = r.data;
		this.say(`effort: ${effort}`, 1500);
	}

	private async doLogin(): Promise<void> {
		const dialog = new LoginDialog((text) => this.core.control("login_code", { text }), () => {
			this.core.control("abort");
		}, (text) => copyText(text), this.view);
		dialog.height = () => this.tui.terminal.rows;
		this.login = dialog;
		this.overlay?.hide();
		this.overlay = this.tui.showOverlay(dialog, { width: "80%", anchor: "center" });
		this.tui.setFocus(dialog);
		this.tui.requestRender();
		const r = await this.core.request("login");
		this.login = null;
		this.closeOverlay();
		if (!r.ok) {
			if (r.error === "aborted" || /cancel/i.test(r.error ?? "")) return this.say("sign-in cancelled");
			return this.notice(`sign-in didn't work: ${r.error}`, "error", "oops");
		}
		this.state = r.data.state;
		this.models = null;
		const who = r.data.account?.email ?? "you";
		this.celebrate = { mood: "happy", text: `signed in as ${who}!`, until: Date.now() + 4000 };
		if (this.state?.provider !== "chatgpt") this.notice("pick a ChatGPT model with /model (they're at the top) to use your plan.", "info");
	}

	private async pickSession(peer = false): Promise<void> {
		const r = await this.core.request("sessions", { peers: peer });
		if (!r.ok) return this.notice(r.error ?? "could not list sessions", "error");
		if (this.busy || this.overlay || this.quitting) return;
		const rows = r.data as any[];
		if (!rows.length) return this.say(peer ? "no other sessions to message yet" : "no earlier sessions yet");
		const ago = (ts: number) => {
			const s = Date.now() / 1000 - ts;
			return s < 3600 ? `${Math.max(1, Math.round(s / 60))}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`;
		};
		if (peer) rows.sort((a, b) => Number(!!b.open) - Number(!!a.open));
		const items = rows.map((s) => ({
			value: s.id,
			label: (s.task || "(no message)").replace(/\s+/g, " ").slice(0, 60),
			description: `${peer ? `${s.id} · ${s.open == null ? "" : s.open ? "open · " : "offline · "}` : ""}${ago(s.updated)} · ${s.turns} turns · ${tildify(s.workdir ?? "")} · ${s.status}`,
			search: `${s.task} ${s.id} ${s.workdir}`,
		}));
		this.showPicker(new Picker(peer ? "message a session" : "resume a session", items, (item) => {
			this.closeOverlay();
			if (peer) this.editor.setText(`/send ${item.value} `);
			else void this.resume(item.value);
		}, () => this.closeOverlay()));
	}

	private async resume(id: string, model?: string): Promise<boolean> {
		const r = await this.core.request("resume", { session: id, model, decisions: "forms" });
		if (!r.ok) {
			if (workerName) {
				process.stderr.write(`Office startup: ${r.error ?? "could not resume"}\n`);
				await this.quit();
			}
			this.notice(r.error ?? "could not resume", "error", "shy");
			return false;
		}
		this.state = r.data.state;
		this.resetChat();
		const status = r.data.status;
		this.renderHistory(r.data.history, status);
		await this.refreshSkills();
		this.notice(`resumed ${this.state!.session}${status && status !== "done" ? ` (it ${status === "interrupted" ? "was interrupted" : `ended: ${status}`}; say "continue" to carry on)` : ""}`, "faint", "idle");
		return true;
	}

	private renderHistory(history: any[], status?: string): void {
		const questions = new Map<string, string>();
		for (const h of history) {
			if (h.role === "user") {
				if (h.mail || h.text?.startsWith("[Office · ")) this.notice(h.text, "info");
				else if (!h.harness) this.chat.addChild(new UserMessage(h.text, h.images));
			} else if (h.role === "assistant") {
				if (h.reasoning?.trim()) {
					const thought = new Thought(this.view);
					thought.add(h.reasoning);
					this.steps().add(thought);
				}
				if (h.text?.trim()) {
					const m = new AssistantMessage(this.state?.workdir);
					m.addText(h.text);
					this.chat.addChild(m);
					if (!h.tool_calls?.length) this.markReply(m);
					this.lastAnswer = h.text;
				}
				for (const c of h.tool_calls ?? []) {
					if (c.tool === "ask_user" && typeof c.arguments?.question === "string") {
						questions.set(c.id, c.arguments.question); continue;
					}
					const b = new ToolBlock(c.id, c.tool ? JSON.stringify(c.arguments) : c.command, c.description, undefined, this.view, false, c.tool);
					b.settle(undefined);
					this.tools.set(c.id, b);
					this.steps().add(b);
				}
			} else if (h.role === "tool") {
				if (questions.has(h.id)) {
					let answer;
					try { answer = JSON.parse(h.content)?.answer; } catch { /* interrupted or invalid */ }
					this.receipt(questions.get(h.id)!, answer);
				} else this.tools.get(h.id)?.settle(h.content);
			}
		}
		// An unfinished run keeps its last steps open, so you can see where it stopped.
		this.foldSteps(status !== "done");
		this.tui.requestRender();
	}

	private copy(): void {
		if (!this.lastAnswer) return this.say("nothing to copy yet");
		this.say(copyText(this.lastAnswer) ? "copied ✧" : "copied (via the terminal) ✧", 1500);
	}

	private async export(arg: string): Promise<void> {
		const r = await this.core.request("history");
		if (!r.ok || !this.state?.session) return this.say("nothing to export yet");
		const out: string[] = [`# freeloop session ${this.state.session}`, "", `model: ${this.state.model}`, ""];
		for (const h of r.data as any[]) {
			if (h.role === "user" && !h.harness) out.push(`## you`, "", h.text, "");
			else if (h.role === "assistant") {
				if (h.text) out.push(`## freeloop`, "", h.text, "");
				for (const c of h.tool_calls ?? []) {
					if (c.tool) out.push(c.tool, "", "```json", JSON.stringify(c.arguments), "```", "");
					else out.push("```bash", c.command, "```", "");
				}
			} else if (h.role === "tool") out.push("```", h.content.trimEnd(), "```", "");
		}
		const path = arg || join(process.cwd(), `freeloop-${this.state.session}.md`);
		try {
			writeFileSync(path, out.join("\n"));
		} catch (e) {
			return this.notice(`could not export: ${(e as Error).message}`, "error");
		}
		this.notice(`saved to ${tildify(path)}`, "good");
	}

	private editTranscript(): void {
		const path = this.state?.transcript;
		if (!path) return this.say("there's no transcript until we've talked");
		const ok = this.externalEditor(path);
		this.notice(ok ? "thanks! I'll read your edits before my next step." : "the editor exited with an error; if you saved, I'll still check the file.", "faint", "tidying");
	}

	private detach(): void {
		const cmd = process.env.FREELOOP_OFFICE_TERMINAL === "tmux" ? ["tmux", "detach-client", "-s", `fl-${process.env.FREELOOP_OFFICE_WORKER}`]
			: ["screen", "-S", process.env.STY ?? "", "-X", "detach"];
		execFile(cmd[0], cmd.slice(1), err => { if (err) this.say(`could not detach: ${err.message}`); });
	}

	async quit(): Promise<void> {
		if (this.quitting) return;
		this.quitting = true;
		if (this.busy) this.core.control("abort");
		this.tui.stop({ preserveScreen: true });
		await this.core.stop();
		const sid = this.state?.session;
		process.stdout.write(`\n  ${paint(say.bye, "lavender")}${sid ? paint(`   resume with: freeloop -r ${sid}`, "faint") : ""}\n\n`);
		process.exit(0);
	}
}

const app = new App(parseArgs(process.argv.slice(2)));
for (const sig of ["SIGTERM", "SIGHUP"] as const) process.on(sig, () => void app.quit());
app.start();
