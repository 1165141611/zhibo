"""单屏看板的有界历史。只使用内存中的合成消息和表情，不创建窗口。"""

from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import Mock, patch
import weakref

from mate_events import board_history, comment_rows
from mate_monitor import Monitor, record_event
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

    def test_gift_does_not_edit_earlier_comments_on_either_board(self):
        for history in (self.history, board_history(dy=False)):
            request = event("comment", "a", is_admin=True)
            normal = event("comment", "a", text="好听", song="")
            other = [event("comment", "b"), event("comment", ""), event("comment", "a", source="open"),
                     event("like", "a"), event("follow", "a")]
            for row in [request, normal, *other]:
                record_event(history, row)
            before = deepcopy(history["comment"])
            record_event(history, event("gift", ""))
            record_event(history, event("gift", "a"))
            self.assertEqual(history["comment"], before)
            if "admin" in history:
                self.assertIs(history["admin"][0], request)

    def test_admin_request_retained_after_left_rollover_gets_emotes_without_gift_changes(self):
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
        self.assertNotIn("both_in_web", row)
        self.assertTrue(row["_hidden"])
        self.assertEqual([gift["count"] for gift in history["gift"]], [1, 3])
        for i in range(80):
            record_event(history, event("gift", str(i)))
        self.assertIs(history["admin"][0], row)
        self.assertEqual(row["emotes"], {"[比心]": "cached:new"})

    def test_gifts_never_scan_comment_columns(self):
        class Guard(dict):
            def get(self, key, default=None):
                if locked:
                    raise AssertionError("收礼时不应扫描旧评论")
                return super().get(key, default)

        locked = False
        history = self.history
        record_event(history, Guard(event("comment", "unrelated", is_admin=True)))
        record_event(history, Guard(event("comment", "a", is_admin=True)))
        locked = True
        record_event(history, event("gift", "a"))
        self.assertEqual(len(history["gift"]), 1)

    def test_histories_release_evicted_rows_and_clear_with_room(self):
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
            self.assertEqual(rows.maxlen, 80)
            rows.clear()
            self.assertFalse(rows)
        record_event(history, event("gift", previous["viewer"]))
        self.assertNotIn("both_in_web", previous)
        self.assertFalse(history["admin"])

    def test_mirror_snapshot_inline_comments_preserve_gift_and_action_labels(self):
        history = board_history(dy=False)
        record_event(history, event("comment", "a", both_in_web=True))
        record_event(history, event("gift", "a"))
        panels = {kind: Mock() for kind in history}
        for c in panels.values():
            c.bbox.return_value = (0, 0, 20, 20)
        owner = Mock(width=320, h=800, feed=None, panels=panels, dy=False, web=False, events_file=None,
                     sides={}, ready=set(history), offset=dict.fromkeys(history, 0), events=history, mirror_sides=True)
        Monitor.draw(owner)
        comments, gifts = ([call.kwargs["text"] for call in panels[k].create_text.call_args_list]
                           for k in ("comment", "gift"))
        self.assertIn("同名：想听《测试曲》", comments)
        self.assertNotIn("送礼观众 · 点歌", comments)
        self.assertIn("单次识别   F2", comments)
        self.assertIn("同名  送出测试花  ×1", gifts)
        self.assertNotIn(history["gift"][0]["time"], gifts)
        self.assertIn("退出看板   Esc", gifts)

    def test_gift_column_copy_and_removal_stay_local(self):
        gifts = self.history["gift"]
        gifts.extend([event("gift", "a"), event("gift", "b")])
        gifts.appendleft(event("gift", "b"))
        copy = deepcopy(gifts)
        copy.pop()
        copy.popleft()
        self.assertEqual([r["viewer"] for r in copy], ["a"])
        self.assertEqual([r["viewer"] for r in gifts], ["b", "a", "b"])

    def test_clock_and_snapshot_labels(self):
        with patch("mate_monitor.datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 1, 3, 7, 59)
            record_event(self.history, event("comment", "a"))
            record_event(self.history, event("comment", "a", snapshot=True))
        self.assertEqual([row["time"] for row in self.history["comment"]], ["已有", "03:07"])
