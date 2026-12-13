# -*- coding: utf-8 -*-
"""扫描导入时的独立试听窗。进度条定位，左右键步进 5 秒，空格暂停或继续，Esc 退出。"""
import argparse
from bisect import bisect_right
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont, messagebox

import numpy as np

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent / "live-remote" / "pc-service")]
import app_icon
from assets import Song, SAMPLE_RATE
from audio_output import open_output
from desktop_dpi import enable_desktop_dpi_awareness, set_editor_geometry
from desktop_slider import Slider
import desktop_theme as ui


STEP_MS = 5000


class PreviewAudio:
    """音频回调和 Tk 只共享播放位置与开关。暂停、播完均保持流打开，便于继续试听。"""

    def __init__(self, audio, volume):
        self.audio = audio
        self.total = len(audio)
        if not self.total:
            raise ValueError("伴奏文件为空")
        self.duration = (self.total * 1000 + SAMPLE_RATE - 1) // SAMPLE_RATE
        self.volume = max(0.0, min(1.0, volume))
        self._lock = threading.Lock()
        self._pos = 0
        self._playing = True

    def callback(self, outdata, frames, t, status):
        with self._lock:
            pos = self._pos
            n = min(frames, self.total - pos) if self._playing else 0
            self._pos += n
            if self._pos == self.total:
                self._playing = False
        if n:
            np.multiply(self.audio[pos:pos + n], self.volume, out=outdata[:n])
        if n < frames:
            outdata[n:] = 0

    def snapshot(self):
        with self._lock:
            return (self.duration if self._pos == self.total else round(self._pos * 1000 / SAMPLE_RATE),
                    self._playing)

    def toggle(self):
        with self._lock:
            if self._pos == self.total:
                self._pos = 0
            self._playing = not self._playing

    def seek(self, ms, *, relative=False):
        with self._lock:
            frame = round(ms * SAMPLE_RATE / 1000)
            if relative:
                frame += self._pos
            self._pos = min(self.total, max(0, frame))
            if self._pos == self.total:
                self._playing = False


def _timestamp(ms):
    return f"{ms // 60000}:{ms // 1000 % 60:02d}"


def _fit(text, font, width, lines=1):
    """只在曲目、歌词行或窗口宽度变化时测量。"""
    text = " ".join(text.splitlines())
    if font.measure(text) <= width:
        return text
    suffix = "…" if lines == 1 else ""
    lo, hi = 0, len(text)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if font.measure(text[:mid] + suffix) <= width:
            lo = mid
        else:
            hi = mid
    if lines > 1:
        return text[:lo].rstrip() + "\n" + _fit(text[lo:].lstrip(), font, width, lines - 1)
    return text[:lo] + suffix


