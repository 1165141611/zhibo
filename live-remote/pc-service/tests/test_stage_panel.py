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
from mate_requests import DEFAULT_FLY_THRESHOLD
from mate_review import ReviewLog
from mate_stage import SingingProtection
from song_vote import DEFAULT_EXCLUSIONS, DEFAULT_GIFT_THRESHOLD, MAX_GIFT_THRESHOLD


def find_button(container, label):
    for widget in container.winfo_children():
        if isinstance(widget, tk.Button) and widget["text"].strip() == label:
            return widget
        if button := find_button(widget, label):
            return button


class StagePanelTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.invoke, self.allowed = Mock(), Mock(return_value=True)
        self.fly = Mock(enabled=False)
        self.fly.set_enabled.side_effect = lambda value: setattr(self.fly, "enabled", value)
        votes, pending = Mock(), Mock()
        with patch("mate_stage.StageControl") as factory:
            self.view = DesktopPanelView(self.root, url="", invoke=self.invoke,
                                         on_toggle_pin=Mock(), can_activate=self.allowed, votes=votes, fly=self.fly,
                                         pending=pending)
        factory.assert_called_once_with(self.view, self.view._render_stage, self.view._protection, votes,
                                        review_factory=ReviewLog, fly=self.fly, pending=pending)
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
        self.view._fly_switch.invoke()
        self.view._edit_words.invoke()
        self.fly.set_enabled.assert_not_called()
        self.assertFalse(self.view._protection.enabled)
        self.assertIsNone(self.view._word_editor)
        self.control.action.assert_not_called()

    def test_fly_switch_syncs_without_opening_web_or_changing_protection(self):
        panel = self.view
        switch = panel._fly_switch
        self.assertFalse(self.focusable(switch))
        panel.select_stage()
        self.assertTrue(self.focusable(switch))
        self.assertFalse(switch.value.get())
        switch.invoke()
        self.fly.set_enabled.assert_called_once_with(True)
        self.assertTrue(switch.value.get())
        self.assertFalse(self.focusable(self.buttons["board"]))
        self.assertIn("等待", panel._interaction_hint["text"])
        self.update(dict(phase="connected"))
        self.assertIn("20 抖币", panel._interaction_hint["text"])
        self.assertFalse(panel._protection.enabled)
        panel._update_protection(True, [], fly_threshold=0)
        self.assertEqual(panel._interaction_hint["text"], "全部礼物飘屏")
        self.update(dict(phase="disconnected"))
        self.assertTrue(switch.value.get())
        self.assertIn("等待", panel._interaction_hint["text"])
        panel._manage_tab.invoke()
        self.fly.enabled = False
        panel.sync_gift_fly()
        panel.select_stage()
        self.assertFalse(switch.value.get())
        self.assertTrue(panel._protection_switch.value.get())
        self.fly.set_enabled.assert_called_once_with(True)
        self.control.action.assert_not_called()
        self.invoke.assert_not_called()

    def test_protection_and_word_editor_work_without_web_or_service(self):
        panel = self.view
        switch, edit = panel._protection_switch, panel._edit_words
        self.assertFalse(self.focusable(switch))
        self.assertFalse(self.focusable(edit))
        self.assertFalse(switch.value.get())
        panel.select_stage()
        self.assertTrue(self.focusable(switch))
        self.assertTrue(self.focusable(edit))
        self.assertEqual(edit.cget("text"), "互动设置")
        with patch("tkinter.Toplevel.deiconify"):
            edit.invoke()
            draft = panel._word_editor
            self.assertEqual(draft.tabs.tab(draft.gift_page, "text"), "礼物门槛")
            self.assertIn(str(draft), draft.tabs.bindtags())
            self.assertTrue(draft.bind("<Control-Return>"))
            self.assertEqual(draft.display_threshold.get(), "0")
            self.assertEqual(draft.fly_threshold.get(), "20")
            draft.editor.insert("1.0", " 测试词 \n\nTest\ntest\n测试词")
            edit.invoke()
            self.assertIs(panel._word_editor, draft)
            switch.invoke()
            self.assertTrue(switch.value.get())
            self.assertEqual(panel._protection.words, ())
            draft._commit()
            self.assertEqual(panel._protection.settings(), {
                "enabled": True, "words": ["测试词", "Test"],
                "exclusions": list(DEFAULT_EXCLUSIONS), "gift_threshold": DEFAULT_GIFT_THRESHOLD,
                "gift_display_threshold": 0, "fly_threshold": DEFAULT_FLY_THRESHOLD,
            })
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

    def test_exclusions_and_threshold_are_drafts_independent_of_protection(self):
        self.enterContext(patch("tkinter.Toplevel.deiconify"))
        panel = self.view
        panel.select_stage()
        panel._save_protection = Mock()
        panel._edit_words.invoke()
        draft = panel._word_editor
        draft.tabs.select(1)
        exclusions = draft.exclusion_editor
        self.assertEqual(exclusions.get("1.0", "end-1c").splitlines(), list(DEFAULT_EXCLUSIONS))
        find_button(exclusions.master, "清空").invoke()
        self.assertEqual(exclusions.get("1.0", "end-1c"), "")
        exclusions.insert("1.0", " 不爱这首 \n\n不爱这首")
        draft.tabs.select(draft.gift_page)
        draft.display_threshold.delete(0, "end")
        draft.display_threshold.insert(0, "10")
        draft.threshold.delete(0, "end")
        draft.threshold.insert(0, "0")
        draft.fly_threshold.delete(0, "end")
        draft.fly_threshold.insert(0, "35")
        panel._fly_switch.invoke()
        draft.tabs.select(0)
        panel._save_protection.assert_not_called()
        find_button(draft, "保存").invoke()
        self.assertFalse(panel._protection.enabled)
        self.assertEqual(panel._protection.exclusions, ("不爱这首",))
        self.assertEqual(panel._protection.gift_threshold, 0)
        self.assertEqual(panel._protection.gift_display_threshold, 10)
        self.assertEqual(panel._protection.fly_threshold, 35)
        self.assertTrue(panel._fly_switch.value.get())
        panel._save_protection.assert_called_once_with(panel._protection.settings())
        panel._protection_switch.invoke()
        panel._edit_words.invoke()
        draft = panel._word_editor
        exclusions = draft.exclusion_editor
        self.assertEqual(exclusions.get("1.0", "end-1c"), "不爱这首")
        self.assertEqual(draft.threshold.get(), "0")
        self.assertEqual(draft.display_threshold.get(), "10")
        self.assertEqual(draft.fly_threshold.get(), "35")
        draft.fly_threshold.delete(0, "end")
        draft.display_threshold.delete(0, "end")
        find_button(draft, "恢复内置").invoke()
        self.assertEqual(exclusions.get("1.0", "end-1c").splitlines(), list(DEFAULT_EXCLUSIONS))
        find_button(draft, "取消").invoke()
        self.assertEqual(panel._protection.exclusions, ("不爱这首",))
        self.assertEqual(panel._protection.gift_display_threshold, 10)
        self.assertEqual(panel._protection.fly_threshold, 35)
        panel._edit_words.invoke()
        draft = panel._word_editor
        find_button(draft.exclusion_editor.master, "清空").invoke()
        draft._commit()
        self.assertEqual(panel._protection.exclusions, ())

    def test_invalid_threshold_and_review_folder_preserve_draft(self):
        self.enterContext(patch("tkinter.Toplevel.deiconify"))
        error = self.enterContext(patch("tkinter.messagebox.showerror"))
        self.view.select_stage()
        self.view._edit_words.invoke()
        draft = self.view._word_editor
        draft.editor.insert("1.0", "未保存")
        folder = find_button(draft, "打开复盘目录")
        with patch("mate_review.open_review_folder", side_effect=[None, OSError("失败")]) as open_folder:
            folder.invoke()
            error.assert_not_called()
            folder.invoke()
            self.assertEqual(open_folder.call_count, 2)
            error.assert_called_once_with("无法打开复盘目录", "失败", parent=draft)
        for label, entry in (("收到礼物", draft.display_threshold), ("送礼点歌", draft.threshold),
                             ("送礼飘屏", draft.fly_threshold)):
            for value in ("", "-1", "0.1", "abc", str(MAX_GIFT_THRESHOLD + 1)):
                with self.subTest(label=label, value=value):
                    error.reset_mock()
                    draft.tabs.select(0)
                    entry.delete(0, "end")
                    entry.insert(0, value)
                    self.assertEqual(draft._commit(), "break")
                    error.assert_called_once()
                    self.assertEqual(error.call_args.args[0], label)
                    self.assertEqual(draft.tabs.select(), str(draft.gift_page))
                    self.assertTrue(draft.winfo_exists())
                    self.assertEqual(self.view._protection.words, ())
                    self.assertEqual(self.view._protection.gift_display_threshold, 0)
                    self.assertEqual(self.view._protection.fly_threshold, DEFAULT_FLY_THRESHOLD)
            entry.delete(0, "end")
            entry.insert(0, str(MAX_GIFT_THRESHOLD))
        self.control.refresh_board.assert_not_called()
        self.assertEqual(draft._commit(), "break")
        self.assertEqual(self.view._protection.gift_threshold, MAX_GIFT_THRESHOLD)
        self.assertEqual(self.view._protection.gift_display_threshold, MAX_GIFT_THRESHOLD)
        self.assertEqual(self.view._protection.fly_threshold, MAX_GIFT_THRESHOLD)
        self.assertEqual(self.view._protection.words, ("未保存",))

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
                                      preferences=server._desktop_preferences, is_playing=lambda: True, fly=self.fly,
                                      save_preferences=server._save_desktop_preferences)

        panel = make_panel()
        panel._view._update_protection(True, ["测试词"], exclusions=["测试排除"],
                                       gift_threshold=29, gift_display_threshold=10, fly_threshold=73)
        panel._persist(pinned=True)
        server._desktop_preferences = {}
        with patch("builtins.print"):
            server._restore_persist()
        restored = make_panel()
        self.assertTrue(restored._preferences["pinned"])
        self.assertTrue(restored._view._protection_switch.value.get())
        self.assertEqual(restored._view._stage.protection.active_terms(), ("测试词",))
        self.assertEqual(restored._view._stage.protection.exclusions, ("测试排除",))
        self.assertEqual(restored._view._stage.protection.gift_threshold, 29)
        self.assertEqual(restored._view._stage.protection.gift_display_threshold, 10)
        self.assertEqual(restored._view._stage.protection.fly_threshold, 73)
        self.assertIs(restored._view._stage.fly, self.fly)
        self.fly.enabled = True
        restored.sync_gift_fly()
        self.assertTrue(restored._view._fly_switch.value.get())
        self.fly.set_enabled.assert_not_called()
        self.assertNotIn("singing_protection", server.STATE)
        self.assertNotIn("gift_display_threshold", str(server.STATE))
        self.assertNotIn("fly_threshold", str(server.STATE))
        self.assertNotIn("测试词", str(server.STATE))
        self.assertNotIn("测试排除", str(server.STATE))
        server._threadsafe_broadcast.assert_not_called()
        for bad in (None, "旧格式", {"enabled": "false", "words": "整行"}):
            self.assertEqual(SingingProtection(settings=bad).settings(), {
                "enabled": False, "words": [], "exclusions": list(DEFAULT_EXCLUSIONS),
                "gift_threshold": DEFAULT_GIFT_THRESHOLD, "gift_display_threshold": 0,
                "fly_threshold": DEFAULT_FLY_THRESHOLD,
            })

    def test_dpi_header_and_stage_fit(self):
        panel = self.view
        panel._stage_tab.invoke()
        panel._update_protection(False, [], fly_threshold=MAX_GIFT_THRESHOLD)
        panel._fly_switch.invoke()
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
