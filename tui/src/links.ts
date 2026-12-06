// Canonical targets for BOTH terminal-native OSC 8 activation and pi-tui's mouse handler.
import { execFile } from "node:child_process";
import { realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { extname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

// A document viewer is fine; don't hand model-authored links to arbitrary URL handlers or executables.
const documents = new Set(".png .jpg .jpeg .webp .gif .svg .avif .bmp .tiff .ico .pdf .md .txt .csv .json .html .htm .mp3 .wav .mp4 .mov".split(" "));
const controls = /[\x00-\x1f\x7f-\x9f]/;
export function linkTarget(href: string, workdir: string): string | undefined {
	if (!href || controls.test(href) || href.startsWith("//") || href.startsWith("#") || href.includes("\\")) return;
	try {
		if (/^https?:\/\//i.test(href)) return new URL(href).href;
		let path: string;
		if (/^file:\/\//i.test(href)) {
			const url = new URL(href);
			if (url.hostname || url.search || url.hash) return;
			path = fileURLToPath(url);
		} else {
			if (/^[a-z][a-z\d+.-]*:/i.test(href)) return;
			const decoded = decodeURIComponent(href);
			if (decoded.startsWith("//") || decoded.includes("\\\\")) return;
			path = decoded.startsWith("~/") ? join(homedir(), decoded.slice(2)) : resolve(workdir, decoded);
		}
		if (controls.test(path) || !documents.has(extname(path).toLowerCase())) return;
		return pathToFileURL(path).href;
	} catch { return; }
}

// Rewrite parsed hyperlinks, not Markdown-looking strings in code examples. Closing markers stay intact.
export function resolveLineLinks(line: string, workdir: string): string {
	return line.replace(/\x1b\]8;;([^\x1b\x07]+)(?:\x1b\\|\x07)/g, (_, href: string) =>
		`\x1b]8;;${linkTarget(href, workdir) ?? ""}\x1b\\`);
}

// pi-tui displays a standalone image as inert alt text. Render its caption as a regular Markdown link.
export function linkImageCaptions(source: string): string {
	let fence = "";
	return source.split("\n").map(line => {
		const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
		if (fence) {
			if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = "";
		} else if (marker) fence = marker[1];
		else return line.replace(/^( {0,3})!\[(.*?)\](?=\(|\[)/, (_, indent, alt) => `${indent}[${alt || "Open image"}]`);
		return line;
	}).join("\n");
}

export function openTarget(href: string, workdir: string, report: (error: string) => void): void {
	if (process.env.FREELOOP_NO_BROWSER) return report("Opening links is disabled (FREELOOP_NO_BROWSER).");
	const target = linkTarget(href, workdir);
	if (!target) return report("Not a supported web or document link.");
	let arg = target;
	if (target.startsWith("file:")) {
		try {
			arg = realpathSync(fileURLToPath(target));
			if (!statSync(arg).isFile() || !documents.has(extname(arg).toLowerCase())) return report("Not a supported document.");
		} catch { return report(`File not found: ${fileURLToPath(target)}`); }
	}
	const cmd = process.platform === "darwin" ? "open" : process.platform === "win32" ? "explorer" : "xdg-open";
	execFile(cmd, [arg], error => { if (error) report(`Couldn't open the link with ${cmd}.`); });
}
