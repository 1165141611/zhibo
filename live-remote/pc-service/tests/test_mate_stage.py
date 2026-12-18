"""控制台场控会话。只使用合成事件，不启动服务、浏览器或直播。"""
import io
from queue import SimpleQueue
import threading
import unittest
from unittest.mock import Mock, call, patch

import win32gui

from mate_dy_view import HostMessages, _control_window
from mate_stage import SingingProtection, StageControl, _collect


def room(n):
    return {"status": "room", "room": n}


def chat(mid="c", content="想听《测试曲》"):
    return dict(event=dict(id=mid, type="chat", content=content,
                           user=dict(id="987654321098765432", nickname="听众")))


def gift():
    return dict(event=dict(id="g", type="gift", gift=dict(name="测试花", count=3),
                           user=dict(id="987654321098765432", nickname="听众")))


def admin_comment(text):
    return dict(kind="comment", source="dy-bot", is_admin=True, viewer="a", name="听众",
                text=text, snapshot=False)


class ProfileFlow(unittest.TestCase):
    def setUp(self):
        self.events, self.states = [], []
        self.flow = HostMessages("", self.events.append, self.states.append)

    def test_starts_unbound_and_requires_trusted_room(self):
        for obj in [chat(), {"status": "profile"}, {"status": "connected"}, {"status": "board"},
                    room("a"), room(123), room("../"), room("１"), room("1"*25), dict(room("1"), **chat()), gift()]:
            self.flow.accept(obj)
        self.assertFalse(self.events)
        self.assertNotIn("connected", self.states)
        self.assertNotIn("board", self.states)
        for obj in [room("123"), {"status": "connected"}, chat(), room("123"), gift()]:
            self.flow.accept(obj)
        self.assertTrue(self.events[-1]["both_in_web"])
        self.assertEqual(len(self.events), 2)
        self.assertEqual(self.states.count("room"), 1)

    def test_profile_and_changed_room_reset_dedup_and_identity(self):
        for obj in [room("123"), chat(), gift(), room("124"), chat(), {"status": "profile"},
                    gift(), room("124"), chat()]:
            self.flow.accept(obj)
        self.assertEqual(len(self.events), 4)
        self.assertEqual(len({e["viewer"] for e in self.events}), 3)
        self.assertEqual([e["both_in_web"] for e in self.events], [False, True, False, False])
        self.assertEqual(self.states.count("reset"), 2)

    def test_numbered_mode_is_still_locked(self):
        fixed = HostMessages("123", self.events.append, self.states.append)
        for obj in [room("999"), gift(), room("123"), chat()]:
            fixed.accept(obj)
        self.assertEqual([e["kind"] for e in self.events], ["comment"])

    def test_command_pipe_only_writes_known_commands(self):
        class Output(io.BytesIO):
            def close(self):
                self.done = True
        pipe = Output()
        commands = SimpleQueue()
        for command in ("show", "profile", "refresh", "profile\nboard", "board", "other",
                        "board_open", "board_closed"):
            commands.put(command)
        stopped = Mock()
        stopped.is_set.side_effect = lambda: commands.empty()
        _control_window(pipe, stopped, commands)
        self.assertEqual(pipe.getvalue(), b"show\nprofile\nrefresh\nboard\nboard_open\nboard_closed\n")
        self.assertTrue(pipe.done)

    def test_native_window_exit_also_stops_command_reader(self):
        pipe, stop = io.BytesIO(), threading.Event()
        inbox, commands = SimpleQueue(), SimpleQueue()
        reader = threading.Thread(target=_control_window, args=(pipe, stop, commands), daemon=True)
        reader.start()
        try:
            with patch("mate_dy_view.listen", return_value=None):
                _collect(inbox, commands, stop)
            self.assertIsNone(inbox.get_nowait())
            self.assertTrue(stop.is_set())
            reader.join(timeout=2)
            self.assertFalse(reader.is_alive())
            self.assertTrue(pipe.closed)
        finally:
            stop.set()
            reader.join(timeout=2)


