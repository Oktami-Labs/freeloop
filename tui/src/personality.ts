// A little syntax for activity: parentheses frame the expression, punctuation adds the action.
// Real text, no emoji presentation selectors, no status that depends on seeing a face.
export type Mood = "idle" | "thinking" | "working" | "tidying" | "happy" | "oops" | "writing" | "stopping" | "sleepy" | "waiting" | "shy";
export const READY = "(•‿•)";
const faces: Record<Mood, string> = {
	idle: READY,
	thinking: "(·_·)?",
	working: "(ง•̀_•́)ง",
	writing: "(•‿•)φ",
	tidying: "(•ᴗ•)ノ",
	happy: "(ᵔ‿ᵔ)✧",
	sleepy: "(-‿-)z",
	waiting: "(·o·)",
	stopping: "(·_·)",
	shy: "(·_·)",
	oops: "(·_·)",
};

// Keep still between state changes. The working line already has a spinner and a clock.
export function face(mood: Mood): string { return faces[mood]; }

const verbs = {
	thinking: ["thinking", "pondering", "connecting the dots"],
	working: ["working", "tinkering", "at the keyboard"],
	retrying: ["retrying"],
};
export function verb(kind: keyof typeof verbs, seed: number): string {
	const list = verbs[kind];
	return list[Math.abs(seed) % list.length];
}

const done = ["all done ✧", "finished ✧", "done and dusted ✧"];
export const say = {
	done: (seed: number) => done[Math.abs(seed) % done.length],
	interrupted: "run stopped.",
	bye: "see you at the prompt. (•‿•)ノ",
};

export const SPINNER = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"];
