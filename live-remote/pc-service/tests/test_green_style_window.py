"""隐藏 Tk 窗口验证绿幕样式和布局。播放器、缓存写入和遥控广播全部隔离。"""

from copy import deepcopy
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock, call, patch

from desktop_slider import Slider
import server


def descendants(parent, kind):
    for child in parent.winfo_children():
        if isinstance(child, kind):
            yield child
        yield from descendants(child, kind)


class GreenStyleWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.send, self.save = Mock(), Mock()
        self.enterContext(patch.dict(server.STATE, server.DEFAULT_GREEN_SCREEN_STYLE,
                                     gift_scale=1.2, gift_color="#abcdef", setlist_pt=28, lyric_pt=40,
                                     vote_scale=.85, vote_title="原主标题", vote_subtitle="原副标题"))
        self.enterContext(patch.multiple(
            server, _ui_root=self.root, _style_root=None, _ui_post=lambda fn: fn(),
            _schedule_dialog_focus=Mock(), _tk_win_close_guard=Mock(), _player_send=self.send,
            _save_persist=self.save, _threadsafe_broadcast=Mock(), _song_vote_pos=[82, 127], _layout_revision=0))
        self.root.report_callback_exception = Mock()
        self.addCleanup(self.root.report_callback_exception.assert_not_called)
        self.addCleanup(self.root.destroy)

    def open_window(self, *, visible=True):
        server.STATE["song_vote"] = dict(visible=visible, round=3)
        self.window = tk.Toplevel(self.root)
        self.window.withdraw()
        # 隐藏窗口收不到键盘和焦点事件。保留实际绑定，测试直接调用其回调。
        self.handlers = {}
        bind = tk.Entry.bind

        def record(entry, sequence, func, add=None):
            self.handlers[entry, sequence] = func
            return bind(entry, sequence, func, add)

        with patch("tkinter.Toplevel", return_value=self.window), patch.object(tk.Entry, "bind", record):
            server._open_style_window()
        self.root.update()
        self.book, = descendants(self.window, ttk.Notebook)
        self.buttons = {b.cget("text").strip(): b for b in descendants(self.window, tk.Button)}
        self.pages = [self.book.nametowidget(name) for name in self.book.tabs()]
        self.title, self.subtitle = descendants(self.pages[3], tk.Entry)
        self.scale, = descendants(self.pages[3], Slider)
        self.send.assert_not_called()

    @staticmethod
    def replace(entry, text):
        entry.delete(0, "end")
        entry.insert(0, text)

    def test_tabs_and_single_percent_steps(self):
        self.open_window(visible=False)
        self.assertEqual(self.book.index("current"), 0)
        tabs = ["礼物菜单", "滚动歌单", "歌词", "点歌榜", "送礼飘屏"]
        self.assertEqual([self.book.tab(p, "text") for p in self.pages], tabs)
        for index, title in enumerate(tabs):
            self.buttons[title].invoke()
            self.root.update()
            self.assertEqual(self.book.index("current"), index)
        self.assertEqual(self.scale.get(), 85)
        self.assertEqual((self.title.get(), self.subtitle.get()), ("原主标题", "原副标题"))
        for requested, expected in ((0, 40), (200, 150), (101, 101)):
            self.scale._change(requested)
            self.assertEqual(self.scale.get(), expected)
        self.scale._finish()
        self.send.assert_called_once_with("vote_scale 1.010")
        self.save.assert_called_once_with()

    def test_fly_simulation_works_without_room_or_switch_and_never_touches_playback(self):
        self.open_window(visible=False)
        self.buttons["送礼飘屏"].invoke()
        self.root.update()
        server.STATE["player_visible"] = False
        before = deepcopy(server.STATE)
        self.buttons["连击"].invoke()
        self.buttons["停止预览"].invoke()
        self.assertEqual(self.send.call_args_list, [call("show"), call("gift_fly demo combo"),
                                                   call("gift_fly demo stop")])
        self.assertEqual(server.STATE, before)
        self.save.assert_not_called()
        server.STATE["player_visible"] = True
        self.send.reset_mock()
        for label in ("普通", "百币", "千币", "双条"):
            self.buttons[label].invoke()
        self.assertEqual(self.send.call_args_list, [call("gift_fly demo " + mode)
                                                   for mode in ("normal", "shine", "grand", "pair")])
        self.send.reset_mock()
        sliders = list(descendants(self.pages[4], Slider))
        for slider, value in zip(sliders, [85, 6.2, 120, 3.5], strict=True):
            slider._change(value)
            slider._finish()
        self.assertEqual(self.send.call_args_list, [call("fly_scale 0.850"), call("fly_duration 6.200"),
                                                   call("fly_intensity 1.200"), call("fly_outline 3.500")])
        with patch("tkinter.colorchooser.askcolor", return_value=(None, "#aabbcc")):
            self.buttons["#FFF5E3"].invoke()
        self.send.assert_called_with("fly_name_color #aabbcc")

    def test_text_limits_commit_on_return_and_focus_out_and_clear_one_line(self):
        self.open_window()
        self.assertEqual(self.book.index("current"), 3)
        self.replace(self.title, "歌\r\n" * 22)
        self.replace(self.subtitle, "字" * 37)
        self.assertEqual(self.title.get(), "歌" * 20)
        self.assertEqual(self.subtitle.get(), "字" * 36)
        self.send.assert_not_called()
        self.handlers[self.title, "<Return>"](tk.Event())
        self.handlers[self.title, "<FocusOut>"](tk.Event())
        self.send.assert_called_once_with('vote_title "' + "歌" * 20 + '"')
        self.assertEqual(server.STATE["vote_subtitle"], "原副标题")
        self.handlers[self.subtitle, "<FocusOut>"](tk.Event())
        self.assertEqual(server.STATE["vote_subtitle"], "字" * 36)
        self.title.delete(0, "end")
        self.handlers[self.title, "<Return>"](tk.Event())
        self.assertEqual(self.title.get(), server.DEFAULT_GREEN_SCREEN_STYLE["vote_title"])
        self.assertEqual(self.subtitle.get(), "字" * 36)
        self.assertEqual(self.save.call_count, 3)

    def test_switch_and_close_flush_only_uncommitted_edits(self):
        self.open_window()
        self.replace(self.title, "  选下一首  ")
        self.buttons["歌词"].invoke()
        self.root.update()
        self.send.assert_called_once_with('vote_title "选下一首"')
        self.buttons["点歌榜"].invoke()
        self.root.update()
        self.assertEqual(self.title.get(), "选下一首")
        self.replace(self.subtitle, "今晚任选")
        self.scale._change(95)
        self.buttons["完成"].invoke()
        self.assertFalse(self.window.winfo_exists())
        self.assertCountEqual(self.send.call_args_list, [
            call('vote_title "选下一首"'), call('vote_subtitle "今晚任选"'), call("vote_scale 0.950")])
        self.assertEqual(self.save.call_count, 3)

    def test_reset_restores_style_and_layout_only_after_confirmation(self):
        server.STATE.update(setlist_y=79, gift_x=64, gift_y=155, player_x=-300, player_y=80,
                            setlist_visible=False, gifts_visible=False, pitch_visible=False,
                            setlist=["test"], gifts=[dict(id="1", text="点歌")])
        self.open_window()
        before = deepcopy(server.STATE)
        self.replace(self.title, "编辑中的标题")
        self.scale._change(119)
        reset = self.buttons["恢复全部默认"]
        with patch("tkinter.messagebox.askyesno", side_effect=[False, True]) as confirm:
            reset.invoke()
            self.assertEqual((self.title.get(), self.scale.get()), ("编辑中的标题", 119))
            self.assertEqual(server.STATE, before)
            self.assertEqual(server._song_vote_pos, [82, 127])
            self.assertEqual(server._layout_revision, 0)
            self.send.assert_not_called()
            self.save.assert_not_called()
            reset.invoke()
            self.assertEqual(confirm.call_count, 2)
        defaults = server.DEFAULT_GREEN_SCREEN_STYLE
        # 只有绿幕内部位置和样式变化，保留桌面窗口位置、显隐、礼物内容、歌单和投票进度。
        expected = {**before, **defaults, "setlist_y": 392, "gift_x": 0, "gift_y": 419}
        self.assertEqual(server.STATE, expected)
        self.assertEqual(server._song_vote_pos, [4, 440])
        self.assertEqual((self.scale.get(), self.title.get(), server.STATE["lyric_pt"]), (66, "想听什么你来选", 24))
        self.assertEqual((self.title.get(), self.subtitle.get()), (defaults["vote_title"], defaults["vote_subtitle"]))
        for page, prefix, keys in zip(self.pages, ("gift", "setlist", "lyric"),
                                      ("scale outline gap", "pt outline margin", "pt outline margin")):
            expected = [defaults[f"{prefix}_{key}"] for key in keys.split()]
            if prefix == "gift":
                expected[0] *= 100
            self.assertEqual([slider.get() for slider in descendants(page, Slider)], expected)
            color, = descendants(page, tk.Button)
            self.assertEqual(color.cget("text").strip().lower(), defaults[f"{prefix}_color"])
        self.assertEqual(self.scale.get(), 100 * defaults["vote_scale"])
        self.window.destroy()
        self.assertIs(type(server._layout_revision), int)
        self.assertGreater(server._layout_revision, 0)
        self.send.assert_called_once_with(f"style_reset {server._layout_revision}")
        self.save.assert_called_once_with()
