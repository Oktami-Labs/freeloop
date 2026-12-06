import type { PickItem } from "./components.js";

// A recommendation list, not an allowlist: don't invent rows the provider didn't return.
const frontier = ["openai/gpt-6.2-astra", "anthropic/claude-opus-5.5", "google/gemini-4-neon"];
export function suggestedModels(items: PickItem[]): PickItem[] {
	const rank = (ref: string) => {
		if (ref === "__login") return -2;
		if (/^chatgpt:(?:gpt-6\.2-)?astra$/i.test(ref)) return -1;
		const i = frontier.indexOf(ref.toLowerCase());
		return i < 0 ? Infinity : i;
	};
	return items.filter((m) => Number.isFinite(rank(m.value))).sort((a, b) => rank(a.value) - rank(b.value));
}
