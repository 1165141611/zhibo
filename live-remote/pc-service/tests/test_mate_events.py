import unittest
from unittest.mock import patch

from mate_events import BoardRefresh, Reading, Tracker


class RefreshTest(unittest.TestCase):
    @patch("mate_events.monotonic")
    def test_slow_draw_leaves_room_to_process_backlog_but_not_at_the_cost_of_final_frame(self, clock):
        refresh = BoardRefresh()
        clock.return_value = 100
        self.assertTrue(refresh.due(50))
        clock.return_value += .120
        refresh.drawn()
        clock.return_value += .010
        self.assertFalse(refresh.due(100))
        clock.return_value += .026
        self.assertTrue(refresh.due(100))
        refresh.drawn()
        self.assertFalse(refresh.due(100))
        self.assertTrue(refresh.due(0))
        refresh.drawn()
        self.assertTrue(refresh.due(100, force=True))

    @patch("mate_events.monotonic")
    def test_dense_updates_share_a_frame_without_delaying_commands_or_tail(self, clock):
        refresh = BoardRefresh()
        clock.return_value = 100
        self.assertTrue(refresh.due(1))
        self.assertTrue(refresh.due(1))
        self.assertFalse(refresh.due(2))
        clock.return_value += .051
        self.assertTrue(refresh.due(2))
        clock.return_value += .060
        self.assertFalse(refresh.due(5))
        clock.return_value += .016
        self.assertTrue(refresh.due(5))
        clock.return_value += .080
        self.assertFalse(refresh.due(40))
        clock.return_value += .011
        self.assertTrue(refresh.due(2))
        self.assertFalse(refresh.due(50))
        self.assertTrue(refresh.due(0))
        self.assertFalse(refresh.due(0))
        self.assertTrue(refresh.due(50, force=True))
        self.assertFalse(refresh.due(0))


def comment(text):
    return Reading("comment", "听众", text)


def gift(count):
    return Reading("gift", "听众", "小心心", count)


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.tracker = Tracker()

    def comments(self, *texts):
        return self.tracker.update("comment", [comment(t) for t in texts])

    def test_separate_snapshots(self):
        self.assertEqual(self.comments("想听吉姆餐厅"), [
            dict(kind="comment", name="听众", text="想听吉姆餐厅", count=0,
                 snapshot=True, song="吉姆餐厅")])
        self.assertEqual(self.tracker.update("gift", [gift(1)]), [
            dict(kind="gift", name="听众", text="小心心", count=1,
                 snapshot=True, song="")])
        self.assertEqual(self.comments("想听吉姆餐厅"), [])
        self.assertEqual(self.tracker.update("gift", [gift(1)]), [])

    def test_missing_and_scrolling(self):
        self.comments("甲", "乙", "丙")
        self.assertEqual(self.comments("甲", "丙"), [])
        self.assertEqual(self.comments(), [])
        self.assertEqual(self.comments("甲", "乙", "丙"), [])
        events = self.comments("乙", "丙", "丁", "戊")
        self.assertEqual([e["text"] for e in events], ["丁", "戊"])
        self.assertFalse(any(e["snapshot"] for e in events))
        self.assertEqual(self.comments("甲", "乙", "丙"), [])
        self.assertEqual(self.comments("丙", "丁", "戊"), [])

    def test_repeated_comment(self):
        self.comments("甲", "乙")
        self.assertEqual([e["text"] for e in self.comments("乙", "乙")], ["乙"])
        self.assertEqual(self.comments("乙", "乙"), [])
        self.assertEqual([e["text"] for e in self.comments("乙", "乙", "甲")], ["甲"])

    def test_reordered_comments_preserve_duplicates(self):
        self.comments("甲", "乙", "乙")
        self.assertEqual(self.comments("乙", "乙", "甲"), [])
        self.assertEqual(self.comments("乙", "乙", "甲"), [])
        self.assertEqual([e["text"] for e in self.comments("乙", "乙", "甲", "甲")], ["甲"])

    def test_reset_only_one_panel(self):
        self.comments("点歌：成都")
        self.tracker.update("gift", [gift(2)])
        self.tracker.reset("gift")
        self.tracker.reset("gift")
        events = self.tracker.update("gift", [gift(3)])
        self.assertEqual([(e["count"], e["snapshot"]) for e in events], [(3, True)])
        self.assertEqual(self.comments("点歌：成都"), [])
        self.tracker.reset("comment")
        self.assertTrue(self.comments("点歌：成都")[0]["snapshot"])
        self.assertEqual(self.tracker.update("gift", [gift(3)]), [])

    def test_gift_reorder_and_increment(self):
        other = Reading("gift", "其他听众", "小心心", 1)
        self.tracker.update("gift", [gift(1), other])
        self.assertEqual(self.tracker.update("gift", []), [])
        self.assertEqual(self.tracker.update("gift", [other, gift(1)]), [])
        self.assertEqual(self.tracker.update("gift", [gift(1), other]), [])
        moved = self.tracker.update("gift", [other, gift(2)])
        self.assertEqual([(e["name"], e["count"]) for e in moved], [("听众", 1)])
        self.assertEqual(self.tracker.update("gift", [gift(2), other]), [])

    def test_combo(self):
        other = Reading("gift", "其他听众", "小心心", 1)
        self.tracker.update("gift", [gift(1), other])
        self.assertEqual(self.tracker.update("gift", [other]), [])
        events = self.tracker.update("gift", [gift(4), other])
        self.assertEqual([(e["name"], e["count"]) for e in events], [("听众", 3)])
        self.assertEqual(self.tracker.update("gift", [gift(1), other]), [])
        self.assertEqual(self.tracker.update("gift", [gift(4), other]), [])

    def test_song_candidates_after_empty_snapshot(self):
        self.comments()
        events = self.comments("点歌：《成都》谢谢", "唱一首 南方姑娘！", "好听", "想听")
        self.assertEqual([e["song"] for e in events], ["成都", "南方姑娘", "", ""])
        self.assertFalse(any(e["snapshot"] for e in events))

    def test_combo_moves_to_tail_and_separate_new_gift(self):
        other = Reading("gift", "其他听众", "小心心", 1)
        self.tracker.update("gift", [gift(2), other])
        moved = self.tracker.update("gift", [other, gift(5)])
        self.assertEqual([e["count"] for e in moved], [3])
        self.assertEqual(self.tracker.update("gift", [other, gift(5)]), [])
        self.assertEqual(self.tracker.update("gift", [gift(5)]), [])
        new = self.tracker.update("gift", [other, gift(5), gift(6)])
        self.assertEqual([e["count"] for e in new], [6])
