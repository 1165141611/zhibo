"""用合成的播放器管道回报验证场控读到的播放状态，不拉起窗口或音频进程。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import server


def frame(playing, error="", *, pos=30, **extra):
    return "STATE " + json.dumps(dict(mid="song", pos=pos, dur=9000, playing=playing,
                                     key=0, vocal=False, title="测试", artist="", audio_error=error, **extra))


class StagePlaybackTests(unittest.TestCase):
    def setUp(self):
        self.proc = SimpleNamespace()
        self.enterContext(patch.dict(server.STATE, k_playing=False, player_visible=False, bgm_playing=True))
        self.enterContext(patch.multiple(
            server, _desktop_panel=None, _ui_post=lambda fn: fn(), _player_proc=self.proc,
            _now_mid=None, _player_audio_error=False, _threadsafe_broadcast=Mock(), _layout_revision=0,
            _report_audio_error=Mock(), _save_persist=Mock(), _player_send=Mock()))
        with patch("desktop_window.DesktopPanelWindow") as panel:
            server._request_desktop_panel()
        self.is_playing = panel.call_args.kwargs["is_playing"]

    def test_playback_independent_of_visibility_and_bgm(self):
        observed = []

        def lines():
            for line in ("VIS:1", frame(False), frame(True), "VIS:0", frame(False),
                         frame(True), "AUDIO_ERROR offline", frame(True, "offline"), frame(True)):
                yield line
                observed.append(self.is_playing())

        self.proc.stdout = lines()
        server._player_reader(self.proc)
        self.assertEqual(observed, [False, False, True, True, False, True, False, False, True])
        self.assertFalse(self.is_playing())  # 隐藏播放中管道关闭
        server._player_send.assert_not_called()

    def test_song_end_clears_playback_before_loading_next_song(self):
        server._now_mid = "song"
        self.proc.stdout = [frame(True), frame(False, pos=9000), frame(False, pos=0)]
        observed = []
        with patch("server.k_advance_paused", side_effect=lambda: observed.append(self.is_playing())):
            server._player_reader(self.proc)
        self.assertEqual(observed, [False])
        server._player_send.assert_not_called()

    def test_last_song_is_unloaded_only_on_end_or_skip(self):
        with patch.object(server, "_queue", []), patch.object(server, "_sync_queue_state"):
            server._now_mid = "song"
            self.proc.stdout = [frame(True), frame(False, pos=2000), frame(True), frame(False, pos=9000)]
            server._player_reader(self.proc)
            server._player_send.assert_called_once_with("unload")
            self.assertIsNone(server._now_mid)
            server._player_send.reset_mock()
            server._now_mid = "song"
            server.k_clear()
            server._player_send.assert_not_called()
            server.k_play_next()
            server._player_send.assert_called_once_with("unload")
            self.assertIsNone(server._now_mid)

    def test_pause_in_final_800ms_retains_audio_until_natural_end(self):
        with patch.object(server, "_queue", []), patch.object(server, "_sync_queue_state"):
            server._now_mid = "song"
            self.proc.stdout = [frame(True, pos=8500, ended=False), frame(False, pos=8800, ended=False)]
            server._player_reader(self.proc)
            server._player_send.assert_not_called()
            self.assertEqual(server._now_mid, "song")
            # 末尾恢复播放的时间可能短于 500ms，来不及上报中间的播放帧。
            self.proc.stdout = [frame(False, pos=8850, ended=True), frame(False, pos=8850, ended=True)]
            server._player_reader(self.proc)
            server._player_send.assert_called_once_with("unload")

    def test_repeated_end_report_cannot_skip_same_track_queued_again(self):
        with patch.object(server, "_queue", ["song", "other"]), patch.object(server, "_sync_queue_state"), \
                patch.object(server, "_player_load") as load:
            server._now_mid = "song"
            self.proc.stdout = [frame(True), frame(False, ended=True), frame(False, ended=True),
                                frame(False, pos=0, ended=False)]
            server._player_reader(self.proc)
            load.assert_called_once_with("song")
            self.assertEqual(server._queue, ["other"])

    def test_restart_clears_playback_but_old_process_cannot_stop_new_one(self):
        server.STATE.update(k_playing=True, player_visible=True)
        with patch("server.subprocess.Popen"), patch("server.threading.Thread"), \
                patch("server._push_setlist"), patch("server._gift_delivery_exec"), patch("builtins.print"):
            server.start_player()
        self.assertFalse(self.is_playing())
        self.assertFalse(server.STATE["player_visible"])
        self.assertIsNot(server._player_proc, self.proc)
        server.STATE.update(k_playing=True, player_visible=True)
        self.proc.stdout = ["AUDIO_ERROR old", frame(False)]
        server._player_reader(self.proc)
        self.assertTrue(self.is_playing())
        self.assertTrue(server.STATE["player_visible"])
