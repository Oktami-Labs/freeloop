// What the conversation is made of on screen. Each component returns lines no wider than the width it is given.
import { closeSync, openSync, readSync, statSync } from "node:fs";
import {
	type Component,
	fuzzyFilter,
	hyperlink,
	Input,
	Markdown,
	type SelectItem,
	type TuiMouseEvent,
	type TuiMouseEventResult,
	SelectList,
	matchesKey,
	Key,
	truncateToWidth,
	visibleWidth,
	wrapTextWithAnsi,
} from "@earendil-works/pi-tui";
import { linkImageCaptions, resolveLineLinks } from "./links.js";
import { face, type Mood, SPINNER } from "./personality.js";
import { markdownTheme, paint, selectTheme, t } from "./theme.js";

/** Wrap plain or styled text to width, each line prefixed (the prefix counts toward the width). */
export function wrap(text: string, width: number, first: string, rest = " ".repeat(visibleWidth(first))): string[] {
	const inner = Math.max(4, width - visibleWidth(first));
	const out: string[] = [];
	for (const [i, line] of wrapTextWithAnsi(text, inner).entries()) {
		out.push(truncateToWidth((i === 0 ? first : rest) + line, width));
	}
	return out.length ? out : [truncateToWidth(first, width)];
}

export function fmtDuration(s: number): string {
	if (s < 1) return `${Math.max(1, Math.round(s * 1000))}ms`;
	if (s < 10) return `${s.toFixed(1)}s`;
	if (s < 60) return `${Math.round(s)}s`;
	const seconds = Math.round(s);
	const m = Math.floor(seconds / 60);
	return m < 60 ? `${m}m${String(seconds % 60).padStart(2, "0")}s` : `${Math.floor(m / 60)}h${m % 60}m`;
}

export function fmtTokens(n: number): string {
	if (n < 1000) return String(n);
	if (n < 100_000) return `${(n / 1000).toFixed(1)}k`;
	if (n < 1_000_000) return `${Math.round(n / 1000)}k`;
	return `${(n / 1_000_000).toFixed(1)}M`;
}

/** Strip escape sequences and control characters a command may print, so output can't repaint the screen. */
export function clean(text: string): string {
	return text
		.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")
		.replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g, "")
		.replace(/\x1b[@-_]/g, "")
		.replace(/\r\n/g, "\n")
		.replace(/[^\n\t\x20-\x7e -￿]/g, "")
		.replace(/\t/g, "    ");
}

// ---- messages ---------------------------------------------------------------------------------------------------- //

// A spinner frame should not re-wrap the whole transcript. Keep only the last width/view.
abstract class TranscriptBlock implements Component {
	private cached?: { width: number; mode: boolean; lines: string[] };
	protected cacheMode(): boolean | undefined { return false; }
	protected abstract draw(width: number): string[];
	render(width: number): string[] {
		const mode = this.cacheMode(); // undefined for a live clock/spinner
		if (this.cached?.width === width && this.cached.mode === mode) return this.cached.lines;
		const lines = this.draw(width);
		if (mode !== undefined) this.cached = { width, mode, lines };
		return lines;
	}
	invalidate(): void { this.cached = undefined; }
}

export class UserMessage extends TranscriptBlock {
	constructor(
		private text: string,
		private images = 0,
		private kind: "user" | "steer" | "bang" | "harness" = "user",
	) { super(); this.text = clean(text); }

	protected draw(width: number): string[] {
		if (this.kind === "harness") return ["", ...wrap(t.faint(this.text), width, t.faint("· "), "  ")];
		const mark = { user: "❯ ", steer: "↳ ", bang: "! " }[this.kind];
		const lines = wrap(this.text, width, mark, "  ");
		if (this.images) lines.push(truncateToWidth(`  ⧉ ${this.images} image${this.images > 1 ? "s" : ""}`, width));
		// Paint after wrapping; every row (including the caption) ends with its own color reset.
		// pi-tui navigates between OSC 133 prompt starts (Ctrl+↑/↓). Mark the first actual
		// content row, not every wrapped line. Markers are UI only, never part of chat text.
		return ["", ...lines.map((line, i) => (i === 0 ? "\x1b]133;A\x07" : "") + t.userLine(truncateToWidth(line, width, "", true)))];
	}
}

