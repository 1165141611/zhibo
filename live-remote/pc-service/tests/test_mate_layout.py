"""只用合成尺寸核对预览、互动栏和临时放大，不创建窗口。"""

import threading
import unittest
from unittest.mock import Mock

from mate_monitor import Monitor, preview_rect


class PreviewLayoutTests(unittest.TestCase):
    def test_top_center_and_three_fifths(self):
        self.assertEqual(preview_rect((684, 200, 1877, 1095), 2560, 1440), (704, 0, 1856, 864))
        self.assertEqual(preview_rect((0, 0, 1080, 1920), 2560, 1440), (1037, 0, 1523, 864))
        self.assertEqual(preview_rect((0, 0, 4, 3), 1920, 1081), (527, 0, 1392, 649))

    def test_wide_source_still_leaves_room_for_both_panels(self):
        self.assertEqual(preview_rect((0, 0, 4000, 1000), 1920, 1200), (140, 0, 1780, 410))

    def test_admin_panel_tracks_space_below_portrait_and_wide_previews(self):
        board = Monitor.__new__(Monitor)
        board.w, board.h = 2560, 1440
        board.thumb, board.draw = Mock(), Mock()
        board.panels = {kind: Mock() for kind in ("comment", "gift", "admin")}
        for source in ((0, 0, 1080, 1920), (0, 0, 4000, 1000)):
            with self.subTest(source=source):
                board.source = Mock(preview=source)
                board.layout()
                left, _, right, bottom = board.preview_rect
                board.panels["admin"].place.assert_called_with(
                    x=left, y=bottom, width=right - left, height=board.h - bottom)
                board.panels["comment"].place.assert_called_with(x=0, y=0, width=left, height=board.h)
                board.panels["gift"].place.assert_called_with(x=right, y=0, width=left, height=board.h)

    def test_gift_requests_split_only_the_right_column_even_with_wide_preview(self):
        board = Monitor.__new__(Monitor)
        board.w, board.h = 2560, 1440
        board.thumb, board.draw = Mock(), Mock()
        board.panels = {kind: Mock() for kind in ("comment", "gift", "admin", "request")}
        for source in ((0, 0, 4, 3), (0, 0, 1080, 1920), (0, 0, 4000, 1000)):
            with self.subTest(source=source):
                board.source = Mock(preview=source)
                board.layout()
                left, _, right, bottom = board.preview_rect
                board.panels["comment"].place.assert_called_with(x=0, y=0, width=left, height=1440)
                board.panels["admin"].place.assert_called_with(
                    x=left, y=bottom, width=right - left, height=1440 - bottom)
                board.panels["gift"].place.assert_called_with(x=right, y=0, width=left, height=864)
                board.panels["request"].place.assert_called_with(x=right, y=864, width=left, height=576)

    def test_panels_and_temporary_zoom(self):
        board = Monitor.__new__(Monitor)
        board.w, board.h = 1920, 1080
        source = (30, 50, 1950, 1130)
        board.source = Mock(preview=source)
        board.thumb, board.draw = Mock(), Mock()
        board.panels = {"comment": Mock(), "gift": Mock()}
        board.sides = {kind: Mock(size=(1024, 1300)) for kind in board.panels}
        board.stop = threading.Event()
        board.layout()
        normal = (384, 0, 1536, 648)
        board.thumb.show.assert_called_once_with(source, normal)
        board.panels["comment"].place.assert_called_once_with(x=0, y=0, width=384, height=1080)
        board.panels["gift"].place.assert_called_once_with(x=1536, y=0, width=384, height=1080)
        for side in board.panels:
            board.enlarge(side, 10)
            board.thumb.show.assert_called_with(source, (768, 0, 1152, 216))
            board.enlarge(None, 0)
            board.thumb.show.assert_called_with(source, normal)
