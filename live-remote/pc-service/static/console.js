const $ = id => document.getElementById(id);

const ui = {
  connection: $("connection"),
  connectionStatus: $("connection-status"),
  retry: $("retry"),
  sceneStatus: $("scene-status"),
  scenes: Array.from(document.querySelectorAll("[data-scene]")),
  studio: $("studio"),
  reset: $("reset"),
  resetConfirm: $("reset-confirm"),
  resetCancel: $("reset-cancel"),
  resetApply: $("reset-apply"),
  sceneFeedback: $("scene-feedback"),
  queueStatus: $("queue-status"),
  karaokeTrack: $("karaoke-track"),
  karaokeArtist: $("karaoke-artist"),
  karaokePlay: $("karaoke-play"),
  karaokeNext: $("karaoke-next"),
  player: $("player"),
  karaokeFeedback: $("karaoke-feedback"),
  bgmStatus: $("bgm-status"),
  bgmTrack: $("bgm-track"),
  bgmArtist: $("bgm-artist"),
  bgmPlay: $("bgm-play"),
  bgmPrev: $("bgm-prev"),
  bgmNext: $("bgm-next"),
  volume: $("volume"),
  volumeValue: $("volume-value"),
  bgmFeedback: $("bgm-feedback"),
};

const feedback = new Map();
const toggleCommands = new Set(["studio_toggle", "kqueue_next", "player_toggle"]);
let socket;
let connection = "connecting";
let state = {};
let retryTimer;
let handshakeTimer;
let retryDelay = 1000;
let clockTimer;
let volumeDragging = false;
let volumePreview = null;
let volumeTimer;

function setText(element, value) {
  if (element.textContent !== value) element.textContent = value;
}

function setDisabled(element, disabled) {
  if (element.disabled !== disabled) element.disabled = disabled;
}

function setFeedback(element, message, style = "", duration = 0, confirm, command) {
  clearTimeout(feedback.get(element)?.timer);
  setText(element, message);
  element.dataset.state = style;
  feedback.delete(element);
  if (!message) return;

  const timer = duration && setTimeout(() => {
    if (confirm) {
      setFeedback(element, "暂未收到状态确认，请查看设备。", "warning", 4500);
    } else {
      setFeedback(element, "");
    }
  }, duration);
  feedback.set(element, { timer, confirm, command });
}

function request(element, command, message, confirm) {
  if (connection !== "online" || socket?.readyState !== WebSocket.OPEN) return false;
  // 防止连续点按反转窗口开关，或一次跳过两首。
  if (toggleCommands.has(command.cmd) && feedback.get(element)?.command === command.cmd) return false;
  try {
    socket.send(JSON.stringify(command));
  } catch {
    disconnect(socket);
    return false;
  }
  setFeedback(element, message, "", confirm ? 5000 : 2200, confirm, command.cmd);
  return true;
}

function setConnection(next, message) {
  connection = next;
  if (next !== "online") setFeedback(ui.sceneFeedback, "");
  ui.connection.dataset.state = next;
  setText(ui.connectionStatus, message);
  ui.retry.hidden = next !== "offline";
  renderControls();
  updateClocks();
}

function disconnect(source) {
  if (source !== socket) return;
  socket = undefined;
  clearTimeout(handshakeTimer);
  clearTimeout(retryTimer);
  if (source && source.readyState < WebSocket.CLOSING) source.close();

  const retryMessage = retryDelay >= 4000 ? "重连中，请检查电脑服务和 Wi-Fi" : "连接断开，正在重连";
  setConnection("offline", navigator.onLine ? retryMessage : "网络已断开");
  toggleReset(false);
  clearTimeout(volumeTimer);
  volumeDragging = false;
  volumePreview = null;
  renderVolume();

  for (const [element, action] of feedback) {
    if (action.confirm) {
      setFeedback(element, "上次操作未确认，请查看设备。", "warning", 4500);
    }
  }

  if (navigator.onLine) {
    retryTimer = setTimeout(connect, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 8000);
  }
}

