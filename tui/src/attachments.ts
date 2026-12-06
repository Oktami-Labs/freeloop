import { extname, isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";

export type ImageAttachment = { path: string } | { data: string; mime: "image/png" };
export const MAX_IMAGES = 4;
export const MAX_IMAGE_BYTES = 4 * 1024 * 1024;
const imageExtension = /^\.(?:png|jpe?g|gif|webp|svg|bmp|tiff?|heic|heif|avif|ico)$/i;
const controls = /[\x00-\x1f\x7f-\x9f]/;

/** Recognize an entire terminal drop, never search a sentence for a filename. Only unquote,
 * unescape and decode local file: URIs. No shell, globbing, file lookup or network access. */
export function imagePaths(input: string): string[] | undefined {
	if (input.length > 32768) return;
	// Also accept one literal absolute path with spaces. Require a directory prefix and
	// no second path token so "/open x.png" and mixed drops never turn into a read.
	const raw = input.trim();
	if (raw.length <= 4096 && /^\/(?!\/)[^\s/]+\//.test(raw) && raw.includes(" ") &&
		!/["'\\]/.test(raw) && !controls.test(raw) && !/\s(?:\/|file:)/i.test(raw) && imageExtension.test(extname(raw))) return [raw];
	const paths: string[] = [];
	let word = "", quote = "";
	const finish = () => {
		if (!word) return true;
		if (controls.test(word)) return false;
		let path = word;
		if (/^file:\/\//i.test(path)) {
			try {
				const url = new URL(path);
				if (url.hostname || url.search || url.hash) return false;
				path = fileURLToPath(url);
			} catch { return false; }
		}
		if (!isAbsolute(path) || /^(?:\/\/|\\\\)/.test(path) || controls.test(path) || path.length > 4096 || !imageExtension.test(extname(path))) return false;
		paths.push(path);
		word = "";
		return true;
	};
	for (let i = 0; i < input.length; i++) {
		const c = input[i];
		if (c === quote) quote = "";
		else if (!quote && (c === '"' || c === "'")) quote = c;
		else if (!quote && /[ \r\n\t]/.test(c)) {
			if (!finish()) return;
		} else if (c === "\\" && quote !== "'" && process.platform !== "win32") {
			if (++i === input.length) return;
			word += input[i];
		} else word += c;
	}
	return !quote && finish() && paths.length ? paths : undefined;
}

export function pastedImages(data: string): string[] | undefined {
	// ProcessTerminal joins even a fragmented bracketed paste before delivering it to the editor.
	if (data.startsWith("\x1b[200~") && data.endsWith("\x1b[201~")) return imagePaths(data.slice(6, -6));
}
