import assert from "node:assert/strict";
import test from "node:test";
import { visibleWidth } from "@earendil-works/pi-tui";
import { DecisionCard, receiptText } from "../dist/decision.js";
import { AssistantMessage } from "../dist/components.js";

const q = { token: "one", question: "How should it look?", options: [{ label: "Gray" }, { label: "Blue", description: "More contrast" }], recommended: "Blue" };
const down = "\x1b[B", up = "\x1b[A";

const enter = "\r", esc = "\x1b";
const plain = s => s.replace(/\x1b\[[0-9;]*m/g, "");
function setup(question = q, height = 15) {
	const answers = [], events = [];
	const card = new DecisionCard(question, () => height, a => answers.push(a), () => events.push("inspect"), () => events.push("abort"));
	card.focused = true;
	return { card, answers, events, key: (...keys) => keys.forEach(k => card.handleInput(k)), frame: (w = 60) => card.render(w).map(plain) };
}

test("single: visible initial focus without submission; confirm exactly once", () => {
	const { answers, events, key, frame } = setup();
	assert.ok(frame().some(l => l.includes("▸ Blue")));
	key(esc); assert.deepEqual(events, ["inspect"]); assert.deepEqual(answers, []);
	key(enter, enter); assert.deepEqual(answers, [{ option: 1 }]);
	const first = setup({ ...q, recommended: undefined });
	assert.ok(first.frame().some(l => l.includes("▸ Gray"))); first.key(enter);
	assert.deepEqual(first.answers, [{ option: 0 }]);
});

test("type or paste immediately; keep the first character, spaces, and draft on inspect", () => {
	const { answers, events, key } = setup();
	key("g", "o", " ", "\x1b[200~violet\x1b[201~", esc);
	assert.deepEqual(events, ["inspect"]); assert.deepEqual(answers, []);
	key(enter, enter); assert.deepEqual(answers, [{ text: "go violet" }]);
	const text = setup({ ...q, mode: "text", options: [] });
	text.key(enter, "\x1b[97u", enter); assert.deepEqual(text.answers, [{ text: "a" }]);
});

test("multi: focus is not a check; mouse and Space toggle, Enter submits checked labels plus text", () => {
	const { answers, events, key, card, frame } = setup({ ...q, mode: "multi", recommended: undefined });
	key(enter); assert.deepEqual(answers, []);
	key(" ", " ", " "); // leave first checked
	card.handleMouse({ type: "click", button: "left", y: frame().findIndex(l => l.includes("[ ] Blue")) });
	assert.ok(frame().some(l => l.includes("▸ [x] Blue")));
	key("Amber", esc); assert.deepEqual(events, ["inspect"]); key(enter, enter);
	assert.deepEqual(answers, [{ options: [0, 1], text: "Amber" }]);
	assert.match(receiptText(["Gray", "Blue"]), /• Gray\n.*• Blue/);
	const cancelled = setup(q); cancelled.key("\x03"); assert.deepEqual(cancelled.events, ["abort"]);
});

test("navigation, typing, confirmation and errors never resize the panel at a fixed width/height", () => {
	for (const h of [1, 2, 3, 5, 14, 30]) for (const w of [1, 8, 24, 80]) {
		const { card, frame, key } = setup({ ...q, options: [q.options[0], { label: "Blue", description: "More contrast ".repeat(12) }] }, h);
		const first = frame(w);
		for (const k of [up, down, down, "x", esc, up, enter]) {
			key(k); const rows = frame(w);
			assert.equal(rows.length, first.length); assert.ok(rows.length <= h && rows.every(r => visibleWidth(r) <= w));
		}
		card.rejected("Try again"); assert.equal(frame(w).length, first.length);
	}
});

test("reply marker invalidates the cached rows without changing the message", () => {
	const m = new AssistantMessage(); m.addText("Actual answer");
	const ordinary = m.render(50);
	m.setLatest(true);
	assert.match(m.render(50).join(""), /▌ Reply/);
	assert.equal(m.text, "Actual answer");
	m.setLatest(false); assert.deepEqual(m.render(50), ordinary);
});

test("question stays pinned when options overflow; paging can read the last description", () => {
	const opts = Array.from({ length: 4 }, (_, i) => ({ label: `Option ${i}`, description: `Description ${i}` }));
	const { frame, key, answers } = setup({ ...q, options: opts }, 7);
	const first = frame();
	key("\x1b[6~", "\x1b[6~", "\x1b[6~");
	const paged = frame();
	assert.equal(paged.length, first.length); assert.equal(paged[1], first[1]);
	assert.ok(paged.some(l => l.includes("Description 3")));
	key(enter); assert.deepEqual(answers, []); // refocus rather than submit an invisible choice
	assert.ok(frame().some(l => l.includes("▸ Option 0")));
});