function connect() {
  clearTimeout(retryTimer);
  clearTimeout(handshakeTimer);
  const previousSocket = socket;
  socket = undefined;
  if (previousSocket && previousSocket.readyState < WebSocket.CLOSING) previousSocket.close();
  if (!navigator.onLine) {
    setConnection("offline", "网络已断开");
    return;
  }
  setConnection("connecting", "正在连接电脑");

  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  let current;
  try {
    current = new WebSocket(scheme + "//" + location.host + "/ws");
  } catch {
    disconnect(undefined);
    return;
  }
  socket = current;
  handshakeTimer = setTimeout(() => disconnect(current), 6000);
  current.addEventListener("open", () => {
    if (socket === current) setConnection("connecting", "正在同步电脑状态");
  });
  current.addEventListener("close", () => disconnect(current));
  current.addEventListener("error", () => disconnect(current));
  current.addEventListener("message", event => {
    if (socket !== current) return;
    let message;
    try {
      message = JSON.parse(event.data);
    } catch {
      return;
    }
    if (message?.type !== "state") return;

    if (connection !== "online") {
      clearTimeout(handshakeTimer);
      retryDelay = 1000;
      state = {};
      updateState(message);
      setConnection("online", "电脑已连接");
    } else {
      updateState(message);
    }
  });
}

function toggleReset(open, moveFocus = false) {
  ui.resetConfirm.hidden = !open;
  ui.reset.setAttribute("aria-expanded", String(open));
  if (moveFocus) (open ? ui.resetCancel : ui.reset).focus();
}

function studioReady() {
  // 旧版 MIDI 服务没有连接字段。VST3 必须明确返回就绪。
  return state.studio_connected === true ||
    (state.studio_mode !== "vst3" && state.studio_connected === undefined);
}

function renderScenes(online) {
  const usesBridge = state.studio_mode === "vst3";
  const ready = online && studioReady();
  if ((!ready || usesBridge) && !ui.resetConfirm.hidden) toggleReset(false);
  ui.reset.hidden = usesBridge;
  setDisabled(ui.reset, !ready || usesBridge);

  let label = "未选择";
  for (const button of ui.scenes) {
    setDisabled(button, !ready);
    const active = ready && !state.studio_pending && !state.studio_error && Number(button.dataset.scene) === state.scene;
    const pressed = String(active);
    if (button.getAttribute("aria-pressed") !== pressed) button.setAttribute("aria-pressed", pressed);
    if (active) label = button.textContent;
  }
  if (ready && usesBridge && state.scene == null && state.studio_muted?.length === 4) {
    const open = ["聊天", "湿唱", "干唱", "喇叭"].filter((_, i) => state.studio_muted[i] === false);
    if (open.length > 1) label = open.join("、");
  }
  const warning = String(!ready || Boolean(state.studio_error));
  if (ui.sceneStatus.dataset.warning !== warning) ui.sceneStatus.dataset.warning = warning;
  let status = "当前 · " + label;
  if (!online) status = "声卡状态未知";
  else if (state.studio_error) status = state.studio_error;
  else if (!ready) status = usesBridge ? "VST3 未连接" : "MIDI 未连接";
  else if (state.studio_pending) status = "等待 Studio One 确认…";
  setText(ui.sceneStatus, status);
}

function renderControls() {
  const online = connection === "online";
  const queueSize = state.queue?.length ?? 0;
  renderScenes(online);
  setDisabled(ui.studio, !online);
  setDisabled(ui.karaokePlay, !online || !state.now);
  setDisabled(ui.karaokeNext, !online || !queueSize);
  setDisabled(ui.player, !online || typeof state.player_visible !== "boolean");
  setDisabled(ui.bgmPlay, !online);
  setDisabled(ui.bgmPrev, !online);
  setDisabled(ui.bgmNext, !online);
  setDisabled(ui.volume, !online);
}

function renderVolume() {
  if (volumeDragging) return;
  const value = volumePreview ?? state.bgm_vol;
  if (Number.isFinite(value) && Number(ui.volume.value) !== value) {
    ui.volume.value = value;
  }
  setText(ui.volumeValue, Number.isFinite(value) ? value + "%" : "—");
}

function formatTime(seconds) {
  const whole = Math.floor(Math.max(0, seconds));
  return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
}

