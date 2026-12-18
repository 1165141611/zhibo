"""送礼飘屏的离屏回归。只画合成数据，不打开音频或读取真实互动。"""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QApplication

import gift_fly_art
from gift_fly_art import BASE_H, BASE_W, GiftArt
from green_screen_style import DEFAULT_GREEN_SCREEN_STYLE


class GiftArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        if "Microsoft YaHei" not in QFontDatabase.families():
            for name in ("msyh.ttc", "msyhbd.ttc", "segoeuiz.ttf", "seguiemj.ttf"):
                path = Path(os.environ.get("WINDIR", "")) / "Fonts" / name
                if path.is_file():
                    index = QFontDatabase.addApplicationFont(str(path))
                    cls.addClassCleanup(QFontDatabase.removeApplicationFont, index)

    @staticmethod
    def make(*, dpr=1, tier=2, icon=None, name="夏夜🦔", gift="小心心", demo=False, **style):
        return GiftArt(name, gift, 66, tier, icon, DEFAULT_GREEN_SCREEN_STYLE | style, dpr, demo=demo)

    @staticmethod
    def render(art, age=1.9, remaining=2, pulse=1.9):
        frame = QImage(BASE_W, BASE_H, QImage.Format_RGBA8888)
        frame.fill(Qt.transparent)
        with QPainter(frame) as p:
            art.draw(p, age, remaining, pulse)
        return np.frombuffer(frame.constBits(), np.uint8).reshape(BASE_H, BASE_W, 4).copy()

    def test_gift_with_icon_and_user_colors(self):
        icon = QImage(60, 100, QImage.Format_RGBA8888)
        icon.fill(QColor("#7924EF"))
        art = self.make(icon=icon, fly_name_color="#AACCEE", fly_gift_color="#FFAD00", fly_color="#190C29")
        frame = self.render(art)
        for color in ("#7924EF", "#AACCEE", "#FFAD00", "#190C29"):
            self.assertTrue((frame == QColor(color).getRgb()).all(axis=2).any(), color)
        x = round(art.x)
        self.assertEqual(tuple(frame[46, x]), QColor("#7924EF").getRgb())
        self.assertFalse((frame[:, x + 22] == QColor("#7924EF").getRgb()).all(axis=1).any())
        # 金色爱心只用于模拟预览。无图的真实礼物不借用其他图标。
        self.assertIsNone(self.make(icon=QImage())._symbol)
        fallback = self.render(self.make(demo=True))
        self.assertGreater((fallback[25:60, x - 20:x + 20, 3] == 255).sum(), 800)
        self.assertLess(np.count_nonzero(fallback[:, :, 3]), BASE_W * BASE_H * .6)

    def test_tiers_motion_and_zero_intensity(self):
        frames = []
        for tier in range(3):
            art = self.make(tier=tier)
            still = self.render(art)
            frames.append(still)
            self.assertFalse(np.array_equal(still, self.render(art, age=.76)))
            self.assertFalse(np.array_equal(still, self.render(art, pulse=.1)))
            self.assertFalse(np.array_equal(still, self.render(art, remaining=.15)))
            calm = self.make(tier=tier, fly_intensity=0.)
            self.assertTrue(np.array_equal(self.render(calm), self.render(calm, age=.76, pulse=.1)))
        self.assertFalse(np.array_equal(frames[0], frames[1]))
        self.assertFalse(np.array_equal(frames[1], frames[2]))

    def test_animation_and_combo_reuse_static_images(self):
        art = self.make()
        before = self.render(art)
        old = art._number
        art.set_count(66)
        self.assertIs(old, art._number)
        with patch("gift_fly_art._blank", wraps=gift_fly_art._blank) as blank:
            art.set_count(1000)
            self.assertIsNot(old, art._number)
            self.assertTrue(all(call.args[0] <= 90 for call in blank.call_args_list))
        with patch("gift_fly_art._blank", side_effect=AssertionError("动画不应分配贴图")), \
                patch("gift_fly_art._font", side_effect=AssertionError("动画不应重新排字")):
            for age in (.1, .77, 1.23, 2.1, 3.98):
                self.render(art, age=age, remaining=4 - age)
            after = self.render(art)
        end = int(art.right)
        self.assertTrue(np.array_equal(before[:, :end], after[:, :end]))
        self.assertFalse(np.array_equal(before[:, end:], after[:, end:]))

    def test_bounds_across_dpi_and_extreme_inputs(self):
        for scale in (1., 1.25, 2.):
            for name, gift in (("🎵🎵🎵🎵", "🎁🎁🎁"), ("爱听歌" * 12, "银河岛屿" * 8)):
                art = self.make(dpr=scale, name=name, gift=gift, fly_outline=6., fly_intensity=1.5)
                art.set_count(2147483647)
                frame = QImage(round((BASE_W + 32) * scale), round((BASE_H + 32) * scale),
                               QImage.Format_RGBA8888)
                frame.setDevicePixelRatio(scale)
                frame.fill(Qt.transparent)
                with QPainter(frame) as p:
                    p.translate(16, 16)
                    for i in range(36):
                        age = i / 20
                        art.draw(p, age, 4 - age, age)
                mask = np.frombuffer(frame.constBits(), np.uint8).reshape(frame.height(), frame.width(), 4)
                y, x = np.nonzero(mask[:, :, 3])
                self.assertGreaterEqual(min(x.min(), y.min()), 16 * scale)
                self.assertLess(x.max(), (16 + BASE_W) * scale)
                self.assertLess(y.max(), (16 + BASE_H) * scale)

    def test_glint_respects_parent_exit_clip_and_restores_painter(self):
        art = self.make()
        frame = QImage(BASE_W, BASE_H, QImage.Format_RGBA8888)
        frame.fill(Qt.transparent)
        with QPainter(frame) as p:
            clip = QRectF(225, 12, 150, 60)
            p.setClipRect(clip)
            hints = p.renderHints()
            art.draw(p, .7, 3.3, .7)
            self.assertEqual(p.clipBoundingRect(), clip)
            self.assertEqual(p.renderHints(), hints)
        pixels = np.frombuffer(frame.constBits(), np.uint8).reshape(BASE_H, BASE_W, 4)
        self.assertTrue(pixels[:, 225:, 3].any())
        self.assertFalse(pixels[:, :225, 3].any())
