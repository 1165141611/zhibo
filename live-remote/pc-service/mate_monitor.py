"""单屏看播。默认直显预览和互动浮窗，也可单独选用文字识别或直播网页。"""

import argparse
import asyncio
from contextlib import suppress
from datetime import datetime
from queue import SimpleQueue
from time import monotonic
import threading
import tkinter as tk
from tkinter import messagebox

import win32con
import win32gui

import desktop_theme as ui
from desktop_dpi import enable_desktop_dpi_awareness
from mate_events import BoardRefresh, board_history, comment_rows, event_batch, gift_visible
from mate_source import find_main
from mate_thumbnail import Thumbnail, fit_rect


_ORDER_ONLY = (win32con.SWP_NOMOVE | win32con.SWP_NOSIZE |
               win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER)
# pywin32 的窗口错误不继承 OSError，DWM 的 HRESULT 错误则由 ctypes 转为 OSError。
PREVIEW_ERRORS = (win32gui.error, OSError, tk.TclError, ValueError)


def preview_rect(source, width, height, *, side=140):
    """预览贴顶居中，高度上限为屏幕的 3/5。超宽画面按两栏间的可用宽度等比缩小。"""
    margin = side if width > 2 * side else 0
    limit = max(1, round(height * 3 / 5))
    left, top, right, bottom = fit_rect(source, (margin, 0, width - margin, limit))
    return left, 0, right, bottom - top


def read_messages(queue, stop, ocr, web=None, events_file=None):
    try:
        if events_file:
            from mate_web import listen_file
            listen_file(queue.put, queue.put, stop.is_set, web, events_file)
        elif web is not None:
            from mate_web import listen
            listen(queue.put, queue.put, stop.is_set, room=web)
        elif ocr:
            from mate_reader import listen
            asyncio.run(listen(queue.put, queue.put, stop.is_set))
        else:
            from mate_gifts import GiftTail
            for event in GiftTail().watch(stop):
                queue.put(event)
    except Exception as error:
        queue.put(f"互动读取已暂停\n{error}")


def read_once(queue, stop):
    """只在主动请求时读当前两栏，结果与日志增量分开，避免重复提醒。"""
    rows = []
    try:
        from mate_reader import listen
        ready = asyncio.run(listen(rows.append, lambda _: None, stop.is_set, once=True))
        note = "" if ready == {"comment", "gift"} else "未能读全两个浮窗"
    except (ImportError, RuntimeError, OSError):
        note = "请检查中文 OCR 与可选依赖"
    queue.put((rows, note))


def record_event(events, msg, *, offset=None, gift_display_threshold=0):
    """返回主栏以便计数。管理员评论另在预览下方显示，普通消息不打断该区翻看。"""
    kind = msg["kind"]
    if kind in ("emotes", "palette"):
        from mate_palette import attach_emotes
        for row in comment_rows(events):
            if row.get("source") == "dy-bot":
                attach_emotes(row, msg["emotes"])
        return
    msg["time"] = "已有" if msg["snapshot"] else datetime.now().time().isoformat(timespec="minutes")
    column = "comment" if kind in ("like", "follow") else kind
    rows = events[column]
    if kind == "comment" and msg.get("is_admin") is True and "admin" in events:
        events["admin"].appendleft(msg)
    if kind == "gift":
        unit = msg.get("unit_price")
        last = rows[0] if rows else None
        merged = False
        if (type(unit) is int and 0 <= unit < 9 and msg.get("viewer") and msg.get("gift_id")
                and not msg["snapshot"]):
            now = msg.setdefault("_gift_at", monotonic())
            if (last and "_gift_at" in last and 0 <= now - last["_gift_at"] <= 3
                    and not last["snapshot"] and last.get("source") == msg.get("source")
                    and last.get("viewer") == msg["viewer"] and last.get("gift_id") == msg["gift_id"]
                    and last.get("unit_price") == unit and last["text"] == msg["text"]):
                # 只累加解码器去重后的本次增量。控制台仍按每次增量计数。
                last.update(msg, count=last["count"] + msg["count"])
                merged = True
        if not merged:
            rows.appendleft(msg)
        # 先合并再判断。未达显示门槛的礼物仍保留在历史中，并照常参与点歌。
        if offset is not None and gift_visible(rows[0], gift_display_threshold):
            offset["gift"] = 0
        return column
    if kind == "like":
        msg["_liked_at"] = now = monotonic()
        # 只合并紧邻的同账号点赞，穿插的评论和关注保持到达顺序。同名、无 ID 不合并。
        last = rows[0] if rows else None
        if (last and last["kind"] == "like" and msg.get("viewer")
                and last.get("viewer") == msg["viewer"] and last.get("source") == msg.get("source")
                and now - last["_liked_at"] <= 3):
            count = last["count"] + msg["count"] if last["count"] and msg["count"] else 0
            last.update(msg, count=count)
            return column
    rows.appendleft(msg)
    return column


