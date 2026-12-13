"""服务路由回归。MIDI、桥接和广播全部替身化，缓存只写临时目录。"""

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import audio_settings
import server
import winmm_midi
from midi_scenes import MidiScenes
from studio_bridge import BridgeClient, BridgeSnapshot


class StudioRoutesTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cache = root / "state_cache.json"
        self.midi = audio_settings.Settings(midi_in="TestFeedback")
        self.vst = replace(self.midi, studio_mode="vst3")
        self.enterContext(patch.multiple(audio_settings, SETTINGS_PATH=root / "settings.json",
                                         _current=self.midi, load_error=""))
        self.out = self.enterContext(patch.object(winmm_midi, "MidiOut"))
        self.inp = self.enterContext(patch.object(winmm_midi, "MidiIn"))
        self.bridge = Mock(spec=BridgeClient)
        self.live = BridgeSnapshot(True, 5, (True,) * 4, ("A", "B", "C", "D"))
        self.bridge.poll.return_value = self.live
        self.bus = Mock()
        self.enterContext(patch.dict(server.STATE, studio_mode="midi", scene=None,
                                     studio_connected=False, studio_pending=False))
        self.enterContext(patch.multiple(
            server, _loop=None, _bridge=self.bridge, _bridge_timer=None,
            _bridge_snapshot=BridgeSnapshot(), _bridge_failed_until=0.0, _desktop_panel=None,
            _midi=MidiScenes(dict(scene=None, studio_connected=False), server._post_midi_feedback),
            _state_broadcaster=self.bus, _pycaw_exec=Mock(), _persist_ready=True,
            PERSIST_PATH=str(self.cache), _desktop_preferences={}))

    def test_plugin_at_startup_preserves_midi_cache_and_ignores_reset(self):
        self.cache.write_text(json.dumps({
            "scene": 2, "mute_state": {"18": True, "19": False, "20": True, "21": True},
        }), encoding="utf-8")
        audio_settings.save_settings(self.vst)
        with patch("builtins.print"):
            server._restore_persist()
        server._start_studio()
        server._handle_cmd({"cmd": "reset_scene"})
        server._apply_settings(replace(self.vst, preview_volume=30))
        server._save_persist()
        self.assertEqual(server.STATE["scene"], 5)
        self.assertEqual(server._desktop_snapshot()["studio_mode"], "vst3")
        cached = json.loads(self.cache.read_text(encoding="utf-8"))
        self.assertEqual(cached["scene"], 2)
        self.assertFalse(cached["mute_state"]["19"])
        self.out.assert_not_called()
        self.inp.assert_not_called()
        self.bridge.send.assert_not_called()

    def test_pending_is_not_success_and_can_be_overwritten_by_current_scene(self):
        audio_settings.save_settings(self.vst)
        server._start_studio()
        self.bus.reset_mock()
        self.bridge.poll.return_value = replace(self.live, pending=True)
        server._handle_cmd({"cmd": "scene", "id": 3})
        self.assertEqual(server.STATE["scene"], 5)
        self.assertTrue(server._desktop_snapshot()["studio_pending"])
        server._handle_cmd({"cmd": "scene", "id": 5})
        self.assertEqual(self.bridge.send.call_args_list, [call(3), call(5)])
        self.bus.publish.assert_called_once_with(server.STATE)
        self.bridge.poll.return_value = replace(self.live, scene=3, muted=(True, True, False, True))
        server._poll_bridge()
        self.assertEqual(server.STATE["scene"], 3)
        self.assertFalse(server.STATE["studio_pending"])
        self.assertEqual(self.bus.publish.call_count, 2)
        self.assertFalse(self.cache.exists())
        self.out.assert_not_called()

    def test_malformed_id_never_opens_a_voice_channel(self):
        audio_settings.save_settings(self.vst)
        server._start_studio()
        for invalid in (True, 1.9, -1, 0, 6, None, "", "12", [], {}):
            server._handle_cmd({"cmd": "scene", "id": invalid})
        self.bridge.send.assert_not_called()
        server._handle_cmd({"cmd": "scene", "id": "5"})
        self.bridge.send.assert_called_once_with(5)

    def test_mixed_channel_changes_broadcast_even_without_a_matching_scene(self):
        audio_settings.save_settings(self.vst)
        server._start_studio()
        for muted in ((False, False, True, True), (False, True, True, False)):
            self.bus.reset_mock()
            self.bridge.poll.return_value = replace(self.live, scene=None, muted=muted)
            server._poll_bridge()
            server._poll_bridge()
            self.bus.publish.assert_called_once_with(server.STATE)
            self.assertIsNone(server.STATE["scene"])
            self.assertEqual(server.STATE["studio_muted"], muted)
        server._apply_settings(self.midi)
        self.assertEqual(server.STATE["studio_muted"], ())

    def test_disconnect_clears_public_state_and_never_falls_back(self):
        audio_settings.save_settings(self.vst)
        self.bridge.poll.return_value = replace(self.live, pending=True)
        server._start_studio()
        self.bridge.poll.return_value = BridgeSnapshot(error="超时", pending=True)
        server._poll_bridge()
        self.assertFalse(server.STATE["studio_connected"])
        self.assertFalse(server.STATE["studio_pending"])
        self.assertEqual(server.STATE["studio_muted"], ())
        self.assertIsNone(server.STATE["scene"])
        server._handle_cmd({"cmd": "scene", "id": 1})
        server._apply_settings(self.vst)
        server.reconnect_midi()
        self.out.assert_not_called()
        self.bridge.send.assert_not_called()
        self.bridge.poll.return_value = self.live
        server._poll_bridge()
        self.assertTrue(server.STATE["studio_connected"])
        self.assertEqual(server.STATE["scene"], 5)
        self.bridge.send.assert_not_called()

    def test_failed_delivery_is_visible_and_retry_does_not_replay_old_request(self):
        audio_settings.save_settings(self.vst)
        server._start_studio()
        self.bridge.send.return_value = False
        server._handle_cmd({"cmd": "scene", "id": 3})
        self.assertIn("未送达", server._desktop_snapshot()["studio_error"])
        self.assertEqual(server.STATE["scene"], 5)
        server._poll_bridge()
        self.assertIn("未送达", server._bridge_snapshot.error)
        self.bridge.send.assert_called_once_with(3)
        self.bridge.send.return_value = True
        server._handle_cmd({"cmd": "scene", "id": 5})
        self.assertFalse(server._bridge_snapshot.error)
        self.assertFalse(server.STATE["studio_error"])
        self.assertEqual(self.bridge.send.call_args_list, [call(3), call(5)])

    def test_switch_closes_ports_and_isolates_queued_midi_feedback(self):
        server._start_studio()
        self.bridge.poll.assert_not_called()
        previous = self.inp.return_value
        server._handle_cmd({"cmd": "scene", "id": 2})
        self.assertEqual(server.STATE["scene"], 2)
        messages = self.out.return_value.note_on
        messages.reset_mock()
        server._apply_settings(self.vst)
        previous.close.assert_called_once()
        self.out.return_value.close.assert_called_once()
        server._receive_midi_feedback(previous, 19, True)
        self.assertEqual(server.STATE["scene"], 5)
        self.assertEqual(server._midi.snapshot()["scene"], 2)
        self.inp.return_value = Mock()
        warnings = server._apply_settings(self.midi)
        self.bridge.close.assert_called_once()
        self.assertIn("归位", "".join(warnings))
        self.assertEqual(server.STATE["studio_mode"], "midi")
        self.assertFalse(server.STATE["studio_connected"])
        self.assertIn("归位", server.STATE["studio_error"])
        server.reset_mute_state()
        self.assertTrue(server.STATE["studio_connected"])
        self.assertIsNone(server.STATE["scene"])
        server._receive_midi_feedback(previous, 18, True)
        self.assertFalse(server._midi.snapshot()["mute_state"]["18"])
        server._receive_midi_feedback(self.inp.return_value, 18, True)
        self.assertTrue(server._midi.snapshot()["mute_state"]["18"])
        messages.assert_not_called()
        self.bridge.send.assert_not_called()

    def test_midi_rollback_blocks_toggle_until_local_reset_even_after_restart(self):
        audio_settings.save_settings(self.vst)
        server._start_studio()
        server._apply_settings(replace(self.midi, midi_in=""))
        self.assertTrue(json.loads(self.cache.read_text(encoding="utf-8"))["midi_needs_reset"])
        server._midi = MidiScenes(dict(scene=None, studio_connected=False), server._post_midi_feedback)
        with patch("builtins.print"):
            server._restore_persist()
        server._start_studio()
        server._handle_cmd({"cmd": "reset_scene"})
        server._handle_cmd({"cmd": "scene", "id": 5})
        self.assertFalse(server.STATE["studio_connected"])
        self.assertFalse(server._midi.send(audio_settings.current_settings(), 5))
        self.out.return_value.note_on.assert_not_called()
        server.reset_mute_state()
        self.assertFalse(json.loads(self.cache.read_text(encoding="utf-8"))["midi_needs_reset"])
        self.assertTrue(server.STATE["studio_connected"])
        self.assertEqual(server.STATE["studio_error"], "")
        server._handle_cmd({"cmd": "scene", "id": 5})
        self.assertEqual(server.STATE["scene"], 5)
        self.assertEqual(self.out.return_value.note_on.call_count, 8)

    def test_repeat_scene_and_reset_acknowledge_without_midi_writes(self):
        server._start_studio()
        with patch.object(server, "_threadsafe_broadcast") as broadcast:
            server._handle_cmd({"cmd": "reset_scene"})
            broadcast.assert_called_once()
        server._handle_cmd({"cmd": "scene", "id": 2})
        self.out.return_value.note_on.reset_mock()
        self.bus.reset_mock()
        server._handle_cmd({"cmd": "scene", "id": 2})
        self.out.return_value.note_on.assert_not_called()
        self.bus.publish.assert_called_once_with(server.STATE)

    def test_one_timer_only_in_plugin_mode_and_no_redundant_broadcasts(self):
        loop = server._loop = Mock()
        loop.call_soon_threadsafe.side_effect = lambda fn: fn()
        loop.call_later.side_effect = lambda *args: Mock()
        server._start_studio()
        loop.call_later.assert_not_called()
        server._apply_settings(self.vst)
        timer = server._bridge_timer
        self.assertIsNotNone(timer)
        self.bus.reset_mock()
        self.bridge.poll.return_value = replace(self.live, names=("A1", "B", "C", "D"))
        server._poll_bridge()
        timer.cancel.assert_called_once()
        self.assertEqual(server._bridge_snapshot.names[0], "A1")
        self.bus.publish.assert_not_called()
        timer = server._bridge_timer
        server._apply_settings(self.midi)
        timer.cancel.assert_called_once()
        self.assertIsNone(server._bridge_timer)
        self.bridge.poll.reset_mock()
        server._poll_bridge()  # 已排队的旧回调
        self.bridge.poll.assert_not_called()
        self.assertIsNone(server._bridge_timer)