export class AssistantMessage extends TranscriptBlock {
	private latest = false;
	setLatest(latest: boolean): void {
		this.latest = latest;
		super.invalidate();
	}
	text = "";
	private markdownDirty = true;
	private md = new Markdown("", 2, 0, markdownTheme);
	constructor(private workdir = process.cwd()) { super(); }

	addText(delta: string): void {
		this.text += delta;
		this.markdownDirty = true;
		super.invalidate();
	}
	reset(): void {
		this.text = "";
		this.markdownDirty = true;
		super.invalidate();
	}
	get empty(): boolean {
		return !this.text.trim();
	}

	protected draw(width: number): string[] {
		if (!this.text.trim()) return [];
		if (this.markdownDirty) {
			this.md.setText(linkImageCaptions(clean(this.text).trimEnd()));
			this.markdownDirty = false;
		}
		const out = ["", ...(this.latest ? [t.blue("  ▌ Reply")] : []), ...this.md.render(width).map(l => resolveLineLinks(l, this.workdir))];
		return out.map((l) => truncateToWidth(l, width));
	}
	override invalidate(): void {
		super.invalidate();
		this.md.invalidate();
	}
}

/** The model's reasoning before a step: its latest line, or all of it with ctrl+t. */
export class Thought extends TranscriptBlock {
	text = "";
	constructor(private view: { showThinking: boolean }) { super(); }
	add(delta: string): void {
		this.text += delta;
		super.invalidate();
	}
	reset(): void {
		this.text = "";
		super.invalidate();
	}
	get empty(): boolean {
		return !this.text.trim();
	}
	protected cacheMode(): boolean { return this.view.showThinking; }
	protected draw(width: number): string[] {
		const thought = clean(this.text).trim();
		if (!thought) return [];
		if (this.view.showThinking) return thought.split("\n").flatMap((line) => wrap(t.italic(line), width, t.faint("  ┊ ")));
		const last = thought.split("\n").filter((l) => l.trim()).pop() ?? "";
		return [truncateToWidth(t.faint("  ∴ ") + t.italic(last.replace(/\*\*/g, "").trim()), width)];
	}
}

export class Notice extends TranscriptBlock {
	constructor(
		private text: string,
		private tone: "info" | "warn" | "error" | "good" | "faint" = "info",
		private mood?: Mood,
	) { super(); this.text = clean(text); }
	protected draw(width: number): string[] {
		const color = { info: t.blue, warn: t.butter, error: t.coral, good: t.mint, faint: t.faint }[this.tone];
		const lead = this.mood && this.tone !== "warn" && this.tone !== "error" ? `${face(this.mood)} ` : "";
		return ["", ...this.text.split("\n").flatMap((l, i) => wrap(color(l), width, i === 0 ? "  " + color(lead) : "  " + " ".repeat(visibleWidth(lead))))];
	}
}

// ---- tool calls -------------------------------------------------------------------------------------------------- //

function tail(path: string, bytes = 16_384): string {
	let fd: number | undefined;
	try {
		const size = statSync(path).size;
		const start = Math.max(0, size - bytes);
		const buf = Buffer.alloc(size - start);
		fd = openSync(path, "r");
		readSync(fd, buf, 0, buf.length, start);
		let s = buf.toString("utf8");
		if (start > 0) s = s.slice(s.indexOf("\n") + 1);
		return s;
	} catch {
		return "";
	} finally {
		if (fd !== undefined) closeSync(fd);
	}
}

/** The `[exit 0, 1.2s]` line the harness appends for the model; the block shows it its own way. */
function stripMarker(text: string): string {
	return text.replace(/\n?\[(exit -?\d+, [\d.]+s|killed by signal \d+, [\d.]+s|killed after \d+s timeout)\]\s*$/, "");
}

export class ToolBlock extends TranscriptBlock {
	running = true;
	private output = "";
	private exit: number | null = null;
	private killed = false;
	private mcpError: boolean | undefined;
	private duration = 0;
	private started = Date.now();
	interrupted = false;

	constructor(
		readonly callId: string | undefined,
		private command: string,
		private description: string | undefined,
		private outPath: string | undefined,
		private view: { expandTools: boolean; tick: number },
		private manual = false,
		private toolName?: string,
	) { super(); }

