import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mate_web import BrowserRoom, WebFeed, messages, room_number


def chat(idx, text="想听《南方姑娘》", name="听众🦔"):
    return [((idx,), [name, "："]), ((idx + 1,), [text])]


def gift(idx, count=1, name="听众🦔"):
    return [((idx,), [name, "："]), ((idx + 1,), ["送出了", "\xa0", "小心心", "\xa0×\xa0", str(count)])]


class MatchLivePage(unittest.TestCase):
    def test_only_douyin_live_rooms(self):
        self.assertEqual(room_number("https://live.douyin.com/123/?from=web"), "123")
        for bad in ("", "http://live.douyin.com/123", "https://live.douyin.com.example.org/123",
                    "https://live.douyin.com/123/abc", "https://live.douyin.com/abc",
                    "https://other@live.douyin.com/123", "https://live.douyin.com/"):
            self.assertEqual(room_number(bad), "")

    def test_wrong_or_background_tab_is_ignored(self):
        reader = object.__new__(BrowserRoom)
        reader.hwnd, reader.room, reader.page = 7, "123", object()
        reader.panel = Mock()
        with patch.object(reader, "candidates", return_value=[]):
            self.assertIsNone(reader.snapshot())
        with patch.object(reader, "candidates", return_value=[7]), \
             patch.object(reader, "number", return_value="987"):
            self.assertIsNone(reader.snapshot())
        reader.panel.FindAllBuildCache.assert_not_called()

    def test_two_rooms_require_explicit_selection(self):
        reader = object.__new__(BrowserRoom)
        reader.room = ""
        reader.document = reader.anchor = object()
        reader.ua = SimpleNamespace(TreeScope_Descendants=4, UIA_ValueValuePropertyId=1)
        reader.ui = Mock()
        pages = [Mock(), Mock()]
        for i, page in enumerate(pages):
            page.GetCurrentPropertyValue.return_value = f"https://live.douyin.com/{i+1}"
        reader.ui.ElementFromHandle.side_effect = lambda h: Mock(FindFirst=lambda *_: pages[h-1])
        with patch.object(reader, "candidates", return_value=[1, 2]):
            self.assertFalse(reader.locate())
            reader.room = "2"
            self.assertTrue(reader.locate())
            self.assertIs(reader.page, pages[1])


class WebFeedTest(unittest.TestCase):
    def setUp(self):
        self.feed = WebFeed()

    def test_realistic_groups(self):
        rows = [((1,), ["高等级用户"]), ((2,), ["恭喜"]), ((3,), ["听众🦔"]),
                ((4,), ["成为在线观众TOP"]), ((5,), ["1"])]
        rows += gift(6) + [((8,), [])] + chat(9)
        rows += [((11,), ["听众🦔", " "]), ((12,), ["来了"])]
        one, two = self.feed.update(rows)
        self.assertEqual((one["kind"], one["text"], one["count"]), ("gift", "小心心", 1))
        self.assertEqual((two["kind"], two["name"], two["song"]), ("comment", "听众🦔", "南方姑娘"))
        self.assertTrue(one["snapshot"] and two["snapshot"])
        self.assertEqual((one["viewer"], two["viewer"]), ("", ""))
        self.assertEqual(self.feed.update(rows), [])

    def test_chat_imitating_gift(self):
        event, = self.feed.update(chat(2, "送出了 小心心 × 10"))
        self.assertEqual(event["kind"], "comment")
        self.assertEqual(event["count"], 0)

    def test_gift_combo_and_repeated_comment(self):
        self.feed.update(gift(1, 2) + chat(3))
        live = self.feed.update(gift(1, 5) + chat(3) + chat(5))
        self.assertEqual([(e["kind"], e["count"]) for e in live], [("gift", 3), ("comment", 0)])
        self.assertFalse(any(e["snapshot"] for e in live))
        self.assertEqual(self.feed.update(gift(1, 2) + chat(5)), [])
        fresh, = self.feed.update(chat(5) + gift(8))
        self.assertEqual(fresh["count"], 1)

    def test_delayed_text(self):
        self.assertEqual(self.feed.update(chat(3, "")), [])
        later, = self.feed.update(chat(3, "点歌 成都"))
        self.assertFalse(later["snapshot"])
        self.assertEqual(later["song"], "成都")
        self.assertFalse(list(messages(gift(10)[:-1])))

    def test_reconnect(self):
        self.feed.update(gift(1))
        self.feed.snapshot = True
        event, = self.feed.update(gift(1) + chat(4))
        self.assertTrue(event["snapshot"])

    def test_invalid_quantity(self):
        for bad in ("0", "-1", "2x", "9" * 100):
            self.assertEqual(self.feed.update(gift(1, bad)), [])
