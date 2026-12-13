import ctypes
import unittest
from unittest.mock import patch

import mate_thumbnail as mate


class FitRectTest(unittest.TestCase):
    def test_fill_height(self):
        # 原图 1193 × 895，放大到 1440 高时宽度约 1919.46。
        self.assertEqual(mate.fit_rect((684, 200, 1877, 1095), (0, 0, 2560, 1440)),
                         (320, 0, 2239, 1440))

    def test_width_limited_with_offset(self):
        self.assertEqual(mate.fit_rect((0, 0, 1920, 1080), (15, 30, 815, 631)),
                         (15, 105, 815, 555))

    def test_tiny_and_invalid_rects(self):
        self.assertEqual(mate.fit_rect((0, 0, 1, 100), (0, 0, 4, 1)), (1, 0, 2, 1))
        with self.assertRaises(ValueError):
            mate.fit_rect((1, 0, 1, 7), (0, 0, 20, 20))
        with self.assertRaises(ValueError):
            mate.fit_rect((0, 0, 1, 7), (0, 2, 4, 0))


class ThumbnailTest(unittest.TestCase):
    @patch("mate_thumbnail._dwm")
    def test_show_and_release(self, get_dwm):
        dwm = get_dwm.return_value

        def register(dest, source, out):
            self.assertEqual((dest, source), (11, 22))
            ctypes.cast(out, ctypes.POINTER(mate.wt.HANDLE))[0] = 123

        def query(handle, out):
            self.assertEqual(handle.value, 123)
            ctypes.cast(out, ctypes.POINTER(mate.wt.SIZE))[0] = mate.wt.SIZE(2560, 1356)

        dwm.DwmRegisterThumbnail.side_effect = register
        dwm.DwmQueryThumbnailSourceSize.side_effect = query
        thumb = mate.Thumbnail(11, 22)
        self.addCleanup(thumb.close)
        self.assertEqual(thumb.size, (2560, 1356))
        thumb.show((100, 200, 900, 800), (0, 0, 1600, 1200))
        handle, pointer = dwm.DwmUpdateThumbnailProperties.call_args.args
        props = ctypes.cast(pointer, ctypes.POINTER(mate._Properties)).contents
        self.assertEqual((props.rcSource.left, props.rcDestination.right), (100, 1600))
        self.assertEqual((props.dwFlags, props.opacity, props.fVisible, props.fSourceClientAreaOnly),
                         (31, 255, True, False))
        thumb.close()
        thumb.close()
        dwm.DwmUnregisterThumbnail.assert_called_once_with(handle)
