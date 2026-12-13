// 只用 Node 内置模块模拟网页和 WebSocket，绝不连接真实声卡服务。
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { runInNewContext } = require("node:vm");

class Element {
  dataset = {};
  handlers = {};
  hidden = true;
  addEventListener(type, fn) { this.handlers[type] = fn; }
  getAttribute(key) { return this[key]; }
  setAttribute(key, value) { this[key] = value; }
  focus() {}
}

let socket;
class Socket extends Element {
  static OPEN = 1;
  readyState = 1;
  constructor() { super(); socket = this; }
  send(text) { this.sent = JSON.parse(text); }
  close() {}
}

const nodes = {};
const buttons = ["聊天", "湿唱", "干唱", "喇叭", "闭麦"].map((textContent, i) =>
  Object.assign(new Element(), { textContent, dataset: { scene: String(i + 1) } }));
const document = Object.assign(new Element(), {
  getElementById: id => nodes[id] ??= new Element(),
  querySelectorAll: () => buttons,
});
runInNewContext(readFileSync(join(__dirname, "../static/console.js"), "utf8"), {
  document, window: new Element(), navigator: { onLine: true }, location: { host: "mock" },
  WebSocket: Socket, clearTimeout() {}, setTimeout() {}, performance,
});
const push = data => socket.handlers.message({ data: JSON.stringify({ type: "state", ...data }) });
const vst = { studio_mode: "vst3", studio_connected: true };
const status = nodes["scene-status"];
const feedback = nodes["scene-feedback"];

push({ scene: 1 });  // 旧版 MIDI
assert.equal(buttons[0]["aria-pressed"], "true");
nodes.reset.handlers.click();
nodes["reset-apply"].handlers.click();
assert.equal(socket.sent.cmd, "reset_scene");
push({ ...vst, scene: null, studio_muted: [false, true, false, true] });
assert.equal(feedback.textContent, "");
assert.equal(nodes.reset.hidden, true);
assert.match(status.textContent, /聊天、干唱/);
buttons[1].handlers.click();
push({ ...vst, studio_pending: true, scene: 2 });
assert.equal(buttons[1]["aria-pressed"], "false");
assert.equal(buttons[4].disabled, false);
buttons[4].handlers.click();
assert.deepEqual(socket.sent, { cmd: "scene", id: 5 });
push({ ...vst, studio_pending: false, scene: 5 });
assert.equal(buttons[4]["aria-pressed"], "true");
socket.handlers.close();
assert.ok(buttons.every(b => b.disabled && b["aria-pressed"] === "false"));
assert.equal(status.textContent, "声卡状态未知");
nodes.retry.handlers.click();
push({ studio_mode: "vst3", scene: 5 });  // 缺少插件就绪标记
assert.equal(buttons[4].disabled, true);
push({ ...vst, scene: 5 });
buttons[2].handlers.click();
push({ studio_mode: "midi", studio_connected: true, scene: 3 });
assert.equal(feedback.textContent, "");
nodes.reset.handlers.click();
push({ studio_mode: "midi", studio_connected: false, scene: null, studio_error: "请在电脑端归位" });
assert.equal(status.textContent, "请在电脑端归位");
assert.ok(nodes.reset.disabled && nodes["reset-confirm"].hidden);
push({ studio_mode: "midi", studio_connected: true, scene: null, studio_error: "" });
assert.ok(!nodes.reset.disabled && !nodes.reset.hidden);
