"""全民 K 歌与 QQ 音乐共用的导入表。每首歌只保留数据，复用单个编辑框。"""
from dataclasses import dataclass
import queue
import threading
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

import desktop_theme as ui


@dataclass
class _Row:
    song: dict
    title: str
    artist: str

    @property
    def locked(self):
        return bool(self.song.get("in_library"))

    def matches(self, keyword):
        return not keyword or keyword in self.title.casefold() or keyword in self.artist.casefold()


class ImportResults(tk.Frame):
    """原生表格处理可见行、滚轮和键盘导航。筛选只调整可见项，勾选与草稿保留。"""

    def __init__(self, parent, *, online, preview, confirm, close=None):
        super().__init__(parent, bg=ui.BG)
        self._online, self._preview, self._confirm = online, preview, confirm
        self._rows = {}
        self._checked = set()
        self._source = None
        self._drafts = {}
        self._imported = set()
        self._visible = set()
        self._visible_count = 0
        self._filter = ""
        self._edit = None
        self._hover = ""
        self._busy = False
        self._scanning = False
        self._icons = [self._box(checked) for checked in (False, True)]
        px = lambda value: ui.px(self, value)

        bar = tk.Frame(self)
        bar.pack(side="bottom", fill="x", pady=(px(12), 0))
        self._all = ui.button(bar, "全选", lambda: self._select_all(True))
        self._all.pack(side="left")
        self._none = ui.button(bar, "全不选", lambda: self._select_all(False))
        self._none.pack(side="left", padx=px(6))
        self._count = tk.Label(bar, fg=ui.MUTED, anchor="w")
        self._count.pack(side="left", padx=px(4))
        self._accept = ui.button(bar, "确认入库", self._submit, kind="primary", padx=px(20))
        self._accept.pack(side="right")
        ui.button(bar, "关闭", close or self.winfo_toplevel().destroy, kind="quiet").pack(side="right", padx=px(8))

        frame = tk.Frame(self, bg=ui.CARD, highlightthickness=1, highlightbackground=ui.LINE)
        frame.pack(fill="both", expand=True)
        style = ttk.Style(self)
        style.configure("Import.Treeview", background=ui.CARD, fieldbackground=ui.CARD,
                        borderwidth=0, foreground=ui.TEXT, font=ui.font(self), rowheight=px(39))
        style.map("Import.Treeview", background=[("selected", ui.BUTTON)],
                  foreground=[("selected", ui.TEXT)])
        style.configure("Import.Treeview.Heading", font=ui.font(self, 12, True), relief="flat",
                        background=ui.BUTTON, foreground=ui.MUTED, padding=px(6))
        style.map("Import.Treeview.Heading", background=[("active", ui.BUTTON)])
        style.layout("Import.Treeview.Item", [("Treeitem.image", {"sticky": ""})])
        tree = self._tree = ttk.Treeview(frame, style="Import.Treeview", selectmode="browse",
                                        columns=("title", "artist", "info", "action"), height=4)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self._scroll)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        tree.column("#0", anchor="center", width=px(44), minwidth=px(44), stretch=False)
        for key, label, width, anchor in (
                ("title", "歌名", 210, "w"), ("artist", "歌手", 146, "w"),
                ("info", "时长" if online else "来源", 80, "center"), ("action", "操作", 84, "center")):
            tree.heading(key, text=label, anchor=anchor)
            tree.column(key, width=px(width), minwidth=px(width), anchor=anchor,
                        stretch=key in ("title", "artist"))
        tree.tag_configure("imported", foreground=ui.MUTED)
        tree.tag_configure("picked", background=ui.ACTIVE, foreground=ui.ACCENT)
        tree.tag_configure("hover", background=ui.BUTTON)
        self._placeholder = tk.Label(frame, bg=ui.CARD, fg=ui.MUTED, font=ui.font(self, 14),
                                     compound="top", image=ui.icon(self, "search" if online else "import", 32))
        self._entry = tk.Entry(tree, width=1, font=ui.font(self), bg=ui.FIELD, fg=ui.TEXT,
                               bd=0, highlightcolor=ui.ACCENT, highlightthickness=1)
        tree.bind("<Button-1>", self._click)
        tree.bind("<Motion>", self._motion)
        tree.bind("<Leave>", lambda _: self._highlight(""))
        tree.bind("<MouseWheel>", self._end_edit)
        tree.bind("<Configure>", self._end_edit)
        tree.bind("<space>", lambda _: self._toggle(tree.focus()))
        tree.bind("<Return>", lambda _: self._start_edit(tree.focus(), "title"))
        tree.bind("<F2>", lambda _: self._start_edit(tree.focus(), "title"))
        tree.bind("<Control-a>", lambda _: self._select_all(True))
        tree.bind("<Control-Return>", lambda _: self._submit())
        tree.bind("<Control-space>", lambda _: self._listen(tree.focus()))
        tree.bind("<FocusIn>", self._focus_first)
        self._entry.bind("<FocusOut>", self._end_edit)
        self._entry.bind("<MouseWheel>", self._wheel)
        self._entry.bind("<Return>", lambda _: self._finish())
        self._entry.bind("<Escape>", lambda _: self._finish(cancel=True))
        self._entry.bind("<Tab>", lambda _: self._next_cell(1))
        self._entry.bind("<Shift-Tab>", lambda _: self._next_cell(-1))
        self._refresh()

    def _box(self, checked):
        size = ui.px(self, 16)
        # 同一张图用于所有候选行。图标与列标题留出一致的边距。
        img = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((2, 2, 61, 61), radius=14, width=5,
                               outline=ui.ACCENT if checked else ui.MUTED,
                               fill=ui.ACCENT if checked else None)
        if checked:
            draw.line([(16, 31), (27, 42), (48, 21)], fill=ui.INK, width=7, joint="curve")
        return ImageTk.PhotoImage(img.resize((size, size), Image.Resampling.LANCZOS), master=self)

    def message(self, text):
        if text:
            self._placeholder.config(text="\n" + text)
            self._placeholder.place(relx=0.5, rely=0.56, anchor="center")
        else:
            self._placeholder.place_forget()

    def counts(self):
        return len(self._rows), sum(not row.locked for row in self._rows.values())

    def switch_source(self, source):
        """电脑和每台手机独立保留编辑与勾选。未选中设备时不允许操作上台设备的歌曲。"""
        if self._source == source:
            return
        self._end_edit()
        if self._rows:
            self._drafts[self._source] = self._rows.copy(), self._checked.copy()
        self.clear()
        self._source = source
        self._rows, self._checked = self._drafts.pop(source, ({}, set()))
        for key, row in self._rows.items():
            if row.song.get("phone") and not row.locked:
                # 暂存目录按 mid 组织，另一台手机试听过同名文件时不能复用。
                row.song["needs_convert"] = True
            self._tree.insert("", "end", iid=key, **self._display(key))
        self.apply_filter(self._filter)
        if not self._rows:
            self.message("选择来源后，点击「开始扫描」")

    def clear(self):
        self._finish(cancel=True, focus=False)
        if self._rows:
            self._tree.delete(*self._rows)
        self._rows.clear()
        self._checked.clear()
        self._imported.clear()
        self._visible.clear()
        self._visible_count = 0
        self._hover = ""
        self._tree.yview_moveto(0)
        self._refresh()

    def append(self, songs):
        for song in songs:
            # 另一页可能在本页的扫描或搜索结果分批返回期间完成入库。
            if song.get("mid") in self._imported:
                song["in_library"] = True
            key = str(len(self._rows))
            row = self._rows[key] = _Row(song, (song.get("title") or "").strip(), song.get("artist") or "")
            self._tree.insert("", "end", iid=key, **self._display(key))
            if not row.matches(self._filter):
                self._tree.detach(key)
            else:
                self._visible_count += 1
                if not row.locked:
                    self._visible.add(key)
        if self._rows:
            self._refresh()

    def _display(self, key):
        row = self._rows[key]
        if self._online:
            seconds = int(row.song.get("interval") or 0)
            info = f"{seconds // 60}:{seconds % 60:02d}"
        else:
            info = row.song.get("source", "")
            info = "电脑" if info == "PC" else info
        return dict(values=(row.title or "待命名", row.artist or "未填写", info, "已入库" if row.locked else "试听"),
                    image="" if row.locked else self._icons[key in self._checked], tags=self._tags(key))

    def _tags(self, key):
        if self._rows[key].locked:
            return ("imported",)
        if key in self._checked:
            return ("picked",)
        return ("hover",) if key == self._hover else ()

    def apply_filter(self, text, *, sort=False):
        self._end_edit()
        self._filter = text.strip().casefold()
        if sort:
            self._rows = dict(sorted(self._rows.items(),
                                     key=lambda item: item[1].song.get("mtime", 0), reverse=True))
        visible = [k for k, row in self._rows.items() if row.matches(self._filter)]
        self._visible = {k for k in visible if not self._rows[k].locked}
        self._visible_count = len(visible)
        self._tree.set_children("", *visible)
        if self._tree.focus() not in visible:
            self._tree.focus("")
        self._tree.yview_moveto(0)
        self._refresh()

    def _refresh(self):
        selected = len(self._checked)
        hidden = len(self._checked - self._visible) if self._filter else 0
        self._count.config(text=f"已选 {selected} 首" + (f"（含隐藏 {hidden} 首）" if hidden else ""))
        enabled = selected and not (self._busy or self._scanning)
        color = ui.ACCENT if enabled else ui.BUTTON
        self._accept.config(state="normal" if enabled else "disabled", bg=color,
                            highlightbackground=color, cursor="hand2" if enabled else "arrow")
        self._all.config(state="normal" if self._visible and not self._busy else "disabled")
        self._none.config(state="normal" if selected > hidden and not self._busy else "disabled")
        if self._rows:
            self.message("" if self._visible_count else "没有匹配的歌曲，请更换筛选词")

    def set_busy(self, busy, *, scanning=False):
        self._end_edit()
        self._busy = busy and not scanning
        self._scanning = scanning
        self._refresh()

    def _submit(self):
        self._end_edit()
        if not self._busy and not self._scanning and self._checked:
            self._confirm([(r.song, r.title.strip(), r.artist.strip()) for k, r in self._rows.items()
                           if k in self._checked and not r.locked])
        return "break"

    def imported(self, mids):
        self._imported.update(mids)
        if self._edit and self._rows[self._edit[0]].song["mid"] in mids:
            self._finish(cancel=True, focus=False)
        for rows, checked in self._drafts.values():
            for key, row in rows.items():
                if row.song["mid"] in mids:
                    row.song["in_library"] = True
                    checked.discard(key)
        for key, row in self._rows.items():
            if row.song["mid"] in mids:
                row.song["in_library"] = True
                self._checked.discard(key)
                self._visible.discard(key)
                self._tree.item(key, **self._display(key))
        self._refresh()

    def _select_all(self, checked):
        if not self._busy:
            for key in self._visible:
                if checked != (key in self._checked):
                    self._toggle(key, refresh=False)
            self._refresh()
        return "break"

    def _toggle(self, key, refresh=True):
        if key in self._visible and not self._busy:
            if key in self._checked:
                self._checked.discard(key)
            else:
                self._checked.add(key)
            self._tree.item(key, image=self._icons[key in self._checked], tags=self._tags(key))
            if refresh:
                self._refresh()
        return "break"

    def _listen(self, key):
        if key in self._visible and not self._busy and not self._scanning:
            self._preview(self._rows[key].song)
        return "break"

    def _focus_first(self, _event):
        if not self._tree.focus() and self._tree.get_children():
            self._tree.focus(self._tree.get_children()[0])
            self._tree.selection_set(self._tree.focus())

    def _highlight(self, key):
        if key != self._hover:
            old, self._hover = self._hover, key
            for update in (key, old):
                if update:
                    self._tree.item(update, tags=self._tags(update))

    def _motion(self, event):
        key = self._tree.identify_row(event.y)
        if self._busy or not key or self._rows[key].locked:
            self._highlight("")
            cursor = "arrow"
        else:
            self._highlight(key)
            col = self._tree.identify_column(event.x)
            cursor = "xterm" if col in ("#1", "#2") else "hand2"
        if str(self._tree.cget("cursor")) != cursor:
            self._tree.config(cursor=cursor)

    def _click(self, event):
        tree = self._tree
        key = tree.identify_row(event.y)
        col = tree.identify_column(event.x)
        if col not in ("#1", "#2") or not key or self._busy or self._rows[key].locked:
            self._end_edit()
            tree.focus_set()
        if key and not self._busy and not self._rows[key].locked:
            tree.focus(key)
            tree.selection_set(key)
            if col in ("#1", "#2"):
                self._start_edit(key, "title" if col == "#1" else "artist")
            elif col == "#4":
                self._listen(key)
            else:
                self._toggle(key)
        return "break"

    def _scroll(self, *args):
        self._end_edit()
        self._tree.yview(*args)

    def _wheel(self, event):
        self._finish()
        self._tree.event_generate("<MouseWheel>", delta=event.delta)
        return "break"

    def _start_edit(self, key, field):
        if not key or self._busy or self._rows[key].locked:
            return "break"
        tree = self._tree
        tree.see(key)
        rect = tree.bbox(key, field)
        if not rect:
            return "break"
        x, y, width, height = rect
        # 连续编辑两个单元格时复用现有焦点，避免旧 FocusOut 又关闭新单元格。
        self._save_edit()
        self._edit = key, field
        self._entry.delete(0, "end")
        self._entry.insert(0, getattr(self._rows[key], field))
        self._entry.place(x=x, y=y + 1, width=width, height=height - 2)
        self._entry.focus_set()
        self._entry.selection_range(0, "end")
        return "break"

    def _next_cell(self, step):
        if self._edit is not None:
            key, field = self._edit
            if (field == "title") == (step > 0):
                self._start_edit(key, "artist" if step > 0 else "title")
            else:
                self._finish()
        return "break"

    def _end_edit(self, _event=None):
        self._finish(focus=False)

    def _save_edit(self):
        if self._edit:
            key, field = self._edit
            setattr(self._rows[key], field, self._entry.get().strip())
            self._tree.item(key, **self._display(key))

    def _finish(self, *, cancel=False, focus=True):
        if self._edit:
            if not cancel:
                self._save_edit()
            self._edit = None
            self._entry.place_forget()
            if focus:
                self._tree.focus_set()
        return "break"


