"""验证看板和本机控制台之间的层级，不操作真实直播或执行鼠标输入。"""

import threading
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import win32con
import win32gui

from desktop_window import DesktopPanelWindow
from mate_monitor import Monitor


class BoardLifecycleTest(unittest.TestCase):
    def test_partial_setup_releases_thumbnail_and_feed_on_layout_failure(self):
        window, source = Mock(), Mock()
        window.winfo_width.return_value = 2560
        window.winfo_height.return_value = 1440
        source.preview = (0, 0, 640, 480)
        with patch("mate_monitor.win32gui.GetAncestor", return_value=12), \
                patch("mate_monitor.Thumbnail") as thumb, patch("mate_monitor.tk.Canvas"), \
                patch("mate_feed.Feed") as feed:
            thumb.return_value.show.side_effect = OSError("源窗口已关闭")
            with self.assertRaises(OSError):
                Monitor(window, source, history={"comment": [], "gift": []})
            thumb.return_value.close.assert_called_once()
            feed.return_value.close.assert_called_once()
            window.destroy.assert_called_once()

    def test_window_lost_during_recheck_releases_other_resources(self):
        board = Monitor.__new__(Monitor)
        board.closed, board.stop, board._timers = False, threading.Event(), {"pending"}
        board.root, board.thumb, board.feed = Mock(), Mock(), Mock()
        board.root.after_cancel.side_effect = tk.TclError("窗口已销毁")
        board.feed.close.side_effect = tk.TclError("画布已销毁")
        board.sides = {"comment": Mock(), "gift": Mock()}
        board.sides["comment"].close.side_effect = OSError("旧缩略图失效")
        with patch("mate_monitor.find_main", side_effect=win32gui.error(1400, "GetWindowRect", "失效")):
            board.check()
            board.check()
        self.assertTrue(board.closed)
        self.assertTrue(board.stop.is_set())
        self.assertFalse(board._timers)
        board.sides["gift"].close.assert_called_once()
        board.thumb.close.assert_called_once()
        board.root.destroy.assert_called_once()
        board.root.after.assert_not_called()


class PanelPinTest(unittest.TestCase):
    def setUp(self):
        panel = self.panel = DesktopPanelWindow.__new__(DesktopPanelWindow)
        panel._visible = True
        panel._expanded = True
        panel._window, panel._ball = Mock(), Mock()
        panel._preferences = dict(floating=True, pinned=True)
        panel._save_preferences = Mock()
        panel._view = Mock()

    def test_visible_windows_only(self):
        panel = self.panel
        self.assertEqual(panel._pinned_windows(), (panel._window, panel._ball))
        panel._expanded = False
        self.assertEqual(panel._pinned_windows(), (panel._ball,))
        panel._ball.winfo_viewable.return_value = False
        self.assertFalse(panel._pinned_windows())
        panel._expanded = True
        self.assertEqual(panel._pinned_windows(), (panel._window,))
        panel._visible = False
        self.assertFalse(panel._pinned_windows())
        panel._ball.deiconify.assert_not_called()

    def test_pin_switch_controls_both_windows(self):
        panel = self.panel
        panel._toggle_pin()
        panel._ball.attributes.assert_called_with("-topmost", False)
        panel._window.attributes.assert_called_with("-topmost", False)
        self.assertFalse(panel._pinned_windows())
        panel._toggle_pin()
        panel._ball.attributes.assert_called_with("-topmost", True)
        panel._window.attributes.assert_called_with("-topmost", True)
        self.assertEqual(panel._pinned_windows(), (panel._window, panel._ball))
        panel._ball = None
        panel._toggle_pin()
        self.assertFalse(panel._preferences["pinned"])


class BoardOrderTest(unittest.TestCase):
    def setUp(self):
        board = self.board = Monitor.__new__(Monitor)
        board.root = Mock()
        board.root.tk.getboolean.side_effect = bool
        board.hwnd, board.stop, board.activated = 101, threading.Event(), False
        self.panel, self.ball = Mock(), Mock()
        self.panel.winfo_id.return_value = 201
        self.ball.winfo_id.return_value = 301
        board.pinned_windows = lambda: (self.panel, self.ball)
        windows = patch("mate_monitor.win32gui")
        self.api = windows.start()
        self.addCleanup(windows.stop)
        self.api.GetForegroundWindow.return_value = board.hwnd
        self.api.GetAncestor.side_effect = lambda widget, kind: widget + 1
        self.api.GetWindowLong.return_value = win32con.WS_EX_TOPMOST

    def test_correct_only_covered_windows_without_activation(self):
        self.board.root.tk.call.side_effect = [False, True, False, False]
        self.board.focus()
        self.board.focus()
        self.api.SetWindowPos.assert_called_once()
        args = self.api.SetWindowPos.call_args.args
        self.assertEqual(args[:2], (302, win32con.HWND_TOPMOST))
        for flag in (win32con.SWP_NOACTIVATE, win32con.SWP_NOMOVE, win32con.SWP_NOSIZE):
            self.assertTrue(args[-1] & flag)
        self.ball.focus_force.assert_not_called()

    def test_click_panel_then_switch_to_unrelated_app(self):
        self.board.activated = True
        self.api.GetForegroundWindow.return_value = 202
        self.board.focus()
        self.api.SetWindowPos.assert_not_called()
        self.api.GetForegroundWindow.return_value = 987
        self.board.focus()
        self.assertEqual(self.api.SetWindowPos.call_args.args[:2], (101, win32con.HWND_NOTOPMOST))

    def test_return_to_board_and_reopen(self):
        self.api.GetWindowLong.return_value = 0
        self.board.root.tk.call.return_value = True
        self.board.focus()
        self.assertEqual([c.args[0] for c in self.api.SetWindowPos.call_args_list], [101, 202, 302])

    def test_standalone_and_closed_board(self):
        self.board.pinned_windows = None
        self.board.focus()
        self.board.stop.set()
        self.board.focus()
        self.api.SetWindowPos.assert_not_called()
        self.board.root.tk.call.assert_not_called()
