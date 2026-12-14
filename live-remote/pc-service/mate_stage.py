"""Windows 控制台的场控会话。网页按需启动，面板和全屏看板共用一份本机互动记录。"""

from collections import deque
from contextlib import suppress
import logging
from queue import Empty, SimpleQueue
import threading
import tkinter as tk


_LOG = logging.getLogger(__name__)
_HINTS = {
    "idle": "开播后刷新个人主页，点头像进直播间",
    "starting": "正在打开抖音个人主页…",
    "profile": "登录后刷新个人主页，点头像进直播间",
    "room": "已进入直播间，等待互动推送",
    "connected": "按用户 ID 标出送礼观众的点歌",
    "disconnected": "等待重连，可刷新网页再试",
    "stopping": "正在关闭网页…",
    "error": "网页启动失败，请检查 WebView2",
}


def _collect(inbox, commands, stop):
    """工作线程只传递状态和匿名化消息，不访问 Tk 对象。"""
    try:
        from mate_dy_view import listen
        listen("", inbox.put, inbox.put, board_stop=stop, commands=commands)
    except Exception as exc:
        _LOG.warning("场控窗口运行失败：%s，系统错误码 %s", type(exc).__name__,
                     getattr(exc, "winerror", None) or getattr(exc, "errno", None) or "-")
        inbox.put("init_error")
    finally:
        # 原生窗口的 X 也会让 listen 返回。此时命令线程可能仍在等待队列。
        stop.set()
        inbox.put(None)


