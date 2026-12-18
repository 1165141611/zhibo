"""用相同的模拟时钟逐像素比较分区刷新和全窗刷新，不连接音频设备。"""
import unittest
from unittest.mock import patch

from bench_green_screen import application, screen


class FrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def test_static_waiting_skips_paints_and_settings_wake_it(self):
        with screen("idle", 1.) as win:
            self.assertTrue(win.frame())
            for _ in range(16):
                self.assertFalse(win.frame())
            for change in (lambda: win.set_song_vote(dict(visible=False)),
                           lambda: win.set_gifts([dict(text="新的菜单")]),
                           lambda: win._apply_style(dict(lyric_pt=28)),
                           lambda: setattr(win, "show_pitch", False),
                           lambda: setattr(win, "status_text", "变调"),
                           lambda: setattr(win, "status_text", "")):
                change()
                self.assertTrue(win.frame())
                self.assertFalse(win.frame())
            win.show_setlist = True
            win.frame()
            win._request_frame()
            self.assertEqual(win.pending.boundingRect(), win._setlist_bbox().toAlignedRect())

    def test_exposures_match_full_redraw_including_seek_drag_and_expiry(self):
        for dpr in (1., 1.25, 1.5, 2.):
            with self.subTest(dpr=dpr), screen("scroll", dpr) as ref, screen("scroll", dpr) as win:
                for step, pos in enumerate((0, 0, 250, 5400, 6000, 6125, 6150, 6150, 6220, 6360, 7120, 238400,
                                            238416, 238432, 238432, 238432, 238432)):
                    ref.engine.seconds = win.engine.seconds = {15: 12., 16: 19.}.get(step, step * .23)
                    for w in (ref, win):
                        w.engine.playing = 1 < step < 13
                        w.engine.pos = pos
                        if step == 5:
                            w._fly.command("demo pair")
                        if step == 8:
                            w.song_vote_pos = (210, 448)
                        if step == 9:
                            w._apply_style(dict(lyric_pt=42, fly_scale=1.15))
                        if step == 13:
                            w._fly.command("clear")
                        if step == 14:
                            w.show_setlist = False
                            w.show_pitch = False
                        if step == 15:
                            w._fly.command("demo normal")
                    ref.frame(full=True)
                    win.frame()
                    self.assertEqual(win.image, ref.image, f"{step=} {pos=}")

    def test_time_does_not_rebuild_status_prefix_and_caches_stay_bounded(self):
        with screen("singing", 1.) as win:
            win.engine.pos = 10000
            win.frame()
            prefix = win._status_cache[1]
            for i in range(12):
                win.engine.pos += 2500
                win.engine.seconds += 3.5
                win.frame()
            self.assertIs(prefix, win._status_cache[1])
            self.assertLessEqual(len(win._word_cache), 4)
            self.assertLessEqual(len(win._setlist_pix[-1]), 9)

    def test_font_shrink_clears_previous_pitch_glow_while_cursor_glides_down(self):
        with screen("singing", 1.5) as ref, screen("singing", 1.5) as win:
            for i, size in enumerate((56, 56, 24, 24, 24, 24)):
                for w in (ref, win):
                    w.engine.pos = 185000 + 16 * i
                    w._apply_style(dict(lyric_pt=size))
                ref.frame(full=True)
                win.frame()
                self.assertEqual(win.image, ref.image)

    def test_overlapping_lines_use_latest_still_active_line(self):
        with screen("singing", 1.) as win:
            lines = win.song.lines
            lines[0].dur = 5100
            win._compute_slots()
            self.assertIsNone(win._line_starts)
            with patch.object(win, "_draw_word_line") as draw:
                win._draw_lyrics(None, 0, 800, 720, 10900)
                self.assertIs(draw.call_args_list[0].args[1], lines[0])