	/** Re-read the live output file; returns true if it changed. */
	poll(): boolean {
		if (!this.running || !this.outPath) return false;
		const next = tail(this.outPath);
		if (next === this.output) return false;
		this.output = next;
		return true;
	}

	finish(d: { exit_code?: number | null; killed?: boolean; is_error?: boolean; duration_s: number; chars: number; result?: string }): void {
		this.running = false;
		this.exit = d.exit_code ?? null;
		this.killed = d.killed ?? false;
		this.mcpError = d.is_error;
		this.duration = d.duration_s;
		const fromFile = this.outPath ? tail(this.outPath, 256_000) : "";
		this.output = fromFile || this.stripResult(d.result || this.output);
	}

	private stripResult(result: string): string {
		return this.toolName ? result.replace(/(?:^|\n)\[(?:Image|MCP) (?:ok|error), [\d.]+s\]\s*$/, "") : stripMarker(result);
	}

	/** For history: a finished call whose output we only know from the transcript. */
	settle(result: string | undefined): void {
		this.running = false;
		this.invalidate();
		this.output = result ?? "";
		this.interrupted = this.output.startsWith("[harness] interrupted");
		if (this.toolName) {
			const marker = /(?:^|\n)\[(?:Image|MCP) (ok|error), ([\d.]+)s\]\s*$/.exec(this.output);
			this.mcpError = marker ? marker[1] === "error" : undefined;
			this.duration = marker ? Number(marker[2]) : 0;
			this.output = this.interrupted ? "" : this.stripResult(this.output);
			return;
		}
		const m = /(?:^|\n)\[exit (-?\d+), ([\d.]+)s\]\s*$/.exec(this.output);
		const signal = /(?:^|\n)\[killed by signal (\d+), ([\d.]+)s\]\s*$/.exec(this.output);
		this.exit = m ? Number(m[1]) : signal ? -Number(signal[1]) : null;
		this.duration = m ? Number(m[2]) : signal ? Number(signal[2]) : 0;
		this.killed = /(?:^|\n)\[killed after \d+s timeout\]\s*$/.test(this.output);
		this.output = this.interrupted ? "" : stripMarker(this.output);
	}

	stopInterrupted(): void {
		if (!this.running) return;
		this.running = false;
		this.interrupted = true;
		this.duration = (Date.now() - this.started) / 1000;
	}

	protected cacheMode(): boolean | undefined { return this.running ? undefined : this.view.expandTools; }

	get failed(): boolean {
		return !this.running && Boolean(this.interrupted || this.killed || this.mcpError || (this.exit !== null && this.exit !== 0));
	}

	/** What the step was, as plain text: the description, the MCP tool, or the command's first line. */
	get label(): string {
		const description = this.description ? clean(String(this.description)).replace(/\s+/g, " ").trim() : "";
		return this.toolName ? clean(this.toolName) : description || clean(this.command).trim().split("\n", 1)[0] || "bash";
	}

