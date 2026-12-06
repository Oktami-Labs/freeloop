import assert from "node:assert/strict";
import test from "node:test";
import { suggestedModels } from "../dist/catalog.js";
import { Picker } from "../dist/components.js";
import { sessionTitle } from "../dist/session-terminal.js";

test("shortlist contains real frontier rows only, plan first; search can still select any catalog row", () => {
	const refs = ["vendor/legacy", "google/gemini-4-neon", "chatgpt:other", "anthropic/claude-opus-5.5", "chatgpt:gpt-6.2-astra"];
	const all = refs.map((value) => ({ value, label: value }));
	const picks = suggestedModels(all);
	assert.deepEqual(picks.map((p) => p.value), [refs[4], refs[3], refs[1]]);
	let result;
	const picker = new Picker("model", all, (item) => { result = item.value; }, () => {}, { initial: picks });
	assert.ok(!picker.render(60).join("").includes("legacy"));
	for (const ch of "legacy") picker.handleInput(ch);
	picker.handleInput("\r");
	assert.equal(result, refs[0]);
	for (const ch of "legacy") picker.handleInput("\x7f");
	assert.ok(!picker.render(60).join("").includes("legacy"));
});

test("tab title uses bounded inert project/session names, not a full path", () => {
	assert.equal(sessionTitle("/private/work/kit", null), "freeloop · kit · new session");
	assert.equal(sessionTitle("/private/work/kit\x1b[2J", "a\x07\nb"), "freeloop · kit · a b");
});
