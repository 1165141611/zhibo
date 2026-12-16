"""仅在隐藏的 Tk 窗口验证场控页，不启动网页、看板或播放器。"""
from itertools import combinations
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import font
import unittest
from unittest.mock import Mock, call, patch

from desktop_panel import DesktopPanelView
from desktop_window import DesktopPanelWindow
from mate_stage import SingingProtection


class StagePanelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.invoke, self.allowed = Mock(), Mock(return_value=True)
        votes = Mock()
        with patch("mate_stage.StageControl") as factory:
            self.view = DesktopPanelView(self.root, url="", invoke=self.invoke,
                                         on_toggle_pin=Mock(), can_activate=self.allowed, votes=votes)
        factory.assert_called_once_with(self.view, self.view._render_stage, self.view._protection, votes)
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
        self.update(dict(phase="connected", hint="已收到直播间推送"))
        panel._manage_tab.invoke()
        self.assertFalse(self.focusable(self.buttons["board"]))
        panel.render(dict(service_ready=True, studio_connected=True))
        panel._stage_tab.invoke()
        self.assertEqual(panel._stage_hint.cget("text"), "已收到直播间推送")
        self.assertFalse(any(label["text"] in ("评论", "礼物") for label, *_ in panel._labels))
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
        self.view._protection_switch.invoke()
        self.view._edit_words.invoke()
        self.assertFalse(self.view._protection.enabled)
        self.assertIsNone(self.view._word_editor)
        self.control.action.assert_not_called()

    def test_protection_and_word_editor_work_without_web_or_service(self):
        panel = self.view
        switch, edit = panel._protection_switch, panel._edit_words
        self.assertFalse(self.focusable(switch))
        self.assertFalse(self.focusable(edit))
        self.assertFalse(switch.value.get())
        panel.select_stage()
        self.assertTrue(self.focusable(switch))
        self.assertTrue(self.focusable(edit))
        with patch("tkinter.Toplevel.deiconify"):
            edit.invoke()
            draft = panel._word_editor
            draft.editor.insert("1.0", " 测试词 \n\nTest\ntest\n测试词")
            edit.invoke()
            self.assertIs(panel._word_editor, draft)
            switch.invoke()
            self.assertTrue(switch.value.get())
            self.assertEqual(panel._protection.words, ())
            draft._commit()
            self.assertEqual(panel._protection.settings(), {"enabled": True, "words": ["测试词", "Test"]})
            edit.invoke()
            draft = panel._word_editor
            self.assertEqual(draft.editor.get("1.0", "end-1c"), "测试词\nTest")
            draft.editor.delete("1.0", "end")
            draft.destroy()
            self.assertEqual(panel._protection.words, ("测试词", "Test"))
        self.update(dict(phase="stopping"))
        switch.invoke()
        self.assertFalse(switch.value.get())
        self.assertEqual(self.control.refresh_board.call_count, 3)
        self.control.action.assert_not_called()
        self.invoke.assert_not_called()

    def test_desktop_preferences_round_trip_without_broadcast_or_shared_state(self):
        import server
        cache = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state_cache.json"
        midi = Mock()
        midi.snapshot.return_value = {"mute_state": {}}
        self.enterContext(patch.multiple(server, _desktop_preferences={}, _midi=midi, _persist_ready=True,
                                         PERSIST_PATH=str(cache), _threadsafe_broadcast=Mock()))
        self.enterContext(patch.dict(server.STATE, studio_visible=True))

        def make_panel():
            return DesktopPanelWindow(self.root, url="", invoke=Mock(), read_state=dict, on_visibility=Mock(),
                                      preferences=server._desktop_preferences, is_playing=lambda: True,
                                      save_preferences=server._save_desktop_preferences)

        panel = make_panel()
        panel._view._update_protection(True, ["测试词"])
        panel._persist(pinned=True)
        server._desktop_preferences = {}
        with patch("builtins.print"):
            server._restore_persist()
        restored = make_panel()
        self.assertTrue(restored._preferences["pinned"])
        self.assertTrue(restored._view._protection_switch.value.get())
        self.assertEqual(restored._view._stage.protection.active_terms(), ("测试词",))
        self.assertNotIn("singing_protection", server.STATE)
        self.assertNotIn("测试词", str(server.STATE))
        server._threadsafe_broadcast.assert_not_called()
        for bad in (None, "旧格式", {"enabled": "false", "words": "整行"}):
            self.assertEqual(SingingProtection(settings=bad).settings(), {"enabled": False, "words": []})

    def test_dpi_header_and_stage_fit(self):
        panel = self.view
        panel._stage_tab.invoke()
        cards = panel._pages["stage"].winfo_children()
        for scale in (1, 1.25, 1.5, 1.75, 2, 1):
            panel.set_scale(scale)
            for phase in ("idle", "connected"):
                self.update(dict(phase=phase, hint="测" * 20))
                panel.render({"service_ready": phase == "connected"})
                self.root.update_idletasks()
                # 读取 Tk 实际取整后的坐标，检查保护开关、编辑入口和看板按钮的热区。
                regions = []
                for control in cards[1].winfo_children():
                    box = control.place_info()
                    x, y, w, h = (int(box[k]) for k in ("x", "y", "width", "height"))
                    self.assertLessEqual(y + h, round(105 * scale))
                    regions.append((x, y, x + w, y + h))
                for a, b in combinations(regions, 2):
                    self.assertTrue(a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])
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