	protected draw(width: number): string[] {
		const bad = this.interrupted || this.killed || this.mcpError || (this.exit !== null && this.exit !== 0);
		const mark = this.running ? t.accent(SPINNER[this.view.tick % SPINNER.length])
			: bad ? t.coral("!") : this.exit === null && this.mcpError === undefined ? t.faint("·") : t.mint("✓");
		const cmd = clean(this.command).trim();
		const description = this.description ? clean(String(this.description)).replace(/\s+/g, " ").trim() : "";
		const label = this.toolName ? t.accent(clean(this.toolName)) : description ? t.accent(description) : t.faint("$ ") + t.lilac(cmd.split("\n", 1)[0] || "bash");
		const failure = this.interrupted ? "interrupted" : this.killed ? "timed out" : this.mcpError ? "error" : this.exit !== null && this.exit < 0 ? `signal ${-this.exit}` : `exit ${this.exit}`;
		const meta = bad ? t.coral(failure) : this.running ? t.dim(fmtDuration((Date.now() - this.started) / 1000))
			: this.duration ? t.faint(fmtDuration(this.duration)) : "";
		const out = [spread(`  ${mark} ${label}`, meta, width)];
		const expanded = this.view.expandTools;
		if (expanded) {
			const lines = cmd.split("\n");
			// With no description the header already shows line one. Show it again only if it was clipped.
			const start = this.toolName || description || visibleWidth(label) + visibleWidth(meta) + 6 > width ? 0 : 1;
			for (const [i, line] of lines.slice(start, 40).entries()) {
				out.push(truncateToWidth(t.faint(i === 0 && start === 0 && !this.toolName ? "    $ " : "      ") + t.lilac(line), width));
			}
			if (lines.length > 40) out.push(truncateToWidth(t.faint(`      … ${lines.length - 40} more command lines`), width));
		}
		// Success needs no log dump. Failures get the last diagnostic; manual !commands keep a useful preview.
		if (expanded || this.manual || bad) {
			const body = clean(this.output).trimEnd();
			if (body) {
				const lines = body.split("\n");
				const keep = expanded ? 200 : this.manual ? 4 : 1;
				if (lines.length > keep && (expanded || this.manual)) out.push(truncateToWidth(t.faint(`    │ … ${lines.length - keep} lines above`), width));
				for (const line of lines.slice(-keep)) out.push(truncateToWidth(t.faint("    │ ") + t.dim(line), width));
			}
		}
		return out;
	}
}

/**
 * A run of steps between two messages: thoughts and tool calls, one line each. While the agent works every step
 * shows. Once a run is done the group folds into one line; ctrl+o or ctrl+t opens every group again.
 */
export class Steps implements Component {
	readonly children: (Thought | ToolBlock)[] = [];
	collapsed = false;
	constructor(private view: { expandTools: boolean; showThinking: boolean }) {}

	add(step: Thought | ToolBlock): void {
		this.children.push(step);
	}
	get tools(): ToolBlock[] {
		return this.children.filter((c): c is ToolBlock => c instanceof ToolBlock);
	}

	render(width: number): string[] {
		const open = !this.collapsed || this.view.expandTools || this.view.showThinking;
		const tools = this.tools;
		let lines: string[];
		if (open) lines = this.children.flatMap((c) => c.render(width));
		else if (tools.length === 1) lines = tools[0].render(width);
		else if (tools.length > 1) lines = [this.summary(tools, width)];
		else lines = [];
		return lines.length ? ["", ...lines] : [];
	}

	private summary(tools: ToolBlock[], width: number): string {
		const failed = tools.filter((b) => b.failed).length;
		const labels = [...new Set(tools.map((b) => b.label))];
		const mark = failed ? t.coral("!") : t.mint("✓");
		const left = `  ${mark} ${t.accent(`${tools.length} steps`)}  ${labels.map((l) => t.dim(l)).join(t.faint(" · "))}`;
		return spread(left, failed ? t.coral(`${failed} failed`) : "", width);
	}

	invalidate(): void {
		for (const c of this.children) c.invalidate();
	}
}

// ---- the working line, the queue and the footer ------------------------------------------------------------------ //

export class Status implements Component {
	lines: string[] = [];
	render(width: number): string[] {
		return this.lines.map((l) => truncateToWidth(l, width));
	}
	invalidate(): void {}
}

/** A left and right part on one line; the left part gives way first. */
export function spread(left: string, right: string, width: number): string {
	const rw = visibleWidth(right);
	if (!rw) return truncateToWidth(left, width);
	if (rw + 2 > width) return truncateToWidth(left, width);
	const l = truncateToWidth(left, width - rw - 2);
	return l + " ".repeat(Math.max(2, width - visibleWidth(l) - rw)) + right;
}

// ---- pickers ----------------------------------------------------------------------------------------------------- //

export type PickItem = SelectItem & { search?: string };

type PickerOptions = {
	preview?: boolean; // keep the selected description readable even when its column is clipped
	hint?: string | ((item: PickItem | null) => string);
	selected?: string;
	initial?: PickItem[]; // e.g. suggestions before searching the full catalog
};