class ImportPage(tk.Frame):
    """扫描与在线搜索共用布局，只有任务执行时才轮询后台进度。"""

    def __init__(self, parent, *, online, preview, confirm, background, close=None):
        super().__init__(parent, bg=ui.BG)
        px = lambda value: ui.px(self, value)
        self._background = background
        self._job = None
        self._stop = None
        self.controls = []
        self.top = tk.Frame(self)
        self.top.pack(fill="x", pady=(px(12), 0))
        self.secondary = tk.Frame(self)
        self.secondary.pack(fill="x", pady=(px(6), 0))
        self._status = tk.Label(self, anchor="w", fg=ui.MUTED, font=ui.font(self, 12))
        self._status.pack(fill="x", pady=(px(6), px(4)))
        rail = tk.Frame(self, height=px(3))
        rail.pack(fill="x", pady=(0, px(4)))
        self._progress = ttk.Progressbar(rail, mode="indeterminate")
        self.results = ImportResults(self, online=online, preview=preview, confirm=confirm, close=close)
        self.results.pack(fill="both", expand=True)
        self.bind("<Destroy>", self._destroyed, add="+")

    def _destroyed(self, event):
        if event.widget is self:
            if self._stop is not None:
                self._stop.set()
            if self._job:
                self.after_cancel(self._job)

    def status(self, message, color=ui.MUTED):
        self._status.config(text=message.replace("\n", " "), fg=color)

    @property
    def busy(self):
        return self._stop is not None

    def cancel(self):
        if self._stop is not None:
            self._stop.set()

    def run(self, message, work, done, *, on_qr=None, scanning=False):
        """work 在后台只传普通数据，扫码、进度及候选项更新留在 UI 线程。"""
        if self.busy:
            return
        stop = self._stop = threading.Event()
        events = queue.SimpleQueue()
        self.status(message)
        self._progress.config(mode="indeterminate")
        self._progress.place(relwidth=1, relheight=1)
        self._progress.start(45)
        states = [(c, str(c.cget("state"))) for c in self.controls]
        for control, _ in states:
            control.config(state="disabled")
        self.results.set_busy(True, scanning=scanning)

        def post(text="", *, pct=None, song=None, qr=None):
            if not stop.is_set():
                events.put((text, pct, song, qr))

        pending = self._background(lambda: work(post, stop.is_set))

        def poll():
            self._job = None
            batch, last = [], None
            finished = pending.done()
            while not events.empty() and len(batch) < 24:
                text, pct, song, qr = events.get()
                if song is not None:
                    batch.append(song)
                if text:
                    last = text, pct
                if qr is not None and on_qr and not stop.is_set():
                    on_qr(qr)
            if batch:
                self.results.append(batch)
            if last:
                text, pct = last
                self.status(text)
                mode = "determinate" if pct is not None else "indeterminate"
                if str(self._progress["mode"]) != mode:
                    self._progress.stop()
                    self._progress.config(mode=mode)
                    if pct is None:
                        self._progress.start(45)
                if pct is not None:
                    self._progress["value"] = pct
            if not finished or not events.empty():
                self._job = self.after(8 if not events.empty() else 100, poll)
                return
            self._stop = None
            self._progress.stop()
            self._progress.place_forget()
            for control, state in states:
                control.config(state="normal" if state == "active" else state)
            self.results.set_busy(False)
            done(pending)

        self._job = self.after(20, poll)
