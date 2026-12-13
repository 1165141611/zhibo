"""曲库管理页。一个 Canvas 仅复用可见行的图元，不创建逐行原生子窗口。"""

import time
import tkinter as tk
from dataclasses import dataclass
from functools import lru_cache
from tkinter import font, ttk

import desktop_theme as ui
from desktop_dpi import desktop_dpi_scale


_ACTIONS = ("setlist", "key_down", "key_up", "edit", "play", "delete")
_LABELS = {"key_down": "−", "key_up": "+", "edit": "编辑", "play": "播放", "delete": "删除"}
_HEADINGS = {"setlist": "歌单", "title": "歌名", "artist": "歌手", "date": "入库时间",
             "key": "调式", "actions": "操作"}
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
class _Paint:
    generation: int
    index: int
    width: int
    selected: bool
    hovered: str | None
    focused: str | None
    pressed: str | None
    checked: bool
    key: int


@dataclass
class _Slot:
    background: int
    cells: dict
    buttons: dict
    focus: int
    tag: str
    signature: _Paint | None = None


class LibraryCanvas(tk.Canvas):
    def __init__(self, master, *, report_scroll, on_setlist, on_key, on_edit, on_play, on_delete):
        super().__init__(master, bg=ui.CARD, highlightthickness=0, takefocus=True,
                         yscrollincrement=1, yscrollcommand=self._scroll_changed)
        self._report_scroll = report_scroll
        self._on_setlist = on_setlist
        self._on_key = on_key
        self._commands = {"edit": on_edit, "play": on_play, "delete": on_delete}
        self._scale = desktop_dpi_scale(master)
        self._font = font.Font(root=self, font=ui.font(self))
        self._measure = lru_cache(maxsize=4096)(self._font.measure)
        self._row_height = max(self._px(42), self._font.metrics("linespace") + self._px(12))
        self._headings = {}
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
        self.bind("<space>", lambda _event: self._activate_selection("setlist"))
        self.bind("<Return>", lambda _event: self._activate_selection("play"))
        for sequence, action in (("<F2>", "edit"), ("<Delete>", "delete"), ("<plus>", "key_up"),
                                 ("<minus>", "key_down"), ("<KP_Add>", "key_up"), ("<KP_Subtract>", "key_down")):
            self.bind(sequence, lambda _event, target=action: self._activate_selection(target))
        self.bind("<Destroy>", self._cancel_paint)

    def _px(self, pixels):
        return round(pixels * self._scale)

    def make_heading(self):
        # 表头独立于滚动区域，只需一个原生窗口，拖动尺寸时无需逐列重新布局控件。
        self._heading = tk.Canvas(self.master, height=self._px(33), width=1, bg=ui.FIELD,
                                  highlightthickness=0, bd=0, takefocus=False)
        for name, text in _HEADINGS.items():
            anchor = "w" if name in ("title", "artist", "date") else "center"
            self._headings[name] = self._heading.create_text(0, 0, text=text, font=ui.font(self, 12),
                                                             fill=ui.MUTED, anchor=anchor)
        return self._heading

    @property
    def selected(self):
        return self._selected

    def set_selected(self, mid):
        if self._selected != mid:
            self._selected = mid
            self._queue_paint()

    def set_songs(self, items, setlist, *, preserve=False):
        # 编辑或删除后保留阅览位置，避免长列表跳回第一首。
        offset = self.canvasy(0) if preserve else 0
        self._rows = [_Song(mid, " ".join((meta.get("title") or "").splitlines()).strip(),
                            " ".join((meta.get("artist") or "").splitlines()).strip(),
                            meta.get("added") or 0, int(meta.get("key") or 0),
                            bool(meta.get("needs_name")), mid in setlist) for mid, meta in items]
        self._generation += 1
        self._positions = {song.mid: i for i, song in enumerate(self._rows)}
        if not preserve or self._selected not in self._positions:
            self._selected = None
        self._clear_pointer()
        self._focus_action = None
        self._update_scroll_region()
        self.yview_moveto(offset / max(1, len(self._rows) * self._row_height))
        self._queue_paint()

    def _resize(self, event):
        size = (event.width, event.height)
        if size == self._viewport:
            return
        if event.width != self._viewport[0] or not self._columns:
            self._layout_columns(event.width)
        self._viewport = size
        self._clear_pointer()
        self._update_scroll_region()
        self._queue_paint()

    def _layout_columns(self, width):
        right = width - self._px(8)
        buttons = {}
        for name, size, gap in (("delete", 46, 4), ("play", 50, 4), ("edit", 46, 16),
                                ("key_up", 26, 38), ("key_down", 26, 14)):
            buttons[name] = (right - self._px(size), right)
            right -= self._px(size + gap)
        buttons["setlist"] = (self._px(10), self._px(40))
        self._buttons = buttons
        title_left = self._px(51)
        available = max(0, right - title_left)
        date = self._px(96) if available >= self._px(260) else 0
        artist = min(self._px(180), (available - date) * 2 // 5)
        self._columns = {"title": (title_left, available - date - artist),
                         "artist": (right - date - artist, artist), "date": (right - date, date),
                         "key": ((buttons["key_down"][1] + buttons["key_up"][0]) / 2, 0)}
        heading_x = {"setlist": sum(buttons["setlist"]) / 2, "actions": sum(buttons["play"]) / 2,
                     "title": title_left, "artist": right - date - artist,
                     "date": right - date if date else -width, "key": self._columns["key"][0]}
        for name, label in self._headings.items():
            self._heading.coords(label, heading_x[name], self._px(16))

    def _update_scroll_region(self):
        width, height = self._viewport
        self.configure(scrollregion=(0, 0, width, max(height, len(self._rows) * self._row_height)))

    def _scroll_changed(self, first, last):
        self._report_scroll(first, last)
        first = float(first)
        if first != self._first:
            self._first = first
            self._clear_pointer()
            self._queue_paint()

    def _wheel(self, event):
        # 触控板的细小增量立即跟手滚动。只累计不足一个像素的余量。
        self._wheel_delta += event.delta * max(1, self._viewport[1] // 10)
        pixels = int(self._wheel_delta / 120)
        if pixels:
            self._wheel_delta -= pixels * 120
            self.yview_scroll(-pixels, "units")
        return "break"

    def _painted(self, index):
        """鼠标和键盘都只能操作当前版本、当前列宽下已绘制的行。"""
        slot = self._pool.get(index)
        painted = slot.signature if slot else None
        if (not painted or painted.generation != self._generation or painted.index != index
                or painted.width != self._viewport[0]):
            return None
        return painted

    def _hit(self, x, y):
        if not (0 <= x < self._viewport[0] and 0 <= y < self._viewport[1]):
            return None
        index, offset = divmod(int(self.canvasy(y)), self._row_height)
        if not 0 <= index < len(self._rows) or not self._painted(index):
            return None
        action = "select"
        for name, (left, right) in self._buttons.items():
            pad = self._button_pad(name)
            if left <= x < right and pad <= offset < self._row_height - pad:
                action = name
                break
        return self._rows[index].mid, action

    def _button_pad(self, name):
        return (self._row_height - self._px(30 if name == "setlist" else 26)) // 2

    def _motion(self, event):
        target = self._hit(event.x, event.y)
        if target != self._hovered:
            self._hovered = target
            self.configure(cursor="hand2" if target and target[1] in _ACTIONS else "")
            self._queue_paint()

    def _clear_pointer(self):
        if self._hovered:
            self.configure(cursor="")
        self._pressed = self._hovered = None

    def _pointer_leave(self, _event):
        if self._hovered is not None:
            self.configure(cursor="")
            self._hovered = None
            self._queue_paint()

    def _press(self, event):
        self.focus_set()
        self._pressed = self._hit(event.x, event.y)
        self._queue_paint()

    def _release(self, event):
        hit = self._hit(event.x, event.y)
        pressed, self._pressed = self._pressed, None
        self._queue_paint()
        if hit is None or hit != pressed:
            return
        mid, action = hit
        self.set_selected(mid)
        # 鼠标点击只执行一次，只有按 Tab 才进入行内操作模式。
        self._focus_action = None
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
        first = (int(self.canvasy(0)) + (self._row_height - 1) // 2) // self._row_height
        return min(max(0, first), len(self._rows) - 1)

    def _move_selection(self, amount):
        current = self._current_index()
        if self._selected is None and abs(amount) == 1:
            return self._select_index(current)
        if abs(amount) == 2:
            rows = max(1, self._viewport[1] // self._row_height - 1)
            amount = rows if amount > 0 else -rows
        return self._select_index(current + amount)

    def _select_index(self, index):
        if self._rows:
            if self._focus_action is not None:
                self._focus_action = None
                self._queue_paint()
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
        # 无选中行、列表正在重排、或仅露出行边缘时，不能猜测要播放或修改哪一首。
        index = self._positions.get(self._selected)
        if index is None:
            return "break"
        painted = self._painted(index)
        middle = index * self._row_height + self._row_height // 2 - self.canvasy(0)
        if painted and painted.selected and 0 <= middle < self._viewport[1]:
            if self._focus_action and action in ("setlist", "play"):
                action = self._focus_action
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
        row = self.create_rectangle(0, 0, 0, 0, outline=ui.LINE, width=1)
        tag = f"slot-{row}"
        self.addtag_withtag(tag, row)
        cells = {name: self.create_text(0, 0, anchor=("center" if name == "key" else "w"), font=self._font,
                                        tags=(tag, f"library-{name}")) for name in ("title", "artist", "date", "key")}
        buttons = {}
        for name in _ACTIONS:
            rect = self.create_rectangle(0, 0, 0, 0, tags=(tag, f"library-action-{name}"),
                                         width=max(1, self._px(1)) if name == "setlist" else 0)
            if name == "setlist":
                label = self.create_line(0, 0, 0, 0, 0, 0, fill=ui.INK, width=self._px(2),
                                         capstyle="round", joinstyle="round", tags=(tag,))
            else:
                label = self.create_text(0, 0, text=_LABELS[name], font=self._font, tags=(tag,))
            buttons[name] = (rect, label)
        focus = self.create_rectangle(0, 0, 0, 0, outline=ui.ACCENT, width=max(1, self._px(1)),
                                      state="hidden", tags=(tag,))
        return _Slot(row, cells, buttons, focus, tag)

    def _drop_slot(self, slot):
        self.delete(slot.tag)

    def _fit_text(self, text, width):
        width -= self._px(10)
        if width <= 0:
            return ""
        if self._measure(text) <= width:
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            middle = (lo + hi + 1) // 2
            if self._measure(text[:middle] + "…") <= width:
                lo = middle
            else:
                hi = middle - 1
        return text[:lo] + "…" if self._measure("…") <= width else ""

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

    def _layout_row(self, slot, width, y):
        h = self._row_height
        middle = y + h // 2
        self.coords(slot.background, -1, y, width + 1, y + h)
        for name, (x, _) in self._columns.items():
            self.coords(slot.cells[name], x, middle)
        for action, (left, right) in self._buttons.items():
            rectangle, label = slot.buttons[action]
            x = (left + right) // 2
            if action == "setlist":
                half, tick = self._px(8), self._px(4)
                self.coords(rectangle, x - half, middle - half, x + half, middle + half)
                self.coords(label, x - tick, middle, x - tick // 3, middle + tick * 2 // 3,
                            x + tick, middle - tick * 2 // 3)
            else:
                pad = self._button_pad(action)
                self.coords(rectangle, left, y + pad, right, y + h - pad)
                self.coords(label, x, middle)

    def _paint_actions(self, slot, paint, bg):
        for action, (rectangle, label) in slot.buttons.items():
            hot = paint.hovered == action
            down = hot and paint.pressed == action
            if action == "setlist":
                self.itemconfigure(rectangle, fill=ui.ACCENT if paint.checked else ui.FIELD,
                                   outline=ui.TEXT if hot else ui.ACCENT if paint.checked else ui.MUTED)
                self.itemconfigure(label, state="normal" if paint.checked else "hidden")
                continue
            if action == "play":
                fill, color = (ui.BUTTON if paint.selected else ui.ACTIVE), ui.ACCENT
                if hot:
                    fill, color = (ui.OK if down else ui.ACCENT), ui.INK
            else:
                fill = ui.BUTTON if action.startswith("key_") else bg
                color = ui.MUTED if action == "delete" else ui.TEXT
                if hot:
                    fill = ui.BUTTON if down else ui.HOVER
                    color = ui.DANGER if action == "delete" else ui.ACCENT
            self.itemconfigure(rectangle, fill=fill)
            self.itemconfigure(label, fill=color)

    def _paint_focus(self, slot, focused, y, width):
        if not focused:
            self.itemconfigure(slot.focus, state="hidden")
            return
        if focused == "select":
            self.coords(slot.focus, 1, y + 1, width - 1, y + self._row_height - 1)
        else:
            left, right = self._buttons[focused]
            pad = self._button_pad(focused)
            self.coords(slot.focus, left - 1, y + pad - 1, right + 1, y + self._row_height - pad + 1)
        self.itemconfigure(slot.focus, state="normal")

    def _paint_row(self, index, slot, width):
        song = self._rows[index]
        selected = song.mid == self._selected
        hovered = self._hovered[1] if self._hovered and self._hovered[0] == song.mid else None
        pressed = self._pressed[1] if self._pressed and self._pressed[0] == song.mid else None
        focused = (self._focus_action or "select") if self._focused and selected else None
        paint = _Paint(self._generation, index, width, selected, hovered, focused, pressed, song.checked, song.key)
        old = slot.signature
        if old == paint:
            return
        y = index * self._row_height
        resized = not old or old.width != width
        changed = not old or old.generation != self._generation or old.index != index
        if resized:
            self._layout_row(slot, width, y)
        elif old.index != index:
            # 同宽滚动只需整组平移图元，免去每行十多次 Tcl 坐标调用。
            self.move(slot.tag, 0, (index - old.index) * self._row_height)
        if changed or resized:
            try:
                date = time.strftime("%m-%d %H:%M", time.localtime(song.added)) if song.added else "—"
            except (OSError, OverflowError, ValueError):
                date = "—"  # 旧清单中的异常时间不能打断整批可见行的绘制。
            for name, text in (("title", song.title or "待命名"), ("artist", song.artist or "—"), ("date", date)):
                color = (ui.WARN if song.needs_name else ui.TEXT) if name == "title" else ui.MUTED
                self.itemconfigure(slot.cells[name], text=self._fit_text(text, self._columns[name][1]), fill=color)
        if not old or old.key != song.key:
            self.itemconfigure(slot.cells["key"], text=f"{song.key:+d}" if song.key else "原调",
                               fill=ui.ACCENT if song.key else ui.MUTED)
        if (not old or old.hovered != hovered or old.pressed != pressed or old.selected != selected
                or old.checked != song.checked):
            bg = ui.ACTIVE if selected else ui.BUTTON if hovered else ui.CARD
            self.itemconfigure(slot.background, fill=bg)
            self._paint_actions(slot, paint, bg)
        if resized or old.focused != focused:
            self._paint_focus(slot, focused, y, width)
        slot.signature = paint


class LibraryView(tk.Frame):
    """窗口内只持有曲目快照，所有改动仍交给服务处理。"""

    def __init__(self, window, *, songs, setlist, on_import, on_setlist, on_key, on_edit, on_play, on_delete):
        super().__init__(window, bg=ui.BG)
        self._songs = songs
        self._setlist = setlist
        self._count = 0
        self._query = tk.StringVar(self)
        self._debounce = None
        self._focus_job = None
        px = lambda n: ui.px(self, n)

        head = ui.header(self, "K 歌曲库", icon="music")
        head.pack(fill="x")
        self._summary = tk.Label(head, fg=ui.MUTED, font=ui.font(self, 12))
        self._summary.pack(side="left")
        ui.button(head, "扫描导入", on_import, kind="primary", icon="import").pack(side="right")
        ui.button(head, "刷新", self.refresh, icon="refresh", kind="quiet").pack(side="right", padx=px(8))

        tools = tk.Frame(self)
        tools.pack(fill="x", padx=px(18), pady=(0, px(12)))
        self._search_field(tools)
        tk.Label(tools, text="筛选", fg=ui.MUTED).pack(side="left", padx=(px(16), px(6)))
        self._filter = ttk.Combobox(tools, state="readonly", width=10, font=ui.font(self),
                                    values=("全部", "只看Live", "排除Live"))
        self._filter.pack(side="left")
        tk.Label(tools, text="排序", fg=ui.MUTED).pack(side="left", padx=(px(16), px(6)))
        self._sort = ttk.Combobox(tools, state="readonly", width=12, font=ui.font(self),
                                  values=("最新入库", "未勾选在前", "已勾选在前"))
        self._sort.pack(side="left")
        for control in self._filter, self._sort:
            control.current(0)
            control.bind("<<ComboboxSelected>>", lambda _e: self.refresh(preserve=False))

        footer = tk.Frame(self)
        footer.pack(side="bottom", fill="x", padx=px(18), pady=px(10))
        tk.Label(footer, text="↑↓ 选歌    空格 勾选    Enter 播放    F2 编辑    Tab 切换操作",
                 font=ui.font(self, 12), fg=ui.MUTED).pack(side="left")
        ui.button(footer, "关闭", window.destroy, padx=px(18)).pack(side="right")

        body = tk.Frame(self, bg=ui.CARD, highlightthickness=1, highlightbackground=ui.LINE,
                        highlightcolor=ui.LINE)
        body.pack(fill="both", expand=True, padx=px(18))
        scroll = ttk.Scrollbar(body, orient="vertical")

        def toggle(mid, checked):
            on_setlist(mid, checked)
            self._update_summary()

        self.canvas = LibraryCanvas(body, report_scroll=scroll.set, on_setlist=toggle,
                                    on_key=on_key, on_edit=on_edit, on_play=on_play, on_delete=on_delete)
        self.canvas.make_heading().pack(fill="x")
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        scroll.configure(command=self.canvas.yview)
        scroll.bind("<MouseWheel>", self.canvas._wheel)

        def route_wheel(event):
            # Windows 可能把滚轮送到焦点控件，仅当指针在列表内才转发。
            if window.winfo_containing(event.x_root, event.y_root) in (self.canvas, scroll):
                return self.canvas._wheel(event)

        self._empty = tk.Frame(self.canvas, bg=ui.CARD)
        self._empty_label = tk.Label(self._empty, bg=ui.CARD, font=ui.font(self, 14, True),
                                     compound="top", pady=px(5))
        self._empty_label.pack()
        self.library_count = None
        self._empty_action = ui.button(self._empty, "", lambda: self._clear(reset_filter=True)
                                       if self.library_count else on_import(), kind="quiet")
        self._empty_action.pack()
        window.bind("<MouseWheel>", route_wheel, add="+")
        window.bind("<Control-f>", self._focus_search)
        window.bind("<F5>", lambda _e: self.refresh())
        window.bind("<Escape>", lambda _e: self._clear() if self._query.get() else window.destroy())
        self.bind("<Destroy>", self._cancel_jobs)
        self._debounce = self.after_idle(self.refresh)
        def focus_window():
            # 快速开窗后立即点搜索框，不能让延迟的置前抢走输入焦点。
            self._focus_job = None
            if not window.focus_displayof():
                window.focus_force()

        self._focus_job = self.after(120, focus_window)

    def _search_field(self, tools):
        field = tk.Frame(tools, bg=ui.FIELD, highlightthickness=1, highlightbackground=ui.LINE)
        field.pack(side="left", fill="both", expand=True)
        tk.Label(field, image=ui.icon(self, "search"), bg=ui.FIELD).pack(side="left", padx=ui.px(self, 7))
        self.search = tk.Entry(field, textvariable=self._query, relief="flat", bg=ui.FIELD, fg=ui.TEXT,
                               bd=0, highlightthickness=0, insertbackground=ui.ACCENT, width=1)
        self.search.pack(side="left", fill="both", expand=True)
        self._hint = tk.Label(self.search, text="搜索歌名或歌手", fg=ui.MUTED, bg=ui.FIELD, cursor="xterm")
        self._hint.bind("<Button-1>", self._focus_search)
        self._shortcut = tk.Label(field, text="Ctrl+F", bg=ui.FIELD, fg=ui.MUTED, font=ui.font(self, 11))
        self._shortcut.bind("<Button-1>", self._focus_search)
        self._clear_button = ui.button(field, "", self._clear, kind="quiet", icon="close", pady=0)
        self._search_active = False
        self._has_query = None
        self._update_search()
        self._query_trace = self._query.trace_add("write", self._on_query)

        def focus(event):
            self._search_active = event.type == tk.EventType.FocusIn
            field.configure(highlightbackground=ui.ACCENT if self._search_active else ui.LINE)
            self._update_search()

        self.search.bind("<FocusIn>", focus)
        self.search.bind("<FocusOut>", focus)
        self.search.bind("<Down>", self._select_first)
        self.search.bind("<Return>", self._select_first)

    def _update_search(self):
        has_query = bool(self._query.get())
        if not has_query and not self._search_active:
            self._hint.place(x=0, rely=0.5, anchor="w")
        else:
            self._hint.place_forget()
        if has_query == self._has_query:
            return
        self._has_query = has_query
        if has_query:
            self._shortcut.pack_forget()
            self._clear_button.pack(side="right")
        else:
            self._clear_button.pack_forget()
            self._shortcut.pack(side="right", padx=ui.px(self, 7))

    def _focus_search(self, _event):
        self.search.focus_set()
        self.search.select_range(0, "end")
        return "break"

    def _select_first(self, _event):
        if self._debounce is not None:
            self.refresh(preserve=False)
        if self._count:
            self.canvas.focus_set()
            self.canvas._select_index(0)
        return "break"

    def _clear(self, *, reset_filter=False):
        if reset_filter:
            self._filter.current(0)
        self._query.set("")
        self.search.focus_set()
        self.refresh(preserve=False)

    def _on_query(self, *_args):
        self._update_search()
        if self._debounce is not None:
            self.after_cancel(self._debounce)
        self._debounce = self.after(200, lambda: self.refresh(preserve=False))

    def _cancel_jobs(self, _event):
        self._query.trace_remove("write", self._query_trace)
        for job in (self._debounce, self._focus_job):
            if job is not None:
                self.after_cancel(job)

    def _update_summary(self):
        count = f"{self._count:,}" if self._count == self.library_count else f"{self._count:,} / {self.library_count:,}"
        self._summary.configure(text=f"{count} 首   ·   歌单 {len(self._setlist()):,} 首")

    def refresh(self, *, preserve=True):
        if self._debounce is not None:
            self.after_cancel(self._debounce)
            self._debounce = None
        keyword = self._query.get().strip().casefold()
        flt, sort = self._filter.get(), self._sort.get()
        setlist = set(self._setlist())
        manifest = self._songs()
        items = []
        for mid, meta in manifest.items():
            title = (meta.get("title") or "").casefold()
            if keyword and keyword not in title and keyword not in (meta.get("artist") or "").casefold():
                continue
            if flt != "全部" and (flt == "只看Live") != ("live" in title):
                continue
            items.append((mid, meta))
        items.sort(key=lambda entry: entry[1].get("added") or 0, reverse=True)
        if sort != "最新入库":
            items.sort(key=lambda entry: entry[0] in setlist, reverse=sort == "已勾选在前")
        self._count = len(items)
        self.library_count = len(manifest)
        self._update_summary()
        self.canvas.set_songs(items, setlist, preserve=preserve)
        if items:
            self._empty.place_forget()
        else:
            self._empty_label.configure(
                image=ui.icon(self, "search" if manifest else "music", 24, ui.MUTED),
                text="没有符合条件的歌曲" if manifest else "曲库还是空的")
            self._empty_action.configure(text="清除筛选和搜索" if manifest else "扫描导入歌曲")
            self._empty.place(relx=0.5, rely=0.5, anchor="center")
