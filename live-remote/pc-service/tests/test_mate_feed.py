"""用内存图片和隐藏 Tk 画布检查互动栏，无需开播。"""

import tkinter as tk
from collections import deque
from queue import SimpleQueue
import unittest
from unittest.mock import Mock, patch

from mate_dy_events import DyEvents, sticker_update
from mate_events import BoardRefresh, board_history
from mate_feed import Feed, _gift_icons, fragments, placements
from mate_monitor import Monitor, record_event
from mate_requests import Donor


URL = "https://p3-webcast.douyinpic.com/static/"


class Ordering(unittest.TestCase):
    def test_short_and_full_lists(self):
        self.assertEqual(placements("comment", [80, 100], 50, 450, 0), ([370, 270], 0))
        self.assertEqual(placements("gift", [80, 100], 50, 450, 0), ([150, 50], 0))
        self.assertEqual(placements("request", [80, 100], 50, 450, 0), ([50, 130], 0))
        rows = [60, 200, 100, 120]
        self.assertEqual(placements("request", rows, 50, 450, 0), ([50, 110, 310, 410], 0))
        self.assertEqual(placements("request", rows, 50, 450, 300), ([-30, 30, 230, 330], 80))
        for kind in ("comment", "gift"):
            self.assertEqual(placements(kind, rows, 50, 450, 0), ([390, 190, 90, -30], 0))
            self.assertEqual(placements(kind, rows, 50, 450, 300), ([470, 270, 170, 50], 80))

    def test_mixed_emotes(self):
        text = "hi[捂脸]🎵👍🏻❤️👩‍🎤\n[比心]"
        parts = list(fragments(text, {"[捂脸]": "url", "[比心]": "url"}))
        self.assertEqual("".join(t for _, t in parts), text)
        self.assertEqual([k for k, _ in parts], ["text", "image", "emoji", "emoji",
                                                  "emoji", "emoji", "break", "image"])

    def test_badges_and_icons_only(self):
        source = DyEvents("123")
        data = dict(source="dy-live-companion", kind="event", room={"url": "https://live.douyin.com/123"})
        user = dict(nickname="听众", id="321", payLevel=23, avatar=URL+"avatar",
                    badges=[URL+"grade.png", "file:///a", URL+"fans.png", URL+"grade.png"],
                    fansClub=dict(name="", level=12, status=1))
        chat = dict(user=user, id="a", type="chat", content="点歌[比心]🎵",
                    emotes=[dict(text="[比心]", image=URL+"heart"), dict(text="其他", image=URL+"other")])
        event = source.decode(dict(data, event=chat))
        self.assertEqual(event["pay_level"], 23)
        self.assertEqual(event["badges"], [URL+"grade.png", URL+"fans.png"])
        self.assertEqual(event["club"]["level"], 12)
        self.assertEqual(event["emotes"], {"[比心]": URL+"heart"})
        self.assertNotIn("avatar", event)
        gift = dict(user=user, id="b", type="gift", gift=dict(count=3, name="小心心", image=URL+"heart"))
        other = source.decode(dict(data, event=gift))
        self.assertEqual(other["gift_image"], URL+"heart")
        self.assertEqual(other["badges"], event["badges"])
        self.assertEqual(other["viewer"], event["viewer"])


