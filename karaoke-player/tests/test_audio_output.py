"""以假声卡验证输出选择与切换，全程不向实体设备发送音频。"""
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import weakref

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assets import load_pcm, PCM_XOR_KEY
from audio_engine import AudioEngine
from audio_output import LEGACY_OUTPUT, open_output, resolve_output, wasapi_outputs


MONITOR = "PLAYBACK 3/4 (ROUTIST R2)"


class OutputTests(unittest.TestCase):
    def test_paused_seek_does_not_subtract_buffer_latency(self):
        engine = AudioEngine(np.zeros((88200, 2)), start_stream=False)
        self.addCleanup(engine.close)
        engine._lat_frames = 7056
        engine.seek_to_ms(1247)
        self.assertEqual(round(engine.current_ms()), 1247)
        self.assertFalse(engine.is_playing())
        engine.seek_to_ms(0)
        self.assertEqual(engine.current_ms(), 0)

    def test_paused_seek_survives_key_and_vocal_changes(self):
        source = np.zeros((88200, 2), np.float32)
        engine = AudioEngine(source, start_stream=False)
        self.addCleanup(engine.close)
        engine._lat_frames = 7056
        engine.seek_to_ms(1247)
        position = engine.current_ms()
        engine.set_semitones(2)
        self.assertEqual(engine.current_ms(), position)
        engine.swap_buffer(source.copy())
        self.assertEqual(engine.current_ms(), position)
        self.assertFalse(engine.is_playing())
        engine.load(source)
        self.assertEqual(engine.current_ms(), 0)

    def test_relative_seek_starts_at_audible_position(self):
        engine = AudioEngine(np.zeros((44100 * 20, 2), np.float32), start_stream=False)
        self.addCleanup(engine.close)
        engine._lat_frames = 7056
        for delta in (5000, -5000):
            engine.seek_to_ms(10000)
            engine._out = 44100  # 又向声卡提交 1 秒，其中 160ms 仍在设备缓冲中。
            self.assertEqual(round(engine.current_ms()), 10840)
            engine.seek_ms(delta)
            self.assertEqual(round(engine.current_ms()), 10840 + delta)
            engine.seek_ms(-delta)
            self.assertEqual(round(engine.current_ms()), 10840)

    def setUp(self):
        self.sd = Mock(_initialized=1)
        self.enterContext(patch.dict(sys.modules, sounddevice=self.sd))
        self.devices = [
            dict(name="耳机", max_output_channels=2),  # 同名 MME 设备
            dict(name="麦克风", max_output_channels=0),
            dict(name=MONITOR, max_output_channels=2),
            dict(name=LEGACY_OUTPUT, max_output_channels=2),
            dict(name="耳机", max_output_channels=2),
        ]
        self.api = dict(name="Windows WASAPI", devices=[1, 2, 3, 4], default_output_device=2)
        self.sd.query_hostapis.return_value = [dict(name="MME"), self.api]
        self.sd.query_devices.return_value = self.devices
        self.stream = self.sd.OutputStream.return_value
        self.stream.active = True
        self.stream.latency = 0.16

    def test_only_wasapi_outputs_and_strict_name(self):
        self.assertEqual(wasapi_outputs(), ([MONITOR, LEGACY_OUTPUT, "耳机"], MONITOR))
        self.assertEqual(resolve_output(None), (3, LEGACY_OUTPUT))
        self.assertEqual(resolve_output("耳机"), (4, "耳机"))
        self.assertEqual(resolve_output(MONITOR), (2, MONITOR))
        for name in ("PLAYBACK 1/2", "麦克风", "不存在"):
            with self.assertRaises(ValueError):
                resolve_output(name)
        self.devices[3]["name"] = "耳机"
        with self.assertRaisesRegex(ValueError, "同名"):
            resolve_output("耳机")

    def test_default_cannot_route_to_monitor(self):
        self.devices[3]["name"] = "其他"
        for mode in (None, ""):
            with self.assertRaisesRegex(ValueError, "监听"):
                resolve_output(mode)
            self.api["default_output_device"] = 4
            self.assertEqual(resolve_output(mode), (4, "耳机"))
            self.api["default_output_device"] = 2

    def test_shared_conversion_and_partial_open_cleanup(self):
        self.stream.start.side_effect = RuntimeError("启动失败")
        with self.assertRaises(RuntimeError):
            open_output(None, "耳机", samplerate=44100)
        self.sd.WasapiSettings.assert_called_once_with(auto_convert=True)
        self.assertEqual(self.sd.OutputStream.call_args.kwargs["device"], 4)
        self.stream.close.assert_called_once()

    def test_fixed_stream_reused_then_disconnected_and_renumbered(self):
        engine = AudioEngine(np.zeros((0, 2)), start_stream=False)
        self.addCleanup(engine.close)
        engine.prepare_output("耳机")
        engine.prepare_output("耳机")
        self.sd.OutputStream.assert_called_once()
        self.sd._terminate.assert_not_called()
        self.stream.active = False
        self.devices[4]["name"] = "其他"
        with self.assertRaises(ValueError):
            engine.prepare_output("耳机")
        self.stream.close.assert_called_once()
        self.assertIsNone(engine.stream)
        self.devices[3]["name"] = "耳机"
        engine.prepare_output("耳机")
        self.assertEqual(self.sd._initialize.call_count, 2)
        self.assertEqual(self.sd.OutputStream.call_args.kwargs["device"], 3)

    def test_follow_default_rechecks_between_songs(self):
        engine = AudioEngine(np.zeros((0, 2)), start_stream=False)
        self.addCleanup(engine.close)
        self.api["default_output_device"] = 3
        engine.prepare_output("")
        self.api["default_output_device"] = 4
        engine.prepare_output("")
        self.assertEqual(self.sd.OutputStream.call_args.kwargs["device"], 4)


