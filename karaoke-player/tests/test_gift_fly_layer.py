"""真实窗口和 IPC 分发的离屏回归。使用模拟时钟、假播放器、合成图片，全程不打开音频设备。"""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6 import QtCore, QtGui, QtWidgets

import gift_fly_layer
import player


def event(number, count=1, tier=0, **extra):
    return dict(id=number, count=count, name="测试观众", gift="测试花", tier=tier, update=False) | extra


def packet(*items):
    return "gift_fly " + json.dumps(items, ensure_ascii=False)


class FlyPlayerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["test", "-platform", "offscreen"])
        for name in ("msyh.ttc", "msyhbd.ttc", "segoeuiz.ttf"):
            path = Path(os.getenv("WINDIR", "")) / "Fonts" / name
            if path.is_file():
                idx = QtGui.QFontDatabase.addApplicationFont(str(path))
                cls.addClassCleanup(QtGui.QFontDatabase.removeApplicationFont, idx)

    def setUp(self):
        self.now = 100.
        self.enterContext(patch("gift_fly_layer.monotonic", lambda: self.now))
        self.engine = Mock(playing=False, volume_pct=50)
        self.engine.current_ms.return_value = 0
        with patch.object(player, "AudioEngine", return_value=self.engine):
            self.win = player.KaraokeWindow(player._IdleSong(), publish_smtc=False, service_mode=True)
        self.addCleanup(self.win.deleteLater)
        self.win.smtc_timer.stop()
        self.visible = True
        self.enterContext(patch.object(self.win, "isVisible", side_effect=lambda: self.visible))
        self.layer = self.win._fly

    def send(self, *commands):
        stream = Mock(argv=["player.py", "--hidden", "--paused", "--no-smtc"],
                      stdin=io.StringIO("\n".join(commands)))
        with (patch("sys.argv", stream.argv),
              patch.multiple(player, sys=stream, os=Mock(), time=Mock(), app_icon=Mock(),
                             Song=Mock(side_effect=AssertionError("不得读曲库")),
                             QtWidgets=Mock(), threading=Mock(), KaraokeWindow=Mock(return_value=self.win))):
            player.main()
            player.threading.Thread.call_args.kwargs["target"]()

    def frame(self, delta=0):
        self.now += delta
        image = QtGui.QImage(self.win.size(), QtGui.QImage.Format_RGBA8888)
        image.fill(QtCore.Qt.transparent)
        self.win.render(image)
        return image

    def state(self):
        with redirect_stdout(io.StringIO()) as out:
            self.win._smtc_tick()
        return json.loads(out.getvalue().removeprefix("STATE "))

    def test_hidden_and_offline_demo_isolation(self):
        self.visible = False
        self.send(packet(event(1)))
        self.assertFalse(self.layer.waiting)
        self.visible = True
        self.send("gift_fly demo combo")
        self.frame(.2)
        demo = self.layer.active[0]
        self.assertEqual(demo.count, 21)
        self.frame(.75)
        self.assertEqual(demo.count, 35)
        self.frame(.7)
        self.assertEqual(demo.count, 66)
        self.frame(.65)
        self.assertEqual((demo.count, demo.tier), (128, 1))
        self.send(packet(event(2)))
        self.frame()
        self.assertEqual(len(self.layer.active), 2)
        self.send("gift_fly demo stop")
        self.assertEqual([c.number for c in self.layer.active.values()], [2])
        self.assertNotIn("测试观众", json.dumps(self.state(), ensure_ascii=False))
        self.send("gift_fly clear")
        self.assertFalse(self.layer.active)
        self.assertFalse(self.layer.waiting)
        self.assertFalse(self.win.timer.isActive())

    def test_dual_demo_restores_minimized_window_and_respects_real_gifts(self):
        with patch.object(self.win, "isMinimized", return_value=True), patch.object(self.win, "show_lyrics") as show:
            self.send("gift_fly demo pair", "gift_fly demo stop", packet(event(1)))
            show.assert_called_once_with()
        self.assertFalse(self.layer.active or self.layer.waiting)
        self.send("gift_fly demo pair")
        self.frame(.2)
        first, second = self.layer.active.values()
        self.assertIsNotNone(first.art)
        self.assertIsNone(second.art)
        self.frame(2.1)
        self.assertEqual((first.count, second.tier), (128, 2))
        self.assertIsNotNone(second.art)
        self.send(packet(event(2)), "gift_fly demo stop")
        self.frame()
        self.assertEqual([c.number for c in self.layer.active.values()], [2])

    def test_delayed_paint_does_not_restart_the_simulated_combo(self):
        self.send("gift_fly demo combo")
        self.frame(.2)
        self.frame(5.8)
        self.assertFalse(self.layer.active)
        self.assertFalse(self.layer.waiting)

    def test_count_update_uses_one_lane_reuses_art_and_expires(self):
        self.send(packet(event(1, 21)))
        self.frame()
        row = self.layer.active[0]
        art = row.art
        self.frame(3)
        self.send(packet(event(1, 35, update=True), event(1, 34, update=True)))
        self.frame(1.4)
        self.assertIs(self.layer.active[0], row)
        self.assertIs(row.art, art)
        self.assertEqual(row.count, 35)
        self.send(packet(event(1, 100, tier=1, update=True)))
        self.frame()
        self.assertEqual(row.tier, 1)
        self.assertIsNot(row.art, art)
        self.assertEqual(self.layer.active[0].start, 100)
        self.frame(3)
        self.assertFalse(self.layer.active)
        self.send(packet(event(1, 101, update=True)))
        self.frame()
        self.assertFalse(self.layer.active)

    def test_bounded_priority_and_no_stale_replay(self):
        self.send(packet(event(1), event(2)))
        self.frame()
        self.send("gift_fly demo grand")
        for i in range(3, 103):
            self.layer.command(json.dumps([event(i)]))
        self.send(packet(event(110, tier=1), event(111, tier=2), event(112, tier=1)))
        self.assertEqual(len(self.layer.waiting), 6)
        self.assertTrue(all(c.number > 0 for c in self.layer.waiting))
        self.assertEqual([c.number for c in self.layer.active.values()], [1, 2])
        self.frame(4.1)
        self.assertEqual([c.number for c in self.layer.active.values()], [111, 110])
        self.frame(13)
        self.assertFalse(self.layer.active)
        self.assertFalse(self.layer.waiting)

    def test_dragged_combo_uses_paused_clock_but_waiting_age_keeps_advancing(self):
        self.send(packet(event(1), event(2), event(3)))
        self.frame()
        self.now += 1
        self.layer.hold(True)
        self.now += 13
        self.send(packet(event(1, count=2, update=True), event(3, count=2, update=True)))
        row = self.layer.active[0]
        self.assertEqual((row.count, row.pulse), (2, 101))
        self.assertFalse(self.layer.waiting)
        self.now += 1
        self.layer.hold(False)
        self.assertEqual(row.pulse, self.now)
        self.assertEqual(row.remaining(self.now, self.win.fly_duration), 3)
        self.frame(3.1)
        self.assertFalse(self.layer.active)

    def test_expired_combo_cannot_revive_between_paints_or_interfere_with_waiting_combo(self):
        self.send("fly_duration 2.5", packet(event(1), event(2), event(3)))
        self.frame()
        self.now += 2.6
        self.send(packet(event(1, count=2, tier=2, update=True), event(3, count=4, update=True)))
        self.frame()
        self.assertEqual([(c.number, c.count) for c in self.layer.active.values()], [(3, 4)])

    def test_safe_area_with_vote_and_setlist_and_while_playing(self):
        w = self.win
        w.set_setlist(["歌单示例"])
        w.set_song_vote(dict(visible=True, top=[dict(title="测试曲", count=5)] * 3))
        self.send(packet(event(1), event(2)))
        self.frame()
        box = self.layer.bounds(w)
        self.assertGreater(box.left(), w._song_vote_bbox().right())
        self.assertGreaterEqual(box.top(), w._setlist_bbox().bottom())
        self.assertLess(box.bottom(), w._layout()[0])
        idle = self.frame(.65).copy(box.toRect())
        self.send("gift_fly clear")
        self.assertNotEqual(idle, self.frame().copy(box.toRect()))
        self.engine.playing = True
        self.send("gift_fly demo grand")
        self.frame(.75)
        self.assertTrue(self.layer.active)
        self.assertTrue(w._ever_played)
        for size in (1.5, .4, .72):
            w._apply_style({"fly_scale": size})
            for y in (392, 0, w._setlist_max_y()):
                w.setlist_y = y
                self.frame()
                box = self.layer.bounds(w)
                self.assertIsNotNone(box)
                self.assertTrue(QtCore.QRectF(w.rect()).contains(box))
                self.assertFalse(box.intersects(w._setlist_bbox()))
                self.assertFalse(box.intersects(w._song_vote_bbox()))
                self.assertLess(box.bottom(), w._layout()[0])

    def test_scale_slider_reuses_existing_resolution_and_respects_screen_dpi(self):
        self.send(packet(event(1)), "fly_scale 0.4")
        with patch.object(self.win, "devicePixelRatioF", return_value=1.):
            self.frame()
            card = self.layer.active[0]
            initial = card.art
            self.win._apply_style(dict(fly_scale=.95))
            self.frame()
            self.assertIs(card.art, initial)
            self.win._apply_style(dict(fly_scale=1.03))
            self.frame()
            enlarged = card.art
            self.assertEqual(enlarged.dpr, 1.25)
            for size in (1.1, 1.2, .72):
                self.win._apply_style(dict(fly_scale=size))
                self.frame()
                self.assertIs(card.art, enlarged)
        with patch.object(self.win, "devicePixelRatioF", return_value=2.):
            self.frame()
            self.assertEqual(card.art.dpr, 2.)
            self.win.set_song_vote(dict(visible=True, top=[dict(title="测试", count=2)] * 3))
            self.win._apply_style(dict(fly_scale=1.5))
            self.frame()
            scale = self.layer.bounds(self.win).width() / gift_fly_layer.BASE_W
            self.assertLess(scale, 1.5)
            self.assertGreaterEqual(card.art.dpr, 2 * scale)
            self.assertLess(card.art.dpr, 2 * scale + .25)

    def test_fallback_when_menu_covers_whole_band_does_not_overwrite_position(self):
        w = self.win
        self.send("gift_fly demo pair", "fly_pos 390 440")
        band = w._setlist_band(w.width())
        menu = QtCore.QRectF(0, band.bottom(), w.width(), w.height())
        with patch.object(w, "_gift_bbox", return_value=menu):
            self.frame(.55)
            box = self.layer.bounds(w)
            self.assertLessEqual(box.bottom(), band.top())
            self.assertFalse(box.intersects(menu))
        self.assertEqual(self.state()["fly_pos"], [390, 440])
        self.assertGreaterEqual(self.layer.bounds(w).top(), band.bottom())

    def test_drag_freezes_lifetime_and_reports_only_position(self):
        self.send("fly_pos 190 490", "fly_duration 3.5", "fly_intensity 0.6", "fly_scale 0.56",
                  "fly_name_color #ddccbb", "fly_gift_color #ffff00", "fly_color #440000", "fly_outline 4",
                  "gift_fly demo normal")
        self.frame(.5)
        rect = self.layer.bounds(self.win)
        pointer = Mock()
        pointer.button.return_value = QtCore.Qt.LeftButton
        pointer.position.return_value = rect.topLeft() + QtCore.QPointF(40, 25)
        self.win.mousePressEvent(pointer)
        self.frame(7)
        self.assertTrue(self.layer.active)
        pointer.position.return_value = QtCore.QPointF(180, 515)
        self.win.mouseMoveEvent(pointer)
        self.win.mouseReleaseEvent(pointer)
        self.assertEqual(self.state()["fly_pos"], [140, 490])
        self.assertEqual(self.win.fly_gift_color.name(), "#ffff00")
        self.assertEqual(self.win.fly_intensity, .6)
        self.assertEqual(self.win.fly_duration, 3.5)
        self.assertEqual(self.win.fly_outline, 4)
        self.frame(3.2)
        self.assertFalse(self.layer.active)
        self.send("style_reset 23")
        self.assertIsNone(self.state()["fly_pos"])
        self.assertEqual(self.win.fly_scale, .72)

    def test_first_frame_has_gift_image_and_no_mid_animation_swap(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=tmp))
        key = "f" * 32
        folder = Path(tmp) / "LiveRemote" / "StageArt" / "v1"
        folder.mkdir(parents=True)
        self.addCleanup(gift_fly_layer._icon.cache_clear)
        self.send(packet(event(1, icon="0"*32)))
        self.frame()
        row = self.layer.active[0]
        self.assertIsNone(row.picture)
        self.assertIsNone(row.art._symbol)
        icon = QtGui.QImage(48, 48, QtGui.QImage.Format_RGBA8888)
        icon.fill(QtGui.QColor("#ffccee"))
        self.assertTrue(icon.save(str(folder / f"{key}.png")))
        self.assertTrue(icon.save(str(folder / ("0"*32 + ".png"))))
        self.send(packet(event(2, icon=key)))
        self.frame()
        second = self.layer.active[1]
        self.assertEqual(second.picture.width(), 48)
        self.assertIsNotNone(second.art._symbol)
        first_picture = second.picture
        self.send(packet(event(2, count=99, tier=2, update=True)))
        self.frame(.6)
        self.assertEqual(row.start, 100)
        self.assertIsNone(row.picture)
        self.assertIs(second.picture, first_picture)
        self.assertEqual(second.count, 99)
        self.assertIsNone(gift_fly_layer._icon("../private"))

    def test_memory_only_thumbnail_and_invalid_embedded_icon(self):
        icon = QtGui.QImage(64, 64, QtGui.QImage.Format_RGBA8888)
        icon.fill(QtGui.QColor("#cc44ff"))
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        self.assertTrue(icon.save(buf, "PNG"))
        data = "png:" + bytes(buf.data().toBase64()).decode()
        self.send(packet(event(10, icon=data), event(11, icon="png:%%")))
        self.frame()
        self.assertEqual(self.layer.active[0].picture.pixelColor(33, 33).name(), "#cc44ff")
        self.assertIsNone(self.layer.active[1].art._symbol)

    def test_invalid_data_never_creates_cards_and_showing_again_starts_empty(self):
        self.send("gift_fly {", "gift_fly {}", packet("?", event(-4), event(1, tier=True), event(2, count=0)))
        self.frame()
        self.assertFalse(self.layer.active)
        self.send("gift_fly demo shine")
        self.frame()
        self.win.hide_lyrics()
        self.assertFalse(self.layer.active)
        self.send(packet(event(3)))
        self.assertFalse(self.layer.waiting)
