import unittest
from dataclasses import replace
from unittest.mock import call, patch

import winmm_midi
from audio_settings import Settings
from midi_scenes import MidiScenes


class MidiScenesTest(unittest.TestCase):
    def setUp(self):
        # 断言所有发送都只经过模拟设备，连上线或读取设置也不向硬件发送探测音符。
        self.out = self.enterContext(patch.object(winmm_midi, "MidiOut"))
        self.inp = self.enterContext(patch.object(winmm_midi, "MidiIn"))
        self.state = {"scene": None, "studio_connected": False}
        self.events = []
        self.midi = MidiScenes(self.state, lambda *args: self.events.append(args))

    def test_custom_tracks_channel_and_unchanged_scene(self):
        settings = Settings(midi_out="Test", tracks=(8, 6, 4, 1), midi_channel=16)
        self.assertEqual(self.midi.reconnect(settings), [])
        self.out.return_value.open_by_name.assert_called_once_with("Test")
        self.inp.assert_not_called()
        send = self.out.return_value.note_on
        send.assert_not_called()
        self.assertTrue(self.midi.send(settings, 2))
        self.assertEqual(self.state["scene"], 2)
        self.assertTrue(self.midi.send(settings, 2))
        self.assertTrue(self.midi.send(settings, 5))
        self.assertEqual(send.call_args_list, [
            call(note, velocity, 15) for note in (23, 19, 16, 21) for velocity in (127, 0)
        ])
        self.midi.reset()
        self.assertIsNone(self.state["scene"])
        self.assertFalse(any(self.midi.snapshot()["mute_state"].values()))
        self.assertEqual(send.call_count, 8)

    def test_legacy_cache_is_scoped_to_original_route(self):
        old = {"scene": 2, "mute_state": {"18": True, "19": False, "20": True, "21": True}}
        settings = Settings()
        self.midi.restore(settings, old)
        self.midi.reconnect(settings)
        self.assertEqual(self.state["scene"], 2)
        saved = self.midi.snapshot()
        self.midi.send(settings, 2)
        self.out.return_value.note_on.assert_not_called()
        for data in [old, saved]:
            for change in [dict(midi_out="Test"), dict(midi_channel=2), dict(tracks=(4, 3, 5, 6))]:
                self.midi.restore(replace(settings, **change), data)
                self.assertIsNone(self.state["scene"])
                self.assertFalse(any(self.midi.snapshot()["mute_state"].values()))
        self.midi.restore(settings, {"scene": 2, "mute_state": {"18": True}})
        self.assertFalse(any(self.midi.snapshot()["mute_state"].values()))

    def test_switch_rebinds_without_probing_or_sending_to_old_port(self):
        old = Settings()
        new = Settings(midi_out="Other", tracks=(1, 2, 3, 4))
        self.midi.reconnect(old)
        self.midi.send(old, 1)
        self.out.return_value.note_on.reset_mock()
        self.assertFalse(self.midi.send(new, 1))
        self.midi.reconnect(new)
        self.assertIsNone(self.state["scene"])
        self.assertEqual(self.midi.snapshot()["mute_state"], dict.fromkeys(["16", "17", "18", "19"], False))
        self.out.return_value.close.assert_called_once()
        self.out.return_value.note_on.assert_not_called()
        self.assertFalse(self.midi.send(old, 1))

    def test_feedback_filters_channel_and_drops_old_callbacks(self):
        settings = Settings(midi_channel=2, midi_in="FB")
        self.midi.reconnect(settings)
        self.assertTrue(self.midi.feedback_connected)
        callback = self.inp.return_value.open_by_name.call_args.args[1]
        callback(0x90, 18, 127)
        callback(0x91, 22, 127)
        self.assertEqual(self.events, [])
        callback(0x91, 18, 127)
        self.assertTrue(self.midi.feedback(*self.events[0]))
        self.assertFalse(self.midi.feedback(*self.events[0]))
        callback(0x91, 18, 0)
        self.midi.reconnect(replace(settings, midi_in=""))
        self.assertFalse(self.midi.feedback_connected)
        self.inp.return_value.close.assert_called_once()
        self.assertFalse(self.midi.feedback(*self.events[-1]))
        self.assertTrue(self.midi.snapshot()["mute_state"]["18"])

    def test_feedback_open_failure_can_retry_without_sending_notes(self):
        settings = Settings(midi_in="FB")
        self.inp.return_value.open_by_name.side_effect = [OSError("busy"), "FB"]
        self.assertTrue(self.midi.reconnect(settings))
        self.assertTrue(self.state["studio_connected"])
        self.assertFalse(self.midi.feedback_connected)
        self.assertEqual(self.midi.reconnect(settings), [])
        self.assertTrue(self.midi.feedback_connected)
        self.out.return_value.note_on.assert_not_called()

    def test_disabled_missing_reconnect_and_send_failure(self):
        self.assertEqual(self.midi.reconnect(Settings(midi_out="")), [])
        self.out.assert_not_called()
        settings = Settings(midi_in="FB")
        self.out.return_value.open_by_name.return_value = None
        self.assertTrue(self.midi.reconnect(settings))
        self.assertFalse(self.state["studio_connected"])
        self.assertFalse(self.midi.send(settings, 1))
        self.inp.assert_not_called()
        self.out.return_value.open_by_name.return_value = settings.midi_out
        self.inp.return_value.open_by_name.return_value = None
        self.assertTrue(self.midi.reconnect(settings))
        self.assertTrue(self.state["studio_connected"])  # 回传可选
        send = self.out.return_value.note_on
        send.side_effect = [True, True, False]
        self.assertFalse(self.midi.send(settings, 1))
        self.assertFalse(self.state["studio_connected"])
        self.assertIsNone(self.state["scene"])
        self.assertTrue(self.midi.snapshot()["mute_state"]["19"])
        self.assertFalse(self.midi.snapshot()["mute_state"]["20"])
        self.assertFalse(self.midi.send(settings, 1))
        self.assertEqual(send.call_count, 3)


class WinMmPortTest(unittest.TestCase):
    def test_match_is_exact_and_unambiguous_for_both_directions(self):
        devices = [(1, "Port 2"), (3, "PORT")]
        self.assertEqual(winmm_midi._unique_device(devices, "port"), (3, "PORT"))
        for name in ("", "Po", "Port 1"):
            self.assertEqual(winmm_midi._unique_device(devices, name), (None, None))
        self.assertEqual(winmm_midi._unique_device(devices + [(4, "port")], "PORT"), (None, None))

    def test_hotplug_cannot_steal_selected_number(self):
        def open_port(handle, *args):
            handle._obj.value = 400
            return 0

        def get_name(device, caps, size):
            caps._obj.szPname = "Port" if device == 0 else "Wrong"
            return 0

        with patch.object(winmm_midi, "_winmm") as api:
            api.midiOutGetNumDevs.return_value = api.midiInGetNumDevs.return_value = 1
            api.midiOutOpen.side_effect = api.midiInOpen.side_effect = open_port
            api.midiOutGetDevCapsW.side_effect = api.midiInGetDevCapsW.side_effect = get_name
            self.assertIsNone(winmm_midi.MidiOut().open_by_name("Port"))
            self.assertIsNone(winmm_midi.MidiIn().open_by_name("Port", lambda *_: None))
            api.midiOutClose.assert_called_once()
            api.midiInClose.assert_called_once()
            api.midiInStart.assert_not_called()
            api.midiOutShortMsg.assert_not_called()
