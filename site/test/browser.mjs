// Run with Node 22.19+ and Chrome (or CHROME_BIN). No dependencies or network services.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { extname, join } from "node:path";

const files = new Set(["index.html", "style.css", "loop.js", "mark.svg", "banner.svg"]);
const mime = { ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml" };
const server = createServer(async (req, res) => {
  const name = req.url === "/" ? "index.html" : req.url.slice(1);
  if (!files.has(name)) { res.writeHead(404).end(); return; }
  try { res.setHeader("Content-Type", mime[extname(name)]); res.end(await readFile(new URL(`../public/${name}`, import.meta.url))); }
  catch { res.writeHead(500).end(); }
});
server.listen(0, "127.0.0.1");
await once(server, "listening");
const url = `http://127.0.0.1:${server.address().port}/`;
const profile = await mkdtemp(join(tmpdir(), "freeloop-expression-browser-"));
const binary = process.env.CHROME_BIN || (process.platform === "darwin" ? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" : "google-chrome");
const chrome = spawn(binary, ["--headless", "--disable-gpu", "--disable-background-networking", "--no-first-run",
  "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
let socket;
try {
  const host = await new Promise((ok, fail) => {
    chrome.once("error", fail); chrome.once("exit", code => fail(Error(`Chrome exited: ${code}`)));
    chrome.stderr.on("data", chunk => { const m = chunk.toString().match(/ws:\/\/(127\.0\.0\.1:\d+)\//); if (m) ok(m[1]); });
  });
  const tabs = await (await fetch(`http://${host}/json/list`)).json();
  socket = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
  await once(socket, "open");
  const pending = new Map(), errors = [];
  let id = 0, onLoad;
  socket.onmessage = event => {
    const msg = JSON.parse(event.data);
    if (msg.method === "Runtime.exceptionThrown") errors.push(msg.params.exceptionDetails.text);
    if (msg.method === "Page.loadEventFired") onLoad?.();
    const done = pending.get(msg.id);
    if (done) { pending.delete(msg.id); msg.error ? done.reject(Error(msg.error.message)) : done.resolve(msg.result); }
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    pending.set(++id, { resolve, reject }); socket.send(JSON.stringify({ id, method, params }));
  });
  const value = async expression => {
    const reply = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true });
    assert.ok(!reply.exceptionDetails, reply.exceptionDetails?.text); return reply.result.value;
  };
  await send("Page.enable"); await send("Runtime.enable");
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  for (const width of [1280, 800, 375, 320]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
    const load = new Promise(resolve => { onLoad = resolve; }); await send("Page.navigate", { url }); await load;
    assert.ok(await value("document.querySelector('.wordmark img').naturalWidth > 0"));
    assert.equal(await value("getComputedStyle(document.querySelector('.display')).transitionDuration"), "0s");
    await value("document.querySelector('input:checked').focus()");
    for (const [phase, glyph] of [["ready", "(•‿•)"], ["think", "(·_·)?"], ["work", "(ง•̀_•́)ง"], ["done", "(ᵔ‿ᵔ)✧"]]) {
      assert.equal(await value("document.querySelector('.instrument').dataset.phase"), phase);
      assert.equal(await value("document.querySelector('#face').textContent"), glyph);
      const [ink, paper] = await value(`[getComputedStyle(document.querySelector('.readout')).color, getComputedStyle(document.querySelector('.display')).backgroundColor]`);
      assert.ok(contrast(ink, paper) >= 4.5, `${phase}: text contrast on ${paper}`);
      assert.ok(await value("document.documentElement.scrollWidth <= innerWidth"), `overflow at ${width}px`);
      assert.ok(await value("document.activeElement.matches('input:checked')"));
      await send("Input.dispatchKeyEvent", { type: "keyDown", key: "ArrowRight", windowsVirtualKeyCode: 39 });
      await send("Input.dispatchKeyEvent", { type: "keyUp", key: "ArrowRight", windowsVirtualKeyCode: 39 });
    }
    assert.equal(await value("document.querySelector('#phase').textContent"), "Ready");
    if (process.env.SCREENSHOT_DIR) {
      const snap = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true });
      await writeFile(join(process.env.SCREENSHOT_DIR, `${width}.png`), Buffer.from(snap.data, "base64"));
    }
    console.log(`${width}px: 4 keyboard states, wraparound, local mark, no overflow, reduced motion`);
  }
  // Never overwrite the machine clipboard in a branding test.
  await value(`Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: async t => { window.testCopy = t; } } })`);
  for (const [button, expected] of [["copy-face", "(•‿•)"], ["copy", "npm i -g https://freeloop.oktami.com/cli.tgz"]]) {
    await value(`document.getElementById('${button}').click()`);
    assert.equal(await value("window.testCopy"), expected);
  }
  // Simulate denied clipboard access. Selection still works and reports what actually happened.
  assert.equal(await value(`(async () => { const done = new Promise(resolve => { const o = new MutationObserver(() => { o.disconnect(); resolve(); }); o.observe(document.querySelector('#feedback'), { childList: true }); }); Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true}); document.querySelector('#copy-face').click(); await done; return getSelection().toString(); })()`), "(•‿•)");
  assert.ok(await value("document.querySelector('#feedback').textContent.includes('selected')"));
  assert.deepEqual(await value(`(async () => { const img = new Image(); img.src = '/banner.svg'; await img.decode(); return [img.naturalWidth, img.naturalHeight]; })()`), [1100, 280]);
  assert.deepEqual(errors, []); console.log("Copy face, install command and denied-clipboard fallback pass.");
} finally {
  socket?.close();
  if (chrome.pid && chrome.exitCode === null && chrome.signalCode === null) { chrome.kill(); await once(chrome, "close"); }
  server.close(); await rm(profile, { recursive: true, force: true, maxRetries: 3 });
}

function contrast(a, b) {
  const luminance = rgb => rgb.match(/\d+/g).slice(0, 3).map(n => Number(n) / 255)
    .map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4)
    .reduce((sum, c, i) => sum + c * [.2126, .7152, .0722][i], 0);
  const [lo, hi] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (hi + .05) / (lo + .05);
}
