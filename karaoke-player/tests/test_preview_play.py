"""试听的传输与回调回归。所有音频均为内存数组，不创建窗口或打开声卡。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import preview_play as preview


class PreviewAudioTests(unittest.TestCase):
    def setUp(self):
        self.samples = np.ones((2 * preview.SAMPLE_RATE, 2), dtype=np.float32)
        self.player = preview.PreviewAudio(self.samples, 0.25)
        self.buffer = np.empty((256, 2), dtype=np.float32)

    def read_block(self):
        self.buffer.fill(-1)
        self.player.callback(self.buffer, len(self.buffer), None, None)

    def test_pause_seek_resume_and_volume_do_not_change_source(self):
        self.player.toggle()
        self.player.seek(1250)
        self.read_block()
        np.testing.assert_array_equal(self.buffer, 0)
        self.assertEqual(self.player.snapshot(), (1250, False))
        self.player.toggle()
        self.read_block()
        np.testing.assert_array_equal(self.buffer, 0.25)
        np.testing.assert_array_equal(self.samples, 1.0)
        position, playing = self.player.snapshot()
        self.assertTrue(playing)
        self.assertGreater(position, 1250)

    def test_short_last_block_clears_remainder_and_restarts(self):
        self.player.seek(1999)
        self.read_block()
        np.testing.assert_array_equal(self.buffer[:44], 0.25)
        np.testing.assert_array_equal(self.buffer[44:], 0)
        self.assertEqual(self.player.snapshot(), (2000, False))
        self.read_block()
        np.testing.assert_array_equal(self.buffer, 0)
        self.player.toggle()
        self.assertEqual(self.player.snapshot(), (0, True))

    def test_relative_seek_clamps_to_both_ends(self):
        self.player.seek(-preview.STEP_MS, relative=True)
        self.assertEqual(self.player.snapshot(), (0, True))
        self.player.seek(preview.STEP_MS, relative=True)
        self.assertEqual(self.player.snapshot(), (2000, False))
        self.player.seek(-350, relative=True)
        self.assertEqual(self.player.snapshot(), (1650, False))

    def test_main_uses_selected_device_and_closes_stream_on_window_error(self):
        song = Mock(title="试听")
        song.accompany.return_value = self.samples
        stream = Mock()
        with patch.object(preview.app_icon, "create_tk_root"), \
                patch.object(preview, "enable_desktop_dpi_awareness"), \
                patch.object(preview, "Song", return_value=song), \
                patch.object(preview, "open_output", return_value=(stream, "耳机")) as output, \
                patch.object(preview, "_preview", side_effect=RuntimeError("window")), \
                patch.object(sys, "argv", ["preview_play.py", "mock", "42", "--output-name=耳机"]), \
                self.assertRaisesRegex(RuntimeError, "window"):
            preview.main()
        self.assertEqual(output.call_args.args[1], "耳机")
        stream.close.assert_called_once_with()
