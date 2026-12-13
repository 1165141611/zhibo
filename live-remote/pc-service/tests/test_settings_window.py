"""用临时配置、隐藏窗口和模拟快照验证设置，不访问硬件。"""
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import audio_settings
from audio_settings import Settings
from settings_window import SettingsWindow, _PATHS, _path_variable, discover_devices


class SettingsWindowTests(unittest.TestCase):
    def test_studio_mode_legacy_and_roundtrip(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "settings.json"
        path.write_text('{"midi_out":"Port","tracks":[4,3,2,1]}', encoding="utf-8")
        original = audio_settings.read_settings(path)
        self.assertEqual(original.studio_mode, "midi")
        with patch.multiple(audio_settings, SETTINGS_PATH=path, _current=original, load_error=""):
            chosen = replace(original, studio_mode="vst3")
            audio_settings.save_settings(chosen)
            self.assertEqual(audio_settings.read_settings(path), chosen)
            for invalid in ("", "VST3", "auto", None, True, [], 1):
                with self.subTest(mode=invalid), self.assertRaises(ValueError):
                    audio_settings.save_settings(replace(chosen, studio_mode=invalid))
            self.assertEqual(audio_settings.read_settings(path), chosen)

    def test_scan_does_not_inherit_detached_console(self):
        with patch("settings_window.subprocess.run") as run, \
                patch("settings_window.winmm_midi.list_output_names", return_value=[]), \
                patch("settings_window.winmm_midi.list_input_names", return_value=[]):
            run.return_value.stdout = '[["耳机"],"耳机"]'
            devices, default, errors = discover_devices()
            self.assertEqual((devices["player"], default, errors), (["耳机"], "耳机", []))
            self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_explicit_default_path_survives_refresh_and_new_defaults(self):
        tk_root = tk.Tcl()
        window = SettingsWindow.__new__(SettingsWindow)
        window._set_devices = Mock()
        window._show_mode = Mock()
        window.boxes = {}
        window.volume = Mock()
        window.level = tk.IntVar(tk_root)
        window.channel = tk.IntVar(tk_root)
        window.tracks = [tk.IntVar(tk_root) for _ in range(4)]
        window.automatic_paths = set()
        window.path_values = {k: _path_variable(tk_root, window.automatic_paths, k) for k in _PATHS}
        library = r"C:\Music\KaraokeLibrary"
        with patch("settings_window.config.DEFAULT_PATHS", (library, r"C:\Res", "adb.exe")):
            window._populate(Settings())
            self.assertEqual(window._read().paths, ("", "", ""))
            with patch("settings_window.filedialog.askdirectory", return_value=library):
                window._changed = Mock()
                window._browse(0)
            data = window._read()
            self.assertEqual(data.paths, (library, "", ""))
            window._populate(data)
            self.assertEqual(window._read(), data)
        with patch("settings_window.config.DEFAULT_PATHS", (r"D:\Library", r"D:\Res", "adb.exe")):
            window._populate(data)
            self.assertEqual(window.path_values["library_dir"].get(), library)
            self.assertEqual(window.path_values["res_dir"].get(), r"D:\Res")
            self.assertEqual(window._read(), data)
            window._populate(Settings())
            self.assertEqual(window._read().paths, ("", "", ""))

    def test_studio_status_shows_unavailable_feedback_until_reconnected(self):
        window = SettingsWindow.__new__(SettingsWindow)
        window.saving, window.pending, window.tab_index = False, None, 1
        window.level = window.volume = window._message = Mock()
        window.boxes = {}
        window.saved = Settings(midi_in="FB")
        window.midi_needs_reset = lambda: False
        window._read = lambda: window.saved
        window.connected = lambda: True
        window.feedback_connected = lambda: False
        window._changed()
        self.assertIn("回传未连接", window._message.call_args.args[0])
        window.feedback_connected = lambda: True
        window._changed()
        self.assertIn("回传端口已连接", window._message.call_args.args[0])


class StudioModeTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        root.withdraw()
        self.addCleanup(root.destroy)
        self.original = Settings(midi_out="A", midi_in="B", midi_channel=16, tracks=(8, 7, 6, 5))
        self.poll = Mock(return_value=SimpleNamespace(
            connected=True, scene=2, muted=(True, False, True, True), names=("A", "B", "C", "D"),
            error="", pending=False))
        self.apply = Mock(return_value=[])

        def background(work):
            future = Future()
            future.set_result(work())
            return future

        def complete(window, future, done):
            window.saving = False
            done(future.result())

        self.enterContext(patch("settings_window._scan", None))
        self.enterContext(patch("settings_window.discover_devices", return_value=({}, "", [])))
        self.enterContext(patch.object(SettingsWindow, "deiconify"))
        self.enterContext(patch.object(SettingsWindow, "_wait", complete))
        self.enterContext(patch.object(audio_settings, "current_settings", return_value=self.original))
        self.window = SettingsWindow(root, background=background, apply=self.apply, reset_midi=Mock(),
                                     connected=lambda: False, bridge_status=self.poll)
        self.window.select_tab(1)
        self.window.mode_buttons["vst3"].invoke()

    def test_draft_is_read_only_and_original_midi_mapping_survives(self):
        w = self.window
        self.assertIn("保存设置", w.bridge_hint.cget("text"))
        self.assertFalse(w.midi_page.winfo_manager())
        self.assertTrue(w.bridge_page.winfo_manager())
        self.poll.assert_not_called()
        self.assertIsNone(w._bridge_timer)
        w.save()
        self.apply.assert_called_once_with(replace(self.original, studio_mode="vst3"))
        self.poll.assert_called_once_with()
        self.assertIsNotNone(w._bridge_timer)
        self.assertIn("湿唱", w.bridge_label.cget("text"))
        self.assertEqual([t.cget("text") for t, _ in w.bridge_rows], list("ABCD"))
        self.assertEqual([s.cget("text") for _, s in w.bridge_rows], ["静音", "未静音", "静音", "静音"])
        w.select_tab(2)
        self.assertIsNone(w._bridge_timer)
        w.select_tab(1)
        self.assertIsNotNone(w._bridge_timer)
        w.mode_buttons["midi"].invoke()
        self.assertIsNone(w._bridge_timer)
        self.assertEqual(w._read(), self.original)
        w._reset()
        w.reset_midi.assert_not_called()
        w.save()
        self.apply.assert_called_with(self.original)
        self.assertEqual(w.reset_button.cget("state"), "normal")

    def test_hidden_incomplete_midi_draft_does_not_replace_saved_mapping(self):
        w = self.window
        w.mode_buttons["midi"].invoke()
        w.tracks[0].set(w.tracks[1].get())
        w._reset()
        w.reset_midi.assert_not_called()
        w.mode_buttons["vst3"].invoke()
        w.save()
        self.apply.assert_called_once_with(replace(self.original, studio_mode="vst3"))
        w.mode_buttons["midi"].invoke()
        self.assertEqual(w._read(), self.original)

    def test_pending_and_disconnected_do_not_claim_success(self):
        w = self.window
        w.save()
        snapshot = self.poll.return_value
        snapshot.pending = True
        snapshot.error = "场景切换请求已超时，请重试"
        w._sync_bridge()
        self.assertIn("等待确认", w.bridge_label.cget("text"))
        self.assertEqual(w.bridge_hint.cget("text"), snapshot.error)
        snapshot.connected = False
        snapshot.error = "未检测到桥接插件"
        w._sync_bridge()
        self.assertEqual(w.bridge_label.cget("text"), "未连接")
        self.assertEqual(w.bridge_hint.cget("text"), snapshot.error)
        self.assertTrue(all(s.cget("text") == "—" for _, s in w.bridge_rows))
        w.destroy()
        self.assertIsNone(w._bridge_timer)