class GiftFlyFlow(unittest.TestCase):
    def setUp(self):
        self.fly = Mock(enabled=True, generation=4)
        self.stage = StageControl(Mock(), Mock(), fly=self.fly)
        self.addCleanup(self.stage.close)
        self.stage._inbox = SimpleQueue()

    def test_merged_rows_reach_fly_once_per_increment_without_board_or_gift_visibility(self):
        stage = self.stage
        stage.protection.configure(True, ["屏蔽"], gift_threshold=30, gift_display_threshold=100,
                                   fly_threshold=20)
        stream = HostMessages("123", stage._inbox.put, stage._inbox.put, update_images=True)
        stream.accept(dict(status="connected"))
        recorded = []

        def capture(row, **options):
            self.assertIs(row, stage.history["gift"][0])
            recorded.append((row["count"], options))

        self.fly.gift.side_effect = capture
        with patch("mate_dy_view.monotonic", return_value=120):
            for i, count in enumerate((20, 21, 21, 28)):
                stream.accept(dict(event=dict(
                    type="gift", id=str(i + 1), user=dict(id="8", nickname="甲"),
                    gift=dict(id="11", name="小礼物", count=count, diamondCount=1,
                              groupId="23", completed=False))))
        stage._drain()
        self.assertIsNone(stage.board)
        self.assertEqual(stage.gifts, 28)
        self.assertEqual(len(stage.history["gift"]), 1)
        self.assertFalse(stage.requests._current)
        self.assertEqual(recorded, [(total, dict(added=delta, threshold=20, generation=4))
                                    for total, delta in [(20, 20), (21, 1), (28, 7)]])
        self.fly.flush.assert_called_once_with(stage._art)
        self.assertEqual(self.fly.connect.call_args, call(True))

    def test_name_only_icon_is_prepared_for_fly_before_board_opens(self):
        self.stage._art = Mock()
        url = "https://p3.douyinpic.com/heart.png"
        with patch("mate_feed._gift_icons", return_value={"小心心": url}):
            self.stage._receive(dict(kind="gift", viewer="8", name="甲", text="小心心", count=1,
                                     source="dy-bot", snapshot=False))
        self.stage._art.prefetch.assert_called_once_with([url], priority=True)
        gift = self.fly.gift.call_args.args[0]
        self.assertEqual(gift["gift_image"], url)
        self.assertNotIn("unit_price", gift)

    def test_only_new_room_refreshes_name_only_icon_before_opening_board(self):
        from mate_feed import reset_gift_icons
        self.addCleanup(reset_gift_icons)
        self.stage._art = Mock()
        stream = HostMessages("", self.stage._inbox.put, self.stage._inbox.put, update_images=True)
        url = "https://p3.douyinpic.com/gift-a.png"
        rows = [dict(name="礼物甲", icon_url=url)]

        def send(room, mid):
            stream.accept(dict(status="room", room=room))
            stream.accept(dict(status="connected"))
            stream.accept(dict(event=dict(type="gift", id=mid, user=dict(id="8", nickname="甲"),
                                         gift=dict(name="礼物甲", count=1))))
            self.stage._drain()
            return self.stage.history["gift"][0].get("gift_image")

        with patch("mate_gifts.catalog_rows", return_value=rows) as read:
            self.assertEqual(send("123", "1"), url)
            rows.append(dict(name="礼物甲", icon_url="https://p3.douyinpic.com/gift-b.png"))
            stream.accept(dict(status="disconnected"))
            self.assertEqual(send("123", "2"), url)
            read.assert_called_once_with()
            self.assertIsNone(send("456", "3"))
            self.assertEqual(read.call_count, 2)

    def test_queued_gift_keeps_receipt_threshold_and_switch_version(self):
        def listen(room, emit, status, **kwargs):
            status("connected")
            emit(dict(kind="gift", name="甲", viewer="8", text="礼物", count=11, gift_id="2",
                      source="dy-bot", unit_price=2, snapshot=False))

        stage = self.stage
        stage.protection.configure(False, [], fly_threshold=14)
        with patch("mate_dy_view.listen", side_effect=listen):
            _collect(stage._inbox, SimpleQueue(), threading.Event(), stage.protection, self.fly)
        stage.protection.configure(False, [], fly_threshold=111)
        self.fly.generation += 2
        for _ in range(2):
            stage._receive(stage._inbox.get_nowait())
        row, = stage.history["gift"]
        self.fly.gift.assert_called_once_with(row, added=11, threshold=14, generation=4)
        self.assertNotIn("_fly_generation", row)
        self.assertNotIn("_request_rules", row)
        self.assertEqual(stage.requests._current["8"]["amount"], 22)
        self.assertEqual(stage.gifts, 11)
        stage._drain()
        self.assertEqual(self.fly.connect.call_args, call(False))

    def test_page_transitions_disconnect_fly_not_board_hide_or_reopen(self):
        stage = self.stage
        stage._receive("connected")
        stage.board = Mock(closed=False)
        stage._receive("close_board")
        self.fly.connect.assert_called_once_with(True)
        for state in ("disconnected", "ready", "connected", "reset", "room", "connected", "profile"):
            stage._receive(state)
            self.assertEqual(self.fly.connect.call_args, call(state == "connected"))
        stage._receive("connected")
        stage._worker, stage._stop = Mock(), threading.Event()
        stage._inbox.put("connected")
        stage._inbox.put(dict(kind="gift", viewer="8", name="甲", text="礼物", count=1,
                              source="dy-bot", unit_price=23, snapshot=False))
        self.fly.reset_mock()
        stage.action("stop")
        self.assertTrue(stage._stop.is_set())
        self.assertEqual(self.fly.connect.call_args, call(False))
        self.assertNotIn(call(True), self.fly.connect.call_args_list)
        self.fly.gift.assert_not_called()
        self.fly.flush.assert_not_called()


