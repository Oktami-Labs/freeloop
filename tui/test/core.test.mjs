import assert from "node:assert/strict";
import test from "node:test";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Core } from "../dist/core.js";

for (const scenario of ["missing executable", "killed core"]) {
	test(`${scenario}: report disconnect, settle requests and allow quit`, { timeout: 5000 }, async (t) => {
		const dir = mkdtempSync(join(tmpdir(), "fl-core-"));
		t.after(() => rmSync(dir, { recursive: true, force: true }));
		const old = { FREELOOP_HOME: process.env.FREELOOP_HOME, FREELOOP_CORE: process.env.FREELOOP_CORE };
		t.after(() => {
			for (const [key, val] of Object.entries(old)) {
				if (val === undefined) delete process.env[key]; else process.env[key] = val;
			}
		});
		process.env.FREELOOP_HOME = dir;
		process.env.FREELOOP_CORE = JSON.stringify(scenario === "missing executable" ? [join(dir, "missing")] :
			[process.execPath, "-e", 'process.stdin.once("data", () => process.kill(process.pid, "SIGTERM"))']);
		const core = new Core();
		const closed = new Promise((resolve) => { core.onExit = resolve; });
		core.start();
		assert.equal((await core.request("state")).ok, false);
		await closed;
		assert.equal((await core.request("state")).ok, false);
		await core.stop();
	});
}
