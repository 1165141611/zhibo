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
from desktop_dpi import desktop_dpi_scale, set_editor_geometry

# 与服务及播放器共享输出策略，不在此进程加载 PortAudio。
if config.KARAOKE_DIR not in sys.path:
    sys.path.append(config.KARAOKE_DIR)
from audio_output import LEGACY_OUTPUT, is_monitor_output


_BG, _CARD, _FIELD = "#10141C", "#191F2B", "#243042"
_TEXT, _DIM, _LINE = "#F1F5FB", "#ADBCD0", "#35455B"
_BLUE, _GREEN, _WARN = "#67D8F7", "#79DCAF", "#FFD194"
_TABS = ("声音输出", "Studio One", "本机路径")
_PATHS = ("library_dir", "res_dir", "adb_path")
_MIDI = ("midi_out", "midi_in", "midi_channel", "tracks")
_FIELDS = (("player", "preview", "preview_volume", "qq"), _MIDI, _PATHS)
_scan = None  # 仅在 Tk 线程读写，快速关窗再打开时复用进行中的扫描


def discover_devices():
    # PortAudio 在进程内缓存枚举结果。独立进程能看到热插拔，不打断播放器已有音频流。
    names, default, errors = [], "", []
    try:
        result = subprocess.run(
            [sys.executable, os.path.join(config.KARAOKE_DIR, "audio_output.py")],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=8,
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
    def __init__(self, master, *, background, apply, reset_midi, connected, feedback_connected=lambda: False):
        super().__init__(master, bg=_BG)
        self.withdraw()
        self.title("设置 · 直播遥控")
        self.background, self.apply = background, apply
        self.reset_midi, self.connected = reset_midi, connected
        self.feedback_connected = feedback_connected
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
        self.font = ("Microsoft YaHei UI", -p(13))
        self.small = ("Microsoft YaHei UI", -p(12))
        self._combo_style()
        set_editor_geometry(self, 536, 448, minimum=(490, 432))

        top = tk.Frame(self, bg=_BG)
        top.pack(fill="x", padx=p(18), pady=(p(16), p(12)))
        self.tabs = []
        for i, title in enumerate(_TABS):
            btn = self._button(top, title, partial(self.select_tab, i))
            btn.pack(side="left", padx=(0, p(4)))
            self.tabs.append(btn)
        self.refresh_button = self._button(top, "刷新设备", self.refresh)
        self.refresh_button.pack(side="right")

        bottom = tk.Frame(self, bg=_BG)
        bottom.pack(side="bottom", fill="x", padx=p(18), pady=(0, p(15)))
        self.defaults = self._button(bottom, "恢复本页默认", self.restore)
        self.defaults.pack(side="left")
        self.save_button = self._button(bottom, "保存设置", self.save, primary=True)
        self.save_button.pack(side="right")
        self._button(bottom, "关闭", self.close).pack(side="right", padx=p(8))
        self.status = tk.Label(self, bg=_BG, fg=_DIM, anchor="w", font=self.small, height=2,
                               wraplength=p(450), justify="left")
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

    def _combo_style(self):
        style = ttk.Style(self)
        if "Live.field" not in style.element_names():
            for part in ("field", "downarrow"):
                style.element_create("Live." + part, "from", "clam", "Combobox." + part)
        style.layout("Live.TCombobox", [
            ("Live.field", {"sticky": "nswe", "children": [
                ("Live.downarrow", {"side": "right", "sticky": "ns"}),
                ("Combobox.padding", {"sticky": "nswe", "children": [
                    ("Combobox.textarea", {"sticky": "nswe"})]})]})])
        style.configure("Live.TCombobox", padding=self.px(5), arrowsize=self.px(15),
                        background=_FIELD, fieldbackground=_FIELD, arrowcolor=_BLUE,
                        bordercolor=_LINE, lightcolor=_FIELD, darkcolor=_FIELD)
        style.map("Live.TCombobox", fieldbackground=[("readonly", _FIELD)],
                  foreground=[("readonly", _TEXT)], selectforeground=[("readonly", _TEXT)],
                  selectbackground=[("readonly", _FIELD)], bordercolor=[("focus", _BLUE)])
        for opt, value in (("background", _FIELD), ("foreground", _TEXT),
                           ("selectBackground", _BLUE), ("selectForeground", _BG),
                           ("font", self.font)):
            self.option_add(f"{self}*TCombobox*Listbox.{opt}", value)

    def _button(self, parent, title, command, primary=False):
        button = tk.Button(parent, text=title, font=self.font, command=command, cursor="hand2",
                           fg=_BG if primary else _TEXT, bg=_BLUE if primary else _FIELD,
                           activebackground="#86E3FB" if primary else _LINE,
                           activeforeground=_BG if primary else _TEXT, relief="flat", bd=0,
                           padx=self.px(13), pady=self.px(6), takefocus=True)
        button.bind("<Return>", lambda _: button.invoke())
        return button

    def _label(self, page, text, row, *, hint=False):
        label = tk.Label(page, bg=_CARD, text=text, font=self.small if hint else self.font,
                         fg=_DIM if hint else _TEXT, anchor="w", justify="left")
        label.grid(row=row, column=0, columnspan=3 if hint else 1, sticky="w",
                   padx=(0, self.px(12)), pady=self.px(4))
        return label

    def _combo(self, parent, values=(), width=1):
        box = ttk.Combobox(parent, state="readonly", values=values, font=self.font,
                           style="Live.TCombobox", width=width, height=10)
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
        slider = tk.Scale(page, orient="horizontal", from_=0, to=100, variable=self.level,
                          bg=_BLUE, troughcolor=_LINE, activebackground="#A4E8FA", highlightthickness=0,
                          bd=0, width=p(10), sliderlength=p(17), sliderrelief="flat", showvalue=False,
                          command=self._changed)
        slider.grid(row=2, column=1, sticky="ew", pady=p(6))
        self.volume = tk.Label(page, bg=_CARD, fg=_BLUE, font=self.font, width=5)
        self.volume.grid(row=2, column=2, sticky="e")
        tk.Frame(page, bg=_LINE, height=1).grid(row=3, columnspan=3, sticky="ew", pady=p(12))
        self._device(page, "qq", "QQ 音乐音量", 4)
        self._label(page, "仅调节所选设备上的 QQ 音乐。实际输出请在 QQ 音乐里切换。", 5, hint=True)
        self._label(page, "伴奏下次载歌生效，试听下次打开生效。", 6, hint=True)

    def _studio(self, page):
        p = self.px
        self._device(page, "midi_out", "MIDI 发送", 0)
        self._device(page, "midi_in", "MIDI 回传", 1)
        self._label(page, "MIDI 通道", 2)
        self.channel = self._combo(page, tuple(range(1, 17)), width=5)
        self.channel.grid(row=2, column=1, sticky="w", pady=p(5))
        self.reset_button = self._button(page, "静音记录归位", self._reset)
        self.reset_button.grid(row=2, column=2, sticky="e")
        tracks = tk.Frame(page, bg=_CARD)
        tracks.grid(row=3, columnspan=3, sticky="ew", pady=p(7))
        self.tracks = []
        for index, name in enumerate(("聊天", "湿唱", "干唱", "喇叭")):
            tracks.columnconfigure(index * 2 + 1, weight=1)
            tk.Label(tracks, text=name, bg=_CARD, fg=_TEXT, font=self.font).grid(
                row=0, column=index * 2, padx=(0, p(4)))
            box = self._combo(tracks, tuple(range(1, 9)), width=2)
            box.grid(row=0, column=index * 2 + 1, sticky="ew", padx=(0, p(9) if index < 3 else 0))
            self.tracks.append(box)
        self._label(page, "轨道对应 Mackie 当前的 1–8 轨，闭麦会静音所选的四轨。", 4, hint=True)
        self._label(page, "首次使用或更换映射前，请先在 Studio One 关闭这四轨的 M。", 5, hint=True)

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
            self._button(page, "浏览", partial(self._browse, idx)).grid(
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
        for key, default in zip(_PATHS, config.DEFAULT_PATHS):
            path = getattr(data, key)
            self.path_values[key].set(path or default)
            if not path:
                self.automatic_paths.add(key)

    def _read(self):
        values = {key: self.values[key][box.current()] for key, box in self.boxes.items()}
        for key, field in self.path_values.items():
            values[key] = "" if key in self.automatic_paths else field.get().strip()
        return audio_settings.Settings(**values, preview_volume=self.level.get(),
                                       midi_channel=int(self.channel.get()),
                                       tracks=tuple(int(box.get()) for box in self.tracks))

    def _message(self, text, color=_DIM):
        self.status.configure(text=text, fg=color)

    def _changed(self, _event=None):
        self.volume.configure(text=f"{self.level.get()}%")
        if self.saving or self.pending is not None:
            return
        data = self._read()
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
        self._message("请选曲库根目录。现有曲库的根目录中包含 library.json。")

    def select_tab(self, index):
        self.tab_index = index
        for i, btn in enumerate(self.tabs):
            btn.configure(bg="#163441" if i == index else _BG, fg=_BLUE if i == index else _DIM)
            if i != index:
                self.pages[i].grid_remove()
        self.pages[index].grid()
        self._changed()

    def _cancel_timer(self, event):
        if event.widget is self and self._timer is not None:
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
            if self.errors:
                self._message(" ".join(self.errors), _WARN)
            elif audio_settings.load_error:
                self._message(audio_settings.load_error, _WARN)

        if _scan is None or _scan.done():
            _scan = self.background(discover_devices)
        self._wait(_scan, show)

    def _reset(self):
        if self.saving:
            return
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