class StageControl:
    def __init__(self, owner, on_state):
        self.owner = owner
        self.on_state = on_state
        self.phase = "idle"
        self.hint = ""
        self.history = {"comment": deque(maxlen=80), "gift": deque(maxlen=80)}
        self.comments = self.gifts = 0
        self.online = None
        self._worker = self._timer = self.board = None
        self._art = None
        self._commands = SimpleQueue()
        self._last = None
        self._closed = False

    def _publish(self):
        state = dict(phase=self.phase, hint=self.hint or _HINTS[self.phase],
                     comments=self.comments, gifts=self.gifts, board_open=self.board is not None)
        if state != self._last and not self._closed:
            if self._worker and state["board_open"] != bool(self._last and self._last["board_open"]):
                self._commands.put("board_open" if state["board_open"] else "board_closed")
            self._last = state
            self.on_state(state)

    def action(self, command):
        if self._closed or self.phase == "stopping":
            return
        if command == "open":
            if self._worker is None:
                from mate_art import ArtCache
                # 预热和看板使用同一份图片。收起、重开看板无需重新下载。
                self._art = ArtCache(self.owner._root(), None)
                self.phase, self.hint = "starting", ""
                self._inbox, self._commands = SimpleQueue(), SimpleQueue()
                self._stop = threading.Event()
                self._worker = threading.Thread(target=_collect, daemon=True, name="dy-stage",
                                                args=(self._inbox, self._commands, self._stop))
                self._worker.start()
                self._timer = self.owner.after(100, self._poll)
            else:
                self._commands.put("show")
        elif command == "refresh" and self._worker:
            self.hint = ""
            self._commands.put("refresh")
        elif command == "board":
            # 面板按钮直接切换。网页窗口会根据已确认的状态发出明确的打开或关闭指令。
            if self.board is not None:
                self._close_board()
            elif self._worker is not None:
                self._show_board()
        elif command == "stop" and self._worker:
            self.phase, self.hint = "stopping", ""
            self._clear()
            self._stop.set()
        self._publish()

    def _close_board(self):
        """只关闭预览，网页仍继续接收互动。Esc 已关闭时不重复销毁。"""
        board, self.board = self.board, None
        if board is not None and not board.closed:
            board.close()

    def _clear(self):
        self._close_board()
        for rows in self.history.values():
            rows.clear()
        self.comments = self.gifts = 0
        self.online = None

    def _release_art(self):
        if self._art:
            self._art.close()
            self._art = None

    def _show_board(self):
        from mate_source import find_main
        from mate_monitor import Monitor, PREVIEW_ERRORS
        window = None
        try:
            if self.board and not self.board.closed:
                window = self.board.root
                window.deiconify()
            else:
                self.board = None
                if self.phase != "connected":
                    return
                source = find_main()
                if not source:
                    self.hint = "请打开直播伴侣，保持主窗口未最小化"
                    return
                window = tk.Toplevel(self.owner._root())
                self.board = Monitor(window, source, history=self.history,
                                     pinned_windows=self.owner.pinned_windows, art=self._art, online=self.online)
            window.lift()
            window.focus_force()
            self.board.focus()
            self.hint = ""
        except PREVIEW_ERRORS:
            if self.board is None and window is not None:
                with suppress(tk.TclError):
                    if window.winfo_exists():
                        window.destroy()
            self._preview_failed()

    def _preview_failed(self):
        _LOG.warning("直播预览不可用", exc_info=True)
        self._close_board()
        self.hint = "预览暂时不可用，请检查直播伴侣"

    def _receive(self, item):
        if item is None:
            self._clear()
            self._release_art()
            self._worker = None
            if self.phase != "error":
                self.phase, self.hint = "idle", ""
            return
        if self.phase in ("stopping", "error"):
            return
        if isinstance(item, dict):
            if item["kind"] == "online":
                if self.phase == "connected":
                    self.online = item["count"]
                return
            from mate_monitor import record_event
            column = record_event(self.history, item)
            if self._art:
                if item["kind"] == "palette":
                    self._art.prefetch(item["emotes"].values())
                else:
                    urls = [*item.get("emotes", {}).values(), *item.get("badges", ())]
                    if item.get("gift_image"):
                        urls.append(item["gift_image"])
                    if urls:
                        self._art.prefetch(urls, priority=True)
            if not column:
                return
            if item["kind"] == "gift":
                self.gifts += item["count"]
            elif item["kind"] == "comment":
                self.comments += 1
            if self.board:
                self.board.offset[column] = 0
        elif item == "reset":
            self._clear()
        elif item == "board":
            self._show_board()
        elif item == "close_board":
            self._close_board()
        elif item == "init_error":
            self.phase, self.hint = "error", ""
            self._stop.set()
        elif item in ("room", "ready", "connected", "profile", "not_in_room", "disconnected"):
            self.phase = {"not_in_room": "profile", "ready": "room"}.get(item, item)
            if self.phase != "connected":
                self.online = None
            self.hint = ""

    def _poll(self):
        self._timer = None
        if self._closed:
            return
        try:
            self._drain()
        finally:
            # 单条消息或临时窗口异常不能永久中断后续轮询。
            if self._worker is not None and not self._closed:
                delay = 16 if self.board else 50 if self.phase == "connected" else 100
                self._timer = self.owner.after(delay if self._inbox.empty() else 5, self._poll)

    def _drain(self):
        if self.board and self.board.closed:
            self.board = None
        changed = False
        # 每次限制处理数量，密集互动时仍留出时间响应切页和关闭按钮。
        for _ in range(256):
            try:
                item = self._inbox.get_nowait()
            except Empty:
                break
            self._receive(item)
            changed = True
            if item is None:
                break
        if changed and self.board:
            from mate_monitor import PREVIEW_ERRORS
            connected = self.phase == "connected"
            self.board.ready = {"gift", "comment"} if connected else set()
            self.board.online = self.online if connected else None
            self.board.error = "" if connected else _HINTS[self.phase]
            try:
                self.board.draw()
            except PREVIEW_ERRORS:
                self._preview_failed()
        self._publish()

    def close(self):
        """面板销毁时才退出。常规隐藏、切换页面和收成悬浮球不影响看播。"""
        self._closed = True
        if self._timer is not None:
            self.owner.after_cancel(self._timer)
            self._timer = None
        if self._worker is not None:
            self._stop.set()
        self._clear()
        self._release_art()