function createPlayhead(progress, time) {
  let position = 0;
  let duration = 0;
  let playing = false;
  let track;
  let anchor = 0;

  return {
    sync(nextTrack, nextPosition, nextDuration, nextPlaying) {
      // 其他控制的全量状态也会带进度。位置没变时继续走本地时钟。
      if (track !== nextTrack || position !== nextPosition || playing !== nextPlaying) {
        anchor = performance.now();
      }
      track = nextTrack;
      position = nextPosition;
      duration = nextDuration;
      playing = nextPlaying;
    },
    draw() {
      const elapsed = playing ? (performance.now() - anchor) / 1000 : 0;
      const current = duration > 0 ? Math.min(duration, position + elapsed) : 0;
      const fraction = duration > 0 ? current / duration : 0;
      if (progress.value !== fraction) progress.value = fraction;
      setText(time, formatTime(current) + " / " + formatTime(duration));
    },
    advancing() {
      return playing && duration > 0 && performance.now() - anchor < (duration - position) * 1000;
    },
  };
}

const karaokeClock = createPlayhead($("karaoke-progress"), $("karaoke-time"));
const bgmClock = createPlayhead($("bgm-progress"), $("bgm-time"));

function updateClocks() {
  if (connection !== "online" || document.hidden) {
    clearTimeout(clockTimer);
    clockTimer = undefined;
    return;
  }
  karaokeClock.draw();
  bgmClock.draw();
  if (!karaokeClock.advancing() && !bgmClock.advancing()) {
    clearTimeout(clockTimer);
    clockTimer = undefined;
  } else if (!clockTimer) {
    clockTimer = setTimeout(() => {
      clockTimer = undefined;
      updateClocks();
    }, 250);
  }
}

function updateState(message) {
  const wasBridge = state.studio_mode === "vst3";
  state = { ...state, ...message };
  // 切换控制方式或断开时，新状态不能确认旧场景指令（尤其是 scene=null 的归位）。
  const previous = feedback.get(ui.sceneFeedback);
  if (previous && previous.command !== "studio_toggle" &&
      (wasBridge !== (state.studio_mode === "vst3") || !studioReady() || state.studio_error)) {
    setFeedback(ui.sceneFeedback, "");
  }
  setText(ui.studio, state.studio_visible ? "隐藏 Studio One" : "显示 Studio One");

  const track = state.now;
  const queueSize = state.queue?.length ?? 0;
  setText(ui.queueStatus, queueSize ? "队列 " + queueSize + " 首" : "队列为空");
  setText(ui.karaokeTrack, track?.title ?? "等待点歌");
  setText(ui.karaokeArtist, track?.artist ?? "");
  setText(ui.karaokePlay, state.k_playing && track ? "暂停伴奏" : "播放伴奏");
  setText(ui.player, state.player_visible ? "隐藏绿幕歌词" : "显示绿幕歌词");
  karaokeClock.sync(track?.mid, track ? (state.k_pos ?? 0) / 1000 : 0,
    track ? (state.k_dur ?? 0) / 1000 : 0, Boolean(track && state.k_playing));

  setText(ui.bgmStatus, !state.bgm_title ? "未检测到播放曲目" : state.bgm_playing ? "播放中" : "已暂停");
  setText(ui.bgmTrack, state.bgm_title || "暂无歌曲");
  setText(ui.bgmArtist, state.bgm_artist || "");
  setText(ui.bgmPlay, state.bgm_playing ? "暂停" : "播放");
  bgmClock.sync((state.bgm_title || "") + "\n" + (state.bgm_artist || ""),
    state.bgm_pos ?? 0, state.bgm_dur ?? 0, Boolean(state.bgm_playing));

  if (volumePreview === state.bgm_vol) {
    clearTimeout(volumeTimer);
    volumePreview = null;
  }
  renderVolume();
  renderControls();
  updateClocks();

  for (const [element, action] of feedback) {
    if (action.confirm?.(state)) {
      setFeedback(element, "已收到电脑状态", "", 2000);
    }
  }
}

