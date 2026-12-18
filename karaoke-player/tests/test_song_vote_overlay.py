"""评论点歌榜的离屏回归，只用模拟播放头和合成歌曲。"""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

import player
from green_screen_style import (DEFAULT_GREEN_SCREEN_LAYOUT, DEFAULT_GREEN_SCREEN_STYLE,
                                VOTE_TEXT_LIMITS, clean_vote_text)
from song_title import viewer_title


class VoteOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test", "-platform", "offscreen"])
        # Windows 的 offscreen 后端可能没有枚举系统字体。
        db = QtGui.QFontDatabase
        if "Microsoft YaHei" not in db.families():
            for name in ("msyh.ttc", "msyhbd.ttc"):
                font = Path(os.environ.get("WINDIR", "")) / "Fonts" / name
                if font.is_file():
                    index = db.addApplicationFont(str(font))
                    cls.addClassCleanup(db.removeApplicationFont, index)

    def new_window(self, *, service_mode=True):
        engine = Mock(playing=False, volume_pct=50)
        engine.current_ms.return_value = 0
        with patch("player.AudioEngine", return_value=engine):
            win = player.KaraokeWindow(player._IdleSong(), publish_smtc=False, service_mode=service_mode)
        self.addCleanup(win.deleteLater)
        win.smtc_timer.stop()
        return win

    def setUp(self):
        self.win = self.new_window()
        self.data = dict(visible=True, top=[dict(title="晴天[副歌-2]", count=12),
                                            dict(title="长歌名" * 12, count=10),
                                            dict(title="第三首", count=7),
                                            dict(title="第四首", count=2)])

    def send(self, **changes):
        self.win._apply_song_vote_command("song_vote", json.dumps(dict(self.data, **changes)))

    def stdin(self, *commands):
        """走托管模式的真实 stdin 分发；用内存和当前线程替代管道、子进程及事件循环。"""
        stream = Mock(argv=["player.py", "--hidden", "--paused", "--no-smtc"],
                      stdin=io.StringIO("\n".join(commands)))
        with (patch("sys.argv", stream.argv),
              patch.multiple(player, sys=stream, os=Mock(), time=Mock(), app_icon=Mock(),
                             Song=Mock(side_effect=AssertionError("离屏测试不得读实际曲库")),
                             QtWidgets=Mock(), threading=Mock(), KaraokeWindow=Mock(return_value=self.win))):
            player.main()
            player.threading.Thread.call_args.kwargs["target"]()

    def state(self):
        with redirect_stdout(io.StringIO()) as out:
            self.win._smtc_tick()
        return json.loads(out.getvalue().removeprefix("STATE "))

    def render(self):
        image = QtGui.QImage(self.win.size(), QtGui.QImage.Format_RGBA8888)
        image.fill(QtCore.Qt.transparent)
        self.win.render(image)
        return image

    def painted_bounds(self, draw):
        """单独绘制一层，按非透明像素核对绘制位置与逻辑外框。"""
        image = QtGui.QImage(self.win.size(), QtGui.QImage.Format_RGBA8888)
        image.fill(QtCore.Qt.transparent)
        with QtGui.QPainter(image) as painter:
            draw(painter)
        pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4)
        y, x = np.nonzero(pixels[:, :, 3])
        self.assertTrue(x.size)
        return QtCore.QRectF(x.min(), y.min(), x.max() - x.min() + 1, y.max() - y.min() + 1)

    def test_only_current_top_three_and_no_internal_title_suffixes(self):
        self.assertIs(player._viewer_title, viewer_title)
        self.assertEqual(viewer_title("  甲[中间]乙 [版本][副歌-2]  "), "甲[中间]乙")
        self.send()
        status, rows = self.win._song_vote
        self.assertIsNone(status)
        self.assertEqual(rows, (("晴天", 12), ("长歌名长歌", 10), ("第三首", 7)))
        self.send(paused=True)
        self.assertEqual(self.win._song_vote[0], "投票已暂停")
        self.send(locked=True, paused=True)
        self.assertEqual(self.win._song_vote, ("本轮已截止", rows))
        self.send(top=[])
        self.assertEqual(self.win._song_vote, (None, ()))
        self.assertIsNotNone(self.win._song_vote_bbox())

    def test_song_title_preserves_graphemes_without_ellipsis(self):
        for prefix in ("春夏秋冬天", "春夏秋冬👩🏽‍🎤", "🇨🇳🎵e\u0301蓝天", "1234❤️"):
            self.assertEqual(player._vote_song_title(prefix + "歌[版本]"), prefix)
        self.assertEqual(player._vote_song_title(" 两个字 [版本]"), "两个字")
        self.assertEqual(player._vote_song_title("春夏\ud800秋冬天气"), "春夏秋冬天")
        self.assertEqual(viewer_title("一起去看流星雨[版本]"), "一起去看流星雨")

    def test_text_sanitization_limits_and_defaults(self):
        for key, limit in VOTE_TEXT_LIMITS.items():
            self.assertIsNone(clean_vote_text(key, 3))
            text = ' \r\n"你"\x00\t好\u2028\u2029\ud800 👩🏽‍🎤\udcff  '
            self.assertEqual(clean_vote_text(key, text), '"你"好 👩🏽‍🎤')
            self.assertEqual(clean_vote_text(key, "字" * 60), "字" * limit)
            self.assertEqual(clean_vote_text(key, "\n\t　"), DEFAULT_GREEN_SCREEN_STYLE[key])
            for blank in ("\u200c \u200d", "\ufe0f\u0300", "\u2800\u3164", "\u200d" * limit + "听"):
                self.assertEqual(clean_vote_text(key, blank), DEFAULT_GREEN_SCREEN_STYLE[key])

    def assert_default_layout(self, win):
        for key, expected in (DEFAULT_GREEN_SCREEN_STYLE | DEFAULT_GREEN_SCREEN_LAYOUT).items():
            value = getattr(win, key)
            self.assertEqual(value.name() if isinstance(value, QtGui.QColor) else value, expected, key)

    def test_initial_style_and_layout_match_for_managed_and_standalone_windows(self):
        for win in (self.win, self.new_window(service_mode=False)):
            self.assert_default_layout(win)
            self.assertEqual((win.setlist_y, win.gift_x, win.gift_y, win.song_vote_pos), (392, 0, 419, (4, 440)))
            self.assertEqual((win.lyric_pt, win.vote_scale, win.vote_title), (24, .66, "想听什么你来选"))
            win.set_song_vote(self.data)
            self.assertEqual(win._song_vote_bbox().topLeft().toTuple(), (4, 440))
        self.assertEqual(self.state()["layout_revision"], 0)

    def test_live_style_and_reset_through_stdin_preserve_results(self):
        win = self.win
        self.stdin("song_vote " + json.dumps(self.data))
        original = win._song_vote
        default = self.render()
        self.stdin("song_vote_pos 140 100", 'vote_title "你点歌，我来唱"', 'vote_subtitle "请发歌名 🎤"',
                   'vote_subtitle null', 'vote_title invalid', 'vote_scale 1.200')
        self.assertEqual((win.vote_title, win.vote_subtitle, win.vote_scale),
                         ("你点歌，我来唱", "请发歌名 🎤", 1.2))
        self.assertNotEqual(default, self.render())
        self.assertEqual(win._song_vote, original)
        self.stdin("style_reset")
        self.assert_default_layout(win)
        self.assertEqual(self.state()["layout_revision"], 0)
        self.assertEqual(default, self.render())

    def test_numbered_reset_acknowledges_layout_without_changing_content_or_switches(self):
        win = self.win
        self.send(locked=True)
        original = win._song_vote
        self.stdin('setlist ["测试歌"]', 'gifts [{"text":"点歌"}]', "pos -78 129",
                   "setlist_show 0", "gifts_show 0", "pitch 0", "setlist_y 165", "gift_pos 70 310",
                   "song_vote_pos auto", "lyric_font 40", "setlist_font 30", "gift_scale 1.5",
                   "style_reset 0", "style_reset -3", "style_reset bad")
        self.assertEqual(win.setlist_y, 165)
        self.assertIsNone(win.song_vote_pos)
        self.stdin("style_reset 123")
        self.assert_default_layout(win)
        self.assertEqual(win._song_vote, original)
        self.assertEqual(win.gift_items, [dict(icon="", text="点歌")])
        self.assertEqual(win.setlist_titles, ["测试歌"])
        for _ in range(2):
            state = self.state()
            self.assertEqual(state["layout_revision"], 123)
            self.assertEqual((state["win_x"], state["win_y"]), (-78, 129))
            self.assertEqual((state["gifts_show"], state["setlist_show"], state["pitch"]), (False,) * 3)
            self.assertEqual((state["setlist_y"], state["gift_x"], state["gift_y"], state["song_vote_pos"]),
                             (392, 0, 419, [4, 440]))
        self.stdin("style_reset 124", "style_reset")
        self.assertEqual(self.state()["layout_revision"], 124)

    def test_reset_cancels_pending_component_drags(self):
        win = self.win
        win.set_setlist(["测试歌"])
        win.set_gifts([dict(text="点歌")])
        self.send()
        pointer = Mock()
        pointer.button.return_value = QtCore.Qt.LeftButton
        for element in (win._setlist_bbox, win._gift_bbox, win._song_vote_bbox):
            with self.subTest(element=element.__name__):
                self.stdin("setlist_y 30", "gift_pos 250 150", "song_vote_pos 40 250")
                pointer.position.return_value = element().center()
                win.mousePressEvent(pointer)
                self.assertTrue(win._setlist_drag or win._gift_drag or win._song_vote_drag is not None)
                self.stdin("style_reset")
                pointer.position.return_value = QtCore.QPointF(330, 330)
                win.mouseMoveEvent(pointer)
                win.mouseReleaseEvent(pointer)
                self.assert_default_layout(win)

    def test_startup_acknowledgement_preserves_restored_style_and_positions(self):
        self.stdin("setlist_y 110", "gift_pos 25 250", "song_vote_pos 305 350",
                   "vote_scale 1.150", 'vote_title "自选歌单"', "lyric_font 33", "layout_revision 28")
        self.stdin("layout_revision", "layout_revision 0", "layout_revision -3", "layout_revision bad")
        state = self.state()
        self.assertEqual(state["layout_revision"], 28)
        self.assertEqual((state["setlist_y"], state["gift_x"], state["gift_y"], state["song_vote_pos"]),
                         (110, 25, 250, [305, 350]))
        self.assertEqual((self.win.vote_scale, self.win.vote_title, state["lyric_pt"]), (1.15, "自选歌单", 33))
        self.stdin("song_vote_pos auto", "layout_revision 29")
        self.assertEqual(self.state()["layout_revision"], 29)
        self.assertIsNone(self.state()["song_vote_pos"])

    def test_late_commands_cannot_undo_newer_startup_layout(self):
        # 播放器重启时同步回填完成，管道才读到上一个进程遗留的指令。
        self.stdin("setlist_y 130", "vote_scale 1.120", "song_vote_pos 230 300", "layout_revision 23",
                   "style_reset 22", "layout_revision 21")
        state = self.state()
        self.assertEqual(state["layout_revision"], 23)
        self.assertEqual(state["setlist_y"], 130)
        self.assertEqual(state["song_vote_pos"], [230, 300])
        self.assertEqual(self.win.vote_scale, 1.12)
        self.stdin("style_reset 24")
        self.assert_default_layout(self.win)
        self.assertEqual(self.state()["layout_revision"], 24)

    def test_opening_title_shrinks_only_when_vote_leaves_too_little_room(self):
        win = self.win
        win.song.title = "测试歌名"
        win.song.artist = "测试原唱"
        win.set_setlist(["测试歌名"])
        self.send()

        def title():
            return self.painted_bounds(lambda p: win._draw_title_card(p, win.width(), win.height(), 1))

        original = title()
        win._apply_style_command("vote_scale", "1.500")
        vote = win._song_vote_bbox()
        small = title()
        self.assertLess(small.height(), original.height())
        self.assertGreaterEqual(small.top(), vote.bottom())
        self.assertLessEqual(small.bottom(), win._main_area()[1])
        self.assertAlmostEqual(small.center().x(), win.width() / 2, delta=4)
        self.assertEqual(win._song_vote_bbox(), vote)
        self.assertEqual(self.state()["song_vote_pos"], [4, 440])
        win._apply_style_command("vote_scale", "0.660")
        self.assertEqual(title(), original)

    def test_large_fonts_keep_setlist_clear_of_pitch_without_overwriting_saved_position(self):
        win = self.win
        win.set_setlist(["测试歌曲"])
        self.send()
        original = win._setlist_bbox()
        for lyric_pt, setlist_pt in ((52, 20), (56, 40)):
            win._apply_style(dict(lyric_pt=lyric_pt, setlist_pt=setlist_pt))
            band = win._setlist_bbox()
            self.assertLessEqual(band.bottom(), win._layout()[0])
            self.assertTrue(band.contains(self.painted_bounds(lambda p: win._draw_setlist(p, win.width()))))
            self.assertEqual(win._main_area()[0], band.bottom())
            self.assertFalse(band.intersects(win._song_vote_bbox()))
            self.assertEqual(self.state()["setlist_y"], 392)
        win._apply_style(dict(lyric_pt=24, setlist_pt=20))
        self.assertEqual(win._setlist_bbox(), original)

        # 避让后键盘和鼠标都应从画面上的实际位置开始移动。
        win._apply_style(dict(lyric_pt=56, setlist_pt=40))
        win._move_setlist(-1)
        self.assertEqual(win.setlist_y, band.top() - 24)
        win.setlist_y = 392
        pointer = Mock()
        pointer.button.return_value = QtCore.Qt.LeftButton
        pointer.position.return_value = band.center()
        win.mousePressEvent(pointer)
        pointer.position.return_value = band.center() - QtCore.QPointF(0, 9)
        win.mouseMoveEvent(pointer)
        win.mouseReleaseEvent(pointer)
        self.assertEqual(win.setlist_y, band.top() - 9)

    def test_paused_or_locked_uses_status_until_voting_resumes(self):
        win = self.win
        for flag in ("paused", "locked"):
            self.send()
            default = self.render()
            self.send(**{flag: True})
            status = self.render()
            win._apply_style_command("vote_subtitle", '"我想听哪首歌"')
            self.assertEqual(status, self.render())
            self.send()
            self.assertNotEqual(default, self.render())
            win._apply_style_command("vote_subtitle", '"  "')
            self.assertEqual(default, self.render())

    def test_long_title_keeps_clearance_for_both_decorations(self):
        win = self.win
        win._apply_style(dict(vote_title="春夏秋冬" * 5, vote_subtitle="甲乙丙丁" * 9))
        self.send()
        image = win._build_song_vote_pix().toImage()
        dpr = image.devicePixelRatio()
        # 声波和标题一起收紧后，两端仍保留描边，左右声波与标题之间均留透明空隙。
        for x in (0, round(27 * dpr), round((win._VOTE_W - 27) * dpr), image.width() - 1):
            self.assertFalse(any(image.pixelColor(x, y).alpha() for y in range(round(40 * dpr))))

    def test_rank_and_counts_span_widest_heading_across_dpi(self):
        win = self.win
        # 标题与提示语谁更宽就跟谁对齐。两侧装饰不计入文字宽度。
        for title, subtitle in (("想听什么你来选", "评论发送歌名 · 每人每首限3票"),
                                ("点歌", "评论发送歌名 · 每人每首限3票"),
                                ("想听什么你来选", "快来投票"), ("一起点歌", "评论歌名"),
                                ("榜", "票"), ("i", "."), ("春夏秋冬" * 5, "甲乙丙丁" * 9)):
            win._apply_style(dict(vote_title=title, vote_subtitle=subtitle))
            for dpr in (1., 1.25, 1.5, 2.):
                with self.subTest(title=title, dpr=dpr), patch.object(win, "devicePixelRatioF", return_value=dpr):
                    self._assert_vote_edges(dpr)

    def _assert_vote_edges(self, dpr):
        win = self.win

        def draw(titles, counts):
            self.send(top=[dict(title=t, count=c) for t, c in zip(titles, counts)])
            frame = win._build_song_vote_pix().toImage().convertToFormat(QtGui.QImage.Format_RGBA8888)
            pixels = np.frombuffer(frame.constBits(), np.uint8).reshape(frame.height(), frame.width(), 4)
            return pixels[:, :, 3].copy()

        titles = ("成都", "理想", "小行迹")
        short = draw(titles, (1, 1, 1))
        original = win._song_vote_bbox()
        two = draw(titles, (10, 9, 2))
        long = draw(("三十岁的女人", "大雨还在下", "你是我的眼"), (12345678, 12345, 999))
        self.assertEqual(win._song_vote_bbox(), original)
        self.assertEqual(original.topLeft().toTuple(), (4, 440))
        # 从个位到十位，名次、歌名和标题的位置都不跳动。
        end = round(135 * dpr)
        self.assertTrue(np.array_equal(short[:, :end], two[:, :end]))
        # 只量白色的文字，不包含金色声波或黑色描边。
        frame = win._build_song_vote_pix().toImage().convertToFormat(QtGui.QImage.Format_RGBA8888)
        pixels = np.frombuffer(frame.constBits(), np.uint8).reshape(frame.height(), frame.width(), 4)
        header = np.flatnonzero((pixels[:round(win._VOTE_HEAD * dpr), :, 2] > 150).any(axis=0))
        if (header[-1] - header[0]) / dpr < 147:
            # 两行都很短时仍留足 150 个逻辑像素，并核对长歌名区域确实有亮色笔画。
            left, right = (win._VOTE_W - 150) / 2, (win._VOTE_W + 150) / 2
            song = pixels[round(72 * dpr):round(108 * dpr), round((left + 30) * dpr):round((left + 84) * dpr), 0]
            self.assertGreater((song > 160).sum(), 100 * dpr ** 2)
        else:
            left, right = header[0] / dpr, header[-1] / dpr
        for mask in (short, two, long):
            for index in range(3):
                y = win._VOTE_HEAD + index * win._VOTE_ROW
                band = mask[round(y * dpr):round((y + win._VOTE_ROW) * dpr)]
                xs = np.flatnonzero(band.any(axis=0))
                # 文字本身两端有字距，下面的名次和票数各计入了 2 像素外描边。
                self.assertAlmostEqual(xs[0] / dpr + 2, left, delta=3)
                self.assertAlmostEqual(xs[-1] / dpr - 2, right, delta=3)
                self.assertGreater(xs[0], 0)
                self.assertLess(xs[-1], mask.shape[1] - 1)
                self.assertGreaterEqual((np.diff(xs).max() - 1) / dpr, 6)

    def test_scale_keeps_dragged_board_under_lowered_setlist(self):
        win = self.win
        win._apply_style(dict(lyric_pt=29, vote_scale=.8))
        win.set_setlist(["测试歌"])
        win.setlist_y = 375
        win._apply_song_vote_command("song_vote_pos", "392 440")
        self.send()
        original = win._song_vote_bbox()
        self.assertAlmostEqual(original.width(), win._VOTE_W * .8)
        for arg, scale in (("-1", .4), ("1", 1), ("2", 1.5), ("nan", 1.5), ("inf", 1.5)):
            win._apply_style_command("vote_scale", arg)
            self.assertEqual(win.vote_scale, scale)
            rect = win._song_vote_bbox()
            self.assertGreaterEqual(rect.top(), win._setlist_bbox().bottom())
            self.assertLess(rect.bottom(), win._layout()[0])
            self.assertLessEqual(rect.width(), win._VOTE_W * scale)
            self.assertEqual(win.song_vote_pos, (392, 440))
            win.show_setlist = False
            self.assertEqual(win._song_vote_bbox(), rect)
            win.show_setlist = True
        win._apply_style_command("vote_scale", "0.800")
        self.assertEqual(win._song_vote_bbox(), original)

    def test_drag_to_setlist_edge_and_restore_after_reopening(self):
        setup = ('setlist ["测试歌"]', "setlist_y 392", "setlist_font 20", "lyric_font 24",
                 "vote_scale 0.660")
        self.stdin(*setup, "song_vote_pos 4 452")
        self.send()
        win = self.win
        band = win._setlist_bbox()
        edge = int(band.bottom())
        # 旧位置保留，只有主播上拖才贴到歌单外框。超过下沿几像素也不能压住歌单。
        self.assertEqual(win._song_vote_bbox().topLeft().toTuple(), (4, 452))
        self.assertEqual(self.state()["song_vote_pos"], [4, 452])
        pointer = Mock()
        pointer.button.return_value = QtCore.Qt.LeftButton
        pointer.position.return_value = QtCore.QPointF(24, 462)
        win.mousePressEvent(pointer)
        pointer.position.return_value = QtCore.QPointF(24, edge + 10 - 5)
        win.mouseMoveEvent(pointer)
        win.mouseReleaseEvent(pointer)
        dragged = win._song_vote_bbox()
        self.assertEqual(dragged.top(), band.bottom())
        self.assertFalse(dragged.intersects(band))
        self.send(visible=False)
        saved = self.state()["song_vote_pos"]
        self.assertEqual(saved, [4, edge])

        self.win = win = self.new_window()
        self.stdin(*setup, "song_vote_pos %d %d" % tuple(saved))
        self.send()
        self.assertEqual(win._song_vote_bbox(), dragged)
        win._apply_style_command("vote_scale", "1.500")
        enlarged = win._song_vote_bbox()
        self.assertGreater(enlarged.width(), dragged.width())
        self.assertEqual(enlarged.top(), band.bottom())
        self.assertLess(enlarged.bottom(), win._layout()[0])
        win.show_setlist = False
        self.assertEqual(win._song_vote_bbox(), enlarged)
        win.show_setlist = True
        win._apply_style_command("vote_scale", "0.660")
        self.assertEqual(win._song_vote_bbox(), dragged)
        self.assertEqual(self.state()["song_vote_pos"], saved)

    def test_idle_and_playing_reuse_pixmap_while_blank_and_hidden_are_clear(self):
        win = self.win
        self.assertIsNone(win._song_vote_bbox())
        self.send()
        box = win._song_vote_bbox().toRect()
        idle = self.render().copy(box)
        self.assertIn(bytes.fromhex("ffcf51ff"), bytes(idle.constBits()))
        cache = win._song_vote_pix
        win.engine.playing = True
        win.engine.current_ms.return_value = 9000
        self.send(top=self.data["top"][:3])
        self.assertEqual(self.render().copy(box), idle)
        self.assertIs(win._song_vote_pix, cache)
        self.send(locked=True)
        self.assertNotEqual(self.render().copy(box), idle)
        win.blank = True
        blank = self.render().copy(box)
        self.assertNotEqual(blank, idle)
        win.blank = False
        self.send(visible=False)
        self.assertIsNone(win._song_vote_bbox())
        self.assertEqual(self.render().copy(box), blank)

    def test_legacy_auto_position_follows_lowered_setlist(self):
        win = self.win
        self.stdin("song_vote_pos auto")
        self.assertIsNone(self.state()["song_vote_pos"])
        win._apply_style(dict(lyric_pt=29, setlist_pt=20))
        win.set_setlist(["测试歌"])
        win.show_setlist = True
        win.setlist_y = 375
        self.send()
        rect = win._song_vote_bbox()
        self.assertEqual(rect.top(), win._setlist_bbox().bottom())
        self.assertGreater(rect.left(), win.width() / 2)
        self.assertLess(rect.bottom(), win._layout()[0])
        self.assertIsNone(win.song_vote_pos)
        win.show_setlist = False
        self.assertEqual(win._song_vote_bbox(), rect)
        win.show_setlist = True
        self.send(top=[])
        self.assertEqual(win._song_vote_bbox().topLeft(), rect.topLeft())
        win.setlist_y = 24
        self.assertLess(win._song_vote_bbox().top(), rect.top())
        win.setlist_y = 375
        win._apply_song_vote_command("song_vote_pos", "110 50")
        self.assertEqual(win._song_vote_bbox().topLeft().toTuple(), (110, 50))

    def test_position_report_and_drag_stay_inside_free_area(self):
        win = self.win
        self.assertEqual(self.state()["song_vote_pos"], [4, 440])
        win._apply_song_vote_command("song_vote_pos", "186 160")
        win._apply_song_vote_command("song_vote_pos", "bad")
        self.send()
        self.assertEqual(win._song_vote_bbox().topLeft().toTuple(), (186, 160))
        pointer = Mock()
        pointer.button.return_value = QtCore.Qt.LeftButton
        pointer.position.return_value = QtCore.QPointF(196, 180)
        win.mousePressEvent(pointer)
        pointer.position.return_value = QtCore.QPointF(110, 200)
        win.mouseMoveEvent(pointer)
        win.mouseReleaseEvent(pointer)
        self.assertEqual(self.state()["song_vote_pos"], [100, 180])
        self.assertIsNone(win._drag_pos)
        win.set_setlist(["测试歌"])
        for lyric_size, list_size in ((29, 20), (56, 40)):
            win._apply_style(dict(lyric_pt=lyric_size, setlist_pt=list_size))
            for win.setlist_y in (24, 145, win._setlist_max_y()):
                rect = win._song_vote_bbox()
                self.assertFalse(rect.intersects(win._setlist_bbox()))
                self.assertLess(rect.bottom(), win._layout()[0])
                self.assertTrue(QtCore.QRectF(win.rect()).contains(rect))
        self.send(visible=False)
        state = self.state()
        self.assertEqual(state["song_vote_pos"], [100, 180])
        self.assertNotIn("song_vote", state)