/** A titled, fuzzy-filterable list in an overlay. Type to filter, arrows to move, Enter to pick, Esc to close. */
export class Picker implements Component {
	focused = false;
	private filter = new Input({ prompt: "", placeholder: "type to filter", placeholderStyle: t.faint });
	height = () => Infinity;
	private list: SelectList;
	private hits: PickItem[];
	private listRow = 0;
	private pageSize = 12;
	private initialSelection?: string;
	private initial: PickItem[];
	private hasDescriptions: boolean;
	constructor(
		private title: string,
		private items: PickItem[],
		private onPick: (item: PickItem) => void,
		private onClose: () => void,
		private options: PickerOptions = {},
	) {
		this.initial = options.initial ?? items;
		this.hits = this.initial;
		this.hasDescriptions = items.some(x => x.description);
		this.list = this.makeList(this.initial);
		this.select(options.selected);
	}

	private select(value?: string): void {
		if (value !== undefined) this.list.setSelectedIndex(this.hits.findIndex(x => x.value === value));
	}

	private makeList(items: PickItem[]): SelectList {
		const list = new SelectList(items, this.pageSize, selectTheme, { minPrimaryColumnWidth: 24, maxPrimaryColumnWidth: 48 });
		list.onSelect = (item) => this.onPick(item as PickItem);
		list.onCancel = () => this.onClose();
		return list;
	}

	handleInput(data: string): void {
		if (matchesKey(data, Key.escape) || matchesKey(data, Key.ctrl("c"))) return this.onClose();
		if (matchesKey(data, Key.up) || matchesKey(data, Key.down) || matchesKey(data, Key.enter) ||
			matchesKey(data, Key.pageUp) || matchesKey(data, Key.pageDown)) {
			return this.list.handleInput(data);
		}
		const before = this.filter.getValue();
		if (matchesKey(data, Key.ctrl("u"))) this.filter.setValue("");
		else this.filter.handleInput(data);
		const q = clean(this.filter.getValue()).replace(/\n/g, " ");
		if (q !== this.filter.getValue()) this.filter.setValue(q);
		if (q !== before) {
			if (!before.trim()) this.initialSelection = this.list.getSelectedItem()?.value;
			this.hits = q.trim() ? fuzzyFilter(this.items, q, (x) => x.search ?? `${x.label} ${x.value} ${x.description ?? ""}`) : this.initial;
			this.list = this.makeList(this.hits);
			if (!q.trim()) this.select(this.initialSelection);
		}
	}

	handleMouse(event: TuiMouseEvent): TuiMouseEventResult | undefined {
		return this.list.handleMouse({ ...event, y: event.y - this.listRow });
	}

	render(width: number): string[] {
		const height = this.height();
		const framed = height >= 7 && width >= 10;
		const inner = Math.max(1, width - (framed ? 4 : 0));
		const filterRow = height >= 2;
		const selected = this.list.getSelectedItem();
		// A narrow SelectList drops its description column. Keep the active item's meaning
		// under the list instead. Reserve a stable footprint while moving between choices.
		const preview = (this.options.preview || inner <= 60) && this.hasDescriptions;
		const bodyRoom = Math.max(1, height - (framed ? 3 : 0) - Number(filterRow));
		const detailRows = preview ? Math.min(height < 8 ? 1 : inner >= 60 ? 2 : 3, bodyRoom - 1) : 0;
		const room = bodyRoom - detailRows;
		// SelectList adds a count row when not all hits fit. At one row, show just the selection.
		const pageSize = Math.max(1, Math.min(12, room - Number(this.hits.length > room)));
		if (this.pageSize !== pageSize) {
			this.pageSize = pageSize;
			this.list = this.makeList(this.hits);
			this.select(selected?.value);
		}
		const border = (s: string) => paint(s, "periwinkle");
		const box = (s: string) => framed ? border("│ ") + truncateToWidth(s, inner, "…", true) + border(" │") : truncateToWidth(s, inner);
		const title = truncateToWidth(clean(this.title).replace(/\n/g, " "), Math.max(1, width - 5));
		const out = framed ? [border("╭─ ") + t.accentBold(title) + border(" " + "─".repeat(Math.max(0, width - visibleWidth(title) - 5)) + "╮")] : [];
		this.filter.focused = this.focused;
		if (filterRow) {
			const prefix = inner > 3 ? t.dim("⌕ ") : "";
			out.push(box(prefix + (this.filter.render(inner - visibleWidth(prefix))[0] ?? "")));
		}
		this.listRow = out.length;
		const rows = this.hits.length ? this.list.render(inner) : [t.dim(this.filter.getValue().trim() ? "No matches · Ctrl+U clears" : "Type to search all models")];
		for (const l of rows.slice(0, room)) out.push(box(l));
		if (detailRows && selected) {
			const lines = wrapTextWithAnsi(clean(selected.description ?? "").replace(/\s+/g, " "), inner);
			for (let i = 0; i < detailRows; i++) {
				const clipped = i === detailRows - 1 && lines.length > detailRows;
				out.push(box(t.dim(clipped ? truncateToWidth(lines[i], inner - 1, "") + "…" : lines[i] ?? "")));
			}
		}
		if (framed) {
			const h = this.options.hint;
			const hint = typeof h === "function" ? h(selected) : h ?? "Esc close · ↑↓ move · Enter pick";
			out.push(box(t.faint(this.hits.length ? hint : "Esc close")));
			out.push(border("╰" + "─".repeat(Math.max(0, width - 2)) + "╯"));
		}
		return out.slice(0, height).map((l) => truncateToWidth(l, width));
	}
	invalidate(): void {
		this.list.invalidate();
	}
}