class ProtectionFlow(unittest.TestCase):
    def setUp(self):
        self.playing = threading.Event()
        self.protection = SingingProtection(self.playing.is_set)
        stage = self.stage = StageControl(Mock(), Mock(), self.protection)
        self.addCleanup(stage.close)
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        self.stream = HostMessages("123", stage._inbox.put, stage._inbox.put, update_images=True)
        self.stream.accept(dict(status="connected"))
        self.board = stage.board = Mock(closed=False, offset={})
        self.rows = stage.history["comment"]

    def test_busy_batches_yield_and_idle_flushes_even_after_blocked_messages(self):
        stage = self.stage
        with patch("mate_events.monotonic", return_value=100) as clock:
            stage._poll()
            self.board.draw.reset_mock()
            for i in range(1100):
                stage._inbox.put(admin_comment(str(i)))
            clock.return_value += .1
            stage._poll()
            self.assertEqual(stage.comments, 512)
            self.assertEqual(stage.owner.after.call_args.args[0], 5)
            self.board.draw.assert_called_once()
            stage._poll()
            stage._poll()
            self.board.draw.assert_called_once()
            self.assertEqual(stage.comments, 1100)
            self.assertEqual([row["text"] for row in self.rows], list(map(str, range(1099, 1019, -1))))
            self.assertIs(self.rows[0], stage.history["admin"][0])
            stage._inbox.put(dict(admin_comment("不显示"), _terms_at_receipt=("不显示",)))
            stage._poll()
            self.assertEqual(self.board.draw.call_count, 2)
            stage._poll()
            self.assertEqual(self.board.draw.call_count, 2)
            self.assertEqual(stage.comments, 1100)

    def test_time_budget_and_immediate_protection_and_disconnect_during_flood(self):
        stage = self.stage
        self.protection.configure(True, ["测试"])
        stage._poll()
        for _ in range(64):
            stage._inbox.put(admin_comment("测试"))
        with patch("mate_events.monotonic", side_effect=[100, 100.006, 100.006]):
            stage._poll()
        self.assertEqual(stage.comments, 16)
        self.playing.set()
        self.board.draw.reset_mock()
        with patch("mate_events.monotonic", return_value=100.01):
            stage._poll()
            self.board.draw.assert_called_once()
            self.assertTrue(self.board.hide_online)
            self.assertTrue(all(row["_hidden"] for row in self.rows))
            self.assertEqual(stage.comments, 16)
            for _ in range(10):
                stage._inbox.put(admin_comment("正常"))
            stage._inbox.put("disconnected")
            stage._poll()
            self.assertEqual(len(self.rows), 26)
            self.assertEqual(self.board.ready, set())
            self.assertEqual(self.board.draw.call_count, 2)

    def test_idle_polls_refresh_existing_rows_and_latest_count_without_new_chat(self):
        self.protection.configure(True, ["测试"])
        self.stream.accept(chat())
        self.stream.accept(dict(event=dict(type="online", count=12)))
        self.stage._poll()
        self.assertFalse(self.board.hide_online)
        self.playing.set()
        self.stage._poll()
        self.assertTrue(self.board.hide_online)
        self.assertTrue(self.rows[0].get("_hidden"))
        self.board.draw.reset_mock()
        self.stage._poll()
        self.board.draw.assert_not_called()
        self.stream.accept(dict(event=dict(type="online", count=0)))
        self.stream.accept(chat("blocked"))
        self.stage._poll()
        self.playing.clear()
        self.stage._poll()
        self.assertFalse(self.board.hide_online)
        self.assertEqual(self.board.online, 0)
        self.assertEqual(len(self.rows), 1)
        self.assertFalse(self.rows[0].get("_hidden"))
        self.stream.accept(chat("paused"))
        self.stage._poll()
        self.assertEqual(len(self.rows), 2)

    def test_toggle_empty_words_and_live_edits_only_affect_comment_body(self):
        self.playing.set()
        self.stage._poll()
        self.assertFalse(self.board.hide_online)
        self.protection.configure(True, [])
        self.stream.accept(chat("a", "新歌 Live 版"))
        self.stage._poll()
        self.assertTrue(self.board.hide_online)
        self.assertEqual(len(self.rows), 1)
        self.protection.configure(True, [" live ", "听众", "测试花", "点赞", "关注"])
        self.stage.refresh_board()
        self.assertTrue(self.rows[0].get("_hidden"))
        self.board.offset["comment"] = 33
        self.stream.accept(chat("b", "来首 LIVE 吧"))
        self.stage._poll()
        self.assertEqual(self.board.offset["comment"], 33)
        user = chat()["event"]["user"]
        for packet in (chat("c"), gift(), dict(event=dict(type="like", id="l", like={"count": 2}, user=user)),
                       dict(event=dict(type="follow", id="f", user=user))):
            self.stream.accept(packet)
        self.stage._poll()
        self.assertEqual([row["kind"] for row in self.rows], ["follow", "like", "comment", "comment"])
        self.assertNotIn("both_in_web", self.rows[2])
        self.assertEqual(self.rows[2]["song"], "测试曲")
        self.assertEqual(self.stage.history["gift"][0]["count"], 3)
        self.protection.configure(False, self.protection.words)
        self.stage.refresh_board()
        self.assertFalse(self.board.hide_online)
        self.assertFalse(any(row.get("_hidden") for row in self.rows))
        self.stream.accept(chat("d", "Live"))
        self.stage._poll()
        self.assertEqual(self.rows[0]["text"], "Live")

    def test_reopen_during_song_uses_protected_first_frame_and_filters_while_closed(self):
        self.protection.configure(True, ["测试"])
        self.playing.set()
        self.board.closed = True
        self.stream.accept(chat("blocked"))
        self.stream.accept(chat("ok", "好听"))
        self.stream.accept(dict(event=dict(type="online", count=42)))
        self.stage._poll()
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            monitor.return_value.closed = False
            self.stage.action("board")
            self.assertTrue(monitor.call_args.kwargs["hide_online"])
            self.assertEqual(monitor.call_args.kwargs["online"], 42)
        self.assertEqual([row["text"] for row in self.rows], ["好听"])

    def test_admin_history_follows_protection_and_survives_board_reopen_until_reset(self):
        self.protection.configure(True, ["测试"])
        self.stage._receive(admin_comment("测试一"))
        for _ in range(80):  # 原评论已被刷出左栏
            self.stage._receive(dict(kind="comment", text="好听", snapshot=False))
        self.board.closed = True
        self.playing.set()
        self.stage._poll()
        self.stage._receive(admin_comment("测试二"))
        self.stage._receive(admin_comment("继续"))
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            monitor.return_value.closed = False
            self.stage.action("board")
            rows = monitor.call_args.kwargs["history"]["admin"]
            self.assertEqual([r["text"] for r in rows if not r.get("_hidden")], ["继续"])
        self.stage.board.offset = {"admin": 20, "comment": 10}
        self.stage._receive(admin_comment("测试三"))
        self.assertEqual(self.stage.board.offset, {"admin": 20, "comment": 10})
        self.playing.clear()
        self.stage._poll()
        self.assertEqual([r["text"] for r in rows if not r.get("_hidden")], ["继续", "测试一"])
        self.stage._receive("reset")
        self.assertFalse(rows)

    def test_backlog_keeps_receipt_time_rules_across_pause_and_resume(self):
        self.protection.configure(True, ["测试"])

        def listen(room_id, emit, status, **kwargs):
            stream = HostMessages("123", emit, status)
            self.playing.set()
            stream.accept(chat("during", "测试一"))
            self.playing.clear()
            stream.accept(chat("after", "测试二"))

        inbox = SimpleQueue()
        with patch("mate_dy_view.listen", side_effect=listen):
            _collect(inbox, SimpleQueue(), threading.Event(), self.protection)
        self.assertEqual(inbox.get_nowait(), "room")
        # 演唱中收到的命中评论，暂停后才消费也不保留。
        self.stage._receive(inbox.get_nowait())
        self.assertFalse(self.rows)
        # 暂停时收到的命中评论，下一首开唱后才消费，仍可在停唱后翻回。
        self.playing.set()
        self.stage._poll()
        self.stage._receive(inbox.get_nowait())
        self.stage._poll()
        self.assertTrue(self.rows[0].get("_hidden"))
        self.playing.clear()
        self.stage._poll()
        self.assertEqual([row["text"] for row in self.rows], ["测试二"])
        self.assertFalse(self.rows[0].get("_hidden"))


