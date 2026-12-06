import { Editor, Key, matchesKey, TuiAltScreen, type TuiMouseEvent } from "@earendil-works/pi-tui";

/** Let pi-tui map cells to graphemes and wrapped draft lines. Keep selection gestures distinct
 * from a plain cursor click, and never interpret Copy on a selection as Clear Draft or Abort. */
export class FreeEditor extends Editor {
	onKey?: (data: string) => boolean;
	override handleMouse(event: TuiMouseEvent) {
		if (event.type === "click" && (event.clickCount ?? 1) > 1 && !this.isShowingAutocomplete()) return undefined;
		return super.handleMouse(event);
	}
	override handleInput(data: string): void {
		const screen = this.tui;
		if (screen instanceof TuiAltScreen && screen.hasActiveSelection()) {
			const copy = matchesKey(data, Key.ctrl("c"));
			if (copy) void screen.copyActiveSelectionToClipboard();
			screen.resetTextSelection();
			if (copy || matchesKey(data, Key.escape)) return;
		}
		if (!this.onKey?.(data)) super.handleInput(data);
	}
}