for (const button of ui.scenes) {
  button.addEventListener("click", () => {
    const id = Number(button.dataset.scene);
    request(ui.sceneFeedback, { cmd: "scene", id }, "正在切换场景…",
      snapshot => !snapshot.studio_pending && !snapshot.studio_error && snapshot.scene === id);
  });
}

ui.studio.addEventListener("click", () => {
  const wanted = !state.studio_visible;
  request(ui.sceneFeedback, { cmd: "studio_toggle" }, "正在切换窗口…", snapshot => snapshot.studio_visible === wanted);
});

ui.reset.addEventListener("click", () => toggleReset(ui.resetConfirm.hidden, true));
ui.resetCancel.addEventListener("click", () => toggleReset(false, true));
ui.resetConfirm.addEventListener("keydown", event => {
  if (event.key === "Escape") toggleReset(false, true);
});
ui.resetApply.addEventListener("click", () => {
  toggleReset(false, true);
  request(ui.sceneFeedback, { cmd: "reset_scene" }, "正在归位…", snapshot => snapshot.scene === null);
});

ui.karaokePlay.addEventListener("click", () => {
  const wanted = !state.k_playing;
  request(ui.karaokeFeedback, { cmd: wanted ? "kplay" : "kpause" }, "正在切换伴奏播放状态…",
    snapshot => snapshot.k_playing === wanted);
});
ui.karaokeNext.addEventListener("click", () => {
  const first = state.queue?.[0];
  if (!first) return;
  const size = state.queue.length;
  request(ui.karaokeFeedback, { cmd: "kqueue_next" }, "正在切换下一首…",
    snapshot => snapshot.now?.mid === first.mid && snapshot.queue?.length < size);
});
ui.player.addEventListener("click", () => {
  const wanted = !state.player_visible;
  request(ui.karaokeFeedback, { cmd: "player_toggle" }, "正在切换绿幕歌词…",
    snapshot => snapshot.player_visible === wanted);
});

ui.bgmPlay.addEventListener("click", () => {
  const wanted = !state.bgm_playing;
  request(ui.bgmFeedback, { cmd: "bgm", action: wanted ? "play" : "pause" }, "正在切换背景音乐播放状态…",
    snapshot => snapshot.bgm_playing === wanted);
});
ui.bgmPrev.addEventListener("click", () => request(ui.bgmFeedback, { cmd: "bgm", action: "prev" }, "已请求播放上一首"));
ui.bgmNext.addEventListener("click", () => request(ui.bgmFeedback, { cmd: "bgm", action: "next" }, "已请求播放下一首"));

ui.volume.addEventListener("pointerdown", event => {
  if (event.isPrimary && event.button === 0) volumeDragging = true;
});
function releaseVolume() {
  if (!volumeDragging) return;
  setTimeout(() => {
    volumeDragging = false;
    renderVolume();
  }, 0);
}
window.addEventListener("pointerup", releaseVolume);
window.addEventListener("pointercancel", releaseVolume);
window.addEventListener("blur", releaseVolume);
ui.volume.addEventListener("input", () => setText(ui.volumeValue, ui.volume.value + "%"));
ui.volume.addEventListener("change", () => {
  const value = Number(ui.volume.value);
  if (request(ui.bgmFeedback, { cmd: "bgm_vol", value }, "正在同步音量…", snapshot => snapshot.bgm_vol === value)) {
    clearTimeout(volumeTimer);
    volumePreview = value;
    volumeTimer = setTimeout(() => {
      volumePreview = null;
      renderVolume();
    }, 5000);
  }
});

ui.retry.addEventListener("click", () => {
  ui.connectionStatus.focus({ preventScroll: true });
  connect();
});
window.addEventListener("online", connect);
window.addEventListener("offline", () => disconnect(socket));
document.addEventListener("visibilitychange", updateClocks);

if (typeof window.Android?.reportHeight === "function") {
  let lastHeight;
  const reportHeight = () => {
    const height = Math.ceil(document.body.getBoundingClientRect().height) + 2;
    if (height !== lastHeight) {
      lastHeight = height;
      window.Android.reportHeight(height);
    }
  };
  if (window.ResizeObserver) new ResizeObserver(reportHeight).observe(document.body);
  window.addEventListener("load", reportHeight);
}

connect();
