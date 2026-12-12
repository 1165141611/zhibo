import unittest
from unittest.mock import Mock

from desktop_window import (DesktopPanelWindow, _Bounds, _HOVER_MS, _fit_to_work_area, _flyout_layout,
                            _near_edge, _snap_ball, _stored_bounds)


class DesktopPlacementTest(unittest.TestCase):
    def test_docking_uses_working_area_on_negative_coordinate_monitor(self):
        work = _Bounds(-1920, 0, 1880, 1030)
        floating = _Bounds(-1100, 470, 432, 612)
        self.assertEqual(_fit_to_work_area(floating, work, "left"),
                         _Bounds(-1920, 418, 432, 612))
        self.assertEqual(_fit_to_work_area(floating, work, "right"),
                         _Bounds(-472, 418, 432, 612))

    def test_offscreen_oversized_restore_is_clamped(self):
        work = _Bounds(24, 40, 800, 500)
        stored = _Bounds(-1700, 1200, 920, 900)
        self.assertEqual(_fit_to_work_area(stored, work), work)

    def test_fixed_panel_restore_ignores_saved_dimensions(self):
        panel = DesktopPanelWindow.__new__(DesktopPanelWindow)
        panel._preferences = {"bounds": [-800, 150, 1200, 1400]}
        panel._panel_size = lambda: (542, 531)
        work = _Bounds(-1920, 0, 1920, 1040)

        def use_anchor(anchor):
            self.assertEqual(anchor, _Bounds(-800, 150, 1, 1))
            return work

        panel._work_area = use_anchor
        self.assertEqual(panel._ordinary_target(), (_Bounds(-800, 150, 542, 531), work))
        smaller = _Bounds(-800, 50, 430, 360)
        panel._work_area = lambda _anchor: smaller
        self.assertEqual(panel._ordinary_target(), (smaller, smaller))

    def test_edge_snap_distance_and_dragging_away(self):
        work = _Bounds(-1920, -100, 1920, 1000)
        self.assertEqual(_near_edge(_Bounds(-1901, 60, 432, 612), work, 24), "left")
        self.assertEqual(_near_edge(_Bounds(-447, 60, 432, 612), work, 24), "right")
        self.assertIsNone(_near_edge(_Bounds(-1300, 60, 432, 612), work, 24))

    def test_handle_and_inward_panel_fit_negative_origin_working_area(self):
        work = _Bounds(-1800, -200, 1600, 930)
        saved = _Bounds(-1250, 600, 530, 600)
        handle = _Bounds(-1800, 190, 63, 63)
        panel, side = _flyout_layout(saved, handle, work, "left", 5, 60)
        self.assertEqual(side, "left")
        self.assertEqual(panel, _Bounds(-1732, 130, 530, 600))
        self.assertEqual(panel.x - handle.right, 5)
        handle = _Bounds(-263, 190, 63, 63)
        panel, side = _flyout_layout(saved, handle, work, "right", 5, 60)
        self.assertEqual(side, "right")
        self.assertEqual(panel, _Bounds(-798, 130, 530, 600))
        self.assertEqual(handle.x - panel.right, 5)

    def test_ball_drag_only_snaps_within_threshold_and_never_leaves_monitor(self):
        work = _Bounds(-1800, -200, 1600, 930)
        interior = _Bounds(-1500, 100, 63, 63)
        self.assertEqual(_snap_ball(interior, work, 30), (interior, None))
        self.assertEqual(_snap_ball(_Bounds(-1785, 100, 63, 63), work, 30),
                         (_Bounds(-1800, 100, 63, 63), "left"))
        self.assertEqual(_snap_ball(_Bounds(-270, 100, 63, 63), work, 30),
                         (_Bounds(-263, 100, 63, 63), "right"))
        self.assertEqual(_snap_ball(_Bounds(-1200, -400, 63, 63), work, 30),
                         (_Bounds(-1200, -200, 63, 63), "top"))
        self.assertEqual(_snap_ball(_Bounds(-1200, 680, 63, 63), work, 30),
                         (_Bounds(-1200, 667, 63, 63), "bottom"))

    def test_vertical_edges_expand_into_the_working_area(self):
        work = _Bounds(-1800, -200, 1600, 930)
        old = _Bounds(-1250, 600, 530, 400)
        top = _Bounds(-1000, -200, 63, 63)
        panel, _ = _flyout_layout(old, top, work, "top", 5, 60)
        self.assertEqual(panel.y - top.bottom, 5)
        bottom = _Bounds(-1000, 667, 63, 63)
        panel, _ = _flyout_layout(old, bottom, work, "bottom", 5, 60)
        self.assertEqual(bottom.y - panel.bottom, 5)

    def test_invalid_saved_geometry_is_ignored(self):
        self.assertEqual(_stored_bounds([-1800, -200, 500, 600]), _Bounds(-1800, -200, 500, 600))
        for invalid in (None, [-4, 5, 6], [False, 5, 6, 7], [0, 0, 0, 3], [0, 0, 400, -1],
                        [2**31, 0, 420, 550]):
            with self.subTest(invalid=invalid):
                self.assertIsNone(_stored_bounds(invalid))


class DesktopFadeTest(unittest.TestCase):
    def setUp(self):
        self.panel = DesktopPanelWindow.__new__(DesktopPanelWindow)
        self.panel._visible = True
        self.panel._expanded = False
        self.panel._closing_on_leave = True
        self.panel._ball_drag = None
        self.panel._hover_blocked = False
        self.panel._hover_job = None
        self.panel._window = Mock()
        self.panel._native = Mock()
        self.panel._native.dragging.return_value = False
        self.panel._expand = Mock()

    def test_ball_reentry_queues_hover_without_reversing_fade(self):
        self.panel._pointer_region = lambda: "ball"
        self.panel._ball_enter(None)
        self.assertFalse(self.panel._reverse_leave())
        self.panel._window.after.assert_called_once_with(_HOVER_MS, self.panel._ball_hover)
        self.panel._expand.assert_not_called()

    def test_dragging_over_panel_does_not_reverse_fade(self):
        self.panel._pointer_region = lambda: "panel"
        self.panel._native.dragging.return_value = True
        self.assertFalse(self.panel._reverse_leave())
        self.panel._expand.assert_not_called()

        self.panel._native.dragging.return_value = False
        self.assertTrue(self.panel._reverse_leave())
        self.panel._expand.assert_called_once_with(by_hover=True)