class PCMTests(unittest.TestCase):
    def test_compact_and_float_sources_play_identically_with_pitch_and_volume(self):
        # 覆盖 -32768、32767、短尾、变调块边界、非整除回调帧数和静音。
        source = np.arange(-32768, 32768, dtype=np.int16).reshape(-1, 2)[:-13]
        normalized = source.astype(np.float32) / 32768.0

        def play(data, key):
            engine = AudioEngine(data, start_stream=False)
            self.assertIs(engine.source, data)
            try:
                engine.set_semitones(key)
                engine.set_playing(True)
                result = []
                deadline = time.monotonic() + 3
                while engine.playing:
                    self.assertLess(time.monotonic(), deadline)
                    if engine._q.qsize() < 3 and engine._prod_pos < len(data):
                        time.sleep(.001)
                        continue
                    engine.set_volume((100, 88, 0)[len(result) % 3])
                    out = np.empty((1301, 2), np.float32)
                    engine._cb(out, len(out), None, None)
                    result.append(out)
                self.assertTrue(engine.ended)
                count = engine._out
                engine.set_playing(True)
                self.assertFalse(engine.ended)
                self.assertEqual(engine.current_ms(), 0)
                return np.concatenate(result), count
            finally:
                engine.close()
                engine._producer.join(timeout=2)

        for key in (0, 3, -5):
            with self.subTest(key=key):
                floats, frames = play(normalized, key)
                compact, count = play(source, key)
                self.assertEqual(count, frames)
                np.testing.assert_array_equal(compact, floats)
                if not key:
                    self.assertEqual(count, len(source))
                    for i, start in enumerate(range(0, count, 1301)):
                        part = normalized[start:start + 1301]
                        gain = AudioEngine._gain_for((100, 88, 0)[i % 3])
                        np.testing.assert_array_equal(compact[start:start + len(part)], part * gain)
                    self.assertFalse(compact[count:].any())

    def test_compact_track_switch_seek_and_unload(self):
        engine = AudioEngine(np.empty((0, 2)), start_stream=False)
        self.addCleanup(engine.close)
        source = np.arange(60000, dtype=np.int16).reshape(-1, 2)
        engine.load(source)
        engine.seek_to_ms(100)
        vocal = -source
        engine.swap_buffer(vocal)
        self.assertIs(engine.source, vocal)
        engine.set_playing(True)
        deadline = time.monotonic() + 2
        while not engine._q.full() and time.monotonic() < deadline:
            time.sleep(.001)
        out = np.empty((1024, 2), np.float32)
        engine._cb(out, len(out), None, None)
        np.testing.assert_array_equal(out, vocal[4410:4410 + len(out)].astype(np.float32) / 32768)
        ref = weakref.ref(vocal)
        del vocal
        engine.load(np.empty((0, 2), np.float32))
        self.assertIsNone(ref())
        self.assertFalse(engine.playing)
        self.assertFalse(engine.ended)
        self.assertEqual(engine.duration_ms(), 0)
        self.assertEqual(engine.current_ms(), 0)

    def test_producer_wakes_for_play_seek_and_exit(self):
        source = np.arange(44100 * 2, dtype=np.float32).reshape(-1, 2) / 88200
        engine = AudioEngine(source, start_stream=False)
        self.addCleanup(engine.close)
        output = np.empty((1024, 2), np.float32)

        def read():
            deadline = time.monotonic() + 2
            while engine._q.empty() and time.monotonic() < deadline:
                time.sleep(.001)
            self.assertFalse(engine._q.empty())
            engine._cb(output, len(output), None, None)

        engine.set_playing(True)
        for i in range(30):   # 连续取走超过队列容量的样本，验证回调重新唤醒生产者。
            read()
            np.testing.assert_array_equal(output, source[i * 1024:(i + 1) * 1024])
        engine.set_playing(False)
        engine._cb(output, len(output), None, None)
        self.assertFalse(engine.ended)
        self.assertFalse(output.any())
        engine.seek_to_ms(100)
        engine.toggle()
        read()
        np.testing.assert_array_equal(output, source[4410:4410 + 1024])
        engine.close()
        engine._producer.join(timeout=2)
        self.assertFalse(engine._producer.is_alive())

    def test_in_place_xor_bit_exact_across_block_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake.pcm"
            for count in (0, 2, 127, 128, 129, 260, 513):
                mono = np.arange(count, dtype=np.int16) * 73
                raw = mono.view(np.uint8)
                encoded = raw ^ np.resize(np.frombuffer(PCM_XOR_KEY, np.uint8), raw.size)
                encoded.tofile(path)
                expected = mono[:count // 2 * 2].reshape(-1, 2).astype(np.float32) / 32768.0
                np.testing.assert_array_equal(load_pcm(path), expected)
                track = load_pcm(path, compact=True)
                self.assertEqual(track.dtype, np.int16)
                np.testing.assert_array_equal(track.astype(np.float32) / 32768, expected)


class PlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import player
        cls.player = player
        Qt = player.QtWidgets
        cls.app = Qt.QApplication.instance() or Qt.QApplication(["test", "-platform", "offscreen"])

    def test_load_uses_next_route_and_old_command_uses_cli(self):
        options = SimpleNamespace(output_name="耳机", device=None, library_dir="库", res_dir="缓存")
        engine = Mock()
        with patch.object(self.player, "Song") as song:
            song.return_value.accompany.return_value = [1]
            self.player._prepare_song("abc", options, engine)
            self.assertTrue(song.call_args.kwargs["compact"])
            engine.prepare_output.assert_called_once_with("耳机", None)
            self.player._prepare_song('{"mid":"abc","output_name":null}', options, engine)
            engine.prepare_output.assert_called_with(None, None)
            self.player._prepare_song('{"mid":"abc","output_name":""}', options, engine)
            engine.prepare_output.assert_called_with("", None)

    def test_failed_load_cannot_replay_old_accompaniment_or_vocal(self):
        player = self.player
        win = player.KaraokeWindow(player._IdleSong(), publish_smtc=False, service_mode=True)
        self.addCleanup(win.deleteLater)
        self.addCleanup(win.engine.close)
        old = player._IdleSong()
        old.mid = "old"
        old._empty = np.ones((2048, 2), np.float32)
        win.finish_load(old, "")
        win.set_playing(True)
        self.assertTrue(win.engine.playing)
        win.begin_load()
        win.finish_load(None, "设备已断开")
        win.set_playing(True)
        win._finish_vocal(old, old._empty)
        self.assertFalse(win.engine.playing)
        self.assertEqual(len(win.engine.source), 0)
        self.assertIsNone(win.kongsinger)
        self.assertEqual(win.audio_error, "设备已断开")
