// A local instrument, not a live agent. Native radio keys give the pad arrow-key navigation.
const frames = {
  ready: ["01", "Ready", "(•‿•)", "At the prompt", "“Which tests cover the editor?” Press Enter to start."],
  think: ["02", "Thinking", "(·_·)?", "Planning a step", "First, inspect the TUI test directory. You can steer before the next step."],
  work: ["03", "Working", "(ง•̀_•́)ง", "Inspecting the repo", "$ ls tui/test\ncore.test.mjs  render.test.mjs  …"],
  done: ["04", "Finished", "(ᵔ‿ᵔ)✧", "Reply ready", "Start with render.test.mjs for text layout. Ctrl+O reveals the command behind the reply."],
};
const $ = id => document.getElementById(id);
const pad = document.querySelector(".instrument");
function show(phase) {
  pad.dataset.phase = phase;
  ["index", "phase", "face", "label", "line"].forEach((id, i) => { $(id).textContent = frames[phase][i]; });
}
$("keys").addEventListener("change", event => { if (Object.hasOwn(frames, event.target.value)) show(event.target.value); });
// Back/forward cache or a browser-restored radio value should never disagree with the display.
show($("keys").querySelector(":checked").value);
$("keys").hidden = false;
let clearFeedback;
async function copy(id, subject) {
  const node = $(id);
  let message;
  try {
    await navigator.clipboard.writeText(node.textContent);
    message = `${subject} copied.`;
  } catch {
    const range = document.createRange(); range.selectNodeContents(node);
    const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
    message = `${subject} selected. Use your system copy shortcut.`;
  }
  $("feedback").textContent = message;
  clearTimeout(clearFeedback);
  clearFeedback = setTimeout(() => { $("feedback").textContent = ""; }, 4000);
}
for (const [button, id, subject] of [["copy", "command", "Install command"], ["copy-face", "face", "Expression"]]) {
  $(button).addEventListener("click", () => copy(id, subject));
  $(button).hidden = false;
}