class _CanvasCase(unittest.TestCase):
    dy = False
    requests = False

    def setUp(self):
        try:
            window = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        window.withdraw()
        self.addCleanup(window.destroy)
        events = board_history(dy=self.dy)
        if self.requests:
            events["request"] = deque(maxlen=80)
        self.owner = Mock(root=window, width=704, h=1440, ready={"gift", "comment"}, events=events,
                          preview_rect=(704, 0, 1856, 864), offset=dict.fromkeys(events, 0),
                          error="", dy=self.dy, online=None, hide_online=False, song_vote=None,
                          gift_display_threshold=0,
                          panels={k: tk.Canvas(window, width=704, height=1440) for k in events})
        self.feed = Feed(self.owner)
        self.owner.draw.side_effect = lambda: self.feed.draw()
        self.addCleanup(self.feed.close)
        self.icon = tk.PhotoImage(master=window, width=40, height=32)
        self.feed.art.get = Mock(return_value=self.icon)

    def event(self, kind, text, **extra):
        record_event(self.owner.events, dict(kind=kind, text=text, name="昵称", count=3, snapshot=False,
                     gift_image=URL+"heart", badges=[URL+"grade", URL+"fans"], pay_level=23,
                     club={"level":12}, emotes={"[比心]":URL+"emote"}, **extra))

    @staticmethod
    def labels(canvas, tag):
        return {canvas.itemcget(i, "text"): i for i in canvas.find_withtag(tag) if canvas.type(i) == "text"}

    def _click_latest(self, c, label="回到底部 ↓"):
        # 隐藏画布也需先创建原生句柄，鼠标事件才会命中标签绑定。
        c.winfo_id()
        item = self.labels(c, "heading")[label]
        left, top, right, bottom = c.bbox(item)
        for event in ("<Motion>", "<Button-1>", "<ButtonRelease-1>"):
            c.event_generate(event, x=(left + right) // 2, y=(top + bottom) // 2)
        self.assertNotIn(label, self.labels(c, "heading"))


class RequestCanvasTests(_CanvasCase):
    dy = True
    requests = True

    def request(self, songs, name="张三", gift="小心心"):
        row = dict(kind="request", name=name, time="20:15", gift_name=gift, count=21,
                   amount=21, donor=Donor(total=21), songs=songs, text="")
        self.owner.events["request"].append(row)
        return row

    def assert_header(self, c, body, tag="event0"):
        """检查真实绘制边界。忽略背景，首行文字和图片都应在歌名上方。"""
        items = [i for i in c.find_withtag(tag) if i != body and c.type(i) in ("image", "text")]
        self.assertEqual(len({c.coords(i)[1] for i in items}), 1)
        right = 0
        for item in sorted(items, key=lambda i: c.bbox(i)[0]):
            x, _, end, bottom = c.bbox(item)
            # Tk 的文字包围盒左右各有一像素额外留白。
            self.assertGreaterEqual(x, max(0, right - 2))
            self.assertLessEqual(end, self.owner.width)
            self.assertLessEqual(bottom, c.bbox(body)[1])
            right = end
        self.assertAlmostEqual(right, self.owner.width - self.feed.pad, delta=2)

    def test_request_layout_and_updates_leave_other_panels_alone(self):
        self.owner.w, self.owner.thumb = 2560, Mock()
        self.owner.source = Mock(preview=(0, 0, 4, 3))
        self.owner.song_vote = dict(visible=True, locked=False, paused=False, round=2, top=[])
        self.event("comment", "成都", is_admin=True)
        self.event("gift", "小心心")
        Monitor.layout(self.owner)
        requests, gifts = self.owner.panels["request"], self.owner.panels["gift"]
        for kind, (y, height) in (("gift", (0, 864)), ("request", (864, 576))):
            info = self.owner.panels[kind].place_info()
            self.assertEqual((int(info["x"]), int(info["y"]), int(info["width"]), int(info["height"])),
                             (1856, y, 704, height))
            self.assertEqual(self.feed._sizes[kind][:2], (704, height))
        self.assertIn("暂无送礼点歌", self.labels(requests, "heading"))
        self.assertIn("0 份待唱", self.labels(requests, "heading"))
        self.assertIn("退出看板  Esc", self.labels(gifts, "heading"))
        untouched = [c for k, c in self.owner.panels.items() if k != "request"] + [self.feed._vote_canvas]
        before = [c.find_all() for c in untouched]
        row = self.request(["成都"])
        self.owner.draw()
        self.assertNotIn("暂无送礼点歌", self.labels(requests, "heading"))
        self.assertIn("送礼点歌", self.labels(requests, "heading"))
        labels = self.labels(requests, "event0")
        self.assertEqual(set(labels), {"张三", "累计 21 抖币", "本次 21 抖币", "成都"})
        self.assert_header(requests, labels["成都"])
        row["songs"].extend(["南方姑娘", "成都"])
        row.update(count=22, amount=22)
        row["donor"].total = 22
        self.owner.draw()
        labels = self.labels(requests, "event0")
        self.assertEqual(set(labels), {"张三", "累计 22 抖币", "本次 22 抖币", "成都 · 南方姑娘 · 成都"})
        row.update(amount=44)
        row["donor"].total = 44
        self.owner.draw()
        self.assertIn("本次 44 抖币", self.labels(requests, "event0"))
        self.request(["晴天"])
        self.owner.draw()
        self.assertIn("2 份待唱", self.labels(requests, "heading"))
        self.assertIn("成都 · 南方姑娘 · 成都", self.labels(requests, "event0"))
        self.assertIn("晴天", self.labels(requests, "event1"))
        self.assertLess(requests.bbox("event0")[1], requests.bbox("event1")[1])
        self.assertEqual(before, [c.find_all() for c in untouched])

    def test_request_badges_fallback_and_real_images_with_no_duplicate_admin(self):
        c = self.owner.panels["request"]
        row = self.request(["成都"])
        icons = [URL + name for name in ("grade", "fans", "admin")]
        row.update(pay_level=23, club={"level": 12, "name": "歌友", "icon": icons[1]}, is_admin=True,
                   badges=icons, pay_icon=icons[0], admin_badge=icons[2])
        self.feed.art.get = Mock(return_value=None)
        self.feed.art.is_pending = Mock(return_value=True)
        self.owner.draw()
        labels = self.labels(c, "event0")
        line = ["23", "粉丝 12", "管", "张三", "累计 21 抖币", "本次 21 抖币"]
        self.assertNotIn("歌友", labels)
        self.assert_header(c, labels["成都"])
        for left, right in zip(line, line[1:]):
            self.assertLess(c.bbox(labels[left])[2], c.bbox(labels[right])[0])
        self.feed.art.get = Mock(return_value=self.icon)
        self.feed.art.is_pending.return_value = False
        self.feed._ready()
        labels = self.labels(c, "event0")
        images = [i for i in c.find_withtag("event0") if c.type(i) == "image"]
        self.assertEqual(len(images), 3)
        self.assert_header(c, labels["成都"])
        self.assertFalse({"23", "粉丝 12", "管"} & labels.keys())
        self.assertLess(c.bbox(images[-1])[2], c.bbox(labels["张三"])[0])
        row.pop("admin_badge")
        row["badges"] = icons[:2]
        self.owner.draw()
        self.assertIn("管", self.labels(c, "event0"))
        row.pop("is_admin")
        self.owner.draw()
        self.assertNotIn("管", self.labels(c, "event0"))

    def test_new_total_updates_both_requests_without_reordering_or_redrawing_other_givers(self):
        first = self.request(["成都"])
        self.request(["南方姑娘"], name="其他观众")
        second = self.request(["晴天"])
        second["donor"] = first["donor"]
        first["donor"].total = 42
        self.owner.draw()
        c = self.owner.panels["request"]
        others = c.find_withtag("event1")
        first["donor"].total += 5
        self.owner.draw()
        for tag, title in (("event0", "成都"), ("event2", "晴天")):
            labels = self.labels(c, tag)
            self.assertTrue({title, "累计 47 抖币", "本次 21 抖币"} <= labels.keys())
            self.assertNotIn("累计 42 抖币", labels)
            self.assert_header(c, labels[title], tag)
        self.assertEqual(others, c.find_withtag("event1"))
        self.assertIn("累计 21 抖币", self.labels(c, "event1"))

    def test_request_name_uses_five_visible_characters_without_splitting_emoji(self):
        c = self.owner.panels["request"]
        row = self.request(["成都"], name="让我偷偷看你看我看他看你们")
        self.owner.draw()
        labels = self.labels(c, "event0")
        self.assertEqual(set(labels), {"让我偷偷看", "累计 21 抖币", "本次 21 抖币", "成都"})
        self.assertEqual(row["name"], "让我偷偷看你看我看他看你们")
        self.assert_header(c, labels["成都"])
        self.feed.art.emoji = Mock(return_value=self.icon)
        row["name"] = "时光👩‍🎤小🦔后面"
        self.owner.draw()
        labels = self.labels(c, "event0")
        self.assertEqual(set(labels), {"时光", "小", "累计 21 抖币", "本次 21 抖币", "成都"})
        self.assertEqual([call.args[0] for call in self.feed.art.emoji.call_args_list], ["👩‍🎤", "🦔"])
        self.assertEqual(sum(c.type(i) == "image" for i in c.find_withtag("event0")), 2)
        self.assert_header(c, labels["成都"])

    def test_narrow_request_keeps_amounts_on_first_line(self):
        row = self.request(["成都"], name="很长的昵称" * 9)
        row.update(pay_level=23, club={"level": 12, "name": "名字很长的粉丝团"}, is_admin=True)
        row["donor"].total = 12345678
        c = self.owner.panels["request"]
        for width in (140, 240, 320, 528, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.draw()
                labels = self.labels(c, "event0")
                self.assert_header(c, labels["成都"])
                self.assertTrue(any(label.startswith("很") for label in labels))
                text = "".join(labels)
                for removed in ("20:15", "小心心", "×21", "名字很长的粉丝团"):
                    self.assertNotIn(removed, text)
                self.assertIn("12345678", text)
                self.assertIn("21", text)

        # 极窄栏和两笔异常大额也要给昵称留位，允许金额缩写。
        self.owner.width = 140
        row["amount"] = 123456789012345678
        row["donor"].total = 987654321098765432
        self.owner.draw()
        labels = self.labels(c, "event0")
        self.assert_header(c, labels["成都"])
        for prefix in ("很", "累计", "本次"):
            self.assertTrue(any(s.startswith(prefix) for s in labels))

    def test_request_uses_two_full_lines_before_ellipsis(self):
        c = self.owner.panels["request"]
        self.request(["成都"])
        self.owner.draw()
        # 按实际中文字体和可用宽度构造两行，每个歌名单独占满一行。
        body = self.labels(c, "event0")["成都"]
        font = c.itemcget(body, "font")
        width = self.owner.width - 2 * self.feed.pad
        length = width // c.tk.call("font", "measure", font, "春")
        first, second = "春" * length, "夏" * length
        row = self.request([first, second])
        self.owner.draw()
        labels = self.labels(c, "event1")
        self.assertIn(first + "\n" + second, labels)
        self.assertFalse(row.get("truncated"))
        row["songs"].append("第三首")
        self.owner.draw()
        text = next(s for s in self.labels(c, "event1") if s.startswith(first))
        top, bottom = text.split("\n")
        self.assertEqual(top, first)
        self.assertTrue(bottom.startswith("夏") and bottom.endswith("..."))
        self.assertNotIn("第三首", text)
        self.assertLessEqual(c.tk.call("font", "measure", font, bottom), width)
        self.assertTrue(row["truncated"])

    def test_batch_stops_appending_before_next_paint_and_new_gift_starts_fresh(self):
        from mate_monitor import record_standalone_event
        from mate_requests import GiftRequests
        from song_vote import SongVote, ballot

        votes = SongVote(Mock(), Mock())
        votes.catalog = ballot(enumerate(("三十岁的女人", "晴天")))
        requests = GiftRequests(votes)
        self.owner.events["request"] = requests.rows
        self.owner.draw()

        def send(kind, text):
            msg = dict(kind=kind, text=text, viewer="a", name="听众", source="dy-bot", snapshot=False)
            if kind == "gift":
                msg.update(count=1, unit_price=21, gift_id="花")
            record_standalone_event(self.owner.events, msg, requests, offset=self.owner.offset,
                                    fit_songs=self.feed.fit_songs)

        send("gift", "测试花")
        for _ in range(16):
            send("comment", "三十岁的女人")
        # 一批消息尚未交给画布。后续点歌继续显示在评论区，提醒区已封顶。
        first, = requests.rows
        self.assertTrue(first["truncated"])
        prefix = list(first["songs"])
        send("comment", "晴天")
        self.assertEqual(first["songs"], prefix)
        self.owner.draw()
        c = self.owner.panels["request"]
        text = next(s for s in self.labels(c, "event0") if s.startswith("三十岁的女人"))
        self.assertTrue(text.endswith("..."))
        self.assertNotIn("晴天", text)
        self.assertIn("晴天", self.labels(self.owner.panels["comment"], "event0"))
        send("gift", "测试花")
        send("comment", "晴天")
        self.owner.draw()
        self.assertTrue({text, "累计 42 抖币", "本次 21 抖币"} <= self.labels(c, "event0").keys())
        self.assertTrue({"晴天", "累计 42 抖币", "本次 21 抖币"} <= self.labels(c, "event1").keys())

    def test_extra_long_title_shows_only_start_and_preserves_overflow_on_redraw(self):
        row = self.request(["开头" + "特别长" * 100 + "结尾", "后来的歌"])
        c = self.owner.panels["request"]
        self.owner.draw()
        for width, total in ((704, 21), (704, 57), (140, 88), (704, 150)):
            with self.subTest(width=width, total=total):
                self.owner.width = width
                row["donor"].total = total
                self.owner.draw()
                labels = self.labels(c, "event0")
                text = next(s for s in labels if s.startswith("开头"))
                self.assertEqual(text.count("\n"), 1)
                self.assertTrue(text.endswith("..."))
                self.assertNotIn("结尾", text)
                self.assertNotIn("后来的歌", text)
                self.assertTrue(row["truncated"])
                self.assertLessEqual(c.bbox(labels[text])[2], width)
                self.assert_header(c, labels[text])
                if width == 704:
                    self.assertIn(f"累计 {total} 抖币", labels)
        self.assertNotIn("后来的歌", row["songs"])

    def test_song_wrapping_narrow_columns_and_independent_scrolling(self):
        for i in range(80):
            self.event("gift", str(i))
        c = self.owner.panels["request"]
        for width in (140, 320, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.offset["gift"] = self.owner.offset["request"] = 0
                self.owner.events["request"].clear()
                row = self.request(["成都", "南方姑娘", "理想", "三十岁的女人"] * 20)
                for i in range(32):
                    self.request([f"后来的歌{i}"])
                self.owner.draw()
                x, top, end, bottom = c.bbox("event0")
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(end, width)
                self.assertLessEqual(bottom, 576)
                self.assertGreaterEqual(top, 0)
                labels = self.labels(c, "event0")
                body = next(s for s in labels if s.startswith("成都"))
                self.assertEqual(body.count("\n"), 1)
                self.assertTrue(body.endswith("..."))
                self.assert_header(c, labels[body])
                self.assertTrue(row["truncated"])
                self.assertLess(len(row["songs"]), 80)
                self.feed.scroll("request", -120)
                self.assertGreater(self.owner.offset["request"], 0)
                self.assertEqual(self.owner.offset["gift"], 0)
                heading = self.labels(c, "heading")
                action = "回到顶部 ↑" if "回到顶部 ↑" in heading else "↑"
                self.assertLess(c.bbox(heading["送礼点歌"])[2], c.bbox(heading[action])[0])
                self.assertLess(c.bbox(heading[action])[2], c.bbox(heading["33 份待唱"])[0])
                self.feed.scroll("gift", 120)
                self.feed.scroll("request", 120)
                self.assertGreater(self.owner.offset["gift"], 0)
                self.assertEqual(self.owner.offset["request"], 0)
                self.assertIn(body, self.labels(c, "event0"))
                gifts = self.owner.panels["gift"]
                heading = self.labels(gifts, "heading")
                self.assertLess(gifts.bbox(heading["回到底部 ↓"])[2], gifts.bbox(heading["退出看板  Esc"])[0])

    def test_first_request_stays_at_top_and_edits_do_not_reset_scrolling(self):
        c = self.owner.panels["request"]
        first = self.request(["成都"], name="最早")
        for i in range(15):
            self.request([f"歌{i}"])
        self.owner.draw()
        top = c.bbox("event0")
        self.assertIn("成都", self.labels(c, "event0"))
        self.assertIsNone(c.bbox("event15"))
        self.request(["晴天"])
        first["songs"].append("鼓楼")
        self.owner.draw()
        self.assertEqual(c.bbox("event0")[:2], top[:2])
        self.assertIn("成都 · 鼓楼", self.labels(c, "event0"))
        self.assertIsNone(c.bbox("event16"))
        self.assertFalse(self.owner._later.called)
        self.feed.scroll("request", -120)
        offset = self.owner.offset["request"]
        before = c.bbox("event2")
        self.request(["新歌"])
        self.owner.events["request"][2]["songs"].append("小雨中")
        self.owner.draw()
        self.assertIn("歌1 · 小雨中", self.labels(c, "event2"))
        self.assertEqual(c.bbox("event2")[:2], before[:2])
        self.assertEqual(self.owner.offset["request"], offset)
        self._click_latest(c, "回到顶部 ↑")
        self.assertEqual(c.bbox("event0")[:2], top[:2])
        self.assertEqual(self.owner.offset["request"], 0)

    def test_pending_total_exceeds_draw_window_and_removal_fills_vacancy(self):
        class Pending(deque):
            total = 87

        c = self.owner.panels["request"]
        rows = self.owner.events["request"] = Pending()
        for i in range(80):
            self.request([f"歌{i}"])
        self.owner.draw()
        self.assertIn("87 份待唱", self.labels(c, "heading"))
        first = c.bbox("event0")
        second = c.find_withtag("event1")
        items = c.find_withtag("feed")
        rows.total += 1
        self.owner.draw()
        self.assertIn("88 份待唱", self.labels(c, "heading"))
        self.assertEqual(c.find_withtag("feed"), items)

        rows.popleft()
        rows.total -= 1
        self.request(["补位"])
        self.owner.draw()
        self.assertEqual(c.bbox("event0")[:2], first[:2])
        self.assertEqual(c.find_withtag("event0"), second)
        self.assertIn("歌1", self.labels(c, "event0"))
        self.assertNotIn("歌0", self.labels(c, "feed"))
        self.owner.offset["request"] = 10**6
        self.owner.draw()
        self.assertIn("补位", self.labels(c, "event79"))
        self.assertIsNone(c.bbox("event0"))
        self.assertLessEqual(len(c.find_withtag("feed")), len(items) + 6)

        # 已翻到末尾时清掉多份清单，剩余行自动补齐当前视口。
        while len(rows) > 2:
            rows.popleft()
        rows.total = 2
        self.owner.draw()
        self.assertEqual(self.owner.offset["request"], 0)
        self.assertIn("歌79", self.labels(c, "event0"))
        self.assertIn("补位", self.labels(c, "event1"))
        self.assertIn("2 份待唱", self.labels(c, "heading"))
        rows.clear()
        rows.total = 0
        self.owner.draw()
        self.assertFalse(c.find_withtag("feed"))
        self.assertIn("暂无送礼点歌", self.labels(c, "heading"))

    def test_reordering_and_repainting_preserve_separate_prefixes(self):
        rows = self.owner.events["request"]
        c = self.owner.panels["request"]
        self.request(["第一首"] + ["成都"] * 2000)
        self.request(["南方姑娘"] * 300, name="李四")
        self.owner.draw()
        first = next(s for s in self.labels(c, "event0") if s.startswith("第一首"))
        second = next(s for s in self.labels(c, "event1") if s.startswith("南方姑娘"))
        self.assertTrue(first.endswith("...") and second.endswith("..."))
        for row in rows:
            self.assertLess(len(row["songs"]), 30)
        items = c.find_all()
        self.owner.draw()
        self.assertEqual(c.find_all(), items)
        rows.rotate(1)
        self.owner.draw()
        self.assertTrue({"李四", second} <= self.labels(c, "event0").keys())
        self.assertTrue({"张三", first} <= self.labels(c, "event1").keys())
        rows.clear()
        self.owner.draw()
        self.assertFalse(c.find_withtag("feed"))


class AdminCanvasTests(_CanvasCase):
    dy = True

    def _receive(self, text, *, kind="comment", admin=False):
        record_event(self.owner.events, dict(kind=kind, text=text, name="听众", count=1,
                     snapshot=False, is_admin=admin, source="dy-bot", viewer="a"), offset=self.owner.offset)

    def _text_box(self, c, text):
        labels = self.labels(c, "feed")
        self.assertIn(text, labels)
        return c.bbox(labels[text])

    def test_new_interactions_preserve_reading_positions_until_individual_clicks(self):
        for i in range(45):
            self.event("comment", f"记录{i}", is_admin=True)
        self.owner.draw()
        left, admin = self.owner.panels["comment"], self.owner.panels["admin"]
        self.feed.scroll("comment", 120)
        self.feed.scroll("comment", 120)
        self.feed.scroll("admin", 120)

        def location(c):
            return self._text_box(c, "记录37")

        before = location(left), location(admin)
        self._receive("点了赞", kind="like")
        self._receive("点了赞", kind="like")
        self._receive("关注了主播", kind="follow")
        self._receive("一条很长的普通评论" * 14)
        self._receive("管理第一行\n第二行\n第三行", admin=True)
        self.owner.draw()
        self.assertEqual((location(left), location(admin)), before)
        self._receive("新管理", admin=True)
        self.owner.draw()
        self.assertEqual((location(left), location(admin)), before)

        self._click_latest(left)
        self.assertIn("新管理", self.labels(left, "event0"))
        self.assertEqual(location(admin), before[1])
        self._receive("再来一条", admin=True)
        self.owner.draw()
        self.assertIn("再来一条", self.labels(left, "event0"))
        self.assertEqual(location(admin), before[1])
        self._click_latest(admin)
        self.assertIn("再来一条", self.labels(admin, "event0"))

    def test_wheel_at_bottom_keeps_reading_until_history_is_replaced(self):
        for i in range(32):
            self._receive(f"记录{i}", admin=True)
        self.owner.draw()
        panels = [self.owner.panels[k] for k in ("comment", "admin")]
        for k in ("comment", "admin"):
            self.feed.scroll(k, 120)
            self.feed.scroll(k, -120)
            self.assertEqual(self.owner.offset[k], 0)
            self.assertIn("回到底部 ↓", self.labels(self.owner.panels[k], "heading"))
        before = [self._text_box(c, "记录31") for c in panels]
        self._receive("先积攒这一条", admin=True)
        self.owner.draw()
        self.assertEqual([self._text_box(c, "记录31") for c in panels], before)
        for i in range(80):
            self._receive(f"新消息{i}", admin=True)
        self.owner.draw()
        for c in panels:
            self.assertNotIn("回到底部 ↓", self.labels(c, "heading"))
            self.assertIn("新消息79", self.labels(c, "event0"))

    def test_first_visible_comment_survives_until_its_own_column_evicts_it(self):
        for i in range(79):
            self.event("comment", f"记录{i}", is_admin=True)
        self.owner.offset.update(comment=10**6, admin=10**6)
        self.owner.draw()
        left, admin = self.owner.panels["comment"], self.owner.panels["admin"]
        before = [self._text_box(c, "记录0") for c in (left, admin)]
        self._receive("第八十条", admin=True)
        self.owner.draw()
        for c, box in zip((left, admin), before):
            self.assertEqual(self._text_box(c, "记录0"), box)
        # 普通评论只会挤掉左侧最老一条。淘汰后允许停在现有最早一条或恢复跟随。
        self._receive("普通新评论")
        self.owner.draw()
        visible = self.labels(left, "feed")
        self.assertNotIn("记录0", visible)
        self.assertIn("普通新评论", visible)
        self.assertNotIn("回到底部 ↓", self.labels(left, "heading"))
        self.assertEqual(self._text_box(admin, "记录0"), before[1])
        self.assertIn("回到底部 ↓", self.labels(admin, "heading"))
        self._receive("管理新评论", admin=True)
        self.owner.draw()
        visible = self.labels(admin, "feed")
        self.assertNotIn("记录0", visible)
        self.assertIn("管理新评论", visible)
        self.assertNotIn("回到底部 ↓", self.labels(admin, "heading"))

    def test_full_history_waits_until_a_visible_comment_is_evicted(self):
        for i in range(80):
            self._receive(f"记录{i}")
        self.owner.draw()
        c = self.owner.panels["comment"]
        self.feed.scroll("comment", 120)
        before = self._text_box(c, "记录72")
        for i in range(80):
            self._receive(f"积攒{i}")
            self.owner.draw()
            if "回到底部 ↓" not in self.labels(c, "heading"):
                break
            self.assertEqual(self._text_box(c, "记录72"), before)
        self.assertGreater(i, 1)
        self.assertLess(i, 79)
        self.assertIn(f"积攒{i}", self.labels(c, "event0"))

    def test_temporary_protection_does_not_end_reading(self):
        for i in range(45):
            self._receive(f"记录{i}", admin=True)
        self.owner.draw()
        c = self.owner.panels["comment"]
        self.feed.scroll("comment", 120)
        before = self._text_box(c, "记录37")
        for row in self.owner.events["comment"]:
            row["_hidden"] = True
        self.owner.hide_online = True
        self.owner.draw()
        self.assertFalse(c.find_withtag("feed"))
        self.assertIn("回到底部 ↓", self.labels(c, "heading"))
        self.owner.hide_online = False
        self._receive("下一条")
        self.owner.draw()
        self.assertEqual(self._text_box(c, "记录37"), before)
        self._click_latest(c)

    def test_comment_and_admin_use_inline_text_without_donor_labels(self):
        self.feed.art.get.return_value = None
        self.event("comment", "想听理想", is_admin=True, source="dy-bot", viewer="a",
                   song="理想", both_in_web=True)
        self.owner.draw()
        panels = [self.owner.panels[k] for k in ("comment", "admin")]
        before = [c.find_withtag("feed") for c in panels]
        for c in panels:
            labels = self.labels(c, "event0")
            self.assertEqual(set(labels), {"23", "粉丝 12", "管", "昵称", "：", "想听理想"})
            line = [labels[key] for key in ("昵称", "：", "想听理想")]
            self.assertEqual(len({c.coords(i)[1] for i in line}), 1)
            self.assertLess(c.coords(line[0])[0], c.coords(line[1])[0])
            self.assertLess(c.coords(line[1])[0], c.coords(line[2])[0])
            self.assertEqual(c.itemcget(line[0], "fill"), c.itemcget(line[1], "fill"))
            self.assertNotEqual(c.itemcget(line[1], "fill"), c.itemcget(line[2], "fill"))
        self.event("gift", "玫瑰", source="dy-bot", viewer="a", unit_price=99)
        self.owner.draw()
        self.assertEqual(before, [c.find_withtag("feed") for c in panels])

    def test_wrapped_comments_keep_full_body_and_start_next_lines_at_left(self):
        self.feed.art.get.return_value = None
        text = "我想听再也不会去丽江" * 3 + "\n还有晴天"
        self.event("comment", text, is_admin=True)
        self.owner.events["comment"][0]["name"] = "听众名字很长" * 9
        self.owner.song_vote = dict(visible=True, locked=False, paused=False, round=1, top=[])
        for width in (140, 320, 576, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.preview_rect = (0, 0, width * 2, 864)
                self.owner.draw()
                for kind in ("comment", "admin"):
                    c = self.owner.panels[kind]
                    items = list(c.find_withtag("event0"))
                    colon = self.labels(c, "event0")["："]
                    body = items[items.index(colon)+1:]
                    self.assertEqual(c.coords(body[0])[1], c.coords(colon)[1])
                    self.assertEqual("".join(c.itemcget(i, "text") for i in body), text.replace("\n", ""))
                    pad = round(17 * self.feed._sizes[kind][2])
                    self.assertTrue(all(c.coords(i)[0] == pad for i in body[1:]))
                    self.assertLessEqual(c.bbox("event0")[2], width)
                    self.assertGreaterEqual(c.bbox("event0")[0], 0)

    def test_room_reset_drops_measured_nicknames_and_comments(self):
        self.event("comment", "上一房间", is_admin=True)
        self.owner.draw()
        faces = tuple(self.feed.fonts.values())
        self.assertTrue(any("上一房间" in f._widths for f in faces))
        self.assertTrue(any("昵称" in f._widths for f in faces))
        self.owner.feed = self.feed
        self.owner._refresh = BoardRefresh()
        self.owner.queue = SimpleQueue()
        self.owner.queue.put({"kind": "reset"})
        self.owner.queue.put({"gift", "comment"})
        self.owner.queue.put(dict(kind="comment", snapshot=False, text="新房间", name="新观众"))
        Monitor.poll(self.owner)
        for face in faces:
            self.assertNotIn("上一房间", face._widths)
            self.assertNotIn("昵称", face._widths)
        self.assertFalse(self.owner.panels["admin"].find_withtag("feed"))
        self.assertIn("新房间", self.labels(self.owner.panels["comment"], "feed"))

    def test_vote_board_toggle_status_and_independent_updates(self):
        for i in range(24):
            self.event("comment", str(i), is_admin=True)
        self.owner.draw()
        admin = self.owner.panels["admin"]
        left = self.owner.panels["comment"]
        left_items = left.find_all()
        full = admin.bbox("event0")
        self.assertIsNone(self.feed._vote_canvas)
        vote = self.owner.song_vote = dict(visible=True, locked=False, paused=False, round=2, top=[])
        self.owner.draw()
        chart = self.feed._vote_canvas
        self.assertIn("暂无投票", self.labels(chart, "all"))
        self.assertLess(admin.bbox("event0")[2], int(chart.place_info()["x"]))
        self.feed.scroll("admin", 120)
        before = self.owner.offset["admin"], admin.find_all()
        vote["top"].append(dict(title="晴天", count=12))
        for locked, paused, label in ((False, False, "投票中"), (False, True, "已暂停"), (True, True, "已截止")):
            vote.update(locked=locked, paused=paused)
            self.owner.draw()
            labels = self.labels(chart, "all")
            self.assertIn(f"第 2 轮 · {label}", labels)
            self.assertIn("晴天", labels)
            self.assertIn("12 票", labels)
            self.assertNotIn("暂无投票", labels)
            self.assertEqual(before, (self.owner.offset["admin"], admin.find_all()))
        self.feed.scroll("admin", -120)
        vote["visible"] = False
        self.owner.draw()
        self.assertFalse(chart.winfo_exists())
        self.assertEqual(admin.bbox("event0"), full)
        self.assertEqual(left.find_all(), left_items)

    def test_vote_top_five_fit_narrow_preview_with_protection(self):
        self.event("comment", "演唱时隐藏", is_admin=True, _hidden=True)
        self.owner.hide_online = True
        top = [dict(title="超长歌名" * 40, count=n) for n in (10000, 5000, 40, 8, 1)]
        self.owner.song_vote = dict(visible=True, locked=False, paused=False, round=1, top=top)
        for width, height in ((1152, 576), (365, 432), (243, 288), (160, 280)):
            with self.subTest(width=width):
                self.owner.preview_rect = (704, 0, 704 + width, self.owner.h - height)
                self.owner.draw()
                admin = self.owner.panels["admin"]
                self.assertNotIn("演唱时隐藏", self.labels(admin, "feed"))
                chart = self.feed._vote_canvas
                self.assertEqual(int(chart.place_info()["x"]) + int(chart.place_info()["width"]), width)
                labels = self.labels(chart, "all")
                self.assertIn("点歌 TOP 5", labels)
                self.assertIn("5", labels)
                self.assertTrue(any(s.endswith("…") for s in labels))
                gold = chart.itemcget(labels["10000 票"], "fill")
                self.assertNotEqual(gold, chart.itemcget(labels["5000 票"], "fill"))
                bars = [chart.coords(i) for i in chart.find_withtag("progress")]
                self.assertEqual(len(bars), 5)
                self.assertAlmostEqual(bars[0][2] - bars[0][0], 2 * (bars[1][2] - bars[1][0]))
                bounds = []
                for item in chart.find_all():
                    if chart.type(item) != "text":
                        continue
                    x, y, right, bottom = chart.bbox(item)
                    self.assertGreaterEqual(min(x, y), 0)
                    self.assertLessEqual(right, width // 2)
                    self.assertLessEqual(bottom, height)
                    for x0, y0, x1, y1 in bounds:
                        self.assertTrue(right <= x0 or x >= x1 or bottom <= y0 or y >= y1)
                    bounds.append((x, y, right, bottom))
                before = chart.find_all()
                self.owner.draw()
                self.assertEqual(before, chart.find_all())

    def test_admin_heading_and_protected_history(self):
        self.owner.online = 12
        self.event("comment", "普通评论")
        self.event("comment", "暂时隐藏", is_admin=True)
        self.event("comment", "正常提醒", is_admin=True)
        self.owner.draw()
        left, admin = self.owner.panels["comment"], self.owner.panels["admin"]
        heading = self.labels(admin, "heading")
        self.assertEqual(set(heading), {"管", "管理员评论"})
        self.assertLess(admin.bbox(heading["管"])[2], admin.bbox(heading["管理员评论"])[0])
        self.assertIn("在线 12 人", self.labels(left, "heading"))
        self.assertNotIn("普通评论", self.labels(admin, "feed"))
        self.owner.events["comment"][1]["_hidden"] = True
        self.owner.hide_online = True
        self.owner.draw()
        for panel in (left, admin):
            self.assertNotIn("暂时隐藏", self.labels(panel, "feed"))
            self.assertIn("正常提醒", self.labels(panel, "event0"))
        self.owner.hide_online = False
        self.owner.draw()
        self.assertIn("暂时隐藏", self.labels(admin, "event1"))

    def test_long_admin_comment_wraps_below_preview_and_scrolls_independently(self):
        for i in range(25):
            self.event("comment", str(i), is_admin=True)
        text = "下一首请唱" * 16
        self.event("comment", text, is_admin=True)
        admin = self.owner.panels["admin"]
        for left, right in ((704, 1856), (1037, 1523)):
            self.owner.width = left
            self.owner.preview_rect = (left, 0, right, 864)
            self.owner.draw()
            x, _, end, bottom = admin.bbox("event0")
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(end, right - left)
            self.assertLessEqual(bottom, self.owner.h - 864)
            parts = [admin.itemcget(i, "text") for i in admin.find_withtag("event0") if admin.type(i) == "text"]
            self.assertIn(text, "".join(parts))
        self.feed.scroll("admin", 120)
        self.assertGreater(self.owner.offset["admin"], 0)
        self.assertEqual(self.owner.offset["comment"], 0)
        heading = self.labels(admin, "heading")
        latest = heading["回到底部 ↓"]
        self.assertIn("latest", admin.gettags(latest))
        self.assertLess(admin.bbox(heading["管理员评论"])[2], admin.bbox(latest)[0])
        self.assertLessEqual(admin.bbox(latest)[2], right - left)
        self.feed.scroll("comment", 120)
        self.feed.scroll("admin", -120)
        self.assertGreater(self.owner.offset["comment"], 0)
        self.assertEqual(self.owner.offset["admin"], 0)


class CanvasTests(_CanvasCase):
    def test_online_changes_only_comment_heading(self):
        self.event("comment", "点歌")
        self.event("gift", "小心心")
        self.owner.draw()
        left, right = self.owner.panels.values()
        stable = left.find_withtag("feed"), right.find_all()
        self.assertFalse(any(t.startswith("在线") for t in self.labels(left, "heading")))
        self.owner.dy = True
        for n, text in ((None, "在线 —"), (0, "在线 0 人"), (12, "在线 12 人")):
            self.owner.online = n
            self.owner.draw()
            labels = self.labels(left, "heading")
            self.assertIn("已连接", labels)
            self.assertEqual(left.coords(labels[text])[0], self.owner.width - self.feed.pad)
            self.assertEqual(stable, (left.find_withtag("feed"), right.find_all()))
            before = left.find_all()
            self.owner.draw()
            self.assertEqual(before, left.find_all())

    def test_hidden_online_omits_placeholder_and_restores_latest_count(self):
        self.event("comment", "点歌")
        self.event("gift", "小心心")
        left, right = self.owner.panels.values()
        self.owner.dy = self.owner.hide_online = True
        self.owner.online = 12
        self.owner.draw()
        self.assertEqual(set(self.labels(left, "heading")), {"互动评论", "已连接"})
        stable = left.find_withtag("feed"), right.find_all()
        for n, text in ((None, "在线 —"), (0, "在线 0 人"), (21, "在线 21 人")):
            before = left.find_all()
            self.owner.online = n
            self.owner.draw()
            self.assertEqual(before, left.find_all())
            self.owner.hide_online = False
            self.owner.draw()
            self.assertIn(text, self.labels(left, "heading"))
            self.owner.hide_online = True
            self.owner.draw()
            self.assertEqual(set(self.labels(left, "heading")), {"互动评论", "已连接"})
            self.assertEqual(stable, (left.find_withtag("feed"), right.find_all()))

    def test_protected_history_reflows_without_gaps_or_stale_canvas_items(self):
        self.owner.dy = True
        for text in ("第一条", "暂时隐藏", "第三条"):
            self.event("comment", text)
        self.event("gift", "暂时隐藏")
        left, right = self.owner.panels.values()
        self.owner.draw()
        bounds = [left.bbox(f"event{i}") for i in range(3)]
        gifts = right.find_all()
        self.owner.events["comment"][1]["_hidden"] = True
        self.owner.hide_online = True
        self.owner.draw()
        self.assertNotIn("暂时隐藏", self.labels(left, "feed"))
        self.assertIn("第一条", self.labels(left, "event1"))
        # 行间没有贯穿整栏的分隔线，字数不同只比较上下边界。
        self.assertEqual(left.bbox("event1")[1::2], bounds[1][1::2])
        self.assertFalse(left.find_withtag("event2"))
        self.assertEqual(gifts, right.find_all())
        self.owner.hide_online = False
        self.owner.draw()
        self.assertIn("暂时隐藏", self.labels(left, "event1"))
        self.assertEqual([left.bbox(f"event{i}") for i in range(3)], bounds)

    def test_online_stays_clear_of_title_and_scroll_action(self):
        left = self.owner.panels["comment"]
        self.owner.dy, self.owner.online = True, 1234567890
        for i in range(80):
            self.owner.events["comment"].append(dict(kind="comment", name="听众", text=str(i)))
        for width in (140, 240, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.offset["comment"] = 80
                self.owner.draw()
                labels = self.labels(left, "heading")
                title = left.bbox(labels["互动评论"])
                status = left.bbox(labels["回到底部 ↓"])
                online = left.bbox(labels["在线 1234567890 人"])
                self.assertLess(max(title[2], status[2]), online[0])
                self.assertTrue(title[2] < status[0] or title[3] <= status[1])
                self.assertLessEqual(online[2], width)
                self.assertIn("latest", left.gettags(labels["回到底部 ↓"]))

    def assert_gift_line(self, tag="event0"):
        """只检查实际内容，不依赖背景或徽章的装饰图元数量。"""
        c = self.owner.panels["gift"]
        items = [i for i in c.find_withtag(tag) if c.type(i) in ("text", "image")]
        self.assertEqual(len({c.coords(i)[1] for i in items}), 1)
        content = sorted(items, key=lambda i: c.bbox(i)[0])
        last = 0
        for i in content:
            x, _, right, _ = c.bbox(i)
            # Tk 文本包围盒左右各多 1 像素，相邻文字允许共享这段留白。
            self.assertGreaterEqual(x, last - 2)
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(right, self.owner.width)
            last = right
        labels = [c.itemcget(i, "text") for i in content if c.type(i) == "text"]
        self.assertIn("送出", "".join(labels))
        self.assertNotIn("\n", "".join(labels))
        self.assertNotIn("23:58", "".join(labels))
        return content

    def test_gift_badges_name_action_icon_quantity_and_amount_on_one_line(self):
        self.event("gift", "小心心", unit_price=1)
        row = self.owner.events["gift"][0]
        row.update(name="小时🦔", time="23:58", is_admin=True)
        c = self.owner.panels["gift"]
        grade, fans, emoji, heart = [tk.PhotoImage(master=self.owner.root, width=w, height=26)
                                     for w in (56, 36, 24, 32)]
        pictures = {URL+"grade": grade, URL+"fans": fans, URL+"heart": heart}
        self.feed.art.get.side_effect = lambda url, *_: pictures[url]
        self.feed.art.emoji = Mock(return_value=emoji)
        self.owner.draw()
        contents = self.assert_gift_line()
        parts = [c.itemcget(i, "text" if c.type(i) == "text" else "image") for i in contents]
        self.assertEqual(parts[:5], [str(grade), str(fans), "管", "小时", str(emoji)])
        self.assertEqual("".join(parts[5:-3]).replace(" ", ""), "送出小心心")
        self.assertEqual(parts[-3:], [str(heart), "×3", "3 抖币"])
        labels = self.labels(c, "event0")
        action = next(i for text, i in labels.items() if "送出" in text)
        self.assertNotEqual(c.itemcget(labels["小时"], "fill"), c.itemcget(action, "fill"))
        self.assertEqual(row["time"], "23:58")

    def test_five_character_gift_name_is_reserved_before_clipping_nickname(self):
        c = self.owner.panels["gift"]
        self.event("gift", "粉丝团灯牌", unit_price=1, is_admin=True)
        row = self.owner.events["gift"][0]
        row.update(count=1, time="23:58")
        grade, fans, emoji, icon = [tk.PhotoImage(master=self.owner.root, width=w, height=30)
                                   for w in (70, 44, 32, 42)]
        pictures = {URL+"grade": grade, URL+"fans": fans, URL+"heart": icon}
        self.feed.art.get.side_effect = lambda url, *_: pictures[url]
        self.feed.art.emoji = Mock(return_value=emoji)
        for title, name in (("粉丝团灯牌", "小时🦔"), ("点亮粉丝团", "很长的昵称" * 6)):
            with self.subTest(title=title):
                row.update(name=name, text=title)
                self.owner.draw()
                contents = self.assert_gift_line()
                parts = [c.itemcget(i, "text" if c.type(i) == "text" else "image") for i in contents]
                self.assertEqual(parts[:3], [str(grade), str(fans), "管"])
                self.assertEqual(parts[-4:], ["送出" + title, str(icon), "×1", "1 抖币"])
                if name == "小时🦔":
                    self.assertEqual(parts[3:-4], ["小时", str(emoji)])
                else:
                    self.assertIn("…", parts)
                self.assertFalse(any(c.type(i) == "line" for i in c.find_withtag("event0")))

    def test_name_only_gift_icon_fallback_requires_an_unambiguous_catalog(self):
        first = URL + "gift-a.png"
        second = URL + "gift-b.png"
        alias = first.replace("p3-", "p9-") + "?v=2"
        catalog = [
            dict(name="点亮粉丝团", icon_url=first), dict(name="点亮粉丝团", icon_url=second),
            dict(name="点亮粉丝团", icon_url=first),  # 后续重复也不能掩盖歧义。
            dict(name="同图", icon_url=first), dict(name="同图", icon_url=alias),
            dict(name="缺图", icon_url=second), dict(name="缺图", icon_url=""),
            dict(name="唯一", icon_url=second),
        ]
        _gift_icons.cache_clear()
        self.addCleanup(_gift_icons.cache_clear)
        with patch("mate_gifts.catalog_rows", return_value=catalog) as read:
            for title, fields in (("点亮粉丝团", {}), ("同图", {}), ("缺图", {}), ("唯一", {}),
                                  ("唯一", {"gift_id": "11"}), ("点亮粉丝团", {"gift_image": second})):
                self.owner.events["gift"].append(dict(kind="gift", name="观众", text=title, count=1, **fields))
            self.owner.draw()
            read.assert_called_once_with()
        c = self.owner.panels["gift"]
        for i, expected in enumerate((False, True, False, True, False, True)):
            tag = f"event{i}"
            self.assert_gift_line(tag)
            self.assertEqual(any(c.type(j) == "image" for j in c.find_withtag(tag)), expected)
        self.assertEqual([call.args[0] for call in self.feed.art.get.call_args_list], [alias, second, second])

    def test_standalone_reset_reads_new_catalog_for_name_only_gifts(self):
        self.addCleanup(_gift_icons.cache_clear)
        row = dict(kind="gift", name="观众", text="礼物甲", count=1)
        first, second = URL + "gift-a.png", URL + "gift-b.png"
        self.owner.events["gift"].append(row)
        with patch("mate_gifts.catalog_rows", return_value=[dict(name="礼物甲", icon_url=first)]) as read:
            self.owner.draw()
            self.assertEqual(self.feed.art.get.call_args.args[0], first)
            read.return_value = [dict(name="礼物甲", icon_url=second)]
            self.feed.reset_room()
            self.owner.draw()
            self.assertEqual(self.feed.art.get.call_args.args[0], second)
            self.assertEqual(read.call_count, 2)

    def test_display_threshold_filters_only_after_merging_and_refreshes_history(self):
        self.owner.gift_display_threshold = 10
        c = self.owner.panels["gift"]
        self.event("gift", "未知单价")
        self.event("gift", "免费礼物", unit_price=0)

        def send(at, count):
            record_event(self.owner.events, dict(kind="gift", text="小心心", name="昵称", gift_id="463",
                         viewer="a", source="dy-bot", snapshot=False, unit_price=1, count=count,
                         _gift_at=at, gift_image=URL+"heart"), offset=self.owner.offset,
                         gift_display_threshold=self.owner.gift_display_threshold)
            self.owner.draw()

        send(0, 6)
        send(2, 4)
        self.assertFalse(c.find_withtag("feed"))
        self.assertIn("暂无超过 10 抖币的礼物", self.labels(c, "heading"))
        send(5, 1)
        self.assertIn("×11", self.labels(c, "event0"))
        self.assertNotIn("暂无超过 10 抖币的礼物", self.labels(c, "heading"))
        send(6, 1)
        self.assertIn("12 抖币", self.labels(c, "event0"))
        shown = c.find_withtag("event0")
        send(10, 1)
        self.assertEqual(shown, c.find_withtag("event0"))
        self.assertFalse(c.find_withtag("event1"))
        self.owner.gift_display_threshold = 12
        self.owner.draw()
        self.assertFalse(c.find_withtag("feed"))
        self.owner.gift_display_threshold = 0
        self.owner.draw()
        self.assertIn("×1", self.labels(c, "event0"))
        self.assertIn("×12", self.labels(c, "event1"))
        self.assertIn("免费", self.labels(c, "event2"))
        self.assertIn("送出未知单价", self.labels(c, "event3"))

    def test_gift_snapshot_keeps_existing_label_without_timestamp(self):
        self.event("gift", "小心心", unit_price=1)
        self.owner.events["gift"][0].update(snapshot=True, time="已有")
        self.owner.draw()
        self.assert_gift_line()
        self.assertIn("已有", self.labels(self.owner.panels["gift"], "event0"))

    def test_delayed_gift_icon_and_failed_badges_keep_one_line_and_other_rows_stable(self):
        c = self.owner.panels["gift"]
        self.event("gift", "玫瑰", unit_price=1)
        self.event("gift", "小心心", unit_price=2)
        row = self.owner.events["gift"][0]
        row.update(time="23:58", gift_image=URL+"delayed")
        pending = {row["gift_image"]}
        self.feed.art.is_pending = pending.__contains__
        self.feed.art.get.side_effect = lambda url, *_: self.icon if url == row["gift_image"] and not pending else None
        self.owner.draw()
        failed = self.assert_gift_line("event1")
        self.assertFalse(any(c.type(i) == "image" for i in failed))
        self.assertIn("玫瑰", "".join(self.labels(c, "event1")))
        before = c.find_withtag("event1"), c.find_withtag("heading")
        for ready in (False, True):
            if ready:
                pending.clear()
                self.feed.art.on_ready()
            labels = self.labels(c, "event0")
            self.assertTrue({"23", "粉丝 12", "昵称", "×3", "6 抖币"} <= labels.keys())
            self.assertTrue(any("小心心" in text for text in labels))
            contents = self.assert_gift_line()
            self.assertEqual(any(c.type(i) == "image" for i in contents), ready)
            self.assertEqual(before, (c.find_withtag("event1"), c.find_withtag("heading")))
        self.assertEqual(len(self.owner.events["gift"]), 2)

    def test_total_value_free_unknown_and_local_repaint(self):
        left, right = self.owner.panels.values()
        self.event("comment", "听歌")
        self.event("gift", "花")
        self.event("gift", "小心心")
        self.owner.draw()
        stable = left.find_all(), right.find_withtag("heading"), right.find_withtag("event1")
        row = self.owner.events["gift"][0]
        for unit, label in ((1, "3 抖币"), (10, "30 抖币"), (0, "免费"), (None, "")):
            row["unit_price"] = unit
            self.owner.draw()
            self.assert_gift_line()
            labels = self.labels(right, "event0")
            self.assertIn("×3", labels)
            self.assertEqual([s for s in labels if "抖币" in s or s == "免费"], [label] if label else [])
            if label:
                self.assertTrue(any("小心心" in text for text in labels))
                self.assertLess(right.bbox(labels["×3"])[2], right.bbox(labels[label])[0])
            self.assertEqual(stable, (left.find_all(), right.find_withtag("heading"), right.find_withtag("event1")))

    def test_merged_hearts_update_only_their_own_total(self):
        right = self.owner.panels["gift"]
        for at in (0, 4, 7):
            record_event(self.owner.events, dict(kind="gift", text="小心心", name="昵称",
                         viewer="a", gift_id="463", source="dy-bot", snapshot=False,
                         unit_price=1, count=1, _gift_at=at, gift_image=URL+"heart"))
            self.owner.draw()
            if at == 4:
                before_combo = right.find_withtag("event0")
        self.assertEqual(right.find_withtag("event0"), before_combo)
        self.assertEqual(len(self.owner.events["gift"]), 2)
        for i, count in enumerate((2, 1)):
            self.assert_gift_line(f"event{i}")
            labels = self.labels(right, f"event{i}")
            self.assertIn(f"×{count}", labels)
            self.assertEqual([s for s in labels if "抖币" in s], [f"{count} 抖币"])

    def test_long_gift_and_nickname_stay_inline_with_count_and_price(self):
        right = self.owner.panels["gift"]
        name, gift = "昵称\r\n很长" * 12, "超长\n礼物名" * 6
        self.event("gift", gift)
        row = self.owner.events["gift"][0]
        row.update(name=name, time="23:58", unit_price=12345, count=999)
        for width in (140, 240, 320, 528, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.draw()
                self.assert_gift_line()
                labels = self.labels(right, "event0")
                price, count = labels["12332655 抖币"], labels["×999"]
                self.assertLess(right.bbox(count)[2], right.bbox(price)[0])
                self.assertEqual(right.coords(price)[0], width - self.feed.pad)
                self.assertLessEqual(right.bbox("event0")[2], width)
        self.assertEqual(row["name"], name)
        self.assertEqual(row["text"], gift)

    def test_draw_rich_lines_and_wheel(self):
        for kind in self.owner.events:
            self.event(kind, "[比心]🎵")
        self.owner.draw()
        a, b = self.owner.panels.values()
        self.assertGreater(a.bbox("event0")[1], 1200)
        self.assertLess(b.bbox("event0")[1], 120)
        self.assertGreaterEqual(sum(a.type(i) == "image" for i in a.find_withtag("event0")), 3)
        for kind in self.owner.events:
            for n in range(35):
                self.event(kind, "中文内容" * 15 + str(n))
        self.owner.draw()
        for canvas in (a, b):
            self.assertGreater(canvas.bbox("event0")[1], canvas.bbox("event1")[1])
            self.assertLessEqual(canvas.bbox("event0")[3], self.owner.h)
            self.assertLessEqual(canvas.bbox("event0")[2], self.owner.width)
        self.feed.scroll("gift", 120)
        self.assertGreater(self.owner.offset["gift"], 0)
        self.assertEqual(self.owner.offset["comment"], 0)
        self.feed.scroll("gift", -120)
        self.assertEqual(self.owner.offset["gift"], 0)

    def test_missing_pictures_keep_labels_and_text(self):
        self.feed.art.get.return_value = None
        self.event("comment", "点歌[比心]")
        self.owner.draw()
        panel = self.owner.panels["comment"]
        labels = [panel.itemcget(item, "text") for item in panel.find_withtag("event0") if panel.type(item) == "text"]
        for text in ("23", "粉丝 12", "点歌", "[比心]"):
            self.assertIn(text, labels)

    def test_delayed_image_redraws_each_occurrence_without_new_row(self):
        events = self.owner.events
        record_event(events, dict(kind="comment", text="[看]测试[看]", name="听众",
                                  source="dy-bot", snapshot=False))
        self.owner.draw()
        canvas = self.owner.panels["comment"]
        self.assertFalse(self.feed.images)
        record_event(events, sticker_update(dict(type="emotes", emotes=[dict(text="[看]", image=URL+"look")])))
        self.owner.draw()
        self.assertEqual(len(events["comment"]), 1)
        self.assertEqual(len(self.feed.images), 2)
        self.assertEqual(events["comment"][0]["text"], "[看]测试[看]")
        self.assertGreater(canvas.bbox("event0")[1], 1200)

    def test_nickname_and_body_use_color_icons_and_clip_at_emoji_boundary(self):
        self.feed.art.emoji = Mock(return_value=self.icon)
        self.owner.width = 370
        record_event(self.owner.events, dict(kind="comment", name="听众🦔" + "长" * 50,
                                             text="唱歌👩‍🎤", snapshot=False))
        self.owner.draw()
        canvas = self.owner.panels["comment"]
        items = canvas.find_withtag("event0")
        self.assertEqual([c.args[0] for c in self.feed.art.emoji.call_args_list], ["🦔", "👩‍🎤"])
        self.assertEqual(sum(canvas.type(i) == "image" for i in items), 2)
        labels = [canvas.itemcget(i, "text") for i in items if canvas.type(i) == "text"]
        self.assertIn("…", labels)
        self.assertFalse(any("🦔" in t or "👩" in t for t in labels))
        self.assertLessEqual(canvas.bbox("event0")[2], self.owner.width)

    def test_activity_is_inline_and_identical_comments_stay_comments(self):
        canvas = self.owner.panels["comment"]
        events = self.owner.events["comment"]
        for kind, count, text in (("like", 0, "为主播点赞"), ("like", 1, "为主播点赞"),
                                  ("like", 12, "为主播点赞"), ("follow", 1, "关注了主播"),
                                  ("comment", 12, "为主播点赞"), ("comment", 1, "关注了主播")):
            events.append(dict(kind=kind, count=count, name="小林", text=text, time="21:10"))
        self.owner.draw()
        colors = []
        baselines = []
        for i, row in enumerate(events):
            items = {canvas.itemcget(j, "text"): j for j in canvas.find_withtag(f"event{i}")
                     if canvas.type(j) == "text"}
            label = items["为主播点赞 ×12" if i == 2 else row["text"]]
            colors.append(canvas.itemcget(label, "fill"))
            name = items["小林"]
            baselines.append(canvas.coords(name)[1])
            self.assertNotIn("21:10", items)
            self.assertFalse(any(canvas.type(j) == "line" for j in canvas.find_withtag(f"event{i}")))
            self.assertEqual(canvas.coords(label)[1], canvas.coords(name)[1])
            if row["kind"] == "comment":
                self.assertLess(canvas.coords(name)[0], canvas.coords(items["："])[0])
                self.assertLess(canvas.coords(items["："])[0], canvas.coords(label)[0])
            else:
                self.assertNotIn("：", items)
                self.assertGreater(canvas.bbox(label)[0], canvas.bbox(name)[2])
        self.assertEqual(len({a - b for a, b in zip(baselines, baselines[1:])}), 1)
        self.assertEqual(len(set(colors[:3])), 1)
        self.assertEqual(colors[4], colors[5])
        self.assertEqual(len(set(colors)), 3)
        self.feed.art.get.assert_not_called()
        self.owner._later.assert_not_called()
        stable = canvas.find_all()
        self.owner.draw()
        self.assertEqual(canvas.find_all(), stable)

    def test_activity_reserves_action_and_count_before_shortening_long_name(self):
        canvas = self.owner.panels["comment"]
        self.feed.art.emoji = Mock(return_value=self.icon)
        row = dict(kind="like", name="🦔" + "听众" * 25, text="为主播点赞", count=120,
                   badges=[URL+"grade"], time="21:10")
        self.owner.events["comment"].append(row)
        for width in (240, 370, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.draw()
                items = canvas.find_withtag("event0")
                self.assertEqual(sum(canvas.type(i) == "image" for i in items), 2)
                texts = {canvas.itemcget(i, "text"): i for i in items if canvas.type(i) == "text"}
                label = texts["为主播点赞 ×120"]
                self.assertNotIn("21:10", texts)
                self.assertEqual(len({canvas.coords(i)[1] for i in items}), 1)
                self.assertGreater(canvas.bbox(label)[0], canvas.bbox(texts["…"])[2])
                self.assertLessEqual(canvas.bbox("event0")[2], width)
                self.assertLessEqual(canvas.bbox("event0")[3], self.owner.h)

    def test_merged_likes_and_follow_keep_badges_and_no_divider(self):
        canvas = self.owner.panels["comment"]
        base = dict(name="小林", viewer="同一观众", snapshot=False, source="dy-bot",
                    badges=[URL+"grade", URL+"fans"], is_admin=True)
        for amount in (1, 1):
            record_event(self.owner.events, dict(base, kind="like", text="为主播点赞", count=amount))
            self.owner.draw()
        record_event(self.owner.events, dict(base, kind="follow", text="关注了主播", count=0))
        self.owner.draw()
        for tag, action in (("event0", "关注了主播"), ("event1", "为主播点赞 ×2")):
            items = canvas.find_withtag(tag)
            self.assertEqual(set(self.labels(canvas, tag)), {"管", "小林", action})
            self.assertEqual(sum(canvas.type(i) == "image" for i in items), 2)
            self.assertFalse(any(canvas.type(i) == "line" for i in items))
            self.assertEqual(len({canvas.coords(i)[1] for i in items if canvas.type(i) in ("image", "text")}), 1)

    def test_pending_sticker_reserves_space_and_only_repaints_affected_row(self):
        self.event("gift", "测试花")
        self.event("comment", "上一条")
        self.event("comment", "前[比心]后")
        url = URL + "emote"
        pending = {url}
        self.feed.art.is_pending = pending.__contains__
        self.feed.art.get.side_effect = lambda link, *_: None if link in pending else self.icon
        self.owner.draw()
        c, other = self.owner.panels.values()
        unchanged = c.find_withtag("event1"), c.find_withtag("heading"), other.find_all()

        def labels():
            return {c.itemcget(i, "text"): c.coords(i) for i in c.find_withtag("event0") if c.type(i) == "text"}

        self.assertNotIn("[比心]", labels())
        self.assertTrue(any(c.type(i) == "oval" for i in c.find_withtag("event0")))
        after = labels()["后"]
        self.feed.art.on_ready()
        self.assertEqual(self.owner.draw.call_count, 1)
        pending.clear()
        self.feed.art.on_ready()
        self.assertEqual(self.owner.draw.call_count, 2)
        self.assertEqual(after, labels()["后"])
        self.assertFalse(any(c.type(i) == "oval" for i in c.find_withtag("event0")))
        self.assertEqual(unchanged, (c.find_withtag("event1"), c.find_withtag("heading"), other.find_all()))

    def test_failure_after_placeholder_restores_text_and_detaches_shared_cache(self):
        self.feed.close()
        art = Mock()
        art.get.return_value = None
        art.is_pending.return_value = True
        self.feed = Feed(self.owner, art=art)
        self.addCleanup(self.feed.close)
        self.event("comment", "[比心]")
        self.owner.draw()
        art.is_pending.return_value = False
        art.on_ready()
        c = self.owner.panels["comment"]
        self.assertIn("[比心]", [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"])
        self.feed.close()
        self.assertIsNone(art.on_ready)
        art.close.assert_not_called()
        self.assertFalse(c.find_all())

    def test_bulk_replacements_keep_canvas_ids_without_stale_content(self):
        left, right = self.owner.panels.values()
        original = None
        for batch in range(30):
            for kind, events in self.owner.events.items():
                events.clear()
                for i in range(60):
                    events.append(dict(kind=kind, name=f"观众{batch:02}", text=f"内容{i:02}",
                                       count=batch + 1, unit_price=3, gift_image=URL+"heart",
                                       badges=[URL+"grade", URL+"fans"]))
            self.owner.draw()
            current = [c.find_withtag("feed") for c in (left, right)]
            if original is None:
                original = current
            self.assertEqual(current, original)
            for c in (left, right):
                self.assertIn(f"观众{batch:02}", self.labels(c, "event0"))
                self.assertLess(c.find_all().index(c.find_withtag("feed")[-1]),
                                c.find_all().index(c.find_withtag("heading")[0]))
            self.assertIn(f"×{batch + 1}", self.labels(right, "event0"))
            self.assertIn(f"{3 * (batch + 1)} 抖币", self.labels(right, "event0"))

    def test_reused_rows_match_fresh_layout_after_content_geometry_and_icon_changes(self):
        for kind in self.owner.events:
            self.event(kind, "原始")
            self.event(kind, "内容")
        self.owner.draw()
        left, right = self.owner.panels.values()
        same_shape = [c.find_withtag("event0") for c in (left, right)]
        icon = tk.PhotoImage(master=self.owner.root, width=30, height=22)
        self.feed.art.get.return_value = icon
        for kind, events in self.owner.events.items():
            events.clear()
            self.event(kind, "跨行长评论" * 12 if kind == "comment" else "玫瑰", is_admin=True)
            self.event(kind, "新消息")
            events[0]["name"] = "花花 $[1]"
        self.owner.draw()
        self.assertEqual(same_shape, [c.find_withtag("event0") for c in (left, right)])
        self.assertNotIn(self.icon, self.feed.images)

        def snapshot():
            return [(c.type(item), c.coords(item),
                     c.itemcget(item, "image" if c.type(item) == "image" else "fill"),
                     c.itemcget(item, "text") if c.type(item) == "text" else "")
                    for c in (left, right) for tag in ("event0", "event1") for item in c.find_withtag(tag)]

        reused = snapshot()
        self.feed.reset_room()
        self.owner.draw()
        self.assertEqual(reused, snapshot())

    def test_full_columns_reuse_items_and_bound_active_rows(self):
        for n in range(80):
            for kind in self.owner.events:
                self.event(kind, str(n))
        self.owner.draw()
        c, other = self.owner.panels.values()
        before = c.find_all()
        other_before = other.find_all()
        first = c.find_withtag("event0")
        self.owner.draw()
        self.assertEqual(c.find_all(), before)
        scheduled = []
        self.owner._later.side_effect = lambda delay, callback: scheduled.append(callback)
        for n in range(90):
            self.event("comment", str(n))
            self.owner.draw()
            if n == 0:
                self.assertEqual(first, c.find_withtag("event1"))
                # 首条开启滑动，顶部保留将要移出的行。连续刷屏不再绘制这部分。
                self.assertGreater(len(c.find_all()), len(before))
            else:
                self.assertEqual(len(c.find_all()), len(before))
            tags = [row.tag for row in self.feed._rows["comment"].values()]
            self.assertEqual(len(tags), len(set(tags)))
            self.assertLess(max(int(tag[3:]) for tag in tags), 160)
        self.assertEqual(len(scheduled), 1)
        while scheduled:
            scheduled.pop()()
        self.assertLessEqual(c.bbox("event0")[3], self.owner.h)
        self.assertEqual(other.find_all(), other_before)

        self.owner.offset["comment"] = 10**6
        self.owner.draw()
        self.assertIsNone(c.bbox("event0"))
        self.assertIsNotNone(c.bbox("event79"))
        self.assertLessEqual(len(c.find_all()), len(before) + 1)
        self.owner.width, self.owner.h = 350, 800
        self.owner.draw()
        self.assertIsNotNone(c.bbox("event79"))
        self.assertLessEqual(c.bbox("event79")[2], 350)
        self.owner.offset["comment"] = 0
        self.owner.draw()
        self.assertIsNotNone(c.bbox("event0"))
        self.assertIsNone(c.bbox("event79"))

    def test_text_width_cache_is_per_font_and_bounded(self):
        self.owner.draw()
        face = self.feed.font(22, True)
        from tkinter import font as tkfont
        measure = tkfont.Font.measure
        with patch.object(tkfont.Font, "measure", autospec=True, side_effect=measure) as calls:
            width = face.measure("同样的礼物")
            self.assertEqual(face.measure("同样的礼物"), width)
            self.assertEqual(calls.call_count, 1)
            self.assertLess(self.feed.font(12).measure("同样的礼物"), width)
            self.assertEqual(calls.call_count, 2)
        for i in range(300):
            face.measure(str(i))
        long = "超长评论" * 80
        self.assertEqual(face.measure(long), measure(face, long))
        self.assertNotIn(long, face._widths)
        self.assertLessEqual(len(face._widths), 128)
        self.owner.width = 368
        self.owner.draw()
        self.assertIsNot(self.feed.font(22, True), face)

    def test_continuous_arrivals_stop_sliding_and_quiet_period_restores_it(self):
        self.event("comment", "第一条")
        self.owner.draw()
        with patch("mate_feed.monotonic", return_value=100) as clock:
            self.event("comment", "第二条")
            self.owner.draw()
            self.assertGreater(self.feed._shift["comment"], 0)
            clock.return_value += .08
            self.event("comment", "第三条")
            self.owner.draw()
            self.assertEqual(self.feed._shift["comment"], 0)
            self.owner._later.call_args.args[1]()
            self.assertNotIn("comment", self.feed._animating)
            clock.return_value += .21
            self.event("comment", "第四条")
            self.owner.draw()
            self.assertGreater(self.feed._shift["comment"], 0)
