"use strict";

const SCHEMES = {
  "pitch-aurora": {
    name: "音高极光",
    description: "音高映射极光色相，演唱能量控制亮度。",
  },
  "audio-lantern": {
    name: "音频灯笼",
    description: "暖白、琥珀和红橙随响度、低频与稀疏瞬态起伏。",
  },
  narrative: {
    name: "章节叙事",
    description: "按歌曲章节、重复唱段、间奏和尾奏做缓慢转场。",
  },
  "stage-breath": {
    name: "舞台呼吸",
    description: "暖白和琥珀随歌词句与伴奏能量缓慢呼吸。",
  },
  "live-pulse": {
    name: "现场脉冲",
    description: "瞬态与低频触发红紫脉冲，保留蓝色底光。",
  },
  "lyric-duotone": {
    name: "歌词双色",
    description: "演唱段靛蓝转青，间奏切换暖白和琥珀。",
  },
};

const NORMAL_SCHEMES = ["pitch-aurora", "audio-lantern", "narrative"];
const LIVE_SCHEMES = ["stage-breath", "live-pulse", "lyric-duotone"];
const COMMAND_NAMES = {
  load: "歌曲已加载",
  play: "开始播放",
  pause: "已暂停",
  stop: "已停止并恢复灯具原色",
  seek: "播放位置已更新",
  scheme: "灯效方案已切换",
  led_enabled: "灯效联动状态已更新",
  brightness: "最大亮度已更新",
  ble_scan: "扫描完成",
  ble_connect: "灯具连接完成",
  ble_disconnect: "灯具已断开并恢复原色",
  restore: "已恢复灯具原色",
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const ui = {
  connectionPill: $("#connectionPill"),
  connectionText: $("#connectionText"),
  loadedBadge: $("#loadedBadge"),
  songCards: $$(".song-card"),
  schemeGrid: $("#schemeGrid"),
  schemeHint: $("#schemeHint"),
  playBtn: $("#playBtn"),
  pauseBtn: $("#pauseBtn"),
  stopBtn: $("#stopBtn"),
  seekSlider: $("#seekSlider"),
  currentTime: $("#currentTime"),
  totalTime: $("#totalTime"),
  brightnessSlider: $("#brightnessSlider"),
  brightnessValue: $("#brightnessValue"),
  ledToggle: $("#ledToggle"),
  fixtureTube: $("#fixtureTube"),
  fixtureGlow: $("#fixtureGlow"),
  previewSignal: $("#previewSignal"),
  channelValues: ["R", "G", "B", "C", "W"].map((key) => $(`#value${key}`)),
  metrics: $("#metrics"),
  activityLabel: $("#activityLabel"),
  phaseLabel: $("#phaseLabel"),
  audioDevice: $("#audioDevice"),
  xruns: $("#xruns"),
  audioError: $("#audioError"),
  scanBtn: $("#scanBtn"),
  disconnectBtn: $("#disconnectBtn"),
  restoreBtn: $("#restoreBtn"),
  deviceList: $("#deviceList"),
  bleStatusBadge: $("#bleStatusBadge"),
  bleAvailable: $("#bleAvailable"),
  bleStatus: $("#bleStatus"),
  bleAddress: $("#bleAddress"),
  bleError: $("#bleError"),
  bleOriginal: $("#bleOriginal"),
  bleLast: $("#bleLast"),
  toastRegion: $("#toastRegion"),
};

const model = {
  socket: null,
  connected: false,
  everConnected: false,
  reconnectTimer: null,
  reconnectDelay: 700,
  state: null,
  pending: new Set(),
  scanDevices: [],
  clock: {
    positionMs: 0,
    durationMs: 0,
    playing: false,
    receivedAt: performance.now(),
  },
  seeking: false,
  seekFinishing: false,
  localSeekMs: 0,
  seekTimer: null,
  lastSeekSent: 0,
  brightnessTimer: null,
  toastTimers: new Set(),
  closingPage: false,
};

function websocketUrl() {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${location.host}/ws`;
}

function setConnection(mode, text) {
  ui.connectionPill.className = `connection-pill is-${mode}`;
  ui.connectionText.textContent = text;
}

function connect() {
  clearTimeout(model.reconnectTimer);
  if (model.socket && model.socket.readyState <= WebSocket.OPEN) return;
  setConnection("connecting", "正在连接");

  let socket;
  try {
    socket = new WebSocket(websocketUrl());
  } catch (error) {
    scheduleReconnect(String(error));
    return;
  }
  model.socket = socket;

  socket.addEventListener("open", () => {
    model.connected = true;
    model.everConnected = true;
    model.reconnectDelay = 700;
    setConnection("online", "服务已连接");
    refreshControls();
    toast("控制服务已连接", "success", 1800);
  });

  socket.addEventListener("message", (event) => {
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      toast("收到无法解析的服务端消息", "error");
      return;
    }
    handleMessage(message);
  });

  socket.addEventListener("error", () => {
    // close 事件统一负责重连，避免同一次故障弹出两条提示。
  });

  socket.addEventListener("close", () => {
    if (model.socket !== socket) return;
    model.connected = false;
    model.pending.clear();
    setConnection("offline", "连接已断开");
    refreshControls();
    if (!model.closingPage) scheduleReconnect("控制服务连接中断");
  });
}

function scheduleReconnect(reason) {
  if (model.closingPage) return;
  setConnection("offline", "等待重连");
  if (model.everConnected) toast(`${reason}，正在自动重连`, "error", 2800);
  clearTimeout(model.reconnectTimer);
  model.reconnectTimer = setTimeout(connect, model.reconnectDelay);
  model.reconnectDelay = Math.min(8000, Math.round(model.reconnectDelay * 1.7));
}

function send(type, value, extra = {}) {
  if (!model.connected || !model.socket || model.socket.readyState !== WebSocket.OPEN) {
    toast("服务未连接，指令没有发送", "error");
    return false;
  }
  if (model.pending.has(type) && ["load", "ble_scan", "ble_connect", "ble_disconnect"].includes(type)) {
    return false;
  }
  const message = { type, ...extra };
  if (value !== undefined) message.value = value;
  model.pending.add(type);
  model.socket.send(JSON.stringify(message));
  refreshControls();
  return true;
}

function handleMessage(message) {
  if (message.type === "state") {
    applyState(message);
    return;
  }
  if (message.type === "ble_scan_result") {
    model.scanDevices = Array.isArray(message.devices) ? message.devices : [];
    renderDeviceList();
    return;
  }
  if (message.type === "ok") {
    model.pending.delete(message.command);
    if (message.command !== "seek" && message.command !== "brightness") {
      toast(COMMAND_NAMES[message.command] || "操作成功", "success");
    }
    refreshControls();
    return;
  }
  if (message.type === "error") {
    model.pending.delete(message.command);
    if (message.command === "ble_scan") {
      model.scanDevices = [];
      renderDeviceList();
    }
    toast(message.error || "操作失败", "error", 5000);
    refreshControls();
  }
}

function applyState(nextState) {
  model.state = nextState;
  const player = nextState.player || {};
  model.clock = {
    positionMs: finite(player.position_ms),
    durationMs: finite(player.duration_ms),
    playing: Boolean(player.playing),
    receivedAt: performance.now(),
  };

  renderSongs(player);
  renderSchemes(player, nextState.scheme);
  renderPreview(nextState.preview || {});
  renderFeatures(nextState.preview?.features, Boolean(player.has_notes));
  renderPlayerMeta(player);
  renderBle(nextState.ble || {});

  const brightness = Math.round(clamp01(finite(nextState.brightness)) * 100);
  if (!model.brightnessTimer) {
    ui.brightnessSlider.value = String(brightness);
    updateRange(ui.brightnessSlider);
  }
  ui.brightnessValue.textContent = `${brightness}%`;
  refreshControls();
}

function renderSongs(player) {
  ui.songCards.forEach((card) => {
    card.classList.toggle("active", card.dataset.mid === player.mid);
  });
  if (player.mid) {
    const title = player.title || player.mid;
    ui.loadedBadge.textContent = `${title} · ${player.has_notes ? "有音准" : "无音准"}`;
  } else {
    ui.loadedBadge.textContent = "尚未加载";
  }
}

function renderSchemes(player, selectedScheme) {
  if (!player.mid) {
    ui.schemeHint.textContent = "加载歌曲后可选";
    ui.schemeGrid.className = "scheme-grid empty-state";
    ui.schemeGrid.innerHTML = "<p>方案会依据歌曲是否含音准数据自动筛选。</p>";
    return;
  }

  const allowed = player.has_notes ? NORMAL_SCHEMES : LIVE_SCHEMES;
  ui.schemeHint.textContent = player.has_notes ? "普通版 · 音准驱动" : "Live 版 · 音频/歌词驱动";
  ui.schemeGrid.className = "scheme-grid";

  const existingKeys = $$(".scheme-option", ui.schemeGrid).map((button) => button.dataset.scheme);
  if (existingKeys.join("|") !== allowed.join("|")) {
    ui.schemeGrid.replaceChildren(...allowed.map((key) => {
      const info = SCHEMES[key];
      const button = document.createElement("button");
      button.type = "button";
      button.className = "scheme-option";
      button.dataset.scheme = key;
      button.innerHTML = `
        <span class="radio-dot" aria-hidden="true"></span>
        <span><strong>${info.name}</strong><small>${info.description}</small></span>
      `;
      button.addEventListener("click", () => send("scheme", key));
      return button;
    }));
  }

  $$(".scheme-option", ui.schemeGrid).forEach((button) => {
    button.classList.toggle("active", button.dataset.scheme === selectedScheme);
    button.disabled = !model.connected || model.pending.has("scheme");
    button.setAttribute("aria-pressed", String(button.dataset.scheme === selectedScheme));
  });
}

function renderPreview(preview) {
  const channels = normalizeChannels(preview.rgbcw);
  channels.forEach((value, index) => {
    ui.channelValues[index].textContent = String(value);
  });
  ui.previewSignal.textContent = preview.signal || "暂无驱动信号";

  const [r, g, b, cold, warm] = channels;
  const screenR = clamp255(r + cold * 0.55 + warm);
  const screenG = clamp255(g + cold * 0.78 + warm * 0.72);
  const screenB = clamp255(b + cold + warm * 0.32);
  const peak = Math.max(screenR, screenG, screenB) / 255;
  const energy = Math.min(1, (r + g + b + cold * 1.35 + warm * 1.25) / 510);
  const visible = Math.max(peak, energy * 0.78);
  const color = `rgb(${screenR}, ${screenG}, ${screenB})`;

  ui.fixtureTube.style.backgroundColor = color;
  ui.fixtureTube.style.boxShadow = [
    "inset 0 7px 11px rgba(255,255,255,.16)",
    "inset 0 -10px 18px rgba(0,0,0,.22)",
    `0 0 ${Math.round(10 + 32 * visible)}px rgba(${screenR},${screenG},${screenB},${(0.08 + visible * 0.42).toFixed(2)})`,
  ].join(",");
  ui.fixtureGlow.style.backgroundColor = color;
  ui.fixtureGlow.style.opacity = String(0.05 + visible * 0.74);
}

function renderFeatures(features, hasNotes) {
  const baseKeys = ["rms", "bass_ratio", "onset"];
  baseKeys.forEach((key) => setMetric(key, features?.[key]));

  if (hasNotes) {
    ui.activityLabel.textContent = "音准活动";
    ui.phaseLabel.textContent = "归一化音高";
    setMetric("activity", features?.note_active);
    setMetric("phase", features?.note_pitch);
  } else {
    ui.activityLabel.textContent = "歌词活动";
    ui.phaseLabel.textContent = "当前句相位";
    setMetric("activity", features?.lyric_active);
    setMetric("phase", features?.line_phase);
  }
}

function setMetric(key, rawValue) {
  const row = ui.metrics.querySelector(`[data-key="${key}"]`);
  if (!row) return;
  const valid = Number.isFinite(Number(rawValue));
  const value = valid ? clamp01(Number(rawValue)) : 0;
  row.querySelector("output").textContent = valid ? value.toFixed(3) : "—";
  row.querySelector(".meter i").style.width = `${value * 100}%`;
}

function renderPlayerMeta(player) {
  const device = player.audio_device;
  ui.audioDevice.textContent = device === null || device === undefined
    ? "未找到"
    : `${player.audio_device_name || "PLAYBACK 1/2"} (#${device})`;
  const xrunValue = player.xruns ?? player.xrun_count ?? player.xrun;
  ui.xruns.textContent = xrunValue === null || xrunValue === undefined ? "未提供" : String(xrunValue);
  if (player.audio_error) {
    ui.audioError.hidden = false;
    ui.audioError.textContent = player.audio_error;
  } else {
    ui.audioError.hidden = true;
    ui.audioError.textContent = "";
  }
  ui.totalTime.textContent = formatTime(finite(player.duration_ms));
}

function renderBle(ble) {
  ui.bleAvailable.textContent = ble.available === true ? "是" : ble.available === false ? "否" : "—";
  ui.bleStatus.textContent = ble.status || "—";
  ui.bleAddress.textContent = ble.address || "—";
  ui.bleError.textContent = ble.error || "—";
  ui.bleOriginal.textContent = formatRgbcw(ble.original_rgbcw);
  ui.bleLast.textContent = formatRgbcw(ble.last_rgbcw);
  ui.ledToggle.checked = Boolean(ble.enabled);

  const labels = {
    unavailable: "不可用",
    disconnected: "未连接",
    connecting: "连接中",
    warming: "预热中",
    connected: ble.enabled ? "联动中" : "已连接",
    reconnecting: "重连中",
    error: "异常",
  };
  const status = ble.status || "unknown";
  ui.bleStatusBadge.textContent = labels[status] || status;
  ui.bleStatusBadge.className = "status-badge";
  if (status === "connected") ui.bleStatusBadge.classList.add("connected");
  if (["connecting", "warming", "reconnecting"].includes(status)) ui.bleStatusBadge.classList.add("busy");
  if (["error", "unavailable"].includes(status)) ui.bleStatusBadge.classList.add("error");
}

function renderDeviceList() {
  if (!model.scanDevices.length) {
    ui.deviceList.innerHTML = `
      <div class="device-empty">
        <span aria-hidden="true">⌁</span>
        <p>没有发现匹配的 RGB / ST / SS LED 灯具</p>
      </div>`;
    return;
  }
  ui.deviceList.replaceChildren(...model.scanDevices.map((device) => {
    const row = document.createElement("div");
    row.className = "device-row";

    const info = document.createElement("div");
    info.className = "device-info";
    const name = document.createElement("strong");
    name.textContent = device.name || "未命名灯具";
    const address = document.createElement("small");
    address.textContent = device.address || "地址未知";
    info.append(name, address);

    const meta = document.createElement("div");
    meta.className = "device-meta";
    const rssi = document.createElement("span");
    rssi.className = "rssi";
    rssi.textContent = Number.isFinite(Number(device.rssi)) ? `${device.rssi} dBm` : "RSSI —";
    const connectButton = document.createElement("button");
    connectButton.type = "button";
    connectButton.className = "connect-device";
    connectButton.textContent = "连接";
    connectButton.disabled = bleBusy() || !model.connected || !device.address;
    connectButton.addEventListener("click", () => send("ble_connect", device.address));
    meta.append(rssi, connectButton);
    row.append(info, meta);
    return row;
  }));
}

function refreshControls() {
  const player = model.state?.player || {};
  const ble = model.state?.ble || {};
  const loaded = Boolean(player.mid);
  const online = model.connected;
  const loading = model.pending.has("load");
  const busy = bleBusy();

  ui.songCards.forEach((card) => {
    card.disabled = !online || loading;
  });
  ui.playBtn.disabled = !online || !loaded || Boolean(player.playing) || model.pending.has("play");
  ui.pauseBtn.disabled = !online || !loaded || !player.playing || model.pending.has("pause");
  ui.stopBtn.disabled = !online || !loaded || model.pending.has("stop");
  ui.seekSlider.disabled = !online || !loaded || finite(player.duration_ms) <= 0;
  ui.brightnessSlider.disabled = !online;

  const canEnableLed = online && ble.available === true && Boolean(ble.address) && !busy;
  ui.ledToggle.disabled = !canEnableLed || model.pending.has("led_enabled");
  ui.scanBtn.disabled = !online || ble.available === false || model.pending.has("ble_scan") || busy;
  ui.scanBtn.textContent = model.pending.has("ble_scan") ? "扫描中…" : "扫描灯具";
  ui.disconnectBtn.disabled = !online || !["connected", "warming", "connecting", "reconnecting", "error"].includes(ble.status) || model.pending.has("ble_disconnect");
  ui.restoreBtn.disabled = !online || ble.status !== "connected" || !ble.original_rgbcw || model.pending.has("restore");

  $$(".scheme-option", ui.schemeGrid).forEach((button) => {
    button.disabled = !online || !loaded || model.pending.has("scheme");
  });
  $$(".connect-device", ui.deviceList).forEach((button) => {
    button.disabled = !online || busy || model.pending.has("ble_connect");
  });
}

function bleBusy() {
  const status = model.state?.ble?.status;
  return ["connecting", "warming", "reconnecting"].includes(status) || model.pending.has("ble_connect");
}

function renderClock(now) {
  let position = model.clock.positionMs;
  if (model.clock.playing) position += now - model.clock.receivedAt;
  position = Math.max(0, Math.min(model.clock.durationMs || position, position));
  if (model.seeking) position = model.localSeekMs;

  if (!model.seeking) ui.seekSlider.value = String(Math.round(position));
  ui.seekSlider.max = String(Math.max(0, Math.round(model.clock.durationMs)));
  updateRange(ui.seekSlider);
  ui.currentTime.textContent = formatTime(position);
  ui.totalTime.textContent = formatTime(model.clock.durationMs);
  requestAnimationFrame(renderClock);
}

function beginSeek() {
  if (ui.seekSlider.disabled) return;
  model.seeking = true;
  model.localSeekMs = Number(ui.seekSlider.value);
}

function previewSeek() {
  if (ui.seekSlider.disabled) return;
  model.seeking = true;
  model.localSeekMs = Number(ui.seekSlider.value);
  updateRange(ui.seekSlider);
  ui.currentTime.textContent = formatTime(model.localSeekMs);

  const now = performance.now();
  const remaining = 180 - (now - model.lastSeekSent);
  clearTimeout(model.seekTimer);
  if (remaining <= 0) {
    sendSeek(model.localSeekMs);
  } else {
    model.seekTimer = setTimeout(() => sendSeek(model.localSeekMs), remaining);
  }
}

function sendSeek(position) {
  model.lastSeekSent = performance.now();
  send("seek", Math.round(position));
}

function finishSeek() {
  if (!model.seeking || model.seekFinishing) return;
  model.seekFinishing = true;
  clearTimeout(model.seekTimer);
  model.localSeekMs = Number(ui.seekSlider.value);
  sendSeek(model.localSeekMs);
  setTimeout(() => {
    model.seeking = false;
    model.seekFinishing = false;
  }, 180);
}

function updateRange(input) {
  const min = Number(input.min) || 0;
  const max = Number(input.max) || 100;
  const value = Number(input.value) || 0;
  const percent = max > min ? ((value - min) / (max - min)) * 100 : 0;
  input.style.setProperty("--range-progress", `${Math.max(0, Math.min(100, percent))}%`);
}

function toast(message, type = "success", duration = 2600) {
  const node = document.createElement("div");
  node.className = `toast ${type}`;
  node.textContent = message;
  ui.toastRegion.append(node);
  const timer = setTimeout(() => {
    node.remove();
    model.toastTimers.delete(timer);
  }, duration);
  model.toastTimers.add(timer);
}

function finite(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : 0;
}

function clamp01(value) {
  return Math.max(0, Math.min(1, value));
}

function clamp255(value) {
  return Math.round(Math.max(0, Math.min(255, value)));
}

function normalizeChannels(value) {
  const channels = Array.isArray(value) ? value.slice(0, 5) : [];
  while (channels.length < 5) channels.push(0);
  return channels.map((channel) => clamp255(finite(channel)));
}

function formatRgbcw(value) {
  if (!Array.isArray(value) || value.length < 5) return "—";
  return normalizeChannels(value).join(" / ");
}

function formatTime(milliseconds) {
  const seconds = Math.max(0, Math.floor(finite(milliseconds) / 1000));
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return `${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`;
}

ui.songCards.forEach((card) => {
  card.addEventListener("click", () => send("load", card.dataset.mid));
});
ui.playBtn.addEventListener("click", () => send("play"));
ui.pauseBtn.addEventListener("click", () => send("pause"));
ui.stopBtn.addEventListener("click", () => send("stop"));

ui.seekSlider.addEventListener("pointerdown", beginSeek);
ui.seekSlider.addEventListener("input", previewSeek);
ui.seekSlider.addEventListener("change", finishSeek);
ui.seekSlider.addEventListener("pointerup", finishSeek);
ui.seekSlider.addEventListener("pointercancel", finishSeek);

ui.brightnessSlider.addEventListener("input", () => {
  const value = Number(ui.brightnessSlider.value);
  ui.brightnessValue.textContent = `${value}%`;
  updateRange(ui.brightnessSlider);
  clearTimeout(model.brightnessTimer);
  model.brightnessTimer = setTimeout(() => {
    send("brightness", value / 100);
    model.brightnessTimer = null;
  }, 90);
});
ui.brightnessSlider.addEventListener("change", () => {
  clearTimeout(model.brightnessTimer);
  model.brightnessTimer = null;
  send("brightness", Number(ui.brightnessSlider.value) / 100);
});

ui.ledToggle.addEventListener("change", () => {
  const enabled = ui.ledToggle.checked;
  if (!send("led_enabled", enabled)) ui.ledToggle.checked = !enabled;
});
ui.scanBtn.addEventListener("click", () => {
  model.scanDevices = [];
  ui.deviceList.innerHTML = `
    <div class="device-empty">
      <span aria-hidden="true">⌁</span>
      <p>正在扫描附近灯具，最多约 5 秒…</p>
    </div>`;
  send("ble_scan", undefined, { timeout: 5 });
});
ui.disconnectBtn.addEventListener("click", () => send("ble_disconnect"));
ui.restoreBtn.addEventListener("click", () => send("restore"));

window.addEventListener("online", connect);
window.addEventListener("beforeunload", () => {
  model.closingPage = true;
  clearTimeout(model.reconnectTimer);
  model.socket?.close();
});

updateRange(ui.seekSlider);
updateRange(ui.brightnessSlider);
connect();
requestAnimationFrame(renderClock);
