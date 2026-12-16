"""单屏看板的有界历史。只使用内存中的合成消息和表情，不创建窗口。"""

from collections import deque
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch
import weakref

from mate_events import board_history, comment_rows
from mate_monitor import donor_label, record_event
from mate_palette import attach_emotes


def event(kind, viewer, **changes):
    row = dict(kind=kind, viewer=viewer, source="dy-bot", name="同名", snapshot=False,
               text="想听《测试曲》" if kind == "comment" else "测试花", count=1,
               song="测试曲" if kind == "comment" else "")
    row.update(changes)
    return row


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.history = board_history(dy=True)

    def test_match_only_same_viewer_and_source_for_indexed_and_plain_histories(self):
        for history in (self.history, board_history(dy=False),
                        {key: deque(maxlen=80) for key in self.history}):
            request = event("comment", "a", is_admin=True)
            normal = event("comment", "a", text="好听", song="")
            other = [event("comment", "b"), event("comment", ""), event("comment", "a", source="open"),
                     event("like", "a"), event("follow", "a")]
            for row in [request, normal, *other]:
                record_event(history, row)
            record_event(history, event("gift", ""))
            self.assertFalse(any(row.get("both_in_web") for row in comment_rows(history)))
            record_event(history, event("gift", "a"))
            self.assertTrue(request["both_in_web"])
            self.assertTrue(normal["both_in_web"])
            self.assertEqual(donor_label(request, []), "送礼观众 · 点歌")
            self.assertFalse(donor_label(normal, history["gift"]))
            for row in other:
                self.assertNotIn("both_in_web", row)
                self.assertFalse(donor_label(row, history["gift"]))
            self.assertEqual(donor_label(event("comment", "", source="web"), history["gift"]), "同名送礼 · 点歌")
            self.assertFalse(donor_label(event("comment", "", source="web", name="同*"), history["gift"]))

    def test_admin_request_retained_after_left_rollover_gets_emotes_and_gift_once(self):
        history = self.history
        row = event("comment", "a", text="点歌 测试曲[比心]", is_admin=True, _hidden=True)
        offset = dict.fromkeys(history, 13)
        record_event(history, row, offset=offset)
        self.assertIs(history["comment"][0], history["admin"][0])
        with patch("mate_palette.attach_emotes", wraps=attach_emotes) as attach:
            record_event(history, dict(kind="emotes", emotes={"[比心]": "cached:heart"}))
            attach.assert_called_once()
        for i in range(80):
            record_event(history, event("comment", str(i)))
        record_event(history, dict(kind="palette", emotes={"[比心]": "cached:new"}))
        self.assertEqual(row["emotes"], {"[比心]": "cached:new"})
        self.assertEqual(len(comment_rows(history)), 81)
        for at in (0, 3, 6, 10):
            record_event(history, event("gift", "a", unit_price=1, gift_id="g", _gift_at=at), offset=offset)
        self.assertEqual(offset, {"comment": 13, "admin": 13, "gift": 0})
        self.assertTrue(row["both_in_web"])
        self.assertTrue(row["_hidden"])
        self.assertEqual([gift["count"] for gift in history["gift"]], [1, 3])
        for i in range(80):
            record_event(history, event("gift", str(i)))
        self.assertEqual(donor_label(row, history["gift"]), "送礼观众 · 点歌")
        self.assertFalse(donor_label(event("comment", "a"), history["gift"]))

    def test_no_unrelated_rows_scanned_and_matched_viewer_released(self):
        class Guard(dict):
            def get(self, key, default=None):
                if locked:
                    raise AssertionError("不应扫描无关行")
                return super().get(key, default)

        locked = False
        history = self.history
        record_event(history, Guard(event("comment", "unrelated", is_admin=True)))
        record_event(history, Guard(event("gift", "unrelated")))
        request = event("comment", "a", is_admin=True)
        record_event(history, request)
        locked = True
        self.assertFalse(donor_label(request, history["gift"]))
        record_event(history, event("gift", "a"))
        self.assertTrue(request["both_in_web"])
        self.assertNotIn("a", history["comment"].by_viewer)
        self.assertNotIn("a", history["admin"].by_viewer)

    def test_indices_release_evicted_rows_and_clear_with_room(self):
        class Row(dict):
            pass

        history = self.history
        first = Row(event("comment", "old", is_admin=True))
        gift = Row(event("gift", "first"))
        first_ref, gift_ref = weakref.ref(first), weakref.ref(gift)
        record_event(history, first)
        record_event(history, gift)
        del first, gift
        for i in range(240):
            record_event(history, event("comment", str(i), is_admin=True))
            record_event(history, event("gift", f"gift-{i}"))
        self.assertIsNone(first_ref())
        self.assertIsNone(gift_ref())
        previous = history["admin"][0]
        for rows in history.values():
            self.assertEqual(len(rows), 80)
            self.assertEqual(sum(map(len, rows.by_viewer.values())), 80)
            rows.clear()
            self.assertFalse(rows.by_viewer)
        record_event(history, event("gift", previous["viewer"]))
        self.assertNotIn("both_in_web", previous)
        self.assertFalse(donor_label(event("comment", "gift-239"), history["gift"]))

    def test_same_viewer_multiple_rows_only_mark_ones_remaining(self):
        history = self.history
        oldest = event("comment", "a")
        record_event(history, oldest)
        for _ in range(80):
            record_event(history, event("comment", "a"))
        record_event(history, event("gift", "a"))
        self.assertNotIn("both_in_web", oldest)
        self.assertTrue(all(row["both_in_web"] for row in history["comment"]))

    def test_gift_column_copy_and_removal_stay_local(self):
        gifts = self.history["gift"]
        gifts.extend([event("gift", "a"), event("gift", "b")])
        gifts.appendleft(event("gift", "b"))
        copy = deepcopy(gifts)
        copy.pop()
        copy.popleft()
        self.assertFalse(donor_label(event("comment", "b"), copy))
        self.assertEqual(donor_label(event("comment", "a"), copy), "送礼观众 · 点歌")
        self.assertEqual(donor_label(event("comment", "b"), gifts), "送礼观众 · 点歌")

    def test_clock_and_snapshot_labels(self):
        with patch("mate_monitor.datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 1, 3, 7, 59)
            record_event(self.history, event("comment", "a"))
            record_event(self.history, event("comment", "a", snapshot=True))
        self.assertEqual([row["time"] for row in self.history["comment"]], ["已有", "03:07"])
