// The Python core (`freeloop rpc`) as a child process speaking JSON lines. Requests get promises; events go to
// one listener. The core's stderr goes to ~/.freeloop/tui.log, so a traceback never lands on the screen.
import { type ChildProcess, spawn } from "node:child_process";
import { createWriteStream, mkdirSync, type WriteStream } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

export type CoreEvent = { event: string; data: Record<string, any> };
export type Response = { ok: boolean; data?: any; error?: string };

export function freeloopHome(): string {
	return process.env.FREELOOP_HOME || join(homedir(), ".freeloop");
}

function coreCommand(): string[] {
	if (process.env.FREELOOP_CORE) {
		const argv = JSON.parse(process.env.FREELOOP_CORE);
		if (Array.isArray(argv) && argv.length > 0) return argv.map(String);
	}
	return ["freeloop", "rpc"];
}

export class Core {
	private proc?: ChildProcess;
	private nextId = 1;
	private pending = new Map<number, (r: Response) => void>();
	private log: WriteStream;
	private stopping = false;
	onEvent: (e: CoreEvent) => void = () => {};
	onExit: (code: number | null, signal: string | null) => void = () => {};

	constructor() {
		mkdirSync(freeloopHome(), { recursive: true });
		this.log = createWriteStream(this.logPath, { flags: "a" });
		// Logging is best effort (e.g. a full disk must not take over the terminal).
		this.log.on("error", () => {});
	}

	get logPath(): string {
		return join(freeloopHome(), "tui.log");
	}

	start(): void {
		let proc: ChildProcess;
		try {
			const [cmd, ...args] = coreCommand();
			this.log.write(`\n--- ${new Date().toISOString()} starting ${[cmd, ...args].join(" ")}\n`);
			// Own process group: Ctrl+C and Ctrl+Z at the terminal belong to the UI.
			proc = spawn(cmd, args, { stdio: ["pipe", "pipe", "pipe"], env: process.env, detached: true });
		} catch (err) {
			this.log.write(`cannot start core: ${err}\n`);
			this.onExit(null, null);
			return;
		}
		this.proc = proc;
		proc.stdin?.on("error", (err) => {
			this.log.write(`core input closed: ${err.message}\n`);
			this.failAll("the freeloop core is not accepting input");
		});
		proc.stderr?.on("data", (chunk) => this.log.write(chunk));
		proc.on("error", (err) => {
			this.log.write(`spawn error: ${err.message}\n`);
			this.failAll(`could not start the freeloop core: ${err.message}`);
		});
		const rl = createInterface({ input: proc.stdout! });
		rl.on("line", (line) => {
			let msg: any;
			try {
				msg = JSON.parse(line);
			} catch {
				this.log.write(`[non-protocol stdout] ${line}\n`);
				return;
			}
			if (msg?.type === "response") {
				const done = this.pending.get(msg.id);
				if (done) {
					this.pending.delete(msg.id);
					done({ ok: !!msg.ok, data: msg.data, error: msg.error });
				}
			} else if (msg?.type === "event") {
				this.onEvent({ event: msg.event, data: msg.data ?? {} });
			}
		});
		// close also fires on spawn failure, and after the last buffered stdout response.
		proc.once("close", (code, signal) => {
			this.proc = undefined;
			this.log.write(`core exited: code=${code} signal=${signal}\n`);
			this.failAll("the freeloop core stopped");
			if (!this.stopping) this.onExit(code, signal);
		});
	}

	private failAll(error: string): void {
		for (const done of this.pending.values()) done({ ok: false, error });
		this.pending.clear();
	}

	request(type: string, fields: Record<string, unknown> = {}): Promise<Response> {
		const id = this.nextId++;
		return new Promise((resolve) => {
			if (!this.proc?.stdin?.writable) return resolve({ ok: false, error: "the freeloop core is not running" });
			this.pending.set(id, resolve);
			this.proc.stdin.write(JSON.stringify({ ...fields, type, id }) + "\n");
		});
	}

	/** Fire-and-forget control commands (abort, steer, login_code) that the core handles immediately. */
	control(type: string, fields: Record<string, unknown> = {}): void {
		void this.request(type, fields);
	}

	async stop(): Promise<void> {
		this.stopping = true;
		const proc = this.proc;
		if (proc) {
			const closed = new Promise<void>((resolve) => proc.once("close", () => resolve()));
			this.control("quit");
			const term = setTimeout(() => proc.kill("SIGTERM"), 3000);
			const kill = setTimeout(() => proc.kill("SIGKILL"), 4500);
			await closed;
			clearTimeout(term);
			clearTimeout(kill);
		}
		this.log.end();
	}
}
