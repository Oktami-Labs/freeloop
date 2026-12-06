import assert from "node:assert/strict";
import test from "node:test";
import { getOsc8LinkAtColumn, setCapabilities, stripTerminalSequences } from "@earendil-works/pi-tui";
import { AssistantMessage } from "../dist/components.js";
import { linkTarget, openTarget } from "../dist/links.js";

test("Warp click hit testing: caption and wrapped Markdown link resolve against resumed workdir", () => {
	setCapabilities({ hyperlinks: true, images: "kitty", trueColor: true });
	const block = new AssistantMessage("/other session");
	block.addText("![scene](./artwork/first-light.svg)\n\n[**First light** — open the postcard](./artwork/first-light.svg)\n\n```md\n![code](./x.png)\n```");
	const rows = block.render(26);
	for (const word of ["scene", "First light", "postcard"]) {
		const line = rows.find(l => stripTerminalSequences(l).includes(word));
		assert.equal(getOsc8LinkAtColumn(line, stripTerminalSequences(line).indexOf(word)), "file:///other%20session/artwork/first-light.svg");
	}
	assert.ok(rows.some(l => stripTerminalSequences(l).includes("![code](./x.png)")));
});

test("only web and local document links are eligible; missing documents report errors", () => {
	for (const href of ["javascript:example", "//host/share.png", "file://other/etc/test.txt", "x.command", "./a%00b.png"]) assert.equal(linkTarget(href, "/tmp"), undefined);
	assert.equal(linkTarget("https://example.com/a?b=c#d", "/tmp"), "https://example.com/a?b=c#d");
	assert.equal(linkTarget("file:///a%20b.png", "/tmp"), "file:///a%20b.png");
	if (!process.env.FREELOOP_NO_BROWSER) {
		let error; openTarget("missing-image.png", "/no-such-session", msg => error = msg);
		assert.match(error, /File not found/);
	}
});
