"""合成送礼、点歌和复盘。所有日志、缓存及歌单均放入临时目录。"""

import json
from pathlib import Path
from queue import SimpleQueue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mate_dy_view import BoardSession, HostMessages
from mate_events import BoardRefresh, gift_visible
from mate_monitor import Monitor
from mate_requests import standalone_requests
from mate_review import ReviewLog
from mate_stage import SingingProtection, StageControl, _collect
from song_vote import SongVote, VoteCommand, ballot


def gift(price, viewer="甲", **extra):
    return dict(kind="gift", name="同名", viewer=viewer, text="测试花", gift_id="1",
                source="dy-bot", snapshot=False, count=1, unit_price=price) | extra


def chat(text, viewer="甲", **extra):
    return dict(kind="comment", viewer=viewer, name="同名", text=text, snapshot=False, source="dy-bot") | extra


class Requests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.votes = SongVote(Mock(), Mock())
        self.votes.catalog = ballot(enumerate(("成都", "南方姑娘", "晴天", "晴天娃娃", "A+B")))
        self.playing = False
        self.protection = SingingProtection(lambda: self.playing)
        self.stage = StageControl(Mock(), Mock(), self.protection, self.votes,
                                  review_factory=lambda: ReviewLog(self.folder))
        self.addCleanup(self.stage.close)
        self.receive = self.stage._receive
        self.receive("connected")
        self.rows = self.stage.history["request"]

    def reviews(self):
        self.stage.close()
        return [json.loads(line) for p in self.folder.glob("*.log")
                for line in p.read_text(encoding="utf-8").splitlines()]

    def vote(self, action):
        self.stage.refresh_board()
        self.receive(VoteCommand(action, self.votes.remote["token"]))

    def test_exit_drains_pending_gifts_and_requests_without_opening_window_or_scheduling(self):
        self.vote("show")
        self.receive(chat("成都", _vote_id=b"vote"))
        self.vote("lock")
        self.stage.refresh_board()
        self.assertTrue(self.votes.locked)
        stage = self.stage
        stage._inbox, stage._worker, stage._stop = SimpleQueue(), Mock(), threading.Event()
        for item in ("board", VoteCommand("schedule", self.votes.remote["token"]), gift(21), chat("晴天")):
            stage._inbox.put(item)
        with patch.object(stage, "_show_board") as show:
            records = self.reviews()
        show.assert_not_called()
        self.votes._schedule.assert_not_called()
        self.assertTrue(stage._stop.is_set())
        self.assertIsNone(self.votes.inbox)
        self.assertEqual([r["歌名"] for r in records], ["成都", "晴天"])
        self.assertEqual(records[-1]["抖币"], 21)
        self.assertTrue(stage._inbox.empty())

    def test_stop_drains_only_messages_before_cutoff(self):
        stage = self.stage
        stage._inbox, stage._worker, stage._stop = SimpleQueue(), Mock(), Mock()
        stage._inbox.put(chat("成都"))
        stage._stop.set.side_effect = lambda: stage._inbox.put(chat("晴天"))
        stage.action("stop")
        self.assertEqual(stage.phase, "stopping")
        stage._inbox.put(None)
        stage._poll()
        self.assertEqual(stage.phase, "idle")
        self.assertEqual([r["歌名"] for r in self.reviews()], ["成都"])

    def test_only_subsequent_requests_by_known_giver_above_strict_threshold(self):
        self.receive(chat("成都"))
        for price in (0, None, 9, 20):
            self.receive(gift(price))
            self.receive(chat("晴天"))
        self.receive(gift(25, snapshot=True))
        self.receive(gift(25, source="ocr"))
        self.receive(gift(25, viewer=""))
        self.receive(chat("晴天", viewer=""))
        self.receive(chat("晴天"))
        self.receive(gift(21))
        self.receive(chat("晴天", viewer="乙"))
        self.receive(chat("晴天", source="ocr"))
        self.receive(chat("晴天", snapshot=True))
        self.receive(chat("想听歌单外的歌曲"))
        self.assertFalse(self.rows)
        self.receive(chat("想听晴天娃娃和成都", is_admin=True))
        self.receive(chat("ａ ＋ Ｂ"))
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.rows[0]["songs"], ["晴天娃娃", "A+B"])
        self.assertEqual(self.rows[0]["amount"], 21)
        self.assertEqual(self.rows[0]["donor"].total, 9 + 20 + 21)
        self.assertFalse(self.votes._total)

    def test_pending_gift_waits_for_first_valid_request_before_allocating_row(self):
        self.receive(gift(7, count=3, _gift_at=1, name="送礼时昵称"))
        self.receive(gift(7, _gift_at=2))
        self.receive(chat("不听成都"))
        pending = self.stage.requests._current["甲"]
        self.assertNotIn("songs", pending)
        self.assertNotIn("donor", pending)
        self.assertFalse(self.rows)
        self.receive(chat("想听成都", name=""))
        entry, = self.rows
        self.assertEqual(entry["name"], "送礼时昵称")
        self.assertEqual((entry["kind"], entry["songs"]), ("request", ["成都"]))
        self.assertEqual((entry["count"], entry["amount"], entry["donor"].total), (4, 28, 28))

    def test_display_threshold_tracks_merged_rows_without_affecting_requests(self):
        board = self.stage.board = Mock(closed=False, offset={"gift": 0, "comment": 31})
        self.protection.configure(False, [], gift_display_threshold=10, gift_threshold=20)
        self.stage.refresh_board()
        board.draw.assert_called_once()
        self.assertEqual(board.gift_display_threshold, 10)
        board.offset["gift"] = 55
        gifts = self.stage.history["gift"]
        for at, count in enumerate((6, 4)):
            self.receive(gift(1, count=count, _gift_at=at))
            self.assertFalse(gift_visible(gifts[0], board.gift_display_threshold))
            self.assertEqual(board.offset["gift"], 55)
        self.receive(chat("成都"))
        self.receive(gift(1, _gift_at=2))
        self.assertTrue(gift_visible(gifts[0], board.gift_display_threshold))
        self.assertEqual(gifts[0]["count"], 11)
        self.assertEqual(board.offset, {"gift": 0, "comment": 31})
        self.receive(chat("晴天"))
        self.assertFalse(self.rows)

        # 顺序反过来，礼物仍隐藏时必须照常开单，累计抖币和件数也要包含所有增量。
        board.draw.reset_mock()
        self.protection.configure(False, [], gift_display_threshold=50)
        self.stage.refresh_board()
        board.draw.assert_called_once()
        self.receive(gift(1, count=10, _gift_at=3))
        self.receive(chat("成都"))
        self.receive(gift(1, count=2, _gift_at=4))
        self.receive(chat("晴天"))
        self.assertEqual(len(gifts), 1)
        self.assertFalse(gift_visible(gifts[0], board.gift_display_threshold))
        self.assertEqual(self.stage.gifts, 23)
        row, = self.rows
        self.assertEqual(row["songs"], ["成都", "晴天"])
        self.assertEqual((row["amount"], row["donor"].total), (23, 23))
        self.protection.configure(True, ["不看"], gift_display_threshold=0)
        self.stage.refresh_board()
        self.assertTrue(gift_visible(gifts[0], board.gift_display_threshold))
        self.assertIs(self.rows[0], row)
        self.assertEqual(self.protection.gift_threshold, 20)

    def test_bad_or_absent_display_setting_keeps_free_and_unknown_gifts(self):
        for value in (None, True, "10", 0.1, -1, 10**12):
            saved = SingingProtection(settings={"gift_display_threshold": value, "gift_threshold": 6,
                                                "fly_threshold": value})
            self.assertEqual(saved.gift_display_threshold, 0)
            self.assertEqual(saved.gift_threshold, 6)
            self.assertEqual(saved.fly_threshold, 20)
        for unit in (None, 0, True, "1"):
            self.assertTrue(gift_visible(gift(unit, count=30), 0))
            self.assertFalse(gift_visible(gift(unit, count=30), 10))

    def test_session_total_updates_all_lists_by_account_without_changing_single_gift(self):
        self.receive(gift(12, count=2))
        self.receive(chat("成都"))
        first = self.rows[0]
        self.receive(gift(35, viewer="乙"))
        self.receive(chat("晴天", viewer="乙"))
        other = self.rows[1]
        self.assertIsNot(first, other)
        self.assertEqual(first["name"], other["name"])
        self.receive(gift(31))
        # 没有新点歌时，上一份清单也应立即显示新累计值。
        self.assertEqual(first["donor"].total, 55)
        self.receive(chat("南方姑娘"))
        self.receive(gift(2, count=3))
        self.assertEqual([r["amount"] for r in self.rows], [24, 35, 31])
        self.assertEqual([r["donor"].total for r in self.rows], [61, 35, 61])
        self.assertEqual([r["抖币"] for r in self.reviews()], [24, 35, 31])

    def test_identity_tracks_latest_valid_request_comment_in_each_list(self):
        self.receive(gift(21, pay_level=2))
        self.receive(chat("成都", pay_level=16, is_admin=True, club={"level": 5}))
        first = self.rows[0]
        self.receive(chat("不听晴天", pay_level=17))
        self.assertEqual(first["pay_level"], 16)
        self.assertTrue(first["is_admin"])
        self.receive(chat("南方姑娘", pay_level=18))
        self.assertEqual(first["pay_level"], 18)
        self.assertFalse(first.get("is_admin"))
        self.assertFalse(first.get("club"))
        self.receive(gift(22))
        self.receive(chat("晴天", pay_level=19, is_admin=True))
        self.assertEqual([r["pay_level"] for r in self.rows], [18, 19])
        self.assertFalse(first.get("is_admin"))

    def test_full_request_stays_in_place_while_votes_logs_and_amounts_continue(self):
        from functools import partial
        from mate_feed import _request_lines

        self.vote("show")
        board = self.stage.board = Mock(closed=False, offset={"request": 0})
        board.feed.fit_songs = partial(_request_lines, Mock(measure=len), 6)
        self.receive(gift(7, count=3, _gift_at=1))
        for i in range(3):
            self.receive(chat("成都", _vote_id=i+1, pay_level=23))
        first, = self.rows
        self.assertEqual(first["text"], "成都\n成都...")
        self.assertEqual(first["songs"], ["成都", "成都"])
        self.receive(gift(7, _gift_at=2))
        self.assertEqual((first["amount"], first["donor"].total), (28, 28))
        self.receive(gift(33, viewer="乙"))
        self.receive(chat("晴天", viewer="乙", _vote_id=4))
        board.offset["request"] = 75
        self.receive(chat("南方姑娘", _vote_id=5, pay_level=25))
        self.assertIs(self.rows[0], first)
        self.assertEqual(board.offset["request"], 75)
        self.assertEqual(first["pay_level"], 23)
        self.assertEqual(self.stage.history["comment"][0]["text"], "南方姑娘")
        self.assertEqual(self.votes._total, 5)

        self.receive("close_board")
        self.receive(chat("晴天", _vote_id=6))
        self.assertIs(self.rows[0], first)
        self.assertEqual(first["songs"], ["成都", "成都"])
        self.receive(gift(23))
        self.receive(chat("晴天", _vote_id=7))
        self.assertEqual(self.rows[-1]["songs"], ["晴天"])
        self.assertEqual((self.rows[-1]["amount"], first["donor"].total), (23, 51))
        records = self.reviews()
        self.assertEqual([r["送礼清单"] for r in records], [1, 1, 1, 2, 1, 1, 3])
        self.assertEqual(records[4]["原评论"], "南方姑娘")
        self.assertTrue(records[4]["计票"])

    def test_before_first_board_pending_songs_are_bounded(self):
        self.receive(gift(21))
        self.receive(chat("晴天"))
        for _ in range(120):
            self.receive(chat("成都"))
        entry, = self.rows
        self.assertEqual(entry["songs"][0], "晴天")
        self.assertTrue(entry["truncated"])
        self.assertLess(len(entry["songs"]), 120)
        self.assertEqual(self.stage.comments, 121)
        self.assertEqual(len(self.reviews()), 121)

    def test_merged_amount_crosses_threshold_and_later_independent_gift_starts_new_list(self):
        self.receive(gift(7, count=2, _gift_at=1))
        self.receive(chat("成都"))
        self.assertFalse(self.rows)
        self.receive(gift(7, _gift_at=4))
        self.receive(chat("晴天"))
        first = self.rows[0]
        self.assertEqual(first["amount"], 21)
        self.receive(gift(7, _gift_at=5))
        self.receive(chat("成都"))
        self.assertEqual((first["amount"], first["count"]), (28, 4))
        self.assertEqual(first["donor"].total, 28)
        self.receive(gift(7, count=3, _gift_at=8.1))
        self.assertEqual(len(self.rows), 1)
        self.receive(chat("南方姑娘"))
        self.receive(gift(1))
        self.receive(chat("成都"))
        self.assertEqual([r["songs"] for r in self.rows], [["晴天", "成都"], ["南方姑娘", "成都"]])
        self.assertEqual([r["送礼清单"] for r in self.reviews() if "送礼清单" in r], [1, 1, 2, 2])

    def test_real_packets_and_duplicate_comments_after_short_cache_rollover(self):
        self.enterContext(patch("mate_gifts.catalog_rows", return_value=[]))
        base = "https://p3-webcast.douyinpic.com/static/"
        self.enterContext(patch("mate_dy_events._is_admin_badge", lambda url: url == base + "admin.png"))
        host = HostMessages("123", self.receive, self.receive, update_images=True)
        host.accept({"status": "connected"})
        self.vote("show")
        user = dict(id="1234567890", nickname="保密昵称", isAdmin=True, payLevel=23,
                    payIcon=base + "grade.png", badges=[base + s for s in ("grade.png", "fans.png", "admin.png")],
                    fansClub=dict(level=12, name="测试团", icon=base + "fans.png"))
        for i, count in enumerate((2, 3, 3, 5)):
            host.accept(dict(event=dict(type="gift", id=f"g{i}", user=user,
                                       gift=dict(id="42", name="测试花", diamondCount=7,
                                                 groupId="1234", completed=False, count=count))))
        for _ in range(2):
            host.stream.feed._seen.clear()
            for i, text in enumerate(("不想听成都", "南方姑娘", "成都", "成都", "成都", "成都")):
                host.accept(dict(event=dict(type="chat", id=f"c{i}", user=user, content=text)))
        self.assertEqual(self.stage.gifts, 5)
        self.assertEqual(self.rows[0]["amount"], 35)
        self.assertEqual(self.rows[0]["donor"].total, 35)
        for key in ("pay_level", "pay_icon", "badges", "club", "is_admin", "admin_badge"):
            self.assertEqual(self.rows[0][key], self.stage.history["comment"][0][key])
        self.assertEqual(self.rows[0]["songs"], ["南方姑娘"] + ["成都"] * 4)
        self.assertEqual(self.votes._total, 4)
        self.assertEqual(self.stage.comments, 6)
        self.assertEqual(len(self.stage.history["admin"]), 6)
        self.assertEqual(self.stage.history["admin"][-1]["text"], "不想听成都")
        viewer = self.stage.history["comment"][0]["viewer"]
        records = self.reviews()
        self.assertEqual(len(records), 6)
        self.assertNotIn(user["nickname"], str(records))
        self.assertNotIn(user["id"], str(records))
        self.assertNotIn(base, str(records))
        self.assertNotIn(user["fansClub"]["name"], str(records))
        self.assertNotIn(viewer, str(records))
        self.assertEqual([r["计票"] for r in records], [False, True, True, True, True, False])
        self.assertFalse(records[0].get("送礼清单"))
        self.assertNotIn("保密昵称", str(self.votes._snapshot()))

    def test_exclusions_protection_and_review_are_independent(self):
        self.vote("show")
        self.receive(gift(31))
        self.protection.configure(True, ["测试屏蔽"])
        for i, text in enumerate(("不听成都", "不 喜 欢南方姑娘", "不要唱成都，想听晴天")):
            self.receive(chat(text, _vote_id=i+1, song="成都"))
        self.assertFalse(self.rows)
        self.assertFalse(any(r["song"] for r in self.stage.history["comment"]))
        self.playing = True
        self.receive(chat("测试屏蔽晴天", _vote_id=4))
        self.playing = False
        self.receive(chat("测试屏蔽晴天", _vote_id=4))
        self.receive(chat("测试屏蔽", _vote_id=5))
        self.receive(chat("无关内容", _vote_id=6))
        self.assertFalse(self.rows)
        self.assertEqual(self.stage.comments, 5)
        self.protection.configure(False, ["测试屏蔽"], exclusions=["请跳过", "请 跳 过"])
        self.receive(chat("请跳过成都", _vote_id=7))
        self.receive(chat("测试屏蔽成都", _vote_id=8))
        self.assertEqual(self.rows[0]["songs"], ["成都"])
        self.assertEqual(self.votes._total, 1)
        records = self.reviews()
        self.assertEqual([r["分类"] for r in records],
                         ["点歌排除"] * 3 + ["疑似恶意", "疑似恶意", "点歌排除", "点歌、疑似恶意"])
        self.assertEqual([r["排除词"] for r in records[:3]], ["不听", "不喜欢", "不要唱"])
        self.assertEqual(records[3]["原评论"], "测试屏蔽晴天")
        self.assertTrue(records[3]["演唱拦截"])
        self.assertFalse(records[3]["计票"])
        self.assertEqual(records[-2]["排除词"], "请跳过")
        self.assertEqual(records[-1]["屏蔽词"], "测试屏蔽")

    def test_catalog_and_round_limits_do_not_discard_requests(self):
        self.receive(gift(99))
        self.vote("show")
        self.votes.catalog = ballot([("other", "后来")])
        self.receive(chat("成都", _vote_id=1))
        self.receive(chat("后来", _vote_id=2))
        self.vote("lock")
        self.receive(chat("后来", _vote_id=3))
        self.vote("hide")
        self.receive(chat("后来", _vote_id=4))
        self.assertEqual(self.votes._total, 1)
        self.vote("reset")
        self.receive(chat("后来", _vote_id=5))
        self.assertEqual(self.votes._total, 1)
        self.assertEqual(self.rows[0]["songs"], ["成都", "后来", "后来", "后来"])
        self.assertEqual([r["计票"] for r in self.reviews()], [True, False, False, True])

    def test_history_rollover_reopen_and_switch(self):
        for i in range(85):
            self.receive(gift(21, str(i)))
            self.receive(chat("成都", str(i), badges=["测试徽章"]))
            if i == 0:
                first = self.rows[0]
                first.update(_song_layout=("测试栏宽", 1, None), text="成都")
        self.assertEqual(len(self.rows), 80)
        self.assertEqual(self.rows.total, 85)
        self.assertEqual([e["number"] for e in self.rows], list(range(1, 81)))
        self.assertIs(self.rows[0], first)
        self.assertEqual(first["badges"], ["测试徽章"])
        self.stage.board = Mock(closed=False, offset={"request": 100})
        self.receive(chat("晴天", "0", badges=["新徽章"]))
        self.assertEqual(self.rows[0]["badges"], ["新徽章"])
        self.assertEqual(self.stage.board.offset["request"], 100)
        self.assertEqual(self.rows[0]["songs"], ["成都", "晴天"])
        self.assertEqual(self.rows[0]["donor"].total, 21)
        self.receive("close_board")
        self.receive("disconnected")
        self.receive("connected")
        self.receive(chat("晴天", "0"))
        self.assertEqual(self.rows[0]["songs"], ["成都", "晴天", "晴天"])
        self.receive(gift(21, "0"))
        self.receive(chat("晴天", "0"))
        self.assertEqual(self.rows.total, 86)
        self.assertEqual(self.rows[0]["songs"], ["成都", "晴天", "晴天"])
        self.assertEqual(self.rows[0]["donor"].total, 42)
        self.receive("reset")
        self.receive(chat("成都", "0"))
        self.assertFalse(self.rows)
        self.receive(gift(25, "0"))
        self.receive(chat("成都", "0"))
        self.assertEqual(self.rows[0]["donor"].total, 25)
        self.reviews()
        self.assertEqual(len(list(self.folder.glob("*.log"))), 2)

    def test_receipt_rules_even_when_preferences_change_before_queue_drains(self):
        self.protection.configure(False, ["原词"], gift_threshold=10, exclusions=["跳过"])

        def listen(room, emit, status, **kwargs):
            emit(gift(11))
            emit(chat("跳过成都"))
            emit(chat("原词晴天"))

        q = SimpleQueue()
        with patch("mate_dy_view.listen", side_effect=listen):
            _collect(q, SimpleQueue(), threading.Event(), self.protection)
        self.protection.configure(False, [], gift_threshold=100, exclusions=[])
        for _ in range(3):
            self.receive(q.get_nowait())
        self.assertEqual(self.rows[0]["songs"], ["晴天"])
        self.assertFalse(any("_request_rules" in r for col in self.stage.history.values() for r in col))
        self.assertEqual([r["分类"] for r in self.reviews()], ["点歌排除", "点歌、疑似恶意"])

    def test_standalone_handoff_and_resets_use_saved_settings_and_selected_titles(self):
        settings, library = self.folder / "prefs", self.folder / "songs"
        prefs = dict(enabled=True, words=["原词"], gift_threshold=5, gift_display_threshold=10, exclusions=["别点"])
        settings.write_text(json.dumps(dict(desktop_panel=dict(singing_protection=prefs), setlist=["1"])))
        library.write_text(json.dumps({"1": {"title": "成都[副歌-2]"}, "2": {"title": "晴天"}}))
        requests = standalone_requests(settings, library, lambda: ReviewLog(self.folder))
        self.addCleanup(requests.clear)
        self.assertEqual(requests.rules.display_threshold, 10)
        dy = BoardSession("123", requests=requests)
        dy._emit(gift(6))
        dy._status("reset")
        dy._emit(chat("成都"))
        self.assertFalse(requests.rows)
        dy._emit(gift(6))
        dy._emit(chat("成都"))
        self.assertEqual(requests.rows[0]["donor"].total, 6)
        dy._status("board")
        dy._emit(chat("晴天"))
        dy._emit(chat("别点成都"))
        dy._emit(chat("原词成都", is_admin=True, pay_level=20))
        dy._emit(gift(2))
        monitor = Monitor.__new__(Monitor)
        monitor.queue, monitor.requests, monitor.dy = dy.queue, requests, True
        monitor.draw, monitor._later, monitor._refresh = Mock(), Mock(), BoardRefresh()
        monitor.ready = set()
        monitor.poll()
        self.assertIs(monitor.events["request"], requests.rows)
        self.assertEqual(requests.rows[0]["songs"], ["成都", "成都"])
        self.assertEqual(requests.rows[0]["donor"].total, 8)
        self.assertEqual(requests.rows[0]["pay_level"], 20)
        self.assertTrue(requests.rows[0]["is_admin"])
        dy._status("reset")
        dy._emit(chat("成都"))
        monitor.poll()
        self.assertFalse(requests.rows)
        self.assertEqual(monitor.offset["request"], 0)
        requests.clear()
        records = self.reviews()
        self.assertEqual(len(records), 5)
        self.assertFalse(any(r["演唱拦截"] or r["计票"] for r in records))


if __name__ == "__main__":
    unittest.main()
