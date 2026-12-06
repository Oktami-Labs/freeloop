// Every component must return lines no wider than the width it is given, whatever it is fed.
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { visibleWidth } from "@earendil-works/pi-tui";
import {
	AssistantMessage, clean, fmtDuration, fmtTokens, LoginDialog, Notice, Picker, spread, Steps, Thought, ToolBlock, UserMessage, wrap,
} from "../dist/components.js";
import { face, verb } from "../dist/personality.js";

const WIDTHS = [1, 2, 5, 12, 40, 80, 200];
const nasty = "plain ascii, 日本語の文字, emoji 🎉🧪, tabs\there, \x1b[31mred\x1b[0m, a_very_long_unbroken_token_".repeat(4);

function fits(component, label) {
	for (const w of WIDTHS) {
		for (const line of component.render(w)) {
			assert.ok(visibleWidth(line) <= w, `${label} at width ${w}: ${visibleWidth(line)} > ${w}: ${JSON.stringify(line)}`);
		}
	}
}

test("messages fit", () => {
	fits(new UserMessage(nasty, 2), "user");
	fits(new UserMessage(nasty, 0, "steer"), "steer");
	const view = { showThinking: false };
	const a = new AssistantMessage();
	a.addText("# Title\n\n" + nasty + "\n\n```js\nconst x = 1;\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |");
	fits(a, "assistant");
	const th = new Thought(view);
	th.add("**Planning**\n" + nasty);
	fits(th, "thought (hidden)");
	view.showThinking = true;
	fits(th, "thought (shown)");
	fits(new Notice(nasty + "\n" + nasty, "error", "oops"), "notice");
});

test("tool blocks fit, running and finished, collapsed and expanded", () => {
	const dir = mkdtempSync(join(tmpdir(), "fl-test-"));
	const out = join(dir, "out.txt");
	writeFileSync(out, Array.from({ length: 300 }, (_, i) => `line ${i} ${nasty}`).join("\n") + "\x1b[2J\x1b]0;title\x07");
	const view = { expandTools: false, tick: 3 };
	const b = new ToolBlock("c1", "for i in 1 2 3; do\n  echo $i\ndone\n" + nasty, "Count " + nasty, out, view);
	assert.ok(b.poll());
	fits(b, "running");
	b.finish({ exit_code: 1, killed: false, duration_s: 12.3, chars: 50_000 });
	fits(b, "finished");
	view.expandTools = true;
	fits(b, "expanded");
	const rendered = b.render(80).join("\n");
	assert.ok(!rendered.includes("\x1b[2J") && !rendered.includes("\x1b]0;"), "command output can't repaint the screen");
	assert.ok(rendered.includes("exit 1"));
});

test("history tool results read exit status and drop the marker", () => {
	const b = new ToolBlock("c", "false", undefined, undefined, { expandTools: false, tick: 0 });
	b.settle("oops\n[exit 1, 0.2s]");
	const r = b.render(80).join("\n");
	assert.ok(r.includes("exit 1") && r.includes("oops") && !r.includes("[exit 1"));
	const k = new ToolBlock("c", "sleep 9", undefined, undefined, { expandTools: false, tick: 0 });
	k.settle("[harness] interrupted by the user; the command was stopped or not run");
	assert.ok(k.render(80).join("\n").includes("interrupted"));
	assert.ok(!k.render(80).join("\n").includes("[harness]"));
});

test("pickers and the sign-in dialog fit", () => {
	const items = Array.from({ length: 40 }, (_, i) => ({ value: `vendor/model-${i}`, label: `vendor/model-${i}`, description: nasty }));
	let picked = null;
	const p = new Picker("pick a model " + nasty, items, (x) => (picked = x.value), () => {});
	fits(p, "picker");
	for (const ch of "model-3") p.handleInput(ch);
	fits(p, "picker filtered");
	p.handleInput("\r");
	assert.match(picked, /model-3/);
	const d = new LoginDialog(() => {}, () => {}, () => {}, { tick: 0 });
	fits(d, "login waiting");
	d.url = "https://auth.openai.com/api/accounts/authorize?" + "x=1&".repeat(100);
	fits(d, "login with url");
});

test("helpers", () => {
	assert.equal(fmtDuration(0.02), "20ms");
	assert.equal(fmtDuration(4.25), "4.3s");
	assert.equal(fmtDuration(125), "2m05s");
	assert.equal(fmtTokens(1234), "1.2k");
	assert.equal(fmtTokens(200_000), "200k");
	assert.equal(clean("a\x1b[1mb\x1b[0m\r\nc\x07"), "ab\nc");
	for (const w of WIDTHS) {
		assert.ok(visibleWidth(spread("left side " + nasty, "right", w)) <= w);
		for (const l of wrap(nasty, w, "❯ ")) assert.ok(visibleWidth(l) <= w);
	}
	assert.ok(face("working", 7).length > 0 && verb("thinking", -3).length > 0);
});

