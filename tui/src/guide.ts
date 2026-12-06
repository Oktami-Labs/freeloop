import type { SlashCommand } from "@earendil-works/pi-tui";
import { READY } from "./personality.js";
import { clean, type PickItem, Picker } from "./components.js";

/** A local reference, not a command dispatcher. A choice can stage text in an empty composer;
 * it must never execute a command, submit a skill, or overwrite the draft that opened help. */
export function commandGuide(commands: SlashCommand[], worker: boolean, canInsert: () => boolean,
	insert: (text: string) => void, close: () => void): Picker {
	const keys = [
		["!command", "Run a shell command; its output goes along with your next message."],
		["@path", "Mention a file. Tab completes the path."],
		["Enter", "Send a message. While the agent works, steer its next step."],
		["PgUp / PgDn", "Scroll the conversation one page at a time."],
		["Ctrl+↑ / Ctrl+↓", "Jump to the previous or next prompt (user or steering message)."],
		["Ctrl+Home / Ctrl+End", "Jump to the start, or follow the latest output again."],
		["Ctrl+Shift+F", "Search the conversation. Enter finds the next match; Esc returns to the draft."],
		["Esc", "Dismiss a selection or completion; otherwise stop the current run."],
		["Ctrl+R", "Reopen a pending decision after using Esc to inspect chat."],
		[worker ? "Ctrl+D twice" : "Ctrl+D", worker ? "Detach with an empty draft. The worker stays running." : "Leave freeloop with an empty draft. Ctrl+C twice also leaves when idle."],
		["Ctrl+G", "Edit the message in $EDITOR."],
		["Drop image files", "Stage local image files. Send to share paths plus native pixels if the model supports images."],
		["Ctrl+V / Ctrl+X", "Attach a clipboard image / remove the last attachment."],
		["Ctrl+U in pickers", "Clear the search filter and go back to your previous choice."],
		["F1", "Open Commands & keys without leaving your draft."],
		[`${READY} Expressions`, "The footer face changes as freeloop thinks, works and finishes. Read the activity line for status."],
	];
	if (process.platform !== "win32") keys.push(["Ctrl+Z", "Suspend freeloop. Use fg to come back."]);
	const items: PickItem[] = [
		...commands.map(c => ({ value: `/${c.name}`, label: `/${c.name}${c.argumentHint ? ` ${clean(c.argumentHint)}` : ""}`,
			description: clean(c.description ?? "").replace(/\s+/g, " ") })),
		...keys.map(([label, description]) => ({ value: label, label, description })),
	];
	const canStage = (item: PickItem | null) => item?.value.startsWith("/") && canInsert();
	return new Picker("Commands & keys", items, item => {
		if (canStage(item)) insert(item.value + (item.label === item.value ? "" : " "));
		close();
	}, close, { preview: true, hint: item => canStage(item) ? "Enter insert · Esc back" : "Esc back · ↑↓ browse" });
}
