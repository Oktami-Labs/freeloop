import { type Component, Container, ScrollView, VStack } from "@earendil-works/pi-tui";

/** Only the conversation scrolls. The editor keeps its cursor row even on a very short terminal. */
export function screenLayout(header: Component, chat: Component, status: Component, editor: Component, footer: Component): VStack {
	const document = new Container();
	document.addChild(header);
	document.addChild(chat);
	return new VStack([
		{ component: new ScrollView(document, { primary: true, follow: "end", scrollbar: "auto" }), basis: 0, grow: 1 },
		{ component: status, basis: 1, shrink: 0, visible: ({ height }) => height >= 8 },
		{ component: editor, minSize: 1 },
		{ component: footer, shrink: 0, visible: ({ height }) => height >= 6 },
	]);
}
