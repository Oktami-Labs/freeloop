import assert from "node:assert/strict";
import test from "node:test";
import { TuiAltScreen, visibleWidth } from "@earendil-works/pi-tui";
import { screenLayout } from "../dist/screen.js";

// Exercise pi-tui's actual layout, diffing and keyboard routing without requiring a TTY in CI.
test("full height on frame one; only history scrolls; normal changes never clear the screen", () => {
	const writes = [];
	const terminal = {
		rows: 24, columns: 60, start(input) { this.input = input; }, stop() {},
		hideCursor() {}, showCursor() {}, write(data) { writes.push(data); },
	};
	const ui = new TuiAltScreen(terminal);
	const lines = (...rows) => ({ rows, render() { return this.rows; }, invalidate() {} });
	const chat = lines(), status = lines(""), editor = lines("draft"), footer = lines("session", "model");
	ui.setLayoutRoot(screenLayout(lines("welcome"), chat, status, editor, footer));
	const frame = () => { ui.renderNow(); return ui.getScreenLines(); };
	try {
		ui.start();
		let rows = frame();
		assert.equal(rows.length, 24);
		assert.match(rows[0], /welcome/);
		assert.match(rows.at(-3), /draft/);
		assert.match(rows.at(-1), /model/);
		const initialRedraws = ui.fullRedraws;
		writes.length = 0;
		chat.rows = Array.from({ length: 100 }, (_, i) => `message ${i}`);
		status.rows = ["writing"];
		assert.match(frame().at(-5), /message 99/);
		terminal.input("\x1b[5~"); // Page Up
		const before = frame();
		assert.equal(ui.isFollowingOutput, false);
		chat.rows = [...chat.rows, "latest"];
		assert.deepEqual(frame(), before);
		ui.scrollToBottom();
		assert.match(frame().at(-5), /latest/);
		const overlay = ui.showOverlay(lines("choose"));
		assert.ok(frame().some((l) => l.includes("choose")));
		overlay.hide();
		chat.rows = [];
		rows = frame();
		assert.ok(!rows.some((l) => /message|choose|latest/.test(l)));
		assert.equal(ui.fullRedraws, initialRedraws);
		assert.ok(!writes.join("").includes("\x1b[2J"));
		for (const [h, w] of [[8, 24], [1, 5], [40, 100]]) {
			terminal.rows = h; terminal.columns = w;
			rows = frame();
			assert.equal(rows.length, h);
			assert.ok(rows.some((l) => l.includes("draft")));
			assert.ok(rows.every((l) => visibleWidth(l) <= w));
		}
	} finally {
		ui.stop({ preserveScreen: true });
	}
	assert.ok(writes.at(-1).includes("\x1b[?1049l"));
});

test("real mouse input: place caret inside wide text, drag-copy, word selection and safe Ctrl+C", async () => {
	const { FreeEditor } = await import("../dist/editor.js");
	const { editorTheme } = await import("../dist/theme.js");
	const terminal = { rows: 15, columns: 32, start(fn) { this.input = fn; }, stop() {}, hideCursor() {}, showCursor() {}, write() {} };
	const copied = [];
	const ui = new TuiAltScreen(terminal, false, undefined, { copySelection: async (v) => { copied.push(v); return true; } });
	const editor = new FreeEditor(ui, editorTheme(), { paddingX: 1 });
	const empty = { render: () => [], invalidate() {} };
	ui.setLayoutRoot(screenLayout(empty, empty, empty, editor, empty));
	editor.setText("猫 hello world");
	ui.setFocus(editor);
	try {
		ui.start(); ui.renderNow();
		const row = ui.getScreenLines().findIndex((l) => l.includes("hello")) + 1;
		const mouse = (x, button = 0, release = false) => terminal.input(`\x1b[<${button};${x};${row}${release ? "m" : "M"}`);
		const click = (x) => { mouse(x); mouse(x, 0, true); };
		click(5);
		assert.deepEqual(editor.getCursor(), { line: 0, col: 2 });
		terminal.input("X"); ui.renderNow();
		assert.equal(editor.getText(), "猫 Xhello world");
		mouse(6); mouse(11, 32); mouse(11, 0, true);
		assert.equal(copied.at(-1), "hello");
		let shortcuts = 0;
		editor.onKey = () => { shortcuts++; return false; };
		terminal.input("\x03");
		assert.equal(shortcuts, 0);
		assert.equal(ui.hasActiveSelection(), false);
		click(13); click(13);
		assert.equal(copied.at(-1), "world");
		await Promise.resolve();
	} finally { ui.stop({ preserveScreen: true }); }
});

test("Ctrl+Up/Down land on user prompts, not wrapped continuations or harness rows", async () => {
	const { UserMessage } = await import("../dist/components.js");
	const { Container } = await import("@earendil-works/pi-tui");
	const terminal = { rows: 11, columns: 32, start(fn) { this.input = fn; }, stop() {}, hideCursor() {}, showCursor() {}, write() {} };
	const ui = new TuiAltScreen(terminal);
	const fixed = (...r) => ({ render: () => r, invalidate() {} });
	const history = new Container();
	for (const [label, kind] of [["FIRST", "user"], ["meter", "harness"], ["SECOND", "steer"], ["THIRD", "user"]]) {
		history.addChild(new UserMessage(label + " wrapped words".repeat(5), 0, kind));
		history.addChild(fixed(...Array(9).fill("response")));
	}
	ui.setLayoutRoot(screenLayout(fixed("header"), history, fixed(""), fixed("unsent draft"), fixed("footer")));
	const frame = () => { ui.renderNow(); return ui.getScreenLines(); };
	try {
		ui.start(); frame();
		for (const [key, prompt] of [["A", "THIRD"], ["A", "SECOND"], ["A", "FIRST"], ["B", "SECOND"]]) {
			terminal.input(`\x1b[1;5${key}`);
			const rows = frame();
			assert.ok(rows[0].includes(prompt), rows[0]);
			assert.ok(rows.at(-2).includes("unsent draft"));
		}
		assert.equal(ui.isFollowingOutput, false);
		history.addChild(fixed("new arrival"));
		assert.ok(frame()[0].includes("SECOND"));
		terminal.input("\x1b[1;5F"); // Ctrl+End
		assert.ok(frame().some(row => row.includes("new arrival")));
		assert.equal(ui.isFollowingOutput, true);
	} finally { ui.stop({ preserveScreen: true }); }
});
