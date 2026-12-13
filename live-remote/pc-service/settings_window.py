"""托盘右键「设置」。UI 线程只处理控件和普通数据，驱动枚举及应用均在后台。"""
import json
import os
import subprocess
import sys
import tkinter as tk
from collections import Counter
from dataclasses import replace
from functools import partial
from tkinter import filedialog, messagebox, ttk

import audio_settings
import config
import winmm_midi
import desktop_theme as ui
from desktop_slider import Slider
from desktop_dpi import desktop_dpi_scale, set_editor_geometry

# 与服务及播放器共享输出策略，不在此进程加载 PortAudio。
if config.KARAOKE_DIR not in sys.path:
    sys.path.append(config.KARAOKE_DIR)
from audio_output import LEGACY_OUTPUT, is_monitor_output


_BG, _CARD, _FIELD = ui.BG, ui.CARD, ui.FIELD
_TEXT, _DIM, _LINE = ui.TEXT, ui.MUTED, ui.LINE
_BLUE, _GREEN, _WARN = ui.ACCENT, ui.OK, ui.WARN
_TABS = ("声音输出", "Studio One", "本机路径")
_PATHS = ("library_dir", "res_dir", "adb_path")
_MIDI = ("midi_out", "midi_in", "midi_channel", "tracks")
_FIELDS = (("player", "preview", "preview_volume", "qq"), ("studio_mode", *_MIDI), _PATHS)
_ROLES = (("聊天", "Chat"), ("湿唱", "Wet"), ("干唱", "Dry"), ("喇叭", "Horn"))
_scan = None  # 仅在 Tk 线程读写，快速关窗再打开时复用进行中的扫描


def discover_devices():
    # PortAudio 在进程内缓存枚举结果。独立进程能看到热插拔，不打断播放器已有音频流。
    names, default, errors = [], "", []
    try:
        result = subprocess.run(
            [sys.executable, os.path.join(config.KARAOKE_DIR, "audio_output.py")],
            stdin=subprocess.DEVNULL, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=8,
            text=True, encoding="utf-8", errors="replace", check=True)
        names, default = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[设置] 枚举音频输出失败 {exc}")
        errors.append("无法读取播放设备，请检查声卡驱动后刷新")
    try:
        outputs, inputs = winmm_midi.list_output_names(), winmm_midi.list_input_names()
    except OSError:
        outputs, inputs = [], []
        errors.append("无法读取 MIDI 端口，请刷新重试")
    return dict(player=names, preview=names, qq=names, midi_out=outputs, midi_in=inputs), default, errors


def device_options(key, names, default, selected):
    """返回 (持久值, 界面标签) 列表，避免把提示文本、序号写入偏好。"""
    counts = Counter(n.casefold() for n in names)
    system = default or "未检测到"
    items = []
    if key == "player":
        auto = next((n for n in names if n.casefold() == LEGACY_OUTPUT.casefold()), system)
        items.append((None, f"自动 · {auto}"))
    label = {"qq": "自动查找 QQ 音乐会话", "midi_out": "关闭场景控制", "midi_in": "关闭回传"}
    items.append(("", label.get(key, f"系统默认 · {system}")))
    for name in sorted(names, key=str.casefold):
        if counts[name.casefold()] == 1:
            value = selected if selected and name.casefold() == selected.casefold() else name
            items.append((value, name))
    if selected and all(key_value != selected for key_value, _ in items):
        status = "重名" if counts[selected.casefold()] else "离线"
        items.append((selected, f"[{status}] {selected}"))
    return items


def _path_variable(master, automatic, key):
    # 直接编辑和「浏览」均触发写入。显式选择的路径即便恰好等于本次默认值也应固定。
    value = tk.StringVar(master)
    value.trace_add("write", lambda *_: automatic.discard(key))
    return value


