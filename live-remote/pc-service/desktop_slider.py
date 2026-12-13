"""桌面端共用的步进滑杆，区分用户预览、提交和程序回填。"""
import tkinter as tk

from PIL import Image, ImageDraw, ImageTk

import desktop_theme as ui


def _thumb(widget, diameter, active):
    # 每个解释器、每种 DPI 只画一次。拖动只移动已有图元。
    root = widget._root()
    cache = vars(root).setdefault("_slider_thumbs", {})
    key = (diameter, active)
    if key not in cache:
        d = diameter * 4
        image = Image.new("RGBA", (d, d))
        draw = ImageDraw.Draw(image)
        if active:
            draw.ellipse((0, 0, d - 1, d - 1), fill=ui.ACTIVE)
        for radius, color in ((.33, ui.ACCENT), (.16, ui.INK if active else ui.CARD)):
            inset = round((.5 - radius) * d)
            draw.ellipse((inset, inset, d - inset - 1, d - inset - 1), fill=color)
        pixels = image.resize((diameter, diameter), Image.Resampling.LANCZOS)
        cache[key] = ImageTk.PhotoImage(pixels, master=root)
    return cache[key]


class Slider(tk.Canvas):
    """variable 直接 set 只更新显示，拖动或按键改变档位触发 command，松手触发 on_commit。"""

    def __init__(self, master, *, from_, to, variable, resolution=1, command=None,
                 on_commit=None, bg=ui.CARD):
        self._lo, self._hi, self._step = from_, to, resolution
        self._variable, self._command, self._commit = variable, command, on_commit
        self._dirty = self._focused = self._hovered = False
        self._geometry = None
        self._margin = ui.px(master, 11)
        super().__init__(master, width=ui.px(master, 100), height=ui.px(master, 24),
                         bg=bg, cursor="hand2", takefocus=True, highlightthickness=0, bd=0)
        track = dict(capstyle="round", width=ui.px(master, 4))
        self._track = self.create_line(0, 0, 1, 0, fill=ui.HOVER, **track)
        self._fill = self.create_line(0, 0, 1, 0, fill=ui.ACCENT, **track)
        self._knob = self.create_image(0, 0, image=_thumb(self, 2 * self._margin, False))
        trace = variable.trace_add("write", self._draw)
        self.bind("<Destroy>", lambda _: variable.trace_remove("write", trace))
        self.bind("<Configure>", self._draw)
        self.bind("<ButtonPress-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._finish)
        self.bind("<KeyPress>", self._key)
        self.bind("<KeyRelease>", self._finish)
        for name in ("FocusIn", "FocusOut", "Enter", "Leave"):
            self.bind("<" + name + ">", self._highlight)

    def get(self):
        return self._variable.get()

    def _draw(self, *_):
        start = self._margin
        width = max(1, self.winfo_width() - 2 * start)
        ratio = min(1, max(0, (self.get() - self._lo) / (self._hi - self._lo)))
        x, y = start + round(width * ratio), self.winfo_height() // 2
        if self._geometry == (width, x, y):
            return  # 播放进度仍落在同一像素时不重绘
        self._geometry = (width, x, y)
        self.coords(self._track, start, y, start + width, y)
        self.coords(self._fill, start, y, x, y)
        self.coords(self._knob, x, y)

    def _highlight(self, event):
        if event.type in (tk.EventType.Enter, tk.EventType.Leave):
            self._hovered = event.type == tk.EventType.Enter
        else:
            self._focused = event.type == tk.EventType.FocusIn
            if not self._focused:
                self._finish()
        self.itemconfigure(self._knob, image=_thumb(self, 2 * self._margin, self._focused or self._hovered))

    def _change(self, value):
        steps = round((value - self._lo) / self._step)
        value = min(self._hi, max(self._lo, round(self._lo + steps * self._step, 6)))
        if value != self.get():
            self._variable.set(value)
            self._dirty = True
            if self._command:
                self._command(value)

    def _drag(self, event):
        if event.type == tk.EventType.ButtonPress:
            self.focus_set()
        ratio = (event.x - self._margin) / max(1, self.winfo_width() - 2 * self._margin)
        self._change(self._lo + ratio * (self._hi - self._lo))
        return "break"

    def _key(self, event):
        if event.keysym in ("Home", "End"):
            self._change(self._lo if event.keysym == "Home" else self._hi)
        elif event.keysym in ("Left", "Right", "Up", "Down"):
            self._change(self.get() + self._step * (1 if event.keysym in ("Up", "Right") else -1))
        else:
            return
        return "break"

    def _finish(self, _event=None):
        if self._dirty:
            self._dirty = False
            if self._commit:
                self._commit(self.get())