test("history caches invalidate on deltas, retry, view changes and late tool results", () => {
	const view = { showThinking: false };
	const a = new AssistantMessage();
	a.addText("plain\x1b[");
	a.addText("2Jtext");
	const initial = a.render(40);
	assert.equal(a.render(40), initial);
	assert.match(initial.join(""), /plaintext/);
	a.reset();
	assert.deepEqual(a.render(40), []);
	const th = new Thought(view);
	th.add("first\nsecond");
	assert.ok(!th.render(40).join("").includes("first"));
	view.showThinking = true;
	assert.match(th.render(40).join(""), /first/);
	th.reset();
	assert.deepEqual(th.render(40), []);
	const b = new ToolBlock("id", "ls", "list\x1b[2J\nfiles", undefined, { expandTools: true, tick: 0 });
	b.settle(undefined);
	const pending = b.render(40);
	assert.ok(pending.every((l) => !/[\n]|\x1b\[2J/.test(l)));
	b.settle("result");
	assert.match(b.render(40).join(""), /result/);
});

test("short picker keeps keyboard selection visible through resize", () => {
	const items = Array.from({ length: 40 }, (_, i) => ({ value: `${i}`, label: `item-${i}` }));
	let picked;
	const picker = new Picker("select", items, (item) => { picked = item.value; }, () => {}, { selected: "39" });
	for (const h of [6, 12, 3, 1, 20]) {
		picker.height = () => h;
		const rows = picker.render(50);
		assert.ok(rows.length <= h);
		assert.ok(rows.some((l) => l.includes("item-39")));
	}
	picker.handleInput("\r");
	assert.equal(picked, "39");
});

test("one-row tool summaries; diagnostics, manual output and expanded detail when needed", () => {
	const view = { expandTools: false, tick: 0 };
	const block = new ToolBlock("id", "ls -lah\necho last", "inspect files", undefined, view);
	assert.equal(block.render(40).length, 1);
	block.settle("lots of verbose output\n[exit 0, 0.3s]");
	assert.equal(block.render(40).length, 1);
	assert.ok(!block.render(40)[0].includes("verbose"));
	view.expandTools = true;
	assert.match(block.render(40).join(""), /ls -lah/);
	assert.match(block.render(40).join(""), /verbose/);
	view.expandTools = false;
	block.settle("noise\nlast diagnostic\n[killed by signal 9, 0.2s]");
	assert.equal(block.render(40).length, 2);
	assert.match(block.render(40).join(""), /signal 9.*last diagnostic/);
	const manual = new ToolBlock(undefined, "pwd", undefined, undefined, view, true);
	manual.settle("/work\n[exit 0, 0.1s]");
	assert.match(manual.render(40).join(""), /\/work/);
});

test("MCP blocks show tool identity, JSON arguments, and a non-shell error in history", () => {
	const view = { expandTools: true, tick: 0 };
	const block = new ToolBlock("id", '{"command":"a value"}', undefined, undefined, view, false, "mcp__test__lookup");
	block.finish({ is_error: false, chars: 2, duration_s: 0.1, result: "42\n[MCP ok, 0.1s]" });
	const live = block.render(80).join("\n");
	assert.ok(live.includes("mcp__test__lookup") && live.includes("a value") && live.includes("42"));
	assert.ok(!live.includes("$ ") && !live.includes("[MCP"));
	view.expandTools = false;
	block.settle("bad argument\n[MCP error, 0.3s]");
	assert.match(block.render(80).join(""), /error.*bad argument/);
	fits(block, "MCP error");
});

test("finished step groups fold into one line; ctrl+o and ctrl+t open them again", () => {
	const view = { expandTools: false, showThinking: false, tick: 0 };
	const group = new Steps(view);
	const thought = new Thought(view);
	thought.add("**Looking around**");
	group.add(thought);
	for (const [i, result] of ["a\n[exit 0, 0.1s]", "b\n[exit 0, 0.2s]", "no match\n[exit 1, 0.1s]"].entries()) {
		const b = new ToolBlock(`c${i}`, `cmd ${i}`, `step ${i} ${nasty}`, undefined, view);
		b.settle(result);
		group.add(b);
	}
	const live = group.render(80);
	assert.equal(live[0], "");
	assert.equal(live.length, 1 + 1 + 3 + 1); // blank, thought, three steps, the failure's diagnostic
	group.collapsed = true;
	const folded = group.render(80);
	assert.equal(folded.length, 2);
	assert.match(folded[1], /3 steps/);
	assert.match(folded[1], /1 failed/);
	fits(group, "folded group");
	view.expandTools = true;
	assert.ok(group.render(80).length > live.length, "ctrl+o shows commands and output too");
	view.expandTools = false;
	view.showThinking = true;
	assert.match(group.render(80).join("\n"), /Looking around/);
	view.showThinking = false;

	const single = new Steps(view);
	const one = new ToolBlock("s", "ls", "list files", undefined, view);
	one.settle("x\n[exit 0, 0.1s]");
	single.add(one);
	single.collapsed = true;
	assert.match(single.render(80)[1], /list files/, "a lone step keeps its own line");

	const thinkingOnly = new Steps(view);
	const t2 = new Thought(view);
	t2.add("just thinking");
	thinkingOnly.add(t2);
	assert.equal(thinkingOnly.render(80).length, 2);
	thinkingOnly.collapsed = true;
	assert.deepEqual(thinkingOnly.render(80), [], "a folded group with no steps disappears");
	assert.deepEqual(new Steps(view).render(80), [], "an empty group takes no space");
});

test("user and steering messages paint each wrapped row and caption, but never the next block", () => {
	const bg = /\x1b\[48;(?:2|5);/;
	for (const kind of ["user", "steer"]) {
		const [spacer, ...rows] = new UserMessage("alpha 日本語\n\nmore words and wrapping", 1, kind).render(14);
		assert.equal(spacer, "");
		assert.ok(rows.length >= 5);
		assert.match(rows.at(-1), /1 image/);
		for (const line of rows) {
			assert.equal(visibleWidth(line), 14);
			assert.match(line, bg);
			assert.ok(line.endsWith("\x1b[49m\x1b[39m"));
		}
	}
	const a = new AssistantMessage(); a.addText("plain reply");
	for (const block of [a, new UserMessage("meter", 0, "harness")]) {
		assert.ok(block.render(20).every(row => !bg.test(row)));
	}
});
