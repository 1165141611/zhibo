"""只用 Tcl 变量验证设置草稿，不创建窗口或枚举硬件。"""
import subprocess
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from audio_settings import Settings
from settings_window import SettingsWindow, _PATHS, _path_variable, discover_devices


class SettingsWindowTests(unittest.TestCase):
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
        window._read = lambda: window.saved
        window.connected = lambda: True
        window.feedback_connected = lambda: False
        window._changed()
        self.assertIn("回传未连接", window._message.call_args.args[0])
        window.feedback_connected = lambda: True
        window._changed()
        self.assertIn("回传端口已连接", window._message.call_args.args[0])
