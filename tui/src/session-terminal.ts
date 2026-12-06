import { basename } from "node:path";
import { ProcessTerminal } from "@earendil-works/pi-tui";
import { clean } from "./components.js";

// Warp and xterm-compatible terminals accept OSC 0 titles and CSI 22/23 title save/restore.
// Never put prompt text, command output, or the user's full directory path into tab chrome.
export function sessionTitle(directory: string, session: string | null): string {
	const part = (s: string) => Array.from(clean(s).replace(/\s+/g, " ").trim()).slice(0, 40).join("");
	return ["freeloop", part(basename(directory)), session ? part(session) : "new session"].filter(Boolean).join(" · ");
}

const POP_TITLE = "\x1b[23;0t";
export class SessionTerminal extends ProcessTerminal {
	private title = sessionTitle(process.cwd(), null);
	private ownsTitle = false;

	updateSession(directory: string, session: string | null): void {
		const title = sessionTitle(directory, session);
		if (this.title === title) return;
		this.title = title;
		if (this.ownsTitle) this.setTitle(title);
	}
	override start(input: (data: string) => void, resize: () => void): void {
		super.start(input, resize);
		this.write("\x1b[22;0t");
		this.ownsTitle = true;
		this.setTitle(this.title);
	}
	override stop(): void {
		if (this.ownsTitle) this.write(POP_TITLE);
		this.ownsTitle = false;
		super.stop();
	}
	override restoreOnExit(before: string, after: string): void {
		super.restoreOnExit(before, (this.ownsTitle ? POP_TITLE : "") + after);
	}
}
