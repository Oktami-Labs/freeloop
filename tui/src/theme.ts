// Pastel terminal accents. The user's chat strip gets a paired foreground/background for light and dark terminals.
import {
	type Color,
	type EditorTheme,
	getTerminalColorMode,
	type MarkdownTheme,
	parseColor,
	type SelectListTheme,
	styleText,
	type TextStyle,
} from "@earendil-works/pi-tui";

import type { Mood } from "./personality.js";

const mode = getTerminalColorMode();
const userSurface = parseColor("#344555");
const badgeInk = parseColor("#382c19");
const focusSurface = parseColor("#43435b");
const userInk = parseColor("#edf3fc");

export const palette = {
	lavender: parseColor("#d1ccff"),
	periwinkle: parseColor("#b7c1ef"),
	glacier: parseColor("#a7d3e9"),
	mint: parseColor("#c0e6e0"),
	lilac: parseColor("#d4bfec"),
	mist: parseColor("#c6d1f1"),
	coral: parseColor("#f4b4b4"),
	butter: parseColor("#f3e3a1"),
	peach: parseColor("#f6c9a8"),
	dim: parseColor("#8a86a0"),
	faint: parseColor("#5d5a6e"),
} satisfies Record<string, Color>;

export type Tone = keyof typeof palette;

export function paint(text: string, fg: Tone | Color, extra: Omit<TextStyle, "fg"> = {}): string {
	const color = typeof fg === "string" ? palette[fg] : fg;
	return styleText(text, { fg: color, ...extra }, mode);
}

// Blackberry Ink paired with the same four keycap stocks as the expression pad on the web.
// The paper travels with the ink: expressions stay legible on a light or dark terminal.
const ink = parseColor("#29233A");
const stock = {
	guava: parseColor("#FFD1DC"), iris: parseColor("#E3D8FF"),
	aqua: parseColor("#C9E9F1"), pistachio: parseColor("#CBEBCE"),
};
export function expressionInk(mark: string, mood: Mood): string {
	const bg = mood === "idle" || mood === "sleepy" ? stock.guava : mood === "happy" ? stock.pistachio
		: mood === "working" || mood === "writing" ? stock.aqua : stock.iris;
	return styleText(mark, { fg: ink, bg, bold: true }, mode);
}

export const t = {
	decisionBadge: (s: string) => styleText(s, { fg: badgeInk, bg: palette.butter, bold: true }, mode),
	decisionFocus: (s: string) => styleText(s, { fg: userInk, bg: focusSurface, bold: true }, mode),
	userLine: (s: string) => styleText(s, { fg: userInk, bg: userSurface }, mode),
	accent: (s: string) => paint(s, "lavender"),
	accentBold: (s: string) => paint(s, "lavender", { bold: true }),
	blue: (s: string) => paint(s, "glacier"),
	mint: (s: string) => paint(s, "mint"),
	lilac: (s: string) => paint(s, "lilac"),
	coral: (s: string) => paint(s, "coral"),
	butter: (s: string) => paint(s, "butter"),
	peach: (s: string) => paint(s, "peach"),
	dim: (s: string) => paint(s, "dim"),
	faint: (s: string) => paint(s, "faint"),
	italic: (s: string) => paint(s, "dim", { italic: true }),
	bold: (s: string) => styleText(s, { bold: true }, mode),
};

export const markdownTheme: MarkdownTheme = {
	heading: (s) => paint(s, "lavender", { bold: true }),
	link: (s) => paint(s, "glacier", { underline: true }),
	linkUrl: (s) => paint(s, "dim"),
	code: (s) => paint(s, "lilac"),
	codeBlock: (s) => paint(s, "mint"),
	codeBlockBorder: (s) => paint(s, "faint"),
	quote: (s) => paint(s, "dim", { italic: true }),
	quoteBorder: (s) => paint(s, "faint"),
	hr: (s) => paint(s, "faint"),
	listBullet: (s) => paint(s, "periwinkle"),
	bold: (s) => styleText(s, { bold: true }, mode),
	italic: (s) => styleText(s, { italic: true }, mode),
	strikethrough: (s) => styleText(s, { strikethrough: true }, mode),
	underline: (s) => styleText(s, { underline: true }, mode),
};

export const selectTheme: SelectListTheme = {
	selectedPrefix: (s) => paint(s, "lavender", { bold: true }),
	selectedText: (s) => paint(s, "lavender", { bold: true }),
	description: (s) => paint(s, "dim"),
	scrollInfo: (s) => paint(s, "faint"),
	noMatch: (s) => paint(s, "dim", { italic: true }),
};

export function editorTheme(border: Tone = "periwinkle"): EditorTheme {
	return { borderColor: (s) => paint(s, border), selectList: selectTheme };
}
