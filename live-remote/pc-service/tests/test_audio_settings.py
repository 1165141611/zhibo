"""本机设置与服务接线回归。不接触真实服务、驱动或用户配置。"""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import audio_settings as settings
import config
import library
from settings_window import device_options
import server


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder)
        self.path = self.root / "settings.json"
        self.enterContext(patch.multiple(settings, SETTINGS_PATH=self.path,
                                         _current=settings.Settings(), load_error=""))

    def test_missing_then_chinese_roundtrip(self):
        original = settings.read_settings(self.path)
        self.assertIsNone(original.player)
        data = replace(original, player="伴奏（外置声卡）", preview="耳机", preview_volume=0,
                       midi_out="演出", midi_channel=16, tracks=(8, 1, 2, 4),
                       library_dir=str(self.root))
        settings.save_settings(data)
        self.assertEqual(settings.read_settings(self.path), data)
        self.assertEqual(settings.current_settings(), data)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_invalid_values_never_publish(self):
        before = settings.current_settings()
        for values in [dict(preview_volume=101), dict(preview_volume=True), dict(midi_channel=0),
                       dict(midi_channel=17), dict(midi_in="LOOPMIDI PORT"),
                       dict(midi_in="回传", midi_out=""), dict(tracks=(1, 2, 2, 4)),
                       dict(tracks=(1, 2, 3, 9)), dict(player=24), dict(qq="设备\n重名"),
                       dict(adb_path="relative"), dict(res_dir=str(self.root / "missing")),
                       dict(library_dir=str(self.root), res_dir=str(self.root / "."))]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                settings.save_settings(replace(before, **values))
        self.assertFalse(self.path.exists())
        self.assertIs(settings.current_settings(), before)

    def test_invalid_file_and_write_failure(self):
        for text in ("[]", "{", '{"tracks": null}', '{"tracks": 3}', '{"midi_channel":false}'):
            self.path.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                settings.read_settings(self.path)
        before = settings.current_settings()
        settings.save_settings(before)
        with patch("audio_settings.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            settings.save_settings(replace(before, player="耳机"))
        self.assertIs(settings.current_settings(), before)
        self.assertEqual(settings.read_settings(self.path), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_missing_drive_uses_music_and_path(self):
        with patch.object(Path, "is_dir", return_value=False), patch.object(Path, "is_file", return_value=False), \
                patch("audio_settings.shutil.which", return_value=None):
            lib, res, adb = settings.default_paths()
        self.assertEqual(Path(lib), Path.home() / "Music" / "KaraokeLibrary")
        self.assertNotEqual(lib, res)
        self.assertEqual(adb, "adb.exe")

    def test_duplicate_and_offline_do_not_switch_to_default(self):
        values = device_options("player", ["A", "a", "B"], "B", "A")
        self.assertEqual([v for v, _ in values], [None, "", "B", "A"])
        self.assertIn("重名", values[-1][1])
        self.assertIn("离线", device_options("midi_out", [], "", "旧端口")[-1][1])

    def test_import_never_overwrites_original(self):
        song = self.root / "song"
        song.mkdir()
        original = song / "song_kongsinger.pcm"
        original.write_bytes(b"voice")
        (song / "song_accompany.pcm").write_bytes(b"music")
        with patch.object(config, "KARAOKE_LIBRARY_DIR", str(self.root)):
            with self.assertRaisesRegex(ValueError, "位置相同"):
                library.import_candidate(dict(mid="song", src_root=str(self.root)), swap=True)
            self.assertEqual(original.read_bytes(), b"voice")
            self.assertFalse(library.delete("song"))
            self.assertTrue(original.exists())

    def test_save_does_not_interrupt_player_or_connected_midi(self):
        with patch.object(server, "_player_send") as send, patch.object(server, "reconnect_midi") as midi, \
                patch.dict(server.STATE, studio_connected=True, k_playing=True):
            server._apply_settings(settings.Settings(player="耳机"))
            send.assert_not_called()
            midi.assert_not_called()

    def test_save_retries_disconnected_feedback(self):
        before = settings.Settings(midi_in="回传")
        settings.save_settings(before)
        with patch.dict(server.STATE, studio_connected=True), \
                patch.object(server, "_midi", SimpleNamespace(feedback_connected=False)), \
                patch.object(server, "reconnect_midi", return_value=[]) as reconnect:
            server._apply_settings(replace(before, preview_volume=23))
            reconnect.assert_called_once_with()

    def test_invalid_cache_does_not_block_valid_entries(self):
        state_path = self.root / "state_cache.json"
        midi = Mock()
        midi.snapshot.return_value = {"mute_state": {}}
        with patch.multiple(server, PERSIST_PATH=str(state_path), _persist_ready=False,
                            _desktop_preferences={}, _midi=midi), \
                patch.dict(server.STATE, performer="测试"), patch("builtins.print"):
            for data in ([], None, {"gifts": [None, {"id": "bad"}, {"id": 4}],
                                    "performer": 7, "k_vol": 31}):
                state_path.write_text(json.dumps(data), encoding="utf-8")
                server._restore_persist()
            self.assertEqual(server.STATE["gifts"], [{"id": 4, "text": ""}])
            self.assertEqual(server.STATE["performer"], "测试")
            self.assertEqual(server.STATE["k_vol"], 31)

    def test_success_after_late_error_does_not_restart_current_song(self):
        state = dict(mid="B", pos=30, dur=1234, playing=True, key=0, vocal=False,
                     title="B", artist="", audio_error="")
        proc = SimpleNamespace(stdout=["AUDIO_ERROR A failed", "STATE " + json.dumps(state)])
        with patch.multiple(server, _player_audio_error=False, _now_mid="B", _player_proc=proc), \
                patch.dict(server.STATE), patch.object(server, "_broadcast"), \
                patch.object(server, "_threadsafe_broadcast"), patch.object(server, "_save_persist"), \
                patch.object(server, "_report_audio_error") as report, patch.object(server, "_player_send") as send:
            server._player_reader(proc)
            report.assert_called_once()
            self.assertEqual(server.STATE["k_mid"], "B")
            server._handle_cmd({"cmd": "kplaypause"})
            send.assert_called_once_with("playpause")

    def test_retry_load_preserves_queue_and_key(self):
        with patch.multiple(server, _player_audio_error=True, _now_mid="abc", _queue=["def"]), \
                patch.object(server, "_broadcast"), patch.object(library, "get_key", return_value=2), \
                patch.object(server, "_player_send") as send:
            settings.save_settings(settings.Settings(player="耳机"))
            server._handle_cmd({"cmd": "kplay"})
            commands = [c.args[0] for c in send.call_args_list]
            self.assertEqual(json.loads(commands[0].removeprefix("load ")), dict(mid="abc", output_name="耳机"))
            self.assertEqual(commands[1:], ["key 2", "play"])
            self.assertEqual(server._queue, ["def"])

    def test_restart_resumes_without_playing_or_counting(self):
        with patch.multiple(server, _player_audio_error=False, _now_mid=None, _queue=[]), \
                patch.dict(server.STATE), patch.dict(library._MANIFEST, abc={"key": 0, "plays": 11}), \
                patch.object(library, "bump_play") as count, patch.object(server, "_player_send") as send:
            server._resume_paused("abc", 320577)
            count.assert_not_called()
            self.assertEqual(server.STATE["now"]["mid"], "abc")
            self.assertEqual(send.call_count, 2)
            send.assert_called_with("seek 320577")

    def test_preview_has_independent_output_and_level(self):
        settings.save_settings(settings.Settings(player="声卡", preview="监听耳机", preview_volume=24))
        with patch.object(server, "_preview_proc", None), patch("server.subprocess.Popen") as popen:
            server._preview(dict(src_root="test", mid="song"))
        self.assertEqual(popen.call_args.args[0][-3:], ["--volume", "0.24", "--output-name=监听耳机"])
