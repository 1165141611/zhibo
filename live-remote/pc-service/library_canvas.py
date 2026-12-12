"""曲库滚动列表。一个 Canvas 复用可见行的图元，无逐行原生子窗口。"""

import time
import tkinter as tk
from dataclasses import dataclass
from tkinter import font

from desktop_dpi import desktop_dpi_scale


_ACTIONS = ("setlist", "key_down", "key_up", "edit", "play", "delete")
_LABELS = {"key_down": "−", "key_up": "+", "edit": "编辑", "play": "播放", "delete": "删除"}
_OVERSCAN = 2


@dataclass
class _Song:
    mid: str
    title: str
    artist: str
    added: float
    key: int
    needs_name: bool
    checked: bool


@dataclass
class _Slot:
    background: int
    cells: dict
    buttons: dict
    focus: int
    signature: tuple | None = None


class LibraryCanvas(tk.Canvas):
    def __init__(self, master, *, report_scroll, on_setlist, on_key, on_edit, on_play, on_delete):
        super().__init__(master, bg="#ffffff", highlightthickness=0, takefocus=True,
                         yscrollincrement=1, yscrollcommand=self._scroll_changed)
        self._report_scroll = report_scroll
        self._on_setlist = on_setlist
        self._on_key = on_key
        self._commands = {"edit": on_edit, "play": on_play, "delete": on_delete}
        self._scale = desktop_dpi_scale(master)
        self._font = font.nametofont("TkDefaultFont", root=self)
        self._row_height = max(self._px(32), self._font.metrics("linespace") + self._px(12))
        self._rows = []
        self._positions = {}
        self._pool = {}
        self._generation = 0
        self._viewport = (1, 1)
        self._columns, self._buttons = {}, {}
        self._paint_job = None
        self._first = 0.0
        self._wheel_delta = 0
        self._selected = None
        self._focused = False
        self._focus_action = None
        self._pressed = self._hovered = None

        self.bind("<Configure>", self._resize)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._pointer_leave)
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda _event: self._focus_changed(True))
        self.bind("<FocusOut>", lambda _event: self._focus_changed(False))
        self.bind("<Tab>", lambda _event: self._tab(1))
        for sequence in ("<Shift-Tab>", "<ISO_Left_Tab>"):
            self.bind(sequence, lambda _event: self._tab(-1))
        for sequence, amount in (("<Up>", -1), ("<Down>", 1), ("<Prior>", -2), ("<Next>", 2)):
            self.bind(sequence, lambda _event, n=amount: self._move_selection(n))
        self.bind("<Home>", lambda _event: self._select_index(0))
        self.bind("<End>", lambda _event: self._select_index(len(self._rows) - 1))
        self.bind("<space>", lambda _event: self._activate_selection(self._focus_action or "setlist"))
        self.bind("<Return>", lambda _event: self._activate_selection(self._focus_action or "play"))
        for sequence, action in (("<F2>", "edit"), ("<Delete>", "delete"), ("<plus>", "key_up"),
                                 ("<minus>", "key_down"), ("<KP_Add>", "key_up"), ("<KP_Subtract>", "key_down")):
            self.bind(sequence, lambda _event, target=action: self._activate_selection(target))
        self.bind("<Destroy>", self._cancel_paint)

    def _px(self, pixels):
        return round(pixels * self._scale)

    @property
    def selected(self):
        return self._selected

    def set_selected(self, mid):
        if self._selected != mid:
            self._selected = mid
            self._queue_paint()

    def set_songs(self, items, setlist):
        self._rows = [_Song(mid, " ".join((meta.get("title") or "").splitlines()).strip(),
                            " ".join((meta.get("artist") or "").splitlines()).strip(),
                            meta.get("added") or 0, int(meta.get("key") or 0),
                            bool(meta.get("needs_name")), mid in setlist) for mid, meta in items]
        self._generation += 1
        self._positions = {song.mid: i for i, song in enumerate(self._rows)}
        self._pressed = self._hovered = None
        self._focus_action = None
        self._update_scroll_region()
        self.yview_moveto(0)
        self._queue_paint()

    def _resize(self, event):
        size = (event.width, event.height)
        if size == self._viewport:
            return
        self._viewport = size
        self._pressed = None
        right = event.width - self._px(6)
        buttons = {}
        for action in ("delete", "play", "edit", "key_up", "key_down"):
            width = self._px(44 if action in self._commands else 21)
            if action == "key_down":
                right -= self._px(36)
            buttons[action] = (right - width, right)
            right -= width + self._px(4)
        left = self._px(8)
        buttons["setlist"] = (left, left + self._px(19))
        self._buttons = buttons
        title_left = self._px(36)
        available = max(0, right - title_left)
        date = min(self._px(78), available // 4)
        artist = min(self._px(104), available // 3)
        self._columns = {"title": (title_left, available - date - artist),
                         "artist": (right - date - artist, artist), "date": (right - date, date),
                         "key": ((buttons["key_down"][1] + buttons["key_up"][0]) / 2, 0)}
        self._update_scroll_region()
        self._queue_paint()

    def _update_scroll_region(self):
        width, height = self._viewport
        self.configure(scrollregion=(0, 0, width, max(height, len(self._rows) * self._row_height)))

    def _scroll_changed(self, first, last):
        self._report_scroll(first, last)
        first = float(first)
        if first != self._first:
            self._first = first
            self._pressed = self._hovered = None
            self._queue_paint()

    def _wheel(self, event):
        self._wheel_delta += event.delta
        steps = int(self._wheel_delta / 120)
        if steps:
            self._wheel_delta -= steps * 120
            # 保留 Tk 默认每格滚动约一成视口的速度，可按像素连续滚动。
            self.yview_scroll(-steps * max(1, self._viewport[1] // 10), "units")
        return "break"

    def _hit(self, x, y):
        if not (0 <= x < self._viewport[0] and 0 <= y < self._viewport[1]):
            return None
        index, offset = divmod(int(self.canvasy(y)), self._row_height)
        if not 0 <= index < len(self._rows):
            return None
        slot = self._pool.get(index)
        layout = (self._generation, index, self._viewport[0])
        # 模型或列坐标已更新但画面还没重绘时，旧按钮不能接受点击。
        if slot is None or slot.signature is None or slot.signature[:3] != layout:
            return None
        action = "select"
        for name, (left, right) in self._buttons.items():
            pad = self._button_pad(name)
            if left <= x < right and pad <= offset < self._row_height - pad:
                action = name
                break
        return self._rows[index].mid, action

    def _button_pad(self, name):
        return max(2, (self._row_height - self._px(19)) // 2) if name == "setlist" else self._px(5)

    def _motion(self, event):
        target = self._hit(event.x, event.y)
        if target != self._hovered:
            self._hovered = target
            self._queue_paint()

    def _pointer_leave(self, _event):
        if self._hovered is not None:
            self._hovered = None
            self._queue_paint()

    def _press(self, event):
        self.focus_set()
        self._pressed = self._hit(event.x, event.y)

    def _release(self, event):
        hit = self._hit(event.x, event.y)
        pressed, self._pressed = self._pressed, None
        if hit is None or hit != pressed:
            return
        mid, action = hit
        self.set_selected(mid)
        self._focus_action = action if action in _ACTIONS else None
        self._queue_paint()
        self._activate(mid, action)

    def _focus_changed(self, focused):
        self._focused = focused
        if not focused:
            self._focus_action = None
        self._queue_paint()

    def _current_index(self):
        selected = self._positions.get(self._selected)
        if selected is not None:
            return selected
        return min(max(0, int(self.canvasy(0)) // self._row_height), len(self._rows) - 1)

    def _move_selection(self, amount):
        current = self._current_index()
        if abs(amount) == 2:
            rows = max(1, self._viewport[1] // self._row_height - 1)
            amount = rows if amount > 0 else -rows
        return self._select_index(current + amount)

    def _select_index(self, index):
        if self._rows:
            index = max(0, min(index, len(self._rows) - 1))
            self.set_selected(self._rows[index].mid)
            start = index * self._row_height
            top, height = self.canvasy(0), self._viewport[1]
            total = max(height, len(self._rows) * self._row_height)
            if start < top:
                self.yview_moveto(start / total)
            elif start + self._row_height > top + height:
                self.yview_moveto(max(0, start + self._row_height - height) / total)
        return "break"

    def _tab(self, direction):
        if not self._rows:
            return None
        if self._focus_action is None:
            follow = 0 if direction > 0 else len(_ACTIONS) - 1
        else:
            follow = _ACTIONS.index(self._focus_action) + direction
            if not 0 <= follow < len(_ACTIONS):
                self._focus_action = None
                return None
        self._select_index(self._current_index())
        self._focus_action = _ACTIONS[follow]
        self._queue_paint()
        return "break"

    def _activate_selection(self, action):
        if self._rows:
            index = self._current_index()
            top = self.canvasy(0)
            row_top = index * self._row_height
            # 滚轮移动视口不会改变选中歌曲，快捷键只操作视口中的选择。
            if row_top + self._row_height > top and row_top < top + self._viewport[1]:
                self._select_index(index)
                self._activate(self._selected, action)
        return "break"

    def _activate(self, mid, action):
        index = self._positions.get(mid)
        if index is None:
            return
        song = self._rows[index]
        if action == "setlist":
            self._on_setlist(mid, not song.checked)
            song.checked = not song.checked
        elif action in ("key_down", "key_up"):
            updated = self._on_key(mid, -1 if action == "key_down" else 1)
            if updated is not None:
                song.key = updated
        elif action in self._commands:
            self._commands[action](mid)
        self._queue_paint()

    def _queue_paint(self):
        if self._paint_job is None:
            self._paint_job = self.after_idle(self._paint)

    def _cancel_paint(self, _event):
        if self._paint_job is not None:
            self.after_cancel(self._paint_job)
            self._paint_job = None

    def _make_slot(self):
        row = self.create_rectangle(0, 0, 0, 0, width=0)
        cells = {name: self.create_text(0, 0, anchor=("center" if name == "key" else "w"), font=self._font,
                                        tags=(f"library-{name}",)) for name in ("title", "artist", "date", "key")}
        buttons = {name: (self.create_rectangle(0, 0, 0, 0, tags=(f"library-action-{name}",)),
                          self.create_text(0, 0, text=_LABELS.get(name, ""), font=self._font))
                   for name in _ACTIONS}
        focus = self.create_rectangle(0, 0, 0, 0, outline="#2459ab", width=max(1, self._px(1)),
                                      dash=(3, 2), state="hidden")
        return _Slot(row, cells, buttons, focus)

    def _drop_slot(self, slot):
        self.delete(slot.background, *slot.cells.values(),
                    *(item for pair in slot.buttons.values() for item in pair), slot.focus)

    def _fit_text(self, text, width):
        width -= self._px(5)
        if width <= 0:
            return ""
        if self._font.measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            middle = (lo + hi + 1) // 2
            if self._font.measure(text[:middle] + "…") <= width:
                lo = middle
            else:
                hi = middle - 1
        return text[:lo] + "…" if self._font.measure("…") <= width else ""

    def _paint(self):
        self._paint_job = None
        if not self._columns:
            return
        width, height = self._viewport
        top = max(0, int(self.canvasy(0)))
        start = max(0, top // self._row_height - _OVERSCAN)
        end = min(len(self._rows), (top + height + self._row_height - 1) // self._row_height + _OVERSCAN)
        recycled = [self._pool.pop(index) for index in tuple(self._pool) if not start <= index < end]
        for index in range(start, end):
            if index not in self._pool:
                self._pool[index] = recycled.pop() if recycled else self._make_slot()
            self._paint_row(index, self._pool[index], width)
        for slot in recycled:
            self._drop_slot(slot)

    def _paint_row(self, index, slot, width):
        song = self._rows[index]
        selected = song.mid == self._selected
        hovered = self._hovered[1] if self._hovered is not None and self._hovered[0] == song.mid else None
        focused = (self._focus_action or "select") if self._focused and selected else None
        signature = (self._generation, index, width, selected, hovered, focused, song.checked, song.key)
        if slot.signature == signature:
            return
        slot.signature = signature
        y = index * self._row_height
        middle = y + self._row_height / 2
        bg = "#c8e0f8" if selected else "#eaf1fb" if hovered else "#f4f5f7" if index % 2 else "#ffffff"
        self.coords(slot.background, 0, y, width, y + self._row_height)
        self.itemconfigure(slot.background, fill=bg)
        texts = {"title": (song.title or "(待命名)", "#b02c20" if song.needs_name else "#161a22"),
                 "artist": (song.artist, "#394354"),
                 "date": (time.strftime("%m-%d %H:%M", time.localtime(song.added)) if song.added else "", "#596677"),
                 "key": (f"{song.key:+d}" if song.key else "原调", "#161a22")}
        for name, (x, cell_width) in self._columns.items():
            self.coords(slot.cells[name], x, middle)
            text, color = texts[name]
            self.itemconfigure(slot.cells[name], text=text if name == "key" else self._fit_text(text, cell_width),
                               fill=color)

        focus = slot.focus
        self.itemconfigure(focus, state="hidden")
        for action, (left, right) in self._buttons.items():
            rectangle, label = slot.buttons[action]
            pad = self._button_pad(action)
            upper, lower = y + pad, y + self._row_height - pad
            checked = action == "setlist" and song.checked
            fill = "#2863aa" if checked else "#dcecff" if hovered == action else "#f9fafc"
            self.coords(rectangle, left, upper, right, lower)
            self.itemconfigure(rectangle, fill=fill, outline="#8898ad")
            self.coords(label, (left + right) / 2, middle)
            self.itemconfigure(label, text="✓" if checked else _LABELS.get(action, ""),
                               fill="#ffffff" if checked else "#b02c20" if action == "delete" else "#1b293a")
            if action == focused:
                self.coords(focus, left - 1, upper - 1, right + 1, lower + 1)
                self.itemconfigure(focus, state="normal")
        if focused == "select":
            self.coords(focus, 2, y + 2, width - 2, y + self._row_height - 2)
            self.itemconfigure(focus, state="normal")
        self.tag_raise(focus)
