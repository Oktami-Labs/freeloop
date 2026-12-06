import assert from "node:assert/strict";
import test from "node:test";
import { visibleWidth } from "@earendil-works/pi-tui";
import { clean, Notice, Picker } from "../dist/components.js";
import { commandGuide } from "../dist/guide.js";
import { READY, face } from "../dist/personality.js";

const commands = [
	{ name: "model", description: "Pick a model (Ctrl+L)", argumentHint: "[ref]" },
	{ name: "office", description: "A local skill for coordination", argumentHint: "TASK" },
	{ name: "quit", description: "Leave" },
];

test("guide finds commands, local skills and keys by intent; Enter only stages a command in an empty draft", () => {
	let draft = "", closed = 0;
	const open = () => commandGuide(commands, false, () => !draft, text => { draft = text; }, () => { closed++; });
	let guide = open();
	guide.handleInput("coordination");
	guide.height = () => 10;
	const rows = guide.render(26).map(clean);
	assert.ok(rows.some(l => l.includes("/office TASK")));
	assert.ok(rows.some(l => l.includes("local skill")));
	guide.handleInput("\r");
	assert.equal(draft, "/office ");
	assert.equal(closed, 1);

	guide = open(); guide.handleInput("quit");
	assert.ok(!guide.render(80).join("").includes("Enter insert"));
	guide.handleInput("\r");
	assert.equal(draft, "/office ", "looking up another command cannot overwrite an existing draft");
	guide = open(); guide.handleInput("previous user");
	assert.ok(guide.render(45).join("").includes("Ctrl+↑"));
	guide.handleInput("\x1b");
	assert.equal(closed, 3);
	assert.equal(draft, "/office ");
});

test("picker: a dead-end search never picks, Ctrl+U restores the previous choice and shortlist after resize", () => {
	const items = Array.from({ length: 20 }, (_, i) => ({ value: `${i}`, label: `choice-${i}`, description: `detail-${i}` }));
	let picked;
	const p = new Picker("Choices", items, x => { picked = x.value; }, () => {}, { initial: items.slice(5, 11) });
	p.handleInput("\x1b[B");
	p.handleInput("impossible");
	p.handleInput("\r");
	assert.equal(picked, undefined);
	assert.match(p.render(50).join(""), /Ctrl\+U/);
	p.handleInput("\x01"); // move to start of the filter; clear must also remove the suffix
	p.handleInput("\x15"); // Ctrl+U
	for (const [w,h] of [[24, 9], [10, 4], [3, 1], [70, 18], [32, 7]]) {
		p.height = () => h;
		const rows = p.render(w);
		assert.ok(rows.length <= h && rows.every(l => visibleWidth(l) <= w));
		if (w >= 24) assert.ok(rows.some(l => l.includes("choice-6")));
		if (w === 24) assert.ok(rows.some(l => l.includes("detail-6")), "narrow picker keeps selected detail out of the clipped column");
	}
	p.handleInput("\r");
	assert.equal(picked, "6");
});

test("expressions read as native text, not color or emoji, and fit their fixed footer lane", () => {
	assert.equal(face("idle"), READY);
	const phases = ["idle", "thinking", "working", "happy"];
	assert.equal(new Set(phases.map(face)).size, phases.length);
	for (const mood of [...phases, "sleepy", "writing", "waiting", "oops", "shy", "stopping", "tidying"]) {
		const mark = face(mood);
		assert.match(mark, /\(.+\)/);
		assert.ok(!/[\u001b\ufe0f]/.test(mark) && visibleWidth(mark) <= 7, `${mood}: ${mark}`);
	}
});

test("warnings and errors show a literal diagnostic even if a mood was supplied", () => {
	for (const tone of ["warn", "error"]) {
		const line = new Notice("model unavailable", tone, "oops").render(52).map(clean).join("").trim();
		assert.equal(line, "model unavailable");
	}
});