class StageFlow(unittest.TestCase):
    def setUp(self):
        self.notify = Mock()
        self.panel = Mock()
        self.control = StageControl(self.panel, self.notify)
        self.addCleanup(self.control.close)

    def test_admin_comments_also_stay_on_left_and_count_once(self):
        stage = self.control
        stage.board = Mock(closed=False, offset={"comment": 10, "admin": 20, "gift": 30})
        for kind in ("like", "follow", "gift"):
            stage._receive(dict(admin_comment("互动"), kind=kind, count=1))
        for invalid in (False, "false", 1):
            stage._receive(dict(admin_comment("普通评论"), is_admin=invalid))
        self.assertFalse(stage.history["admin"])
        self.assertEqual(stage.board.offset["admin"], 20)
        stage.board.offset.update(comment=10, gift=30)
        stage._receive(admin_comment("收到"))
        self.assertEqual(stage.board.offset, {"comment": 10, "admin": 20, "gift": 30})
        self.assertEqual(stage.history["comment"][0]["text"], "收到")
        self.assertEqual(stage.history["admin"][0]["text"], "收到")
        self.assertEqual((stage.comments, stage.gifts), (4, 1))
        for i in range(80):
            stage._receive(admin_comment(str(i)))
        self.assertEqual([r["text"] for r in stage.history["admin"]], [str(i) for i in reversed(range(80))])

    def test_admin_request_after_left_rollover_updates_only_on_emotes(self):
        stage = self.control
        stage._receive(dict(admin_comment("点歌 测试曲[比心]"), song="测试曲"))
        for _ in range(80):
            stage._receive(dict(kind="comment", text="好听", snapshot=False))
        stage.board = Mock(closed=False, offset={"comment": 10, "admin": 20, "gift": 30})
        icons = {"[比心]": "https://p3-pc-sign.douyinpic.com/img/emote.png"}
        stage._receive(dict(kind="emotes", emotes=icons))
        stage._receive(dict(kind="gift", source="dy-bot", viewer="a", text="测试花", count=1, snapshot=False))
        row, = stage.history["admin"]
        self.assertEqual(row["emotes"], icons)
        self.assertNotIn("both_in_web", row)
        self.assertEqual(stage.board.offset, {"comment": 10, "admin": 20, "gift": 0})

    def test_source_vanishes_then_messages_continue_and_board_reopens(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        stage.phase = "connected"
        stage._inbox.put("board")
        stage._inbox.put(dict(kind="comment", name="观众", snapshot=False))
        with patch("mate_source.find_main", side_effect=win32gui.error(1400, "EnumWindows", "无效窗口")), \
                self.assertLogs("mate_stage", level="WARNING"):
            stage._poll()
        self.assertEqual(stage.comments, 1)
        self.assertIsNone(stage.board)
        self.assertIn("直播伴侣", stage.hint)
        self.assertFalse(stage._stop.is_set())
        self.assertIs(stage._timer, self.panel.after.return_value)
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            monitor.return_value.closed = False
            stage._inbox.put("board")
            self.panel.after.call_args.args[1]()
            self.assertIs(stage.board, monitor.return_value)
            self.assertEqual(stage.comments, 1)

    def test_failure_after_construction_releases_monitor_and_keeps_history(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        stage.phase = "connected"
        for method in ("focus", "draw"):
            board = Mock(closed=False, offset={})
            getattr(board, method).side_effect = OSError("失效窗口")
            with self.subTest(method=method), patch("mate_source.find_main", return_value=Mock()), \
                    patch("mate_stage.tk.Toplevel"), patch("mate_monitor.Monitor", return_value=board), \
                    self.assertLogs("mate_stage", level="WARNING"):
                stage._inbox.put("board")
                stage._inbox.put(dict(kind="gift", name="听众", count=1, snapshot=False))
                stage._poll()
                board.close.assert_called_once()
                self.assertIsNone(stage.board)
                self.assertFalse(stage._stop.is_set())
        self.assertEqual(stage.gifts, 2)
        self.assertEqual(len(stage.history["gift"]), 2)

    def test_unexpected_callback_error_does_not_cancel_next_tick(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        self.notify.side_effect = RuntimeError("测试回调异常")
        with self.assertRaises(RuntimeError):
            stage._poll()
        self.assertIs(stage._timer, self.panel.after.return_value)
        self.notify.side_effect = None
        stage._inbox.put("connected")
        self.panel.after.call_args.args[1]()
        self.assertEqual(stage.phase, "connected")

    def test_online_count_survives_board_reopen_but_not_disconnect_or_new_room(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        stream = HostMessages("", stage._inbox.put, stage._inbox.put, update_images=True)

        def online(value):
            stream.accept(dict(event=dict(type="online", count=value)))
            stage._poll()

        online(99)
        self.assertIsNone(stage.online)
        stream.accept(room("123"))
        stream.accept(dict(status="connected"))
        online(0)
        self.assertEqual(stage.online, 0)
        for wrong in [True, -1, "5", 3.5, 2**33, None]:
            online(wrong)
            self.assertEqual(stage.online, 0)
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            monitor.return_value.closed = False
            stage.action("board")
            self.assertEqual(monitor.call_args.kwargs["online"], 0)
            stage.board.offset = {"comment": 33, "gift": 44}
            online(2)
            self.assertEqual(stage.board.online, 2)
            self.assertEqual(stage.board.offset, {"comment": 33, "gift": 44})
            stage.action("board")
            online(3)
            stage.action("board")
            self.assertEqual(monitor.call_args.kwargs["online"], 3)
            stream.accept(dict(status="disconnected"))
            online(99)
            self.assertIsNone(stage.board.online)
            stream.accept(dict(status="connected"))
            online(12)
            self.assertEqual(stage.board.online, 12)
            stream.accept(room("234"))
            stage._poll()
            self.assertIsNone(stage.online)
        self.assertFalse(any(stage.history.values()))
        self.assertEqual((stage.comments, stage.gifts), (0, 0))

    def test_discount_gifts_merge_adjacent_in_gift_column_only_and_keep_true_count(self):
        stage = self.control
        stream = HostMessages("123", stage._receive, stage._receive, update_images=True)
        rows = stage.history["gift"]

        def send(mid, price=8, gid="x", uid="a", count=1):
            event = dict(type="gift", id=mid, user=dict(id=uid, nickname="同名"),
                         gift=dict(id=gid, name="同款", count=count, diamondCount=price, completed=True))
            stream.accept(dict(event=event))

        with patch("mate_dy_view.monotonic", return_value=100) as clock:
            send("1")
            stream.accept(chat())
            clock.return_value += 3
            send("2", count=2)
            send("2", count=2)
            clock.return_value += 2
            send("3")
            self.assertEqual([r["count"] for r in rows], [4])
            self.assertEqual(stage.gifts, 4)
            clock.return_value += 3.01
            send("4")
            send("5", gid="y")
            send("6", uid="b", gid="y")
            send("7")
            self.assertEqual(len(rows), 5)
            for unit in (9, 10, None):
                send(f"a{unit}", unit)
                send(f"b{unit}", unit)
            self.assertEqual(len(rows), 11)
            for i in range(2):
                send(f"anon{i}", uid=None)
                send(f"anon{i}b", uid=None)
            self.assertEqual(len(rows), 15)
            send("free1", price=0)
            send("free2", price=0)
            self.assertEqual(rows[0]["count"], 2)
            self.assertEqual(sum(r["count"] for r in rows), stage.gifts)
            self.assertEqual(stage.comments, 1)

    def test_activity_goes_only_to_left_column_without_changing_counts_or_matching_gifts(self):
        stage = self.control
        stream = HostMessages("123", stage._receive, stage._receive, update_images=True)
        stage.board = Mock(closed=False, offset={"comment": 45, "gift": 50})
        user = chat()["event"]["user"]
        like = dict(event=dict(type="like", id="a", like={"count": 2, "total": 888}, user=user))
        follow = dict(event=dict(type="follow", id="b", user=user))
        for packet in (like, like, follow, follow):
            stream.accept(packet)
        self.assertEqual((stage.comments, stage.gifts), (0, 0))
        self.assertEqual(stage.board.offset, {"comment": 45, "gift": 50})
        self.assertFalse(stage.history["gift"])
        new, older = stage.history["comment"]
        self.assertEqual((new["kind"], new["text"], new["song"]), ("follow", "关注了主播", ""))
        self.assertEqual((older["kind"], older["text"], older["count"]), ("like", "为主播点赞", 2))
        stream.accept(gift())
        self.assertIsNone(stream.stream.types)
        self.assertNotIn("both_in_web", stage.history["gift"][0])
        self.assertNotIn("both_in_web", new)
        stream.accept(chat())
        self.assertNotIn("both_in_web", stage.history["comment"][0])
        self.assertEqual(stage.history["comment"][0]["viewer"], stage.history["gift"][0]["viewer"])
        self.assertEqual((stage.comments, stage.gifts), (1, 3))
        cli = Mock()
        other = HostMessages("123", cli, Mock())
        other.accept(like)
        other.accept(follow)
        cli.assert_not_called()

    def test_merge_only_adjacent_likes_of_same_known_viewer_within_three_seconds(self):
        stage = self.control
        stream = HostMessages("123", stage._receive, stage._receive, update_images=True)
        rows = stage.history["comment"]

        def send(mid, uid, count=1):
            stream.accept(dict(event=dict(type="like", id=mid, user=dict(id=uid, nickname="同名"),
                                          like=dict(count=count))))
        with patch("mate_monitor.monotonic", return_value=100) as clock:
            send("like-1", 5, 2)
            send("like-2", 5, 3)
            self.assertEqual([r["count"] for r in rows], [5])
            clock.return_value += 4
            send("like-3", 5)
            send("like-4", 6)
            stream.accept(chat())
            send("like-5", 6)
            send("like-6", None)
            send("like-7", None)
        self.assertEqual([r["count"] for r in rows], [1, 1, 1, 0, 1, 1, 5])
        self.assertEqual(stage.comments, 1)
        stream.accept(dict(status="profile"))
        self.assertFalse(rows)

    def test_late_images_patch_only_matching_rows_no_counter_or_scroll_change(self):
        stage = self.control
        stream = HostMessages("123", stage._receive, stage._receive, update_images=True)
        stage.board = Mock(closed=False, offset={})
        row = chat()
        row["event"]["content"] = "想听《成都》[比心]"
        stream.accept(row)
        stream.accept(chat("two"))
        stream.accept(gift())
        stage.board.offset["comment"] = 45
        url = "https://p3-pc-sign.douyinpic.com/img/emote.png"
        update = dict(event=dict(type="emotes", emotes=[
            dict(text="[比心]", image=url), dict(text="成都", image=url),
            dict(text="[看]", image="https://localhost/no")]))
        stream.accept(update)
        stream.accept(update)
        other, original = stage.history["comment"]
        self.assertEqual(original["emotes"], {"[比心]": url})
        self.assertNotIn("emotes", other)
        self.assertNotIn("both_in_web", original)
        self.assertEqual((stage.comments, stage.gifts), (2, 3))
        self.assertEqual(stage.board.offset["comment"], 45)
        cli = Mock()
        HostMessages("123", cli, Mock()).accept(update)
        cli.assert_not_called()

    def test_no_duplicate_browser_actions_counts_and_stop(self):
        stage = self.control
        sent = threading.Event()

        def listen(number, emit, status, *, board_stop, commands):
            self.assertEqual(number, "")
            flow = HostMessages(number, emit, status)
            for obj in [{"status": "profile"}, room("123"), {"status": "connected"}, chat(), gift()]:
                flow.accept(obj)
            sent.set()
            board_stop.wait(5)

        with patch("mate_dy_view.listen", side_effect=listen) as launch:
            stage.action("open")
            self.assertTrue(sent.wait(3))
            stage._poll()
            self.assertEqual((stage.phase, stage.comments, stage.gifts), ("connected", 1, 3))
            self.assertFalse(stage.history["comment"][0]["both_in_web"])
            self.assertTrue(stage.history["gift"][0]["both_in_web"])
            stage.action("open")
            stage.action("refresh")
            self.assertEqual(stage._commands.get_nowait(), "show")
            self.assertEqual(stage._commands.get_nowait(), "refresh")
            launch.assert_called_once()
            with patch("mate_source.find_main", return_value=None):
                stage.action("board")
            self.assertIn("直播伴侣", stage.hint)
            self.assertFalse(stage._stop.is_set())
            stage.action("stop")
            stage._worker.join(2)
            stage._poll()
            self.assertEqual(stage.phase, "idle")
            self.assertFalse(stage.history["comment"])
            self.assertEqual((stage.comments, stage.gifts), (0, 0))

    def test_esc_keeps_session_and_profile_return_clears_history(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        stage.phase = "connected"
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor") as monitor:
            monitor.return_value.closed = False
            stage.action("board")
            stage._inbox.put("board")
            stage._poll()
            monitor.assert_called_once()
            self.assertIs(monitor.call_args.kwargs["history"], stage.history)
            self.assertIs(monitor.call_args.kwargs["pinned_windows"], self.panel.pinned_windows)
            self.assertEqual(monitor.return_value.focus.call_count, 2)
            self.assertTrue(self.notify.call_args.args[0]["board_open"])
            self.assertEqual(stage._commands.get_nowait(), "board_open")
            monitor.return_value.closed = True
            stage._poll()
            self.assertFalse(self.notify.call_args.args[0]["board_open"])
            self.assertEqual(stage._commands.get_nowait(), "board_closed")
            monitor.return_value.close.assert_not_called()
            self.assertFalse(stage._stop.is_set())
            self.assertIsNone(stage.board)
            stage._inbox.put({"kind": "comment", "name": "观众", "snapshot": False})
            stage._poll()
            self.assertEqual(stage.comments, 1)
            stage._inbox.put("reset")
            stage._inbox.put("profile")
            stage._poll()
            self.assertEqual((stage.phase, stage.comments), ("profile", 0))

    def test_panel_closes_only_board_and_collects_until_reopened(self):
        stage = self.control
        worker = Mock()
        stage._worker, stage._stop, stage._inbox = worker, threading.Event(), SimpleQueue()
        stage.phase = "connected"
        stage._receive(dict(kind="comment", name="观众", snapshot=False))
        stage._receive(dict(kind="gift", name="观众", count=3, snapshot=False))
        first, second = Mock(closed=False), Mock(closed=False)
        with patch("mate_source.find_main", return_value=Mock()), patch("mate_stage.tk.Toplevel"), \
                patch("mate_monitor.Monitor", side_effect=[first, second]) as monitor:
            stage.action("board")
            stage._receive("disconnected")
            stage.action("board")
            first.close.assert_called_once_with()
            self.assertIsNone(stage.board)
            self.assertFalse(self.notify.call_args.args[0]["board_open"])
            self.assertFalse(stage._stop.is_set())
            self.assertIs(stage._worker, worker)
            self.assertEqual((stage.comments, stage.gifts), (1, 3))
            stage.action("board")
            self.assertIsNone(stage.board)
            stage._receive("connected")
            stage._receive(dict(kind="comment", name="新观众", snapshot=False))
            stage.action("board")
            self.assertIs(stage.board, second)
            self.assertIs(monitor.call_args.kwargs["history"], stage.history)
            self.assertEqual([r["name"] for r in stage.history["comment"]], ["新观众", "观众"])
            self.assertEqual(stage.history["gift"][0]["count"], 3)
            self.assertEqual((stage.comments, stage.gifts), (2, 3))
            stage.action("board")
            second.close.assert_called_once_with()

    def test_init_failure_does_not_leave_running_state(self):
        with patch("mate_dy_view.listen", side_effect=RuntimeError("private-payload")):
            with self.assertLogs("mate_stage", level="WARNING") as logs:
                self.control.action("open")
                self.control._worker.join(2)
                self.control._poll()
            self.assertIn("RuntimeError", logs.output[0])
            self.assertIn("_collect", logs.output[0])
            self.assertNotIn("private-payload", logs.output[0])
            self.assertEqual(self.control.phase, "error")
            self.assertIsNone(self.control._worker)

    def test_web_close_ack_is_idempotent(self):
        stage = self.control
        stage._worker, stage._stop, stage._inbox = Mock(), threading.Event(), SimpleQueue()
        stage.phase = "connected"
        stage.board = board = Mock(closed=False, offset={})
        stage._publish()
        stream = HostMessages("", stage._inbox.put, stage._inbox.put)
        for obj in (room("123"), {"status": "connected"}, chat(), {"status": "close_board"},
                    {"status": "close_board"}, gift()):
            stream.accept(obj)
        stage._poll()
        board.close.assert_called_once()
        self.assertFalse(stage._stop.is_set())
        self.assertEqual((stage.comments, stage.gifts), (1, 3))
        self.assertEqual(stage._commands.get_nowait(), "board_open")
        self.assertEqual(stage._commands.get_nowait(), "board_closed")