def _preview(root, song, title, player, stream, device):
    def px(n):
        return ui.px(root, n)

    ui.install(root)
    set_editor_geometry(root, 568, 340, minimum=(468, 292))
    root.title(f"试听预览 · {title} · {device}")
    root.attributes("-topmost", True)
    root.grid_columnconfigure(0, weight=1)
    root.grid_rowconfigure(1, weight=1)
    title_font = tkfont.Font(root=root, font=ui.font(root, 17, True))
    detail_font = tkfont.Font(root=root, font=ui.font(root, 12))
    header = ui.header(root, _fit(title, title_font, px(254)),
                       _fit(song.artist or "伴奏试听", detail_font, px(254)), icon="music")
    header.grid(row=0, column=0, sticky="ew")
    tk.Label(header, text=f"试听音量   {player.volume:.0%}", bg=ui.ACTIVE, fg=ui.ACCENT,
             font=ui.font(root, 12, True), padx=px(10), pady=px(5)).pack(side="right")

    lyrics = tk.Frame(root, bg=ui.CARD)
    lyrics.grid(row=1, column=0, sticky="nsew", padx=px(16))
    lyrics.grid_columnconfigure(0, weight=1)
    lines = song.lines
    starts = [line.start for line in lines]
    adjacent = tkfont.Font(root=root, font=ui.font(root, 14))
    main_font = tkfont.Font(root=root, font=ui.font(root, 21, True))
    labels = []
    for row in range(3):
        current = row == 1
        lyrics.grid_rowconfigure(row, weight=2 if current else 1, uniform="line")
        label = tk.Label(lyrics, bg=ui.CARD, fg=ui.ACCENT if current else ui.MUTED,
                         font=main_font if current else adjacent, padx=0, pady=0)
        label.grid(row=row, column=0, sticky="nsew", padx=px(12))
        labels.append(label)
    lyrics.grid_propagate(False)

    controls = tk.Frame(root)
    controls.grid(row=2, column=0, sticky="ew", padx=px(16), pady=px(10))
    controls.grid_columnconfigure(1, weight=1)
    elapsed = tk.Label(controls, text="0:00", width=6, anchor="w", font=ui.font(root, 12))
    elapsed.grid(row=0, column=0)
    tk.Label(controls, text=_timestamp(player.duration), width=6, anchor="e",
             font=ui.font(root, 12), fg=ui.MUTED).grid(row=0, column=2)
    position = tk.IntVar(master=root)
    preview_ms = None
    previous_line = previous_second = previous_mode = None

    def render():
        nonlocal previous_line, previous_second, previous_mode
        ms, playing = player.snapshot()
        if preview_ms is not None:
            ms = preview_ms
        elif position.get() != ms:
            position.set(ms)
        mode = ("暂停", "pause") if playing else ("重播" if ms == player.duration else "继续", "play")
        if previous_mode != mode:
            play.configure(text=" " + mode[0], image=ui.icon(root, mode[1], 15, ui.INK))
            previous_mode = mode
        if ms // 1000 != previous_second:
            elapsed.configure(text=_timestamp(ms))
            previous_second = ms // 1000
        i = bisect_right(starts, ms) - 1
        width = max(px(100), lyrics.winfo_width() - px(32))
        if previous_line == (i, width):
            return playing
        previous_line = (i, width)
        before = lines[i - 1].text if i > 0 else ""
        current = lines[i].text if i >= 0 else ("前奏" if lines else "暂无歌词")
        after = lines[i + 1].text if i + 1 < len(lines) else ""
        labels[0].configure(text=_fit(before, adjacent, width))
        labels[1].configure(text=_fit(current, main_font, width, lines=2))
        labels[2].configure(text=_fit(after, adjacent, width))
        return playing

    def scrub(ms):
        nonlocal preview_ms
        preview_ms = ms
        render()

    def seek(ms, relative=False):
        nonlocal preview_ms
        preview_ms = None
        player.seek(ms, relative=relative)
        render()
        return "break"

    def toggle(_event=None):
        player.toggle()
        render()
        return "break"

    progress = Slider(controls, from_=0, to=player.duration, variable=position, bg=ui.BG,
                      command=scrub, on_commit=seek)
    progress.grid(row=0, column=1, sticky="ew")
    bar = tk.Frame(controls)
    bar.grid(row=1, column=0, columnspan=3, pady=(px(6), px(5)))
    back = ui.button(bar, "− 5 秒", lambda: seek(-STEP_MS, True))
    back.pack(side="left")
    play = ui.button(bar, "暂停", toggle, kind="primary", icon="pause", padx=px(20))
    play.pack(side="left", padx=px(10))
    forward = ui.button(bar, "+ 5 秒", lambda: seek(STEP_MS, True))
    forward.pack(side="left")
    tk.Label(controls, text="← / →  快退快进       空格  暂停或继续       Esc  关闭",
             fg=ui.MUTED, font=ui.font(root, 12)).grid(row=2, column=0, columnspan=3)

    for widget in (root, back, play, forward, progress):
        widget.bind("<space>", toggle)
        widget.bind("<Left>", lambda e: seek(-STEP_MS, True))
        widget.bind("<Right>", lambda e: seek(STEP_MS, True))
    root.bind("<Escape>", lambda _: root.destroy())

    def tick():
        try:
            active = stream.active
        except Exception:
            active = False
        if not active:
            messagebox.showerror("试听已停止", "设备已断开，请检查托盘设置后重新试听", parent=root)
            root.destroy()
            return
        playing = root.winfo_viewable() and render()
        root.after(80 if playing else 300, tick)

    lyrics.bind("<Configure>", lambda e: render())
    root.deiconify()
    root.after(100, root.focus_force)
    tick()
    root.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("song_dir")
    ap.add_argument("mid")
    ap.add_argument("--volume", type=float, default=0.4)
    output = ap.add_mutually_exclusive_group()
    output.add_argument("--output-name", default="")
    output.add_argument("--auto-output", dest="output_name", action="store_const", const=None)
    a = ap.parse_args()
    enable_desktop_dpi_awareness()
    song = Song(a.song_dir, a.mid)
    player = PreviewAudio(song.accompany(), a.volume)
    root = app_icon.create_tk_root()
    root.withdraw()
    try:
        stream, device = open_output(player.callback, a.output_name, samplerate=SAMPLE_RATE)
    except Exception:
        root.destroy()
        raise
    try:
        _preview(root, song, song.title or a.mid, player, stream, device)
    finally:
        stream.close()


if __name__ == "__main__":
    app_icon.set_taskbar_identity()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        main()
    except Exception as exc:
        error_root = app_icon.create_tk_root()
        error_root.withdraw()
        try:
            messagebox.showerror("无法试听", str(exc), parent=error_root)
        finally:
            error_root.destroy()
        sys.exit(1)
