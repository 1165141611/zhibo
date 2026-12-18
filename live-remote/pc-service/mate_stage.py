"""Windows 控制台的场控会话。网页按需启动，面板和全屏看板共用一份本机互动记录。"""

from contextlib import suppress
import logging
from queue import SimpleQueue
import threading
import tkinter as tk
import traceback

from mate_events import BoardRefresh, board_history, comment_rows, event_batch
from mate_requests import DEFAULT_FLY_THRESHOLD, GiftRequests, RequestRules
from pending_songs import RemovePending
from song_vote import (DEFAULT_EXCLUSIONS, DEFAULT_GIFT_THRESHOLD, MAX_GIFT_THRESHOLD,
                       SongVote, VoteCommand, exclusion_terms)


_LOG = logging.getLogger(__name__)
_HINTS = {
    "idle": "开播后刷新个人主页，点头像进直播间",
    "starting": "正在打开抖音个人主页…",
    "profile": "登录后刷新个人主页，点头像进直播间",
    "room": "已进入直播间，等待互动推送",
    "connected": "送礼点歌请查看看板右下方",
    "disconnected": "等待重连，可刷新网页再试",
    "stopping": "正在关闭网页…",
    "error": "网页启动失败，请检查 WebView2",
}


class SingingProtection:
    """本机偏好由 Tk 修改。收消息的线程只读不可变的词表和播放器回报。"""

    def __init__(self, is_playing=None, settings=None):
        self._is_playing = is_playing or (lambda: False)
        settings = settings if isinstance(settings, dict) else {}
        self.rules = RequestRules()
        self.configure(settings.get("enabled"), settings.get("words"),
                       exclusions=settings.get("exclusions"), gift_threshold=settings.get("gift_threshold"),
                       gift_display_threshold=settings.get("gift_display_threshold"),
                       fly_threshold=settings.get("fly_threshold"))

    def configure(self, enabled, words, *, exclusions=None, gift_threshold=None, gift_display_threshold=None,
                  fly_threshold=None):
        # 保存首次输入的写法。忽略空行、重复词和旧缓存中的无效值。
        unique = {}
        if isinstance(words, (list, tuple)):
            for word in words:
                if isinstance(word, str) and (word := word.strip()):
                    unique.setdefault(word.casefold(), word)
        self.words = tuple(unique.values())
        self.enabled = enabled is True
        self._terms = tuple(unique) if self.enabled else None
        terms = self.rules.exclusions
        if exclusions is not None:
            terms = exclusion_terms(exclusions if isinstance(exclusions, (list, tuple)) else DEFAULT_EXCLUSIONS)

        def threshold(value, current, default):
            if value is None:
                return current
            return value if type(value) is int and 0 <= value <= MAX_GIFT_THRESHOLD else default

        self.rules = RequestRules(
            watch=tuple(unique.items()), exclusions=terms,
            threshold=threshold(gift_threshold, self.gift_threshold, DEFAULT_GIFT_THRESHOLD),
            display_threshold=threshold(gift_display_threshold, self.gift_display_threshold, 0),
            fly_threshold=threshold(fly_threshold, self.fly_threshold, DEFAULT_FLY_THRESHOLD),
        )

    @property
    def exclusions(self):
        return tuple(word for _, word in self.rules.exclusions)

    @property
    def gift_threshold(self):
        return self.rules.threshold

    @property
    def gift_display_threshold(self):
        return self.rules.display_threshold

    @property
    def fly_threshold(self):
        return self.rules.fly_threshold

    def settings(self):
        return {"enabled": self.enabled, "words": list(self.words),
                "exclusions": list(self.exclusions), "gift_threshold": self.gift_threshold,
                "gift_display_threshold": self.gift_display_threshold, "fly_threshold": self.fly_threshold}

    def active_terms(self):
        # None 表示当前未保护，空元组表示仅隐藏人数。
        terms = self._terms
        return terms if terms is not None and self._is_playing() else None

    @staticmethod
    def matches(item, terms):
        if not terms or item["kind"] != "comment":
            return False
        text = item.get("text", "").casefold()
        return any(word in text for word in terms)


def _collect(inbox, commands, stop, protection=None, fly=None):
    """工作线程只传递状态和匿名化消息，不访问 Tk 对象。"""
    def emit(item):
        if fly is not None and item["kind"] == "gift":
            # 不让积压的旧礼物在关闭再打开飘屏后补播。工作线程只读开关版本号。
            item["_fly_generation"] = fly.generation
        # 队列积压可能跨过开唱、暂停或改词。只保留接收瞬间的不可变词表引用。
        if protection is not None and item["kind"] in ("comment", "gift"):
            item["_request_rules"] = protection.rules
            if item["kind"] == "comment":
                item["_terms_at_receipt"] = protection.active_terms()
        inbox.put(item)

    try:
        from mate_dy_view import listen
        listen("", emit, inbox.put, board_stop=stop, commands=commands)
    except Exception as exc:
        # 异常参数可能含网页地址或消息内容，只保留类型、错误码和调用位置。
        _LOG.warning("场控窗口运行失败：%s，系统错误码 %s\n%s", type(exc).__name__,
                     getattr(exc, "winerror", None) or getattr(exc, "errno", None) or "-",
                     "".join(traceback.format_tb(exc.__traceback__)).rstrip())
        inbox.put("init_error")
    finally:
        # 原生窗口的 X 也会让 listen 返回。此时命令线程可能仍在等待队列。
        stop.set()
        inbox.put(None)


