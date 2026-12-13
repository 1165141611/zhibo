"""仅在隐藏的 Tk 根窗口验证场控页，所有网页和看板动作都由模拟控制器接收。"""
import tkinter as tk
from tkinter import font
import unittest
from unittest.mock import Mock, call, patch

from desktop_panel import DesktopPanelView


class StagePanelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.invoke, self.allowed = Mock(), Mock(return_value=True)
        with patch("mate_stage.StageControl") as factory:
            self.view = DesktopPanelView(self.root, url="", invoke=self.invoke,
                                         on_toggle_pin=Mock(), can_activate=self.allowed)
        factory.assert_called_once_with(self.view, self.view._render_stage)
        self.control = factory.return_value
        self.update = factory.call_args.args[1]
        self.buttons = self.view._stage_buttons

    def focusable(self, widget):
        return self.root.tk.getboolean(self.root.tk.call(widget.cget("takefocus"), str(widget)))

    def test_page_switch_and_keyboard_focus(self):
        panel = self.view
        self.assertEqual(panel._selected, "live")
        self.assertFalse(self.focusable(self.buttons["open"]))
        with patch.object(panel, "focus_get", return_value=panel._midi), \
                patch.object(panel._stage_tab, "focus_set") as focus:
            panel._stage_tab.invoke()
            focus.assert_called_once()
        self.assertEqual(panel._selected, "stage")
        self.assertFalse(self.focusable(panel._midi))
        self.assertTrue(self.focusable(self.buttons["open"]))
        self.assertFalse(self.focusable(self.buttons["board"]))
        self.assertEqual(panel._stage_hint.cget("text"), "开播后刷新个人主页，点头像进直播间")
        self.update(dict(phase="connected", comments=21, gifts=9, hint="已收到直播间推送"))
        panel._manage_tab.invoke()
        self.assertFalse(self.focusable(self.buttons["board"]))
        panel.render(dict(service_ready=True, studio_connected=True))
        panel._stage_tab.invoke()
        self.assertEqual(panel._stage_hint.cget("text"), "已收到直播间推送")
        self.assertEqual(panel._stage_comments.cget("text"), "21")
        self.assertEqual(panel._stage_gifts.cget("text"), "9")
        self.assertTrue(self.focusable(self.buttons["board"]))
        self.control.action.assert_not_called()
        panel.destroy()
        self.control.close.assert_called_once_with()

    def test_dispatch_only_enabled_actions(self):
        self.view._stage_tab.invoke()
        for phase, enabled in [
            ("idle", ["open"]), ("starting", ["stop"]),
            ("profile", ["open", "refresh", "stop"]), ("room", ["open", "refresh", "stop"]),
            ("connected", ["open", "refresh", "stop", "board"]),
            ("disconnected", ["open", "refresh", "stop"]), ("stopping", []), ("error", ["open"]),
        ]:
            with self.subTest(phase=phase):
                self.update({"phase": phase})
                self.control.action.reset_mock()
                for button in self.buttons.values():
                    button.invoke()
                self.assertEqual(self.control.action.call_args_list, [call(key) for key in enabled])
        self.invoke.assert_not_called()

    def test_board_switch_tracks_window_even_while_reconnecting(self):
        self.view._stage_tab.invoke()
        button = self.buttons["board"]
        for phase in ("connected", "disconnected", "room"):
            with self.subTest(phase=phase):
                self.update(dict(phase=phase, board_open=True))
                self.assertEqual(button.cget("text"), "关闭看板")
                self.assertTrue(self.focusable(button))
                self.control.action.reset_mock()
                button.invoke()
                self.control.action.assert_called_once_with("board")
                self.update(dict(phase=phase, board_open=False))
                self.assertEqual(button.cget("text"), "打开单屏看板")
                self.assertEqual(self.focusable(button), phase == "connected")

    def test_hidden_or_fading_panel_ignores_queued_action(self):
        self.update({"phase": "connected"})
        self.buttons["open"].invoke()
        self.view._stage_tab.invoke()
        self.allowed.return_value = False
        for button in self.buttons.values():
            button.invoke()
        self.control.action.assert_not_called()

    def test_dpi_header_and_stage_fit(self):
        panel = self.view
        panel._stage_tab.invoke()
        cards = panel._pages["stage"].winfo_children()
        for scale in (1, 1.25, 1.5, 1.75, 1):
            panel.set_scale(scale)
            for phase in ("idle", "connected"):
                self.update(dict(phase=phase, hint="测" * 20, comments=1234567, gifts=1234567))
                panel.render({"service_ready": phase == "connected"})
                self.root.update_idletasks()
                for widget, *_ in panel._layout:
                    if widget.master not in (panel, *cards):
                        continue
                    with self.subTest(scale=scale, widget=str(widget)):
                        left = int(widget.place_info()["x"])
                        w = int(widget.place_info()["width"])
                        h = int(widget.place_info()["height"])
                        limit = 296 if widget.master is panel else 276
                        self.assertLessEqual(left + w, round(limit * scale))
                        if widget.winfo_class() == "TButton":
                            face = font.Font(root=self.root, font=panel._style.lookup(widget["style"], "font"))
                            icon = widget.cget("image")
                            icon_width = self.root.tk.call("image", "width", icon[0]) if icon else 0
                            self.assertLessEqual(face.measure(widget["text"]) + icon_width, w)
                            self.assertLessEqual(face.metrics("linespace"), h)
                        elif widget.winfo_class() in ("Label", "TCheckbutton"):
                            self.assertLessEqual(widget.winfo_reqwidth(), w)
                            self.assertLessEqual(widget.winfo_reqheight(), h)