class SettingsWindow(tk.Toplevel):
    def __init__(self, master, *, background, apply, reset_midi, connected, feedback_connected=lambda: False,
                 bridge_status=None, midi_needs_reset=lambda: False):
        super().__init__(master, bg=_BG)
        self.withdraw()
        ui.install(self)
        self.title("设置 · 直播遥控")
        self.background, self.apply = background, apply
        self.reset_midi, self.connected = reset_midi, connected
        self.feedback_connected = feedback_connected
        self.midi_needs_reset = midi_needs_reset
        self.bridge_status = bridge_status
        self._bridge_timer = self._bridge_view = None
        self.bind("<Unmap>", lambda e: self._stop_bridge() if e.widget is self else None, add="+")
        self.bind("<Map>", lambda e: self._sync_bridge() if e.widget is self else None, add="+")
        self.saved = audio_settings.current_settings()
        self.pending = None
        self._timer = None
        self.bind("<Destroy>", self._cancel_timer, add="+")
        self.saving = False
        self.devices, self.default, self.errors = {}, "", []
        self.boxes, self.values = {}, {}
        self.tab_index = 0
        scale = desktop_dpi_scale(self)
        self.px = p = lambda value: round(value * scale)
        self.font, self.small = ui.font(self), ui.font(self, 12)
        set_editor_geometry(self, 584, 516, minimum=(512, 490))
        head = ui.header(self, "设置", "管理声音输出、Studio One 与曲库路径", icon="settings")
        head.pack(fill="x")
        self.refresh_button = ui.button(head, "刷新设备", self.refresh, icon="refresh", kind="quiet")
        self.refresh_button.pack(side="right")
        self.tabs = []
        top = tk.Frame(self, bg=_BG)
        top.pack(fill="x", padx=p(18), pady=(0, p(10)))
        for i, title in enumerate(_TABS):
            btn = ui.button(top, title, partial(self.select_tab, i), font=ui.font(self, 13, True))
            btn.pack(side="left", padx=(0, p(4)))
            self.tabs.append(btn)
            self.bind(f"<Control-Key-{i+1}>", lambda e, idx=i: self.select_tab(idx))
        self.bind("<F5>", lambda e: self.refresh())

        bottom = tk.Frame(self, bg=_BG)
        bottom.pack(side="bottom", fill="x", padx=p(18), pady=(0, p(15)))
        self.defaults = ui.button(bottom, "恢复本页默认", self.restore, icon="reset", kind="quiet")
        self.defaults.pack(side="left")
        self.save_button = ui.button(bottom, "保存设置", self.save, icon="check", kind="primary")
        self.save_button.pack(side="right")
        ui.button(bottom, "关闭", self.close).pack(side="right", padx=p(8))
        self.status = tk.Label(self, bg=_BG, fg=_DIM, anchor="w", font=self.small, height=2,
                               wraplength=p(468), justify="left")
        self.status.pack(side="bottom", fill="x", padx=p(20), pady=p(5))

        body = tk.Frame(self, bg=_CARD, highlightthickness=1, highlightbackground=_LINE)
        body.pack(fill="both", expand=True, padx=p(18))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.pages = []
        for builder in (self._sound, self._studio, self._paths):
            page = tk.Frame(body, bg=_CARD)
            page.grid(row=0, column=0, sticky="nsew", padx=p(16), pady=p(12))
            page.columnconfigure(1, weight=1)
            self.pages.append(page)
            builder(page)

        self._populate(self.saved)
        self.select_tab(0)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        self.bind("<Control-s>", lambda _: self.save())
        self.refresh()
        self.deiconify()

    def _label(self, page, text, row, *, hint=False):
        label = tk.Label(page, bg=_CARD, text=text, font=self.small if hint else self.font,
                         fg=_DIM if hint else _TEXT, anchor="w", justify="left")
        label.grid(row=row, column=0, columnspan=3 if hint else 1, sticky="w",
                   padx=(0, self.px(12)), pady=self.px(4))
        return label

    def _combo(self, parent, values=(), width=1):
        box = ttk.Combobox(parent, state="readonly", values=values, font=self.font,
                           width=width, height=10)
        box.bind("<MouseWheel>", lambda _: "break")  # 避免滚动时误换输出
        box.bind("<<ComboboxSelected>>", self._changed)
        return box

    def _device(self, page, key, title, row):
        self._label(page, title, row)
        box = self.boxes[key] = self._combo(page)
        box.grid(row=row, column=1, columnspan=2, sticky="ew", pady=self.px(6))

    def _sound(self, page):
        p = self.px
        self._device(page, "player", "K 歌伴奏", 0)
        self._device(page, "preview", "导入试听", 1)
        self._label(page, "试听音量", 2)
        self.level = tk.IntVar(self)
        slider = Slider(page, from_=0, to=100, variable=self.level, command=self._changed)
        slider.grid(row=2, column=1, sticky="ew", pady=p(6))
        self.volume = tk.Label(page, bg=_CARD, fg=_BLUE, font=self.font, width=5)
        self.volume.grid(row=2, column=2, sticky="e")
        tk.Frame(page, bg=_LINE, height=1).grid(row=3, columnspan=3, sticky="ew", pady=p(12))
        self._device(page, "qq", "QQ 音乐音量", 4)
        self._label(page, "仅调节所选设备上的 QQ 音乐。实际输出请在 QQ 音乐里切换。", 5, hint=True)
        self._label(page, "伴奏下次载歌生效，试听下次打开生效。", 6, hint=True)

    def _studio(self, page):
        p = self.px
        modes = tk.Frame(page, bg=_CARD)
        modes.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, p(5)))
        tk.Label(modes, text="控制模式", font=self.font, bg=_CARD).pack(side="left", padx=(0, p(12)))
        self.mode_buttons = {}
        for mode, text in (("midi", "MIDI"), ("vst3", "VST3 插件")):
            button = ui.button(modes, text, partial(self._choose_mode, mode),
                               font=ui.font(self, 12, True), pady=p(4), padx=p(14))
            button.pack(side="left", padx=(0, p(4)))
            self.mode_buttons[mode] = button
        self.bridge_label = tk.Label(modes, bg=_CARD, font=ui.font(self, 12, True))
        self.bridge_label.pack(side="right")
        self.midi_page = tk.Frame(page, bg=_CARD)
        self.midi_page.columnconfigure(1, weight=1)
        self._midi_controls(self.midi_page)
        self.bridge_page = tk.Frame(page, bg=_CARD)
        self._bridge_controls(self.bridge_page)

    def _midi_controls(self, page):
        p = self.px
        self._device(page, "midi_out", "MIDI 发送", 0)
        self._device(page, "midi_in", "MIDI 回传", 1)
        self._label(page, "MIDI 通道", 2)
        self.channel = self._combo(page, tuple(range(1, 17)), width=5)
        self.channel.grid(row=2, column=1, sticky="w", pady=p(5))
        self.reset_button = ui.button(page, "静音记录归位", self._reset)
        self.reset_button.grid(row=2, column=2, sticky="e")
        tracks = tk.Frame(page, bg=_CARD)
        tracks.grid(row=3, columnspan=3, sticky="ew", pady=p(7))
        self.tracks = []
        for index, (name, _) in enumerate(_ROLES):
            tracks.columnconfigure(index * 2 + 1, weight=1)
            tk.Label(tracks, text=name, bg=_CARD, fg=_TEXT, font=self.font).grid(
                row=0, column=index * 2, padx=(0, p(4)))
            box = self._combo(tracks, tuple(range(1, 9)), width=2)
            box.grid(row=0, column=index * 2 + 1, sticky="ew", padx=(0, p(9) if index < 3 else 0))
            self.tracks.append(box)
        self._label(page, "对应 Mackie 当前的 1–8 轨。首次使用或更换映射前请关闭四轨的 M。", 4, hint=True)

    def _bridge_controls(self, page):
        p = self.px
        tk.Label(page, text="在 Studio One 的四条人声通道分别插入对应插件，各一份并保持启用。",
                 bg=_CARD, fg=_DIM, font=self.small).pack(anchor="w", pady=(p(2), p(4)))
        table = tk.Frame(page, bg=_FIELD, padx=p(8), pady=p(3))
        table.pack(fill="x", pady=(p(4), 0))
        table.columnconfigure(2, weight=1)

        def cell(row, column, text, color=_TEXT):
            label = tk.Label(table, text=text, fg=color, font=self.small, bg=_FIELD,
                             anchor="e" if column == 3 else "w", width=1 if column == 2 else 0)
            label.grid(row=row, column=column, sticky="ew", padx=p(6), pady=p(4))
            return label

        for i, title in enumerate(("场景", "插入插件", "Studio One 通道", "通道状态")):
            cell(0, i, title, _DIM)
        self.bridge_rows = []
        for row, (name, role) in enumerate(_ROLES, 1):
            cell(row, 0, name)
            cell(row, 1, "LiveRemote " + role)
            self.bridge_rows.append((cell(row, 2, "—", _DIM), cell(row, 3, "—", _DIM)))
        self.bridge_hint = tk.Label(page, bg=_CARD, font=self.small, anchor="w",
                                    justify="left", wraplength=p(428))
        self.bridge_hint.pack(fill="x", pady=(p(5), 0))

    def _choose_mode(self, mode):
        if self.saving or mode == self.studio_mode:
            return
        self.studio_mode = mode
        self._show_mode()
        self._changed()

    def _show_mode(self):
        for key, button in self.mode_buttons.items():
            selected = key == self.studio_mode
            bg = ui.ACTIVE if selected else ui.BUTTON
            button.configure(bg=bg, highlightbackground=bg, fg=_BLUE if selected else _DIM)
        vst = self.studio_mode == "vst3"
        show, hide = (self.bridge_page, self.midi_page) if vst else (self.midi_page, self.bridge_page)
        hide.grid_remove()
        show.grid(row=1, column=0, columnspan=3, sticky="ew")
        self.reset_button.configure(state="normal" if self.saved.studio_mode == "midi" else "disabled")
        self._sync_bridge()

    def _stop_bridge(self):
        if self._bridge_timer is not None:
            self.after_cancel(self._bridge_timer)
            self._bridge_timer = None

    def _sync_bridge(self):
        """只在当前页显示已启用的 VST3 时轮询，只读服务快照，不向宿主发指令。"""
        self._stop_bridge()
        if self.studio_mode != "vst3":
            self.bridge_label.configure(text="")
            self._bridge_view = None
        elif self.tab_index == 1:
            if self.saved.studio_mode != "vst3":
                self._render_bridge("尚未启用", "单击「保存设置」启用 VST3 控制。", _DIM)
            else:
                self._poll_bridge()

    def _poll_bridge(self):
        self._bridge_timer = None
        try:
            snapshot = self.bridge_status() if self.bridge_status else None
        except OSError:
            snapshot = None
        if snapshot is None or not snapshot.connected:
            reason = snapshot.error if snapshot else ""
            self._render_bridge("未连接", reason or "未收到插件状态。请检查 Studio One 是否已加载四个插件。", _WARN)
        elif snapshot.pending:
            self._render_bridge("等待确认", snapshot.error or "等待 Studio One 确认，表格显示最近一次实际回读。",
                                _WARN, snapshot.names, snapshot.muted)
        else:
            scene = snapshot.scene
            current = "闭麦" if scene == 5 else (_ROLES[scene - 1][0] if scene in (1, 2, 3, 4) else "")
            title = f"{current} · 已连接" if current else "已连接"
            self._render_bridge(title, snapshot.error or "显示 Studio One 的实际静音状态。闭麦会静音这四个通道。",
                                _WARN if snapshot.error else _GREEN, snapshot.names, snapshot.muted)
        if self.bridge_status:
            self._bridge_timer = self.after(450, self._poll_bridge)

    def _render_bridge(self, title, hint, color, names=(), muted=()):
        view = (title, hint, color, names, muted)
        if view == self._bridge_view:
            return
        self._bridge_view = view
        self.bridge_label.configure(text=title, fg=color)
        self.bridge_hint.configure(text=hint, fg=color if color == _WARN else _DIM)
        for i, (track, status) in enumerate(self.bridge_rows):
            track.configure(text=names[i] if i < len(names) and names[i] else "—")
            if i >= len(muted):
                status.configure(text="—", fg=_DIM)
            elif muted[i]:
                status.configure(text="静音", fg=_DIM)
            else:
                status.configure(text="未静音", fg=_GREEN)

    def _paths(self, page):
        self.path_values = {}
        self.automatic_paths = set()
        for idx, title in enumerate(("永久曲库", "全民 K 歌缓存 · Res", "手机导入工具 · adb.exe")):
            self._label(page, title, idx * 2)
            key = _PATHS[idx]
            var = self.path_values[key] = _path_variable(self, self.automatic_paths, key)
            entry = tk.Entry(page, textvariable=var, font=self.small, bg=_FIELD, fg=_TEXT,
                             insertbackground=_TEXT, bd=0, highlightbackground=_LINE,
                             highlightcolor=_BLUE, highlightthickness=1)
            entry.grid(row=idx * 2 + 1, columnspan=2, sticky="ew", ipady=self.px(6))
            ui.button(page, "浏览", partial(self._browse, idx), icon="folder").grid(
                row=idx * 2 + 1, column=2, padx=(self.px(8), 0))
        self._label(page, "路径修改重启后生效。选择曲库只会切换目录，不会搬移歌曲。", 6, hint=True)

    def _browse(self, idx):
        var = self.path_values[_PATHS[idx]]
        if idx == 2:
            path = filedialog.askopenfilename(parent=self, filetypes=[("Android 调试桥", "adb.exe")])
        else:
            path = filedialog.askdirectory(parent=self, mustexist=True)
        if path:
            var.set(os.path.normpath(path))
            self._changed()

    def _set_devices(self, data):
        for key, box in self.boxes.items():
            value = getattr(data, key)
            opts = device_options(key, self.devices.get(key, ()), self.default, value)
            self.values[key] = [v for v, _ in opts]
            box.configure(values=[label for _, label in opts])
            box.current(self.values[key].index(value))

    def _populate(self, data):
        self._set_devices(data)
        self.level.set(data.preview_volume)
        self.volume.configure(text=f"{data.preview_volume}%")
        self.channel.set(data.midi_channel)
        for box, number in zip(self.tracks, data.tracks):
            box.set(number)
        self.studio_mode = data.studio_mode
        self._show_mode()
        for key, default in zip(_PATHS, config.DEFAULT_PATHS):
            path = getattr(data, key)
            self.path_values[key].set(path or default)
            if not path:
                self.automatic_paths.add(key)

    def _read(self):
        values = {key: self.values[key][box.current()] for key, box in self.boxes.items()}
        for key, field in self.path_values.items():
            values[key] = "" if key in self.automatic_paths else field.get().strip()
        return audio_settings.Settings(**values, preview_volume=self.level.get(), studio_mode=self.studio_mode,
                                       midi_channel=int(self.channel.get()),
                                       tracks=tuple(int(box.get()) for box in self.tracks))

    def _message(self, text, color=_DIM):
        self.status.configure(text=text, fg=color)

    def _changed(self, _event=None):
        self.volume.configure(text=f"{self.level.get()}%")
        if self.saving or self.pending is not None:
            return
        data = self._read()
        if self.tab_index == 1 and data.studio_mode == "vst3":
            return self._message("VST3 模式无需 MIDI 回传或静音记录归位。切换模式会保留 MIDI 配置。")
        if self.tab_index == 1 and self.saved.studio_mode != data.studio_mode:
            return self._message("保存后切换至 MIDI 控制。请先检查发送端口、通道和轨道。")
        if self.tab_index == 1 and data.midi_out and self.midi_needs_reset():
            return self._message("场景切换已暂停。请在非直播状态下解除四条人声轨静音，再点「静音记录归位」。", _WARN)
        if self.tab_index == 1 and data.midi_in == self.saved.midi_in and data.midi_in:
            if self.connected() and not self.feedback_connected():
                return self._message("MIDI 回传未连接，暂用本地静音记录。接好设备后刷新并保存即可重试。", _WARN)
        if self.tab_index < 2:
            for key in _FIELDS[self.tab_index]:
                if key in self.boxes and self.boxes[key].get().startswith(("[离线]", "[重名]")):
                    return self._message("所选设备已离线或重名。请检查连接后刷新，或选择其他设备。", _WARN)
        if self.tab_index == 0:
            names = [name.casefold() for name in self.devices.get("player", ())]
            auto = data.player is None and LEGACY_OUTPUT.casefold() in names
            if not names:
                return self._message("未检测到播放设备，请检查声卡驱动后刷新。", _WARN)
            if is_monitor_output(self.default):
                targets = ("伴奏" if not data.player and not auto else "") + ("试听" if not data.preview else "")
                if targets:
                    return self._message(f"系统默认是 R2 麦克风监听通道。请为{targets}另选输出，以免回授。", _WARN)
            if len(set(names)) < len(names):
                return self._message("已隐藏同名播放设备，请先在 Windows 中将设备重命名。", _WARN)
            return self._message(f"已检测到 {len(self.devices.get('player', ()))} 个播放设备 · Windows WASAPI")
        if self.tab_index == 1:
            if any(getattr(data, key) != getattr(self.saved, key) for key in _MIDI):
                return self._message("MIDI 设置尚未保存。保存后将按新设置重新连接。")
            if not data.midi_out:
                return self._message("MIDI 场景控制已关闭")
            if not self.connected():
                return self._message("MIDI 未连接。接好设备后刷新并保存即可重连。", _WARN)
            return self._message("MIDI 发送与回传端口已连接" if data.midi_in else "MIDI 发送端口已连接", _GREEN)
        if self.saved.paths != config.STARTUP_PATHS:
            return self._message("有待生效的路径修改，请重启电脑端服务。", _WARN)
        self._message("已有曲库请选包含 library.json 的文件夹。")

    def select_tab(self, index):
        self.tab_index = index
        for i, btn in enumerate(self.tabs):
            bg = ui.ACTIVE if i == index else ui.CARD
            btn.configure(bg=bg, highlightbackground=bg, fg=_BLUE if i == index else _DIM)
            if i != index:
                self.pages[i].grid_remove()
        self.pages[index].grid()
        self._sync_bridge()
        self._changed()

    def _cancel_timer(self, event):
        if event.widget is self:
            self._stop_bridge()
            if self._timer is not None:
                self.after_cancel(self._timer)
                self._timer = None

    def _wait(self, future, done):
        self.pending = future
        self.refresh_button.configure(state="disabled")
        self.save_button.configure(state="disabled")

        def poll():
            if not self.pending.done():
                self._timer = self.after(40, poll)
                return
            self._timer = None
            future, self.pending = self.pending, None
            self.saving = False
            self.refresh_button.configure(state="normal")
            self.save_button.configure(state="normal")
            try:
                result = future.result()
            except Exception as exc:
                self._message(f"操作失败，请重试。{exc}", _WARN)
                return
            done(result)

        self._timer = self.after(30, poll)

    def refresh(self):
        global _scan
        if self.pending is not None:
            return
        self._message("正在查找播放设备和 MIDI 端口…")

        def show(result):
            self.devices, self.default, self.errors = result
            self._set_devices(self._read())
            self._changed()
            if self.errors and not (self.tab_index == 1 and self.studio_mode == "vst3"):
                self._message(" ".join(self.errors), _WARN)
            elif audio_settings.load_error:
                self._message(audio_settings.load_error, _WARN)

        if _scan is None or _scan.done():
            _scan = self.background(discover_devices)
        self._wait(_scan, show)

    def _reset(self):
        if self.saving or self.saved.studio_mode != "midi" or self.studio_mode != "midi":
            return
        draft = self._read()
        if any(getattr(draft, k) != getattr(self.saved, k) for k in _MIDI):
            return self._message("请先保存 MIDI 映射，再确认静音记录归位。", _WARN)
        if messagebox.askyesno("静音记录归位", "请确认 Studio One 当前四条人声轨的 M 均已关闭。\n"
                               "将已保存映射的记录重置为全部未静音？", parent=self, default="no"):
            self.reset_midi()
            self._message("静音记录已归位，未向设备发送指令。", _GREEN)

    def restore(self):
        if self.saving:
            return
        default = audio_settings.Settings()
        if messagebox.askyesno("恢复本页默认", f"恢复「{_TABS[self.tab_index]}」的默认值？\n保存设置后生效。",
                               parent=self, default="no"):
            self._populate(replace(self._read(), **{k: getattr(default, k) for k in _FIELDS[self.tab_index]}))
            self._changed()

    def save(self):
        if self.pending is not None:
            return
        data = self._read()
        if data.studio_mode == "vst3":
            # 保存插件模式时不把已隐藏、可能只编辑了一半的 MIDI 映射写入配置。
            data = replace(data, **{k: getattr(self.saved, k) for k in _MIDI})
        try:
            data.validate()
        except ValueError as exc:
            self._message(str(exc), _WARN)
            return
        if any(is_monitor_output(v) and v != old for v, old in
               ((data.player, self.saved.player), (data.preview, self.saved.preview))):
            if not messagebox.askyesno("确认监听通道", "R2 的 PLAYBACK 3/4 可能用于麦克风监听。\n"
                                       "请先检查声卡路由，避免产生回授。仍要使用它吗？",
                                       parent=self, default="no", icon="warning"):
                return
        self.saving = True
        self._message("正在保存并应用设置…")

        def done(warnings):
            self.saved = data
            if data.studio_mode == "vst3":
                self._set_devices(replace(self._read(), midi_out=data.midi_out, midi_in=data.midi_in))
                self.channel.set(data.midi_channel)
                for box, number in zip(self.tracks, data.tracks):
                    box.set(number)
            self._show_mode()
            if warnings:
                self._message("已保存。" + " ".join(warnings), _WARN)
            else:
                self._message("设置已保存。" + ("还有未保存的修改。" if self._read() != data else ""), _GREEN)

        self._wait(self.background(partial(self.apply, data)), done)

    def close(self):
        if self.saving:
            return
        if self._read() != self.saved and not messagebox.askyesno(
                "关闭设置", "放弃尚未保存的修改？", parent=self, default="no"):
            return
        self.destroy()
