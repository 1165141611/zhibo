"""使用合成日志和内存事件核对看板，不连接直播间。"""

from collections import deque
import json
import os
from pathlib import Path
from queue import SimpleQueue
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mate_dy_view import BoardSession, HostMessages, RoomFeed, bundle, console_event, listen
from mate_events import BoardRefresh
from mate_monitor import Monitor


UID = 2**60 + 1


def chat(mid="a", uid=UID):
    return dict(type="chat", id=mid, user={"id": str(uid), "nickname": "同名观众"},
                content="想听《测试曲》")


def gift(mid="b", uid=UID):
    return dict(type="gift", id=mid, user={"id": uid, "nickname": "同名观众"},
                gift={"id": "10", "name": "测试花", "count": 1, "completed": True})


class RoomFeedTests(unittest.TestCase):
    def test_console_excludes_signed_images_and_internal_metadata(self):
        address = "https://cdn.douyinpic.com/image?sign=temporary"
        item = dict(kind="comment", text="点歌", viewer="abc", pay_level=7,
                    club=dict(name="音乐", level=12, icon=address),
                    badges=[address], pay_icon=address, gift_image=address,
                    emotes={"[图]": address}, prior_gift_groups=2)
        self.assertEqual(console_event(item), dict(kind="comment", text="点歌", viewer="abc",
                         club=dict(name="音乐", level=12), pay_level=7, prior_gift_groups=2))
        self.assertIn("icon", item["club"])

    def test_tray_host_does_not_inherit_detached_console_handles(self):
        with patch("dy_view.build.build", return_value="RoomWindow.exe"), \
                patch("subprocess.CREATE_NO_WINDOW", 0, create=True), \
                patch("subprocess.Popen") as launch:
            listen("", Mock(), Mock())
            options = launch.call_args.kwargs
            self.assertEqual(options["stdin"], subprocess.PIPE)
            self.assertEqual(options["stdout"], subprocess.PIPE)
            self.assertEqual(options["stderr"], subprocess.DEVNULL)

    def test_log_compare_only_final_groups_since_start(self):
        def row(group, when, end=1):
            body = dict(userId=UID, groupId=group, giftId=10, repeatEnd=end, totalCount=1)
            return f"[2026-01-02T{when}.500] [centerConsoleGiftDebug] {json.dumps(body)}\n"

        with TemporaryDirectory() as tmp, patch.dict(os.environ, APPDATA=tmp):
            folder = Path(tmp) / "webcast_mate" / "biz-logs"
            folder.mkdir(parents=True)
            data = (row(10, "11:59:59") + row(20, "12:00:00", 0)
                    + row(30, "12:01:00") * 2 + row(40, "12:02:00"))
            (folder / "test.log").write_text(data, encoding="utf-8")
            feed = RoomFeed("123", "2026-01-02T12:00:00")
            before = feed.event(chat())
            self.assertEqual(before["prior_gift_groups"], 2)
            self.assertFalse(before["both_in_web"])
            self.assertEqual(feed.event(chat("c", UID + 1))["prior_gift_groups"], 0)
            after = feed.event(gift())
            self.assertTrue(after["both_in_web"])
            self.assertEqual(before["viewer"], after["viewer"])
            self.assertNotIn(str(UID), json.dumps([before, after]))
            self.assertIsNone(feed.event(gift()))

    def test_console_keeps_same_account_status_without_board_history(self):
        feed = RoomFeed("123")
        self.assertFalse(feed.event(gift())["both_in_web"])
        self.assertTrue(console_event(feed.event(chat()))["both_in_web"])
        self.assertFalse(feed.event(chat("other", UID + 1))["both_in_web"])
        self.assertNotIn("prior_gift_groups", feed.event(chat("d")))
        self.assertIsNone(feed.event(None))

    def test_gift_never_backfills_status_into_earlier_comments(self):
        feed = RoomFeed("123")
        monitor = Monitor.__new__(Monitor)
        monitor.root, monitor.draw = Mock(), Mock()
        monitor._refresh = BoardRefresh()
        monitor._timers, monitor.closed = set(), False
        monitor.queue, monitor.dy, monitor.offset = SimpleQueue(), True, {}
        monitor.ready = set()
        monitor.events = {"comment": deque(maxlen=80), "gift": deque(maxlen=80)}
        monitor.queue.put("掉线")
        monitor.queue.put({"comment", "gift"})
        for item in (chat(), chat("other", UID + 1), gift()):
            monitor.queue.put(feed.event(item))
        monitor.poll()
        other, same = monitor.events["comment"]
        self.assertEqual(monitor.error, "")
        self.assertFalse(other["both_in_web"])
        self.assertFalse(same["both_in_web"])
        self.assertTrue(monitor.events["gift"][0]["both_in_web"])

    def test_closing_before_board_does_not_open_full_screen(self):
        with patch("mate_dy_view.listen", return_value=None):
            session = BoardSession("123")
            self.assertFalse(session.open())
            session.close()
            self.assertFalse(session.worker.is_alive())

    def test_standalone_keeps_rolling_history_while_waiting_and_hands_off_once(self):
        session = BoardSession("123")
        session._emit(dict(kind="comment", text="旧房间", snapshot=False, is_admin=True))
        session._emit(dict(kind="online", count=99))
        session._status("reset")
        self.assertIsNone(session._online)
        self.assertFalse(any(session._history.values()))
        session._status("connected")
        session._emit(dict(kind="palette", emotes={"[图]": "预热图"}))
        for i in range(1000):
            session._emit(dict(kind="comment", text=str(i), viewer=str(i), source="dy-bot",
                               is_admin=i % 10 == 0, snapshot=False))
            session._emit(dict(kind="gift", viewer=str(i), source="dy-bot", count=1,
                               text="花", snapshot=False))
            session._emit(dict(kind="online", count=i))
        self.assertTrue(session.queue.empty())
        history = session._history
        self.assertEqual([len(rows) for rows in history.values()], [80, 80, 80])
        self.assertEqual(history["admin"][-1]["text"], "200")
        self.assertNotIn("both_in_web", history["admin"][-1])
        session._status("board")
        session._status("board")
        self.assertIsNone(session._history)
        session._emit(dict(kind="comment", text="打开后", snapshot=False))
        self.assertEqual(history["comment"][0]["text"], "999")
        self.assertEqual(session.queue.qsize(), 4)  # 最新连接状态、预热、历史、打开后的评论
        monitor = Monitor.__new__(Monitor)
        monitor.events, monitor.queue = {k: deque() for k in history}, session.queue
        monitor.offset = dict.fromkeys(history, 0)
        monitor.dy, monitor.ready, monitor._refresh = True, set(), BoardRefresh()
        monitor.draw, monitor._later = Mock(), Mock()
        monitor.poll()
        self.assertIs(monitor.events, history)
        self.assertEqual(monitor.online, 999)
        self.assertEqual(history["comment"][0]["text"], "打开后")
        self.assertEqual(history["admin"][0]["text"], "990")
        self.assertEqual(len(history["comment"]), 80)
        monitor.draw.assert_called_once()
        session._status("reset")
        monitor.poll()
        self.assertFalse(any(history.values()))
        self.assertIsNone(monitor.online)

    def test_standalone_coalesces_reconnects_and_palette_until_first_board(self):
        session = BoardSession("123")
        for i in range(12):
            session._status("connected")
            session._emit(dict(kind="palette", emotes={"[旧]": str(i)}))
            session._status("disconnected")
            session._status("reset")
        self.assertFalse(session._warm_icons)
        self.assertIsNone(session._waiting_status)
        session._status("ready")
        session._status("connected")
        session._emit(dict(kind="palette", emotes={f"[{i}]": str(i) for i in range(480)}))
        session._emit(dict(kind="palette", emotes={"[0]": "新签名", "[新]": "新图"}))
        session._emit(dict(kind="online", count=0))
        self.assertTrue(session.queue.empty())
        session._status("board")
        session._status("disconnected")
        session._status("reset")
        session._status("connected")
        session._emit(dict(kind="palette", emotes={"[其他]": "图"}))
        self.assertEqual(session.queue.get_nowait(), {"gift", "comment"})
        icons = session.queue.get_nowait()["emotes"]
        self.assertEqual(len(icons), 480)
        self.assertNotIn("[旧]", icons)
        self.assertNotIn("[1]", icons)
        self.assertEqual(icons["[0]"], "新签名")
        self.assertEqual(icons["[新]"], "新图")
        self.assertEqual(session.queue.get_nowait()["online"], 0)
        self.assertIsInstance(session.queue.get_nowait(), str)
        self.assertEqual(session.queue.get_nowait(), {"kind": "reset"})
        self.assertEqual(session.queue.get_nowait(), {"gift", "comment"})
        self.assertEqual(session.queue.get_nowait()["emotes"], {"[其他]": "图"})
        self.assertTrue(session.queue.empty())

    def test_board_request_and_stop(self):
        def mock_listen(room, emit, status, *, board_stop, commands):
            status("ready")
            status("connected")
            status("board")
            board_stop.wait(timeout=3)

        with patch("mate_dy_view.listen", mock_listen):
            session = BoardSession("123")
            self.assertTrue(session.open())
            self.assertEqual(session.commands.get_nowait(), "board_open")
            session._status("close_board")
            self.assertTrue(session.stop.is_set())
            session.close()
            self.assertFalse(session.worker.is_alive())
            self.assertEqual(session.queue.get_nowait(), {"gift", "comment"})
            self.assertIsNone(session.queue.get_nowait())

    def test_close_standalone_board_after_returning_to_profile(self):
        session = BoardSession("123")
        host = HostMessages("123", Mock(), session._status)
        for status in ("board", "profile", "close_board"):
            host.accept({"status": status})
        self.assertTrue(session.stop.is_set())

    def test_initialization_error_releases_waiter(self):
        def fail(room, emit, status, *, board_stop, commands):
            status("init_error")
            board_stop.wait(timeout=2)

        with patch("mate_dy_view.listen", fail):
            session = BoardSession("123")
            with self.assertRaisesRegex(RuntimeError, "WebView2"):
                session.open()
            self.assertTrue(session.stop.is_set())
            self.assertFalse(session.worker.is_alive())

    def test_no_script_interpolation(self):
        for room in ("../123", "12'; alert(1)", "123/456"):
            with self.assertRaises(ValueError):
                bundle(room)