class StageControl:
    def __init__(self, owner, on_state, protection=None, votes=None, *, review_factory=None, fly=None, pending=None):
        self.owner = owner
        self.on_state = on_state
        self.protection = protection or SingingProtection()
        self._gift_display_threshold = self.protection.gift_display_threshold
        self.votes = votes
        self.fly = fly
        self._active_terms = None
        self.phase = "idle"
        self.hint = ""
        self.history = board_history(dy=True)
        self.requests = GiftRequests(votes or SongVote(None, None), review_factory, pending=pending)
        self.history["request"] = self.requests.rows
        self._refresh = BoardRefresh()
        self.comments = self.gifts = 0
        self.online = None
        self._worker = self._timer = self.board = None
        self._art = None
        self._commands = SimpleQueue()
        self._last = None
        self._closed = False

    def _publish(self):
        state = dict(phase=self.phase, hint=self.hint or _HINTS[self.phase], board_open=self.board is not None)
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
                if self.votes:
                    self.votes.inbox = self._inbox
                if self.requests.pending:
                    self.requests.pending.inbox = self._inbox
                self._stop = threading.Event()
                self._worker = threading.Thread(target=_collect, daemon=True, name="dy-stage",
                                                args=(self._inbox, self._commands, self._stop, self.protection, self.fly))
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
            self._finish_session()
        self._publish()

    def _close_board(self):
        """只关闭预览，网页仍继续接收互动。Esc 已关闭时不重复销毁。"""
        self._refresh = BoardRefresh()
        board, self.board = self.board, None
        if board is not None and not board.closed:
            board.close()

    def _clear(self):
        if self.fly is not None:
            self.fly.connect(False)
        self._close_board()
        self.requests.clear()
        if self.votes:
            self.votes.flush()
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
                self._sync_protection()
                window = tk.Toplevel(self.owner._root())
                self.board = Monitor(window, source, history=self.history,
                                     pinned_windows=self.owner.pinned_windows, art=self._art, online=self.online,
                                     song_vote=self.votes.board if self.votes else None,
                                     gift_display_threshold=self.protection.gift_display_threshold,
                                     hide_online=self._active_terms is not None)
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
        """按序更新会话。返回本条互动是否需要重新绘制，控制消息另行处理。"""
        if item is None:
            if self.votes:
                self.votes.inbox = None
            if self.requests.pending:
                self.requests.pending.inbox = None
            self._clear()
            self._release_art()
            self._worker = None
            if self.phase != "error":
                self.phase, self.hint = "idle", ""
            return
        if self.phase in ("stopping", "error"):
            return
        if isinstance(item, RemovePending):
            self.requests.remove(item.token)
        elif isinstance(item, VoteCommand):
            self.votes.apply(item)
        elif isinstance(item, dict):
            rules = item.pop("_request_rules", self.protection.rules)
            if item["kind"] == "gift":
                generation = item.pop("_fly_generation", None)
                if self._art and self.fly and self.fly.enabled and not item.get("gift_image"):
                    # 仅有名称的礼物也与看板共用唯一图标，费用仍须由推送或 ID 确认。
                    from mate_feed import gift_icon_url
                    if url := gift_icon_url(item):
                        item["gift_image"] = url
            offset = self.board.offset if self.board else None
            if item["kind"] == "online":
                if self.phase != "connected" or self.online == item["count"]:
                    return False
                self.online = item["count"]
                return True
            if item["kind"] == "comment":
                active = self.protection.active_terms()
                received = item.pop("_terms_at_receipt", active)
                blocked = self.protection.matches(item, received)
                fit = self.board.feed.fit_songs if self.board and not self.board.closed else None
                if not self.requests.comment(item, blocked=blocked, rules=rules, offset=offset, fit_songs=fit):
                    return False
                if received != active and self.protection.matches(item, active):
                    item["_hidden"] = True
            from mate_monitor import record_event
            record_event(self.history, item, offset=offset,
                         gift_display_threshold=self.protection.gift_display_threshold)
            if self._art:
                if item["kind"] == "palette":
                    self._art.prefetch(item["emotes"].values())
                else:
                    urls = [*item.get("emotes", {}).values(), *item.get("badges", ())]
                    if item.get("gift_image"):
                        urls.insert(0, item["gift_image"])
                    if urls:
                        self._art.prefetch(urls, priority=True)
            if item["kind"] == "gift":
                gift = self.history["gift"][0]
                self.requests.gift(gift, rules, added=item["count"])
                self.gifts += item["count"]
                if self.fly is not None:
                    self.fly.gift(gift, added=item["count"], threshold=rules.fly_threshold,
                                  generation=self.fly.generation if generation is None else generation)
            elif item["kind"] == "comment":
                self.comments += 1
            return True
        elif item == "reset":
            self._clear()
        elif item == "board":
            self._show_board()
        elif item == "close_board":
            self._close_board()
        elif item == "init_error":
            self.phase, self.hint = "error", ""
            self._clear()
            self._stop.set()
        elif item in ("room", "ready", "connected", "profile", "not_in_room", "disconnected"):
            if item == "room":
                # HostMessages 新建房间的 DyEvents 时发出，同房重连和开关看板均不重复读目录。
                from mate_feed import reset_gift_icons
                reset_gift_icons()
            self.phase = {"not_in_room": "profile", "ready": "room"}.get(item, item)
            if self.votes:
                self.votes.connect(self.phase == "connected")
            if self.fly is not None:
                self.fly.connect(self.phase == "connected")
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
            self._close_board()
        changes, control = 0, False
        for item in event_batch(self._inbox):
            if self._receive(item):
                changes += 1
            elif not isinstance(item, dict):
                control = True
            if item is None:
                break
        # 飘屏随网页会话逐批发送，与看板是否打开和绘制节奏无关。
        if self.fly is not None:
            self.fly.flush(self._art)
        # 只合并互动绘制，保护、连接状态和投票指令仍逐批同步。
        self.refresh_board(control, interactions=changes)
        self._publish()

    def _sync_protection(self):
        terms = self.protection.active_terms()
        if terms == self._active_terms:
            return False
        self._active_terms = terms
        # 开唱前已有的评论只临时隐藏。切换保护或修改词表时才重查，保留点歌等原始记录。
        for row in comment_rows(self.history):
            if self.protection.matches(row, terms):
                row["_hidden"] = True
            else:
                row.pop("_hidden", None)
        return True

    def refresh_board(self, changed=False, *, interactions=0):
        """没有新互动时也要响应开唱、暂停、结束以及保护设置的变化。"""
        changed = self._sync_protection() or changed
        # 显示门槛始终按最新设置重筛历史。点歌门槛仍按礼物到达时的规则处理。
        if self._gift_display_threshold != self.protection.gift_display_threshold:
            self._gift_display_threshold = self.protection.gift_display_threshold
            if self.board:
                self.board.offset["gift"] = 0
            changed = True
        if self.votes:
            # 榜单发布独立计时。连刷时让票数随下一个互动帧一起画，遥控命令仍立即刷新。
            if self.votes.flush() and not interactions:
                changed = True
        if self.board and not self.board.closed and self._refresh.due(interactions, force=changed):
            from mate_monitor import PREVIEW_ERRORS
            connected = self.phase == "connected"
            self.board.ready = {"gift", "comment"} if connected else set()
            self.board.online = self.online if connected else None
            self.board.hide_online = self._active_terms is not None
            self.board.gift_display_threshold = self._gift_display_threshold
            if self.votes:
                self.board.song_vote = self.votes.board
            self.board.error = "" if connected else _HINTS[self.phase]
            try:
                self.board.draw()
                self._refresh.drawn()
            except PREVIEW_ERRORS:
                self._preview_failed()
        self.requests.flush()

    def _finish_session(self):
        """以收件队列中的标记划定本场终点。只处理终点前的互动，不再打开看板或排歌。"""
        if self.votes:
            self.votes.inbox = None
        if self.requests.pending:
            self.requests.pending.inbox = None
        # 收尾时仍可能遇到排队的「已连接」及礼物，只做本场统计与复盘。
        fly = self.fly
        if fly is not None:
            fly.connect(False)
            self.fly = None
        try:
            if self._worker is None or self.phase == "stopping":
                return
            end = object()
            self._inbox.put(end)
            self._stop.set()
            self._close_board()
            self._release_art()
            while (item := self._inbox.get_nowait()) is not end:
                if item == "board" or (isinstance(item, VoteCommand) and item.action == "schedule"):
                    continue
                self._receive(item)
                if item is None:
                    break
        finally:
            self.fly = fly
            if self._worker is not None and self.phase != "error":
                self.phase, self.hint = "stopping", ""
            self._clear()
            self._release_art()

    def close(self):
        """面板销毁时才退出。常规隐藏、切换页面和收成悬浮球不影响看播。"""
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self.owner.after_cancel(self._timer)
            self._timer = None
        self._finish_session()
