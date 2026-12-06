import { type Component, Input, Key, matchesKey, truncateToWidth, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { clean, wrap } from "./components.js";
import { t } from "./theme.js";

export type Question = {
	token: string; question: string; options: { label: string; description?: string }[];
	mode?: "single" | "multi" | "text"; recommended?: string;
};
export type Answer = { option: number } | { text: string } | { options: number[]; text?: string };

export function receiptText(answer: unknown): string {
	if (typeof answer === "string") return `You chose: ${answer}`;
	if (Array.isArray(answer) && answer.length && answer.every(a => typeof a === "string")) {
		return `You chose:\n${answer.map(a => `  • ${a}`).join("\n")}`;
	}
	return "Not answered";
}

/** Focus, checked values, and confirmation are separate. Typing goes straight to the always-present answer line. */
export class DecisionCard implements Component {
	readonly capturesViewportInput = true;
	focused = false;
	private active: number; // option index, or options.length for the text field
	private checked = new Set<number>();
	private sending = false;
	private error = "";
	private input = new Input({ prompt: "  ✎ ", placeholder: "Type your answer…", placeholderStyle: t.dim });
	private hitRows: number[] = [];
	private offset = 0;
	private pageSize = 1;
	private manualScroll = false;
	constructor(readonly q: Question, private height: () => number, private confirm: (a: Answer) => void,
		private inspect: () => void, private abort: () => void) {
		this.active = Math.max(0, q.options.findIndex(o => o.label === q.recommended));
	}
	private get writing(): boolean { return this.active === this.q.options.length; }
	private get multi(): boolean { return this.q.mode === "multi"; }
	private toggle(i: number): void { if (!this.checked.delete(i)) this.checked.add(i); }
	rejected(message: string): void { this.sending = false; this.error = clean(message); }

	private submit(): void {
		const text = this.input.getValue().trim();
		let result: Answer;
		if (this.multi) {
			const options = [...this.checked].sort((a, b) => a - b);
			if (!options.length && !text) { this.error = "Select with Space, or type your answer."; return; }
			result = { options, ...(text ? { text } : {}) };
		} else if (this.writing) {
			if (!text) return;
			result = { text };
		} else result = { option: this.active };
		this.sending = true;
		this.confirm(result);
	}
	handleInput(data: string): void {
		if (matchesKey(data, Key.ctrl("c"))) return this.abort();
		if (this.sending) return;
		if (matchesKey(data, Key.escape)) return this.inspect();
		if (matchesKey(data, Key.pageUp) || matchesKey(data, Key.pageDown)) {
			this.scroll(matchesKey(data, Key.pageUp) ? -this.pageSize : this.pageSize);
			return;
		}
		// Paging is read-only. Bring a scrolled-away option back before acting on it.
		const hidden = this.manualScroll && !this.writing && !this.hitRows.includes(this.active);
		this.manualScroll = false;
		if (hidden && (matchesKey(data, Key.enter) || matchesKey(data, Key.space))) return;
		this.error = "";
		const size = this.q.options.length + 1;
		if (matchesKey(data, Key.down) || matchesKey(data, Key.tab)) this.active = (this.active + 1) % size;
		else if (matchesKey(data, Key.up) || matchesKey(data, Key.shift("tab"))) this.active = (this.active + size - 1) % size;
		else if (matchesKey(data, Key.enter)) this.submit();
		else if (this.multi && !this.writing && matchesKey(data, Key.space)) this.toggle(this.active);
		else {
			// Input decodes printable Kitty/xterm keys, IME text and bracketed paste. Don't mistake
			// an unhandled shortcut for a request to change focus, or discard the first keystroke.
			const before = this.input.getValue();
			this.input.handleInput(data);
			const after = this.input.getValue();
			if (after !== before) {
				const safe = clean(after).replace(/\n/g, " ");
				if (safe !== after) this.input.setValue(safe);
				this.active = size - 1;
			}
		}
	}
	private scroll(delta: number): void {
		this.manualScroll = true;
		this.offset = Math.max(0, this.offset + delta);
	}
	handleMouse(event: TuiMouseEvent) {
		if (event.type === "wheel" && event.wheelDelta) {
			this.scroll(event.wheelDelta);
			return { handled: true };
		}
		if (event.type !== "click" || event.button !== "left" || this.sending) return undefined;
		const i = this.hitRows[event.y];
		if (i === undefined || i < 0) return undefined;
		this.active = i;
		this.manualScroll = false;
		if (this.multi && !this.writing) this.toggle(i);
		this.error = "";
		return { handled: true };
	}

	render(width: number): string[] {
		const cap = Math.max(1, this.height());
		const mode = this.multi ? "Select all that apply" : this.q.options.length ? "Choose one" : "Written answer";
		const header = "  " + t.decisionBadge(" DECISION NEEDED ") + t.dim(`  ${mode}`);
		const hint = this.multi ? "Space toggle · Enter send checks + text · Esc inspect" : this.writing
			? "Enter send answer · Esc inspect" : "↑↓ choose · Enter confirm · or just type · Esc inspect";

		const inputIndex = this.q.options.length;
		this.input.focused = this.focused && this.writing;
		const placeholder = this.multi ? "Type an additional answer…" : "Type your own answer…";
		const field = this.writing ? this.input.render(width)[0] : t.dim(`  ✎ ${this.input.getValue() || placeholder}`);

		// All option labels and descriptions participate in layout, selected or not. Only the paint changes.
		// On short terminals, scroll *inside* the same footprint and keep the active choice in view.
		const body = wrap(clean(this.q.question), width, "  ").map(t.bold);
		const promptHeight = body.length;
		const ids = body.map(() => -1);
		let anchor = 0;
		for (const [i, opt] of this.q.options.entries()) {
			const active = this.active === i;
			const prefix = (active ? "  ▸ " : "    ") + (this.multi ? this.checked.has(i) ? "[x] " : "[ ] " : "");
			if (active) anchor = body.length;
			const label = clean(opt.label) + (opt.label === this.q.recommended ? "  · recommended" : "");
			const lines = wrap(label, width, prefix).map(l => active ? t.decisionFocus(truncateToWidth(l, width, "", true)) : l);
			if (opt.description) lines.push(...wrap(clean(opt.description), width, this.multi ? "        " : "    ").map(t.dim));
			body.push(...lines);
			ids.push(...lines.map(() => i));
		}
		const title = cap >= 3 ? [header] : [];
		const showFooter = cap >= 4;
		const room = cap - title.length - Number(showFooter) - 1; // pinned answer field, even when not editing
		if (room === 0) {
			this.hitRows = [this.active];
			return [truncateToWidth(this.writing ? field : body[anchor], width)];
		}
		// Pin the question above the scroll region whenever it leaves room for at least one choice.
		const sticky = promptHeight < room ? promptHeight : 0;
		const visible = Math.min(room - sticky, body.length - sticky);
		this.pageSize = Math.max(1, visible);
		this.offset = Math.min(this.offset, body.length - visible - sticky);
		if (!this.writing && !this.manualScroll) {
			this.offset = Math.max(0, anchor - sticky - visible + 1, Math.min(this.offset, anchor - sticky));
		}
		const start = sticky + this.offset;
		this.hitRows = [...title.map(() => -1), ...ids.slice(0, sticky), ...ids.slice(start, start + visible), inputIndex];
		const help = (body.length > room ? "PgUp/Dn read · " : "") + hint;
		const foot = showFooter ? ["  " + (this.error ? t.coral(this.error) : t.dim(this.sending ? "Sending…" : help))] : [];
		return [...title, ...body.slice(0, sticky), ...body.slice(start, start + visible), field, ...foot]
			.map(l => truncateToWidth(l, width));
	}
	invalidate(): void { this.input.invalidate(); }
}