/** The sign-in dialog: shows the link, waits, and takes a pasted redirect URL when the browser can't come back. */
export class LoginDialog implements Component {
	height = () => Infinity;
	focused = false;
	private input = new Input({ prompt: "", placeholder: "…or paste the URL your browser ended on", placeholderStyle: t.faint });
	url = "";
	note = "";
	constructor(
		private onPaste: (text: string) => void,
		private onCancel: () => void,
		private onCopy: (text: string) => void,
		private view: { tick: number },
	) {
		this.input.onSubmit = (v) => {
			if (v.trim()) {
				this.onPaste(v.trim());
				this.note = "checking…";
				this.input.setValue("");
			}
		};
	}

	handleInput(data: string): void {
		if (matchesKey(data, Key.escape) || matchesKey(data, Key.ctrl("c"))) return this.onCancel();
		if (matchesKey(data, Key.ctrl("y")) && this.url) {
			this.onCopy(this.url);
			this.note = "link copied ✧";
			return;
		}
		this.input.handleInput(data);
	}

	render(width: number): string[] {
		const inner = Math.max(10, width - 4);
		const border = (s: string) => paint(s, "mint");
		const box = (s: string) => border("│ ") + truncateToWidth(s, inner) + " ".repeat(Math.max(0, inner - visibleWidth(truncateToWidth(s, inner)))) + border(" │");
		const title = "Sign in with ChatGPT";
		const out = [border("╭─ ") + paint(title, "mint", { bold: true }) + border(" " + "─".repeat(Math.max(0, width - title.length - 5)) + "╮")];
		this.input.focused = this.focused;
		if (this.height() < 15) {
			const input = box(this.input.render(inner)[0] ?? "");
			const link = this.url ? hyperlink(t.blue("open sign-in link"), this.url) + t.dim(" · ctrl+y copy") : t.dim("getting a link…");
			const rows = this.height() < 3 ? [input, box(link)] : [...out, box(link), input, box(t.dim(this.note || "esc to cancel"))];
			return rows.slice(0, this.height()).map((l) => truncateToWidth(l, width));
		}
		out.push(box(""));
		out.push(box(`${t.accent(face("waiting"))}  ${this.url ? "I opened your browser. Finish signing in there." : "getting a sign-in link…"}`));
		out.push(box(""));
		if (this.url) {
			out.push(box(t.dim("If nothing opened, click the link or press ctrl+y to copy it:")));
			for (const l of wrapTextWithAnsi(this.url, inner).slice(0, 4)) out.push(box(hyperlink(t.blue(l), this.url)));
			out.push(box(""));
		}
		out.push(box(this.input.render(inner)[0] ?? ""));
		if (this.note) out.push(box(t.dim(this.note)));
		out.push(box(""));
		out.push(box(t.faint("Your plan's usage is shared with ChatGPT and Codex. esc to cancel")));
		out.push(border("╰" + "─".repeat(Math.max(0, width - 2)) + "╯"));
		return out.map((l) => truncateToWidth(l, width));
	}
	invalidate(): void {}
}
