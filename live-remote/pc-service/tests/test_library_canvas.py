"""在未映射的 Tk 根上验证虚拟行和快捷键，不连接服务或真实曲库。"""
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import desktop_theme as ui
from library_canvas import LibraryCanvas


class LibraryCanvasTest(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(root.destroy)
        ui.install(root)
        self.play, self.toggle, self.delete = Mock(), Mock(), Mock()
        self.key = Mock(return_value=1)
        self.canvas = canvas = LibraryCanvas(
            root, report_scroll=Mock(), on_edit=Mock(), on_setlist=self.toggle,
            on_key=self.key, on_play=self.play, on_delete=self.delete)
        self.height = canvas._row_height
        self.top = 0
        # 不显示窗口。只模拟滚动视口，图元以及选中态由真实 Canvas 绘制。
        canvas.canvasy = lambda y: self.top + y
        canvas._resize(SimpleNamespace(width=ui.px(root, 800), height=self.height * 6))
        self.songs = [(str(i), {"title": f"歌 {i}"}) for i in range(3000)]
        canvas.set_songs(self.songs, set())
        root.update_idletasks()

    def click(self, row, action):
        canvas = self.canvas
        event = SimpleNamespace(x=sum(canvas._buttons[action]) // 2,
                                y=row * self.height + self.height // 2 - self.top)
        canvas._press(event)
        canvas._release(event)
        canvas.update_idletasks()

    def test_click_does_not_change_space_and_return(self):
        c = self.canvas
        self.click(1, "play")
        c._move_selection(1)
        c.update_idletasks()
        c._activate_selection("setlist")
        self.play.assert_called_once_with("1")
        self.toggle.assert_called_once_with("2", True)
        self.click(2, "setlist")
        c._move_selection(1)
        c.update_idletasks()
        c._activate_selection("play")
        self.play.assert_called_with("3")
        self.click(0, "key_up")
        c._activate_selection("setlist")
        self.key.assert_called_once_with("0", 1)
        self.toggle.assert_called_with("0", True)

    def test_tab_action_applies_to_current_row_only(self):
        c = self.canvas
        c._focus_changed(True)
        c._select_index(0)
        c._tab(1)
        c._tab(1)
        c.update_idletasks()
        c._activate_selection("play")
        self.key.assert_called_once_with("0", -1)
        c._move_selection(1)
        c.update_idletasks()
        c._activate_selection("play")
        self.play.assert_called_once_with("1")

    def test_no_implicit_action_during_refresh_or_on_obscured_rows(self):
        c = self.canvas
        c._activate_selection("play")
        c._activate_selection("delete")
        c._select_index(0)
        c.update_idletasks()
        self.top = self.height - 1
        c._activate_selection("play")
        c._activate_selection("delete")
        self.top = 0
        c.set_songs(list(reversed(self.songs)), set())
        c._activate_selection("play")
        c._select_index(0)
        c._activate_selection("play")
        c._activate_selection("delete")
        self.play.assert_not_called()
        self.delete.assert_not_called()
        c.update_idletasks()
        c._activate_selection("play")
        self.play.assert_called_once_with("2999")

    def test_invalid_timestamp_does_not_leave_stale_rows(self):
        c = self.canvas
        c.set_songs([("x", {"title": "无日期", "added": 10**30}), ("y", {"title": "第二首"})], set())
        c.update_idletasks()
        self.assertEqual(c.itemcget(c._pool[0].cells["date"], "text"), "—")
        self.assertEqual(c.itemcget(c._pool[1].cells["title"], "text"), "第二首")

    def test_scroll_reuses_bounded_pool_with_correct_targets(self):
        c = self.canvas
        for first in (500, 1300, 2994, 0, 1470):
            self.top = first * self.height
            c._queue_paint()
            c.update_idletasks()
            self.assertLessEqual(len(c._pool), 10)
            if first == 500:
                original = {slot.tag for slot in c._pool.values()}
            if first == 1300:
                self.assertEqual({slot.tag for slot in c._pool.values()}, original)
            for index, slot in c._pool.items():
                self.assertEqual(c.itemcget(slot.cells["title"], "text"), f"歌 {index}")
                self.assertEqual(c.coords(slot.background)[1], index * self.height)
            self.click(1 + first, "play")
            self.play.assert_called_with(str(1 + first))
