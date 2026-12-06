import assert from "node:assert/strict";
import test from "node:test";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { imagePaths, pastedImages } from "../dist/attachments.js";

const paste = s => `\x1b[200~${s}\x1b[201~`;
test("isolated terminal drops: local absolute paths, URI escapes, common quoting and lists", () => {
	const jpeg = resolve("tmp", "c d.jpeg");
	assert.deepEqual(pastedImages(paste(`'/tmp/a b.PNG' ${pathToFileURL(jpeg).href}\r\n"/tmp/$(id).gif" `)), ["/tmp/a b.PNG", jpeg, "/tmp/$(id).gif"]);
	assert.deepEqual(pastedImages(paste("/tmp/subdir/my photo.png ")), ["/tmp/subdir/my photo.png"]);
	if (process.platform !== 'win32') assert.deepEqual(imagePaths(String.raw`/tmp/some\ photo.webp`), ["/tmp/some photo.webp"]);
	const b = resolve("tmp", "b.png");
	assert.deepEqual(imagePaths(pathToFileURL(b).href.replace("file:///", "file://localhost/").replace(".png", "%2Epng")), [b]);
});
test("ordinary mentions, mixed pastes, URLs and malformed paths stay text", () => {
	for (const s of ["look at /tmp/x.png", "/tmp/x.png is cute", "@/tmp/x.png", "/open /tmp/x.png", "/tmp/x.txt /tmp/y.png", "relative.png", "'unclosed.png", "https://site/x.png", "//host/share/x.png", "file://host/tmp/x.png", "file:///tmp/x.png?secret", "file:///tmp/x%00.png", '"/tmp/x\ny.png"']) assert.equal(pastedImages(paste(s)), undefined, s);
	assert.equal(pastedImages("/tmp/a.png"), undefined);
});
