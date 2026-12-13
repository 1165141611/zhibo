"""桌面组件回归，根窗口始终隐藏。只操作模拟的本机状态。"""
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import desktop_theme as ui
from desktop_panel import DesktopPanelView
from desktop_slider import Slider
from desktop_window import DesktopMenu, DesktopPanelWindow, _Bounds, _menu_bounds
import server


class RenderingTests(unittest.TestCase):
    def test_menu_flips_away_from_taskbar_on_secondary_screen(self):
        work = _Bounds(-1920, 0, 1920, 1030)
        self.assertEqual(_menu_bounds(-10, 1060, 210, 160, work, 4),
                         _Bounds(-224, 870, 210, 160))
        self.assertEqual(_menu_bounds(-1920, -3, 210, 160, work, 4),
                         _Bounds(-1916, 1, 210, 160))

    def test_live_refresh_coalesces_bursts_and_ignores_clock(self):
        with patch.multiple(server, _desktop_panel=Mock(), _desktop_panel_visible=True,
                            _panel_refresh_pending=False, _panel_last_values=None), \
                patch.dict(server.STATE, scene=1), patch.object(server, "_ui_post") as post:
            server._refresh_panel_on_change()
            server.STATE.update(scene=2)
            server._refresh_panel_on_change()
            post.assert_called_once()
            post.call_args.args[0]()
            server._desktop_panel.refresh.assert_called_once()
            server.STATE.update(k_pos=120000, bgm_vol=22)
            server._refresh_panel_on_change()
            post.assert_called_once()
            server.STATE.update(player_visible=not server.STATE["player_visible"])
            server._refresh_panel_on_change()
            self.assertEqual(post.call_count, 2)

    def test_midi_goes_directly_to_studio_page(self):
        with patch.object(server, "_open_settings") as settings:
            server._invoke_desktop_action("midi")
            settings.assert_called_once_with(tab=1)


class WidgetTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        ui.install(self.root)

    def test_menu_wraps_and_ignores_queued_keys_after_escape(self):
        menu = DesktopMenu(self.root)
        first, last, previous = Mock(), Mock(), Mock()
        menu._items = (("显示控制台", "window", first), ("退出", "exit", last))
        menu._move(-1)
        self.assertEqual(menu._index, 1)
        menu._move(1)
        self.assertEqual(menu._index, 0)
        menu._previous_focus = previous
        with patch.object(menu, "focus_displayof", return_value=menu):
            menu.dismiss()
        previous.focus_set.assert_called_once_with()
        menu._move(1)
        menu._move(-1)
        menu._choose(0)
        self.assertEqual(menu._index, -1)
        # 三项托盘菜单切到一项悬浮球菜单时，旧行的释放事件也应忽略。
        menu._items = (("退出悬浮", "window", first),)
        menu._choose(2)
        first.assert_not_called()
        last.assert_not_called()
        menu._choose(0)
        first.assert_called_once_with()

    def test_menu_does_not_reclaim_focus_on_external_click(self):
        menu = DesktopMenu(self.root)
        previous = Mock()
        menu._previous_focus = previous
        menu._items = (("设置", "settings", Mock()),)
        with patch.object(menu, "focus_displayof", return_value=None):
            menu._blur(Mock(widget=menu))
        previous.focus_set.assert_not_called()
        self.assertFalse(menu._items)

    def test_hover_raises_panel_without_taking_keyboard_focus(self):
        panel = DesktopPanelWindow(self.root, url="", invoke=Mock(), preferences={"floating": True},
                                   save_preferences=Mock(), read_state=dict, on_visibility=Mock())
        panel._visible = True
        with patch.object(panel._window, "state") as state, patch.object(panel._window, "lift") as lift, \
                patch.object(panel._window, "deiconify") as activate, patch.object(panel, "_schedule_focus") as focus:
            panel._expand(by_hover=True)
            state.assert_called_once_with("normal")
            lift.assert_called_once_with()
            activate.assert_not_called()
            focus.assert_not_called()
            panel.show(activate=True)
            focus.assert_called_once_with()

    def test_fading_and_hidden_controls_cannot_operate_live_scene(self):
        invoke, save = Mock(), Mock()
        panel = DesktopPanelWindow(self.root, url="", invoke=invoke, preferences={},
                                   save_preferences=save, read_state=Mock(), on_visibility=Mock())
        panel._view.render(dict(service_ready=True, studio_connected=True))
        mute = panel._view._scenes[5]
        panel._visible = panel._expanded = True
        mute.invoke()  # 尚未映射
        with patch.object(panel._window, "winfo_viewable", return_value=True):
            panel._expanded = False
            mute.invoke()  # 淡出期间尚未 withdraw
            panel._view._pin.invoke()
            panel._visible = False
            mute.invoke()
            invoke.assert_not_called()
            save.assert_not_called()
            panel._visible = panel._expanded = True
            mute.invoke()
            invoke.assert_called_once_with("scene:5")

    def test_panel_disabled_controls_and_confirmed_switch_state(self):
        invoke, pin = Mock(), Mock()
        view = DesktopPanelView(self.root, url="http://localhost", invoke=invoke, on_toggle_pin=pin)
        view._scenes[1].invoke()
        invoke.assert_not_called()
        state = dict(service_ready=True, studio_connected=True, scene=2, player_visible=True)
        view.render(state)
        view._windows["lyrics"].invoke()
        invoke.assert_called_once_with("lyrics")
        self.assertTrue(view._windows["lyrics"].value.get())
        state["player_visible"] = False
        view.render(state)
        self.assertFalse(view._windows["lyrics"].value.get())
        view._scenes[3].invoke()
        invoke.assert_called_with("scene:3")
        view._pin.invoke()
        pin.assert_called_once_with()
        view._manage_tab.invoke()
        self.assertEqual(view._selected, "manage")
        state.update(remote_url="http://192.168.10.7:8765", remote_url_refreshing=True)
        view.render(state)
        self.assertEqual(view._remote_address.cget("text"), "192.168.10.7:8765")
        self.assertTrue(view._refresh_ip.instate(["disabled"]))

    def test_vst3_scene_waits_for_confirmation_and_allows_override(self):
        invoke = Mock()
        view = DesktopPanelView(self.root, url="", invoke=invoke, on_toggle_pin=Mock())
        state = dict(service_ready=True, studio_mode="vst3", studio_connected=True, scene=2)
        view.render(state)
        self.assertIn("VST3 已连接", view._midi.cget("text"))
        self.assertEqual(view._scenes[2]._presentation[1], "active")
        view.render(dict(state, studio_error="静音回读与目标场景不一致"))
        self.assertIn("切换失败", view._midi.cget("text"))
        self.assertEqual(view._scenes[2]._presentation[1], "regular")
        view.render(dict(state, scene=None))
        self.assertIn("多轨开启", view._midi.cget("text"))
        state["studio_pending"] = True
        view.render(state)
        self.assertIn("待确认", view._midi.cget("text"))
        self.assertEqual(view._scenes[2]._presentation[1], "regular")
        view._scenes[5].invoke()
        invoke.assert_called_once_with("scene:5")
        state["studio_connected"] = False
        view.render(state)
        self.assertIn("连接 VST3", view._midi.cget("text"))
        self.assertTrue(view._scenes[5].instate(["disabled"]))
        view.render(dict(state, studio_mode="midi", studio_error="请先在电脑端确认静音记录归位"))
        self.assertIn("待归位", view._midi.cget("text"))
        self.assertTrue(view._scenes[5].instate(["disabled"]))
        state.update(studio_mode="midi", studio_connected=True)
        view.render(state)
        self.assertIn("MIDI 已连接", view._midi.cget("text"))

    def test_theme_install_does_not_reset_styles_or_leak_images(self):
        icons = [ui.icon(self.root, "music")]
        for _ in range(3):
            ui.install(self.root)
            icons.append(ui.icon(self.root, "music"))
            panel = DesktopPanelView(self.root, url="", invoke=Mock(), on_toggle_pin=Mock())
            panel.destroy()
            if len(icons) == 2:
                initial = set(self.root.tk.call("image", "names"))
        self.assertTrue(all(image is icons[0] for image in icons))
        self.assertEqual(initial, set(self.root.tk.call("image", "names")))

    def test_slider_commits_only_user_changes_once(self):
        variable = tk.IntVar(self.root, 50)
        change, commit = Mock(), Mock()
        slider = Slider(self.root, from_=0, to=100, variable=variable,
                        command=change, on_commit=commit)
        variable.set(60)
        slider._finish()
        change.assert_not_called()
        commit.assert_not_called()
        slider._change(80)
        slider._change(110)
        slider._finish()
        slider._finish()
        self.assertEqual(slider.get(), 100)
        self.assertEqual(change.call_count, 2)
        commit.assert_called_once_with(100)

    def test_style_close_flushes_last_drag_without_waiting_for_button_release(self):
        def descendants(parent):
            for child in parent.winfo_children():
                yield child
                yield from descendants(child)

        window = tk.Toplevel(self.root)
        window.withdraw()
        with patch.multiple(server, _ui_root=self.root, _style_root=None,
                            _ui_post=lambda fn: fn(), _schedule_dialog_focus=Mock(),
                            _tk_win_close_guard=Mock()), \
                patch("tkinter.Toplevel", return_value=window), \
                patch.object(server, "set_style") as save:
            server._open_style_window()
            slider = next(child for child in descendants(window) if isinstance(child, Slider))
            slider._change(90)
            slider._change(110)
            window.destroy()
            save.assert_called_once_with("gift_scale", 1.1)
