# -*- coding: utf-8 -*-
"""扫描窗口「试听」用的轻量预览播放器(pc-service 以子进程拉起)。

- 走托盘设置中指定的试听设备(默认跟随系统)播伴奏,音量压低;
- 一个**纯文本歌词窗**:当前行高亮 + 上一行/下一行淡显,随播放推进;
- `←` `→` 步退/步进 5 秒,`Esc` 退出。

只为快速预览"是不是这首歌 / 伴奏对不对",不涉及绿幕/音准/变调(那是 player.py 的活)。

用法: python preview_play.py <song_dir> <mid> [--volume 0.4] [--output-name 完整设备名]
"""
import os
import sys
import argparse
import threading
from bisect import bisect_right

import tkinter as tk
from tkinter import messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from assets import Song, SAMPLE_RATE   # noqa: E402
import app_icon
from audio_output import open_output   # noqa: E402

STEP_MS = 5000   # ←/→ 步进步退


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("song_dir")
    ap.add_argument("mid")
    ap.add_argument("--volume", type=float, default=0.4)
    output = ap.add_mutually_exclusive_group()
    output.add_argument("--output-name", default="")
    output.add_argument("--auto-output", dest="output_name", action="store_const", const=None)
    a = ap.parse_args()

    song = Song(a.song_dir, a.mid)
    audio = song.accompany()                 # float32 (N,2)(伴奏)
    total = audio.shape[0]
    if not total:
        raise ValueError("伴奏文件为空")
    vol = max(0.0, min(1.0, a.volume))
    lines = song.lines
    starts = [line.start for line in lines]
    st = {"pos": 0}
    lock = threading.Lock()

    def _cb(outdata, frames, t, status):     # sounddevice 音频回调:从 pos 取块、推进
        with lock:
            pos = st["pos"]
            st["pos"] = min(pos + frames, total)
        end = min(pos + frames, total)
        n = end - pos
        if n > 0:
            outdata[:n] = audio[pos:end] * vol
        if n < frames:
            outdata[n:] = 0

    def cur_ms():
        with lock:
            return int(st["pos"] / SAMPLE_RATE * 1000)

    def seek(dms):
        with lock:
            st["pos"] = max(0, min(total, st["pos"] + int(dms / 1000 * SAMPLE_RATE)))

    # ---- 纯文本歌词窗 ----
    root = app_icon.create_tk_root()
    root.withdraw()
    root.configure(bg="#111111")
    root.geometry("580x300")
    root.attributes("-topmost", True)
    tk.Label(root, text="%s — %s" % (song.title or a.mid, song.artist or ""),
             fg="#8a8a8a", bg="#111111", font=("Microsoft YaHei", 11)).pack(pady=(16, 6))
    lbl_prev = tk.Label(root, text="", fg="#5a5a5a", bg="#111111", font=("Microsoft YaHei", 13))
    lbl_prev.pack()
    lbl_cur = tk.Label(root, text="♪", fg="#ffffff", bg="#111111",
                       font=("Microsoft YaHei", 20, "bold"), wraplength=540)
    lbl_cur.pack(pady=10)
    lbl_next = tk.Label(root, text="", fg="#5a5a5a", bg="#111111", font=("Microsoft YaHei", 13))
    lbl_next.pack()
    tk.Label(root, text="←  →  步退/进 5 秒        Esc  退出",
             fg="#4a4a4a", bg="#111111", font=("Microsoft YaHei", 9)).pack(side="bottom", pady=6)
    lbl_time = tk.Label(root, text="", fg="#4a4a4a", bg="#111111", font=("Consolas", 10))
    lbl_time.pack(side="bottom")
    last_line = last_second = None

    def tick():
        nonlocal last_line, last_second
        try:
            active = stream.active
        except Exception:
            active = False
        if not active:
            messagebox.showerror("试听已停止", "设备已断开，请检查托盘设置后重新试听", parent=root)
            root.destroy()
            return
        ms = cur_ms()
        i = bisect_right(starts, ms) - 1
        if i != last_line:
            lbl_prev.config(text=lines[i - 1].text if i >= 1 else "")
            lbl_cur.config(text=lines[i].text if i >= 0 else "♪ 前奏 ♪")
            lbl_next.config(text=lines[i + 1].text if i + 1 < len(lines) else "")
            last_line = i
        if ms // 1000 != last_second:
            last_second = ms // 1000
            tot_s = total // SAMPLE_RATE
            lbl_time.config(text="%d:%02d / %d:%02d" %
                            (ms // 60000, last_second % 60, tot_s // 60, tot_s % 60))
        root.after(80, tick)

    root.bind("<Left>", lambda e: seek(-STEP_MS))
    root.bind("<Right>", lambda e: seek(STEP_MS))
    root.bind("<Escape>", lambda _: root.destroy())
    try:
        stream, device = open_output(_cb, a.output_name, samplerate=SAMPLE_RATE)
    except Exception:
        root.destroy()
        raise
    try:
        root.title(f"试听预览 · {song.title or a.mid} · {device}")
        root.deiconify()
        root.after(100, root.focus_force)
        tick()
        root.mainloop()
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
