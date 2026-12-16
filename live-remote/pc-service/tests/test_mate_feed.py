"""用内存图片和隐藏 Tk 画布检查互动栏，无需开播。"""

import tkinter as tk
from queue import SimpleQueue
import unittest
from unittest.mock import Mock, patch

from mate_dy_events import DyEvents, sticker_update
from mate_events import BoardRefresh, board_history
from mate_feed import Feed, fragments, placements
from mate_monitor import Monitor, donor_label, record_event


URL = "https://p3-webcast.douyinpic.com/static/"


class Ordering(unittest.TestCase):
    def test_short_and_full_lists(self):
        self.assertEqual(placements("comment", [80, 100], 50, 450, 0), ([370, 270], 0))
        self.assertEqual(placements("gift", [80, 100], 50, 450, 0), ([150, 50], 0))
        for kind in ("comment", "gift"):
            rows = [60, 200, 100, 120]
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

    def setUp(self):
        try:
            window = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        window.withdraw()
        self.addCleanup(window.destroy)
        events = board_history(dy=self.dy)
        self.owner = Mock(root=window, width=704, h=1440, ready={"gift", "comment"}, events=events,
                          preview_rect=(704, 0, 1856, 864), offset=dict.fromkeys(events, 0),
                          error="", dy=self.dy, online=None, hide_online=False, song_vote=None,
                          panels={k: tk.Canvas(window, width=704, height=1440) for k in events})
        self.feed = Feed(self.owner)
        self.owner.draw.side_effect = lambda: self.feed.draw(donor_label)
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


class AdminCanvasTests(_CanvasCase):
    dy = True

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
        self.assertEqual(left.bbox("event1"), bounds[1])
        self.assertFalse(left.find_withtag("event2"))
        self.assertEqual(gifts, right.find_all())
        self.owner.hide_online = False
        self.owner.draw()
        self.assertIn("暂时隐藏", self.labels(left, "event1"))
        self.assertEqual([left.bbox(f"event{i}") for i in range(3)], bounds)

    def test_online_stays_clear_of_title_and_scroll_action(self):
        left = self.owner.panels["comment"]
        self.owner.dy, self.owner.online = True, 1234567890
        for i in range(50):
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
            labels = self.labels(right, "event0")
            self.assertIn("×3", labels)
            self.assertEqual([s for s in labels if "抖币" in s or s == "免费"], [label] if label else [])
            if label:
                self.assertEqual(right.coords(labels[label])[1], right.coords(labels["小心心"])[1])
                self.assertLess(right.bbox(labels["×3"])[2], right.bbox(labels[label])[0])
            self.assertEqual(stable, (left.find_all(), right.find_withtag("heading"), right.find_withtag("event1")))

    def test_merged_hearts_update_only_their_own_total(self):
        right = self.owner.panels["gift"]
        for at in (0, 4, 7):
            record_event(self.owner.events, dict(kind="gift", text="小心心", name="昵称",
                         viewer="a", gift_id="463", source="dy-bot", snapshot=False,
                         unit_price=1, count=1, _gift_at=at, gift_image=URL+"heart"))
            self.owner.draw()
        self.assertEqual(len(self.owner.events["gift"]), 2)
        for i, count in enumerate((2, 1)):
            labels = self.labels(right, f"event{i}")
            self.assertIn(f"×{count}", labels)
            self.assertEqual([s for s in labels if "抖币" in s], [f"{count} 抖币"])

    def test_price_aligns_with_count_after_wrapping_long_name(self):
        right = self.owner.panels["gift"]
        self.event("gift", "超长礼物名" * 6)
        self.owner.events["gift"][0].update(unit_price=12345, count=999)
        for width in (140, 240, 704):
            with self.subTest(width=width):
                self.owner.width = width
                self.owner.draw()
                labels = self.labels(right, "event0")
                price, count = labels["12332655 抖币"], labels["×999"]
                self.assertEqual(right.coords(price), [width - self.feed.pad, right.coords(count)[1]])
                self.assertLess(right.bbox(count)[2], right.bbox(price)[0])
                self.assertLessEqual(right.bbox("event0")[2], width)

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
        for i, row in enumerate(events):
            items = {canvas.itemcget(j, "text"): j for j in canvas.find_withtag(f"event{i}")
                     if canvas.type(j) == "text"}
            label = items["为主播点赞 ×12" if i == 2 else row["text"]]
            colors.append(canvas.itemcget(label, "fill"))
            name = items["小林"]
            if row["kind"] == "comment":
                self.assertGreater(canvas.coords(label)[1], canvas.coords(name)[1])
            else:
                self.assertEqual(canvas.coords(label)[1], canvas.coords(name)[1])
                self.assertGreater(canvas.bbox(label)[0], canvas.bbox(name)[2])
                self.assertLess(canvas.bbox(label)[2], canvas.bbox(items["21:10"])[0])
        self.assertEqual(len(set(colors[:3])), 1)
        self.assertEqual(colors[4], colors[5])
        self.assertEqual(len(set(colors)), 3)
        self.feed.art.get.assert_not_called()
        self.owner._later.assert_not_called()
        stable = canvas.find_all()
        self.owner.draw()
        self.assertEqual(canvas.find_all(), stable)

    def test_activity_wraps_after_long_name_with_badge_emoji_and_time(self):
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
                self.assertEqual(canvas.coords(label)[0], self.feed.pad)
                self.assertGreater(canvas.bbox(label)[1], canvas.bbox(texts["…"])[3])
                self.assertGreater(canvas.bbox(label)[1], canvas.bbox(texts["21:10"])[3])
                self.assertLessEqual(canvas.bbox("event0")[2], width)
                self.assertLessEqual(canvas.bbox("event0")[3], self.owner.h)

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
            self.assertEqual(len(c.find_all()), len(before))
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