def record_standalone_event(events, msg, requests, *, offset=None, fit_songs=None):
    """独立看板开窗前后均只处理一次，礼物按上栏实际合并后的记录判定。"""
    if requests is not None and msg["kind"] == "comment":
        if not requests.comment(msg, offset=offset, fit_songs=fit_songs):
            return
    record_event(events, msg, offset=offset,
                 gift_display_threshold=requests.rules.display_threshold if requests is not None else 0)
    if requests is not None and msg["kind"] == "gift":
        requests.gift(events["gift"][0], added=msg["count"])


class Monitor:
    def __init__(self, root, source, ocr=False, web=None, events_file=None, dy=None, history=None,
                 pinned_windows=None, art=None, online=None, hide_online=False, song_vote=None,
                 gift_display_threshold=0):
        self.root = root
        self.source = source
        self.pinned_windows = pinned_windows
        # --web 不带房间号时传空字符串，仍然只读网页。
        self.dy = dy is not None or history is not None
        self.online = online
        self.hide_online = hide_online
        self.song_vote = song_vote
        self.web = web is not None or self.dy
        self.closed = False
        self.events_file = events_file
        self.mirror_sides = not ocr and not self.web
        self.sides = {}
        self.side_windows = None
        self.zoom = None
        self.activated = False
        self.once = None
        self.snapshot_note = ""
        self.ready = set()
        self.error = ""
        self.events = history if history is not None else board_history(dy=self.dy)
        self.requests = getattr(dy, "requests", None)
        self.gift_display_threshold = gift_display_threshold
        if self.requests is not None:
            self.events["request"] = self.requests.rows
            self.gift_display_threshold = self.requests.rules.display_threshold
        self._refresh = BoardRefresh()
        self.offset = dict.fromkeys(self.events, 0)
        if history is not None:
            # 控制台持有网页和消息队列，全屏窗口只负责绘制这一份历史。
            self.ready = {"gift", "comment"}
            self.stop = threading.Event()
            self.worker = None
        elif dy is not None:
            self.queue, self.stop, self.worker = dy.queue, dy.stop, dy.worker
        else:
            self.queue = SimpleQueue()
            self.stop = threading.Event()
            self.worker = threading.Thread(target=read_messages,
                                           args=(self.queue, self.stop, ocr, web, events_file), daemon=True)

        root.title("单屏看播")
        root.configure(bg=ui.BG)
        root.attributes("-fullscreen", True)
        root.attributes("-topmost", True)
        root.update_idletasks()
        root.focus_set()
        self.w, self.h = root.winfo_width(), root.winfo_height()
        self.hwnd = win32gui.GetAncestor(root.winfo_id(), 2)
        self.thumb = Thumbnail(self.hwnd, source.hwnd)
        self.panels = {}
        self.feed = None
        self._timers = set()
        try:
            self._setup(art, history is None)
        except Exception:
            # 预览窗口可能在注册缩略图后消失。释放缩略图并解除共享图片回调。
            self.close()
            raise

    def _setup(self, art, poll):
        root = self.root
        for kind in self.events:
            canvas = tk.Canvas(root, bg=ui.BG, highlightthickness=0)
            canvas.bind("<MouseWheel>", lambda e, k=kind: self.scroll(k, e.delta))
            if self.mirror_sides:
                canvas.bind("<ButtonPress-1>", lambda e, k=kind: self.enlarge(k, e.y))
                canvas.bind("<ButtonRelease-1>", lambda e: self.enlarge(None, 0))
            self.panels[kind] = canvas
        if not self.mirror_sides:
            from mate_feed import Feed
            self.feed = Feed(self, art=art)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", self.close)
        if self.mirror_sides:
            root.bind("<F2>", self.snapshot)
        root.bind("<FocusOut>", lambda e: self._later(0, self.focus))
        root.bind("<FocusIn>", lambda e: self._later(0, self.focus))
        self.layout()
        self.sync_sides()
        if not self.dy:
            self.worker.start()
        if poll:
            self.poll()
        if self.closed:
            return
        self._later(120, self.focus)
        self._later(550, self.focus)
        self._later(1200, self.check)

    def _later(self, delay, callback):
        # 看板是控制台的子窗口时，Esc 后主 Tk 循环仍会运行。
        if self.closed:
            return
        def run():
            self._timers.discard(token)
            if not self.closed:
                callback()
        token = self.root.after(delay, run)
        self._timers.add(token)

    def focus(self):
        if self.stop.is_set():
            return
        front = win32gui.GetForegroundWindow()
        active = front == self.hwnd
        self.activated |= active
        pinned = self.pinned_windows() if self.pinned_windows else ()
        overlays = [(w, win32gui.GetAncestor(w.winfo_id(), win32con.GA_ROOT)) for w in pinned]
        topmost = win32gui.GetWindowLong(self.hwnd, win32con.GWL_EXSTYLE) & win32con.WS_EX_TOPMOST
        if self.activated and not active:
            # 操作置顶面板时保留后面的预览。切到其他程序仍按原逻辑让出前台。
            if topmost and not any(hwnd == front for _, hwnd in overlays):
                win32gui.SetWindowPos(self.hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0, _ORDER_ONLY)
            return
        if not topmost:
            win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, _ORDER_ONLY)
        if overlays and self.root.winfo_viewable():
            # 同为 topmost 的窗口仍有前后顺序。只纠正被看板盖住的窗口，不转移键盘焦点。
            for widget, hwnd in overlays:
                if self.root.tk.getboolean(self.root.tk.call("wm", "stackorder", widget, "isbelow", self.root)):
                    win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0, _ORDER_ONLY)

    def layout(self):
        self.preview_rect = preview_rect(self.source.preview, self.w, self.h)
        self.thumb.show(self.source.preview, self.preview_rect)
        self.width = self.preview_rect[0]
        divider = self.h
        if "request" in self.panels:
            from mate_feed import right_divider
            divider = right_divider(self.h)
        for kind, panel in self.panels.items():
            if kind == "admin":
                left, _, right, bottom = self.preview_rect
                if right - left < 140 or self.h - bottom < 100:
                    panel.place_forget()
                else:
                    panel.place(x=left, y=bottom, width=right - left, height=self.h - bottom)
            elif self.width < 140 or (kind == "request" and divider == self.h):
                panel.place_forget()
            else:
                y = divider if kind == "request" else 0
                bottom = divider if kind == "gift" else self.h
                panel.place(x=0 if kind == "comment" else self.w - self.width, y=y,
                            width=self.width, height=bottom - y)
        self.draw()

    def sync_sides(self):
        if not self.mirror_sides:
            return
        from mate_source import panels
        ordered = panels()
        if ordered == self.side_windows:
            return
        self.side_windows = ordered
        for thumb in self.sides.values():
            thumb.close()
        self.sides.clear()
        if len(ordered) == 2 and self.width >= 140:
            for kind, side in zip(("comment", "gift"), ordered):
                self.sides[kind] = Thumbnail(self.hwnd, side.hwnd)
        self.ready = set(self.sides)
        self.draw()
        self.focus()

    def enlarge(self, kind, y):
        if not self.stop.is_set() and (kind in self.sides or self.zoom) and y < self.h * 0.65:
            self.zoom = kind
            # 放大浮窗时对称留出空间，松开后精确恢复贴顶预览。
            extra = min(self.w * 2 // 5, self.sides[kind].size[0]) if kind in self.sides else 0
            rect = (preview_rect(self.source.preview, self.w, self.h, side=extra)
                    if extra > self.width else self.preview_rect)
            self.thumb.show(self.source.preview, rect)
            self.draw()

    def snapshot(self, event=None):
        if not self.mirror_sides or (self.once and self.once.is_alive()):
            return
        self.snapshot_note = "正在读当前浮窗…"
        self.events["comment"].clear()
        self.offset["comment"] = 0
        self.draw()
        self.once = threading.Thread(target=read_once, args=(self.queue, self.stop), daemon=True)
        self.once.start()

    def mirror(self, kind, y, pad):
        thumb = self.sides[kind]
        width, height = thumb.size
        source = (0, 0, width, height)
        w = self.width if kind != self.zoom else min(width, self.w * 2 // 5)
        left = 0 if kind == "comment" else self.w - w
        limit = self.h - 5 * pad if self.zoom == kind else int(self.h * 0.64)
        box = fit_rect(source, (left, y, left + w, limit))
        top = y
        bottom = top + box[3] - box[1]
        thumb.show(source, (box[0], top, box[2], bottom))
        return bottom

    def check(self):
        if self.closed:
            return
        try:
            source = find_main()
            if not source or source.hwnd != self.source.hwnd:
                self.close()
                return
            if source.preview != self.source.preview:
                self.source = source
                self.layout()
                self.side_windows = None
            self.sync_sides()
            self.focus()
        except PREVIEW_ERRORS:
            # 枚举和刷新之间源窗口可能已经失效。仅退出看板，不打断控制台收消息。
            self.close()
            return
        self._later(1200, self.check)

    def poll(self):
        changes, control = 0, False
        for msg in event_batch(self.queue):
            if msg is None:
                self.close()
                return
            if isinstance(msg, set):
                self.ready = msg
                self.error = ""
            elif isinstance(msg, tuple):
                rows, note = msg
                now = datetime.now().strftime("%H:%M")
                for row in rows:
                    if row["kind"] == "comment":
                        self.events["comment"].appendleft(dict(row, time=now))
                self.snapshot_note = note or ("单次读取" if self.events["comment"] else "未识别到评论")
            elif isinstance(msg, str):
                self.error = msg
                self.ready.clear()
                self.online = None
            elif msg.get("kind") == "online":
                self.online = msg["count"]
            elif msg.get("kind") == "history":
                self.events, self.online = msg["rows"], msg["online"]
                self.offset = dict.fromkeys(self.events, 0)
            elif msg.get("kind") == "reset":
                self.online = None
                if requests := getattr(self, "requests", None):
                    requests.clear()
                for rows in self.events.values():
                    rows.clear()
                if feed := getattr(self, "feed", None):
                    feed.reset_room()
                self.offset = dict.fromkeys(self.events, 0)
                self.ready.clear()
            else:
                feed = getattr(self, "feed", None)
                record_standalone_event(self.events, msg, getattr(self, "requests", None), offset=self.offset,
                                        fit_songs=feed.fit_songs if feed else None)
                if msg["kind"] == "palette" and feed:
                    feed.art.prefetch(msg["emotes"].values())
            if isinstance(msg, dict) and msg.get("kind") not in ("reset", "history"):
                changes += 1
            else:
                control = True
        if self._refresh.due(changes, force=control):
            self.draw()
            self._refresh.drawn()
        delay = 16 if self.dy else 180
        self._later(delay if self.queue.empty() else 5, self.poll)

    def scroll(self, kind, delta):
        if self.feed:
            self.feed.scroll(kind, delta)
            return
        n = self.offset[kind] + (1 if delta < 0 else -1)
        self.offset[kind] = max(0, min(len(self.events[kind]) - 1, n))
        self.draw()

    def draw(self):
        w, h = self.width, self.h
        if w < 140:
            return
        if self.feed:
            self.feed.draw()
            return
        unit = min(w / 184, h / 580)
        pad = round(14 * unit)
        for kind, c in self.panels.items():
            c.delete("all")
            gift = kind == "gift"

            def label(x, y, text, size, color=ui.TEXT, bold=False, **kw):
                item = c.create_text(x, y, text=text, anchor="nw", fill=color,
                                     font=("Microsoft YaHei UI", -round(size * unit),
                                           "bold" if bold else "normal"), **kw)
                return c.bbox(item)[3]

            y = label(pad, pad, "收到礼物" if gift else "互动评论", 18, bold=True)
            ok = kind in self.ready
            radius = round(2.7 * unit)
            cy = y + round(12 * unit)
            c.create_oval(pad, cy - radius, pad + 2 * radius, cy + radius,
                          fill=ui.OK if ok else ui.WARN, outline="")
            if self.dy:
                status = "直播推送已连接" if ok else "等待直播推送"
            elif self.events_file:
                status = "本机事件文件已连接" if ok else "等待事件文件"
            elif self.web:
                status = "正在读取直播网页" if ok else "等待直播网页"
            else:
                active = "原窗直显 · 按住放大" if self.mirror_sides else "正在识别"
                status = active if ok else "等待浮窗"
            y = label(pad + 4 * radius, y + round(4 * unit),
                      status, 12, ui.MUTED)
            y += pad
            c.create_line(pad, y, w - pad, y, fill=ui.LINE)
            if kind in self.sides:
                y = self.mirror(kind, y + pad, pad) + pad
                if gift and self.zoom != kind:
                    y = label(pad, y, "新增礼物记录", 13, ui.WARN, True) + pad
                    c.create_line(pad, y, w - pad, y, fill=ui.LINE)
                elif not gift and self.snapshot_note:
                    y = label(pad, y, self.snapshot_note, 13, ui.ACCENT, True, width=w-2*pad) + pad
                    c.create_line(pad, y, w - pad, y, fill=ui.LINE)
            items = list(self.events[kind])[self.offset[kind]:]
            if not ok or (not items and (not self.mirror_sides or gift)):
                note = self.error or ("暂无礼物" if gift else "暂无评论")
                if self.mirror_sides and not self.error:
                    note = "等待本机日志更新"
                if not ok and not self.error:
                    note = ("请让浏览器停留在抖音直播间标签页，看板可覆盖浏览器。"
                            if self.web else "请在直播伴侣中打开评论和礼物两个独立浮窗")
                    if self.events_file:
                        note = "等待本机事件文件恢复"
                y = label(pad, y + pad, note, 13, ui.MUTED, width=w - 2 * pad) + pad
            floor = h - round(68 * unit)
            for e in items:
                if y + 5 * pad > floor:
                    break
                y += pad
                if gift:
                    # 浮窗镜像下方的日志没有徽章和礼物图片，也按单行排，保留件数。
                    name = " ".join((e.get("name") or "观众").splitlines())
                    title = " ".join(e["text"].splitlines())
                    item = c.create_text(pad, y, anchor="nw", fill="#FFC0CE",
                                         font=("Microsoft YaHei UI", -round(13 * unit), "bold"),
                                         text=f'{name}  送出{title}  ×{e["count"]}')
                    while c.bbox(item)[2] > w - pad and max(len(name), len(title)) > 2:
                        if len(name) >= len(title):
                            name = name[:len(name)//2] + "…"
                        else:
                            title = title[:len(title)//2] + "…"
                        c.itemconfigure(item, text=f'{name}  送出{title}  ×{e["count"]}')
                    y = c.bbox(item)[3]
                else:
                    body = f'{e.get("name") or "观众"}：{e["text"]}'
                    y = label(pad, y, body, 16, ui.TEXT, True, width=w - 2 * pad)
                y += pad
                c.create_line(pad, y, w - pad, y, fill=ui.LINE)
            c.create_rectangle(0, floor, w, h, fill=ui.BG, outline="")
            if gift or self.mirror_sides:
                c.create_rectangle(pad, floor + pad, w - pad, h - pad, fill=ui.BUTTON,
                                   outline="", tags="action")
                action = "退出看板   Esc" if gift else "单次识别   F2"
                c.create_text(w // 2, (floor + h) // 2, text=action, fill=ui.TEXT,
                              font=("Microsoft YaHei UI", -round(13 * unit)), tags="action")
                c.tag_bind("action", "<Button-1>", self.close if gift else self.snapshot)
            else:
                source = "抖音直播网页" if self.web else "本机文字识别"
                if self.dy:
                    source = "dy-bot · 本机只读"
                label(pad, floor + pad, "dy-bot 转发" if self.events_file else source, 11, ui.MUTED)
                label(pad, floor + pad + round(18 * unit), "滚轮翻看", 11, ui.DIM)

    def close(self, event=None):
        if self.closed:
            return
        self.closed = True
        self.stop.set()
        for timer in self._timers:
            with suppress(tk.TclError):
                self.root.after_cancel(timer)
        self._timers.clear()
        if self.feed:
            with suppress(tk.TclError):
                self.feed.close()
        # 一块失效的缩略图不能妨碍其余资源释放。
        for thumb in (*self.sides.values(), self.thumb):
            with suppress(OSError):
                thumb.close()
        with suppress(tk.TclError):
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="单屏看播，Esc 退出，不改变推流")
    parser.add_argument("--seconds", type=int, default=0, help="限时预览，默认手动退出")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ocr", action="store_true", help="启用互动浮窗文字识别，替代原窗直显与日志")
    modes.add_argument("--web", nargs="?", const="", metavar="房间号",
                       help="仅从当前抖音直播网页读取互动，可指定网页房间号")
    modes.add_argument("--dy", nargs="?", const="", metavar="房间号",
                       help="独立静音网页接收实时评论和礼物，按用户 ID 关联")
    parser.add_argument("--events", metavar="文件", help="配合 --web 房间号，从已有 dy-bot 事件文件读取")
    args = parser.parse_args()
    if args.events and not args.web:
        parser.error("--events 需要 --web 房间号")
    enable_desktop_dpi_awareness()
    dy = None
    if args.dy is not None:
        from pathlib import Path
        import config
        from mate_dy_view import BoardSession
        from mate_requests import standalone_requests
        from mate_review import ReviewLog
        from mate_web import room_number
        room = room_number(args.dy) or args.dy
        if room and not (room.isascii() and room.isdecimal() and len(room) <= 24):
            parser.error("请填写抖音直播网页地址末尾的数字房间号")
        print("请在独立窗口登录并进入本场直播，然后点击右上角的「打开单屏看板」。", flush=True)
        requests = standalone_requests(Path(config.BASE_DIR) / "state_cache.json", config.LIBRARY_JSON, ReviewLog)
        dy = BoardSession(room, requests=requests)
        if not dy.open():
            dy.close()
            return
    try:
        run_monitor(args, dy)
    finally:
        if dy:
            dy.close()


def run_monitor(args, dy=None):
    source = find_main()
    root = tk.Tk()
    if not source:
        root.withdraw()
        messagebox.showinfo("单屏看播", "没有找到直播伴侣预览。请保持主窗口打开、未最小化，再试一次。")
        root.destroy()
        return
    monitor = Monitor(root, source, args.ocr, args.web, args.events, dy)
    if args.seconds > 0:
        root.after(args.seconds * 1000, monitor.close)
    try:
        root.mainloop()
    finally:
        monitor.close()
        monitor.worker.join(timeout=3)
        if monitor.once:
            monitor.once.join(timeout=3)


if __name__ == "__main__":
    main()
