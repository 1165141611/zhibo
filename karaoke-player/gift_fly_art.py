"""送礼飘屏的单条美术层。动画由播放器时钟驱动，不创建定时器或独立窗口。"""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPen)


BASE_W, BASE_H = 440, 92
_GOLD = "#FFCB60"
_LIGHT = "#FFF6DB"


def _blank(width, height, dpr):
    image = QImage(math.ceil(width * dpr), math.ceil(height * dpr), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    return image


def _font(size, *, italic=False):
    font = QFont("Segoe UI" if italic else "Microsoft YaHei")
    font.setPixelSize(size)
    font.setBold(True)
    font.setItalic(italic)
    return font


def _gradient(y, h, colors):
    brush = QLinearGradient(0, y, 0, y + h)
    for offset, color in colors:
        brush.setColorAt(offset, QColor(color))
    return brush


def _tint(layer, color):
    result = layer.copy()
    with QPainter(result) as p:
        p.setCompositionMode(QPainter.CompositionMode_SourceIn)
        p.fillRect(result.rect(), color)
    return result


def _outlined(layer, width, color):
    """彩色表情与半透明礼物共用实色剪影，颜色不会在动画中直接与绿幕混合。"""
    solid = _tint(layer, color)
    result = QImage(layer.size(), layer.format())
    result.setDevicePixelRatio(layer.devicePixelRatio())
    result.fill(Qt.transparent)
    with QPainter(result) as p:
        p.drawImage(0, 0, solid)
        rings = 12 if width > 3 else 8
        for i in range(rings):
            angle = math.tau * i / rings
            p.drawImage(QPointF(width * math.cos(angle), width * math.sin(angle)), solid)
        p.drawImage(0, 0, layer)
    return result


def _heart(p):
    """模拟送礼专用的音符糖心。"""
    heart = QPainterPath(QPointF(34, 58))
    heart.cubicTo(29, 58, 7, 39, 7, 26)
    heart.cubicTo(7, 10, 23, 4, 34, 17)
    heart.cubicTo(45, 4, 61, 10, 61, 26)
    heart.cubicTo(61, 39, 39, 58, 34, 58)
    p.setPen(QPen(QColor("#FFEB98"), 2))
    p.setBrush(_gradient(9, 48, [(0, "#FFFBC6"), (.38, "#FFCF4C"), (.78, "#FA7E26"), (1, "#BA3933")]))
    p.drawPath(heart)
    # 切面高光在图标内部叠色，外缘保持不透明。
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#FFFBE6"))
    highlight = QPainterPath(QPointF(12, 25))
    highlight.cubicTo(12, 14, 22, 10, 27, 16)
    highlight.cubicTo(24, 18, 17, 18, 16, 25)
    p.drawPath(highlight)
    p.drawEllipse(QPointF(15, 29), 1.7, 1.7)
    edge = QPainterPath(QPointF(33, 54))
    edge.cubicTo(38, 53, 54, 40, 55, 31)
    edge.cubicTo(50, 40, 38, 48, 33, 54)
    p.setBrush(QColor("#FFDE80"))
    p.drawPath(edge)
    p.translate(34, 33)
    p.scale(1.3, 1.3)
    p.setBrush(QColor("#AD4524"))
    _note(p)
    p.translate(0, -1.5)
    p.setBrush(QColor("#FFFBDB"))
    _note(p)


def _note(p):
    p.save()
    p.rotate(8)
    p.drawEllipse(QRectF(-6, 2, 8, 6))
    path = QPainterPath(QPointF(-1, 5))
    path.lineTo(-1, -8)
    path.lineTo(7, -6)
    path.lineTo(7, -2)
    path.lineTo(2, -4)
    path.lineTo(2, 5)
    p.drawPath(path)
    p.restore()


def _sprite(dpr, outline, note=False):
    """四芒星和音符用同一套缩放、抛物线运动，避免逐帧构造路径和画笔。"""
    layer = _blank(24, 24, dpr)
    with QPainter(layer) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(12, 12)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(_GOLD))
        if note:
            _note(p)
        else:
            star = QPainterPath(QPointF(0, -10))
            star.quadTo(1, -1, 8, 0)
            star.quadTo(1, 1, 0, 10)
            star.quadTo(-1, 1, -8, 0)
            star.quadTo(-1, -1, 0, -10)
            p.drawPath(star)
            p.setBrush(QColor("#FFFBDD"))
            p.drawEllipse(QPointF(), 2.8, 2.8)
    return _outlined(layer, 2, outline)


class GiftArt:
    """构造时光栅化分层，数量更新只换右侧贴图。绘图区为 BASE_W × BASE_H。"""

    def __init__(self, name: str, gift: str, count: int, tier: int, icon: QImage | None,
                 style: dict, dpr: float, *, demo=False):
        self.dpr = dpr
        self.tier = tier
        self.intensity = style["fly_intensity"]
        self._ink = QColor(style["fly_color"])
        self._outline = style["fly_outline"]
        self._gold = QColor(style["fly_gift_color"])
        if self.intensity:
            self._star = _sprite(dpr, self._ink)
            if tier:
                self._note = _sprite(dpr, self._ink, True)

        self._symbol = None
        if demo or (icon is not None and not icon.isNull()):
            symbol = _blank(68, 68, dpr)
            with QPainter(symbol) as p:
                p.setRenderHint(QPainter.Antialiasing)
                if demo:
                    _heart(p)
                else:
                    p.setRenderHint(QPainter.SmoothPixmapTransform)
                    ratio = 54 / max(icon.width(), icon.height())
                    w, h = icon.width() * ratio, icon.height() * ratio
                    p.drawImage(QRectF(34 - w / 2, 34 - h / 2, w, h), icon)
            self._symbol = _outlined(symbol, self._outline, self._ink)

        # 先给图标、连接词、数字留位，按实测宽度在昵称与礼物名之间调剂。
        name, gift = name.strip() or "观众", gift.strip() or "礼物"
        limit = 211 if self._symbol is not None else 280
        for size in (26, 24, 22):
            face = _font(size)
            fm = QFontMetricsF(face)
            nw, gw = fm.horizontalAdvance(name), fm.horizontalAdvance(gift)
            if nw + gw <= limit:
                break
        if nw + gw > limit:
            bound = max(limit - gw, min(nw, limit * .54))
            name = fm.elidedText(name, Qt.ElideRight, bound)
            gift = fm.elidedText(gift, Qt.ElideRight, limit - bound)
            nw, gw = fm.horizontalAdvance(name), fm.horizontalAdvance(gift)
        self.left = (87 if self._symbol is not None else 18) + (limit - nw - gw) / 2
        self.x = self.left - 41
        self.right = self.left + nw + gw + 54
        words = _blank(BASE_W, 54, dpr)
        with QPainter(words) as p:
            p.setRenderHint(QPainter.TextAntialiasing)
            for x, text, font, color in ((self.left, name, face, QColor(style["fly_name_color"])),
                                         (self.left + nw + 9, "送出", _font(18), QColor(_LIGHT)),
                                         (self.left + nw + 54, gift, face, self._gold)):
                metrics = QFontMetricsF(font)
                p.setFont(font)
                p.setPen(color)
                p.drawText(QPointF(x, 26 + (metrics.ascent() - metrics.descent()) / 2), text)
        if tier and self.intensity:
            self._gloss = _tint(words, QColor("#FFFFFF"))
        self._base = self._filigree()
        with QPainter(self._base) as p:
            p.drawImage(0, 15, _outlined(words, self._outline, self._ink))
        self._count = None
        self.set_count(count)

    def _filigree(self):
        """礼物下方的双曲线和声波。第二档以上加一条环绕图标的星轨。"""
        layer = _blank(BASE_W, BASE_H, self.dpr)
        with QPainter(layer) as p:
            p.setRenderHint(QPainter.Antialiasing)
            pen = QPen(QColor(_GOLD), 2, Qt.SolidLine, Qt.RoundCap)
            p.setPen(pen)
            end = self.right + 47
            x = self.left + 28
            self._wave = QPainterPath(QPointF(x, 67))
            self._wave.cubicTo(x + 62, 61, end - 84, 78, end, 64)
            p.drawPath(self._wave)
            pen.setWidthF(3.5)
            p.setPen(pen)
            for i, height in enumerate((3, 9, 5, 12, 4)):
                cx = self.left + i * 5.5
                p.drawLine(QPointF(cx, 67 - height / 2), QPointF(cx, 67 + height / 2))
            if self.tier and self._symbol is not None:
                pen.setColor(QColor(_LIGHT))
                pen.setWidthF(1.8)
                p.setPen(pen)
                p.drawArc(QRectF(self.x - 36, 10, 72, 72), 28 * 16, 247 * 16)
            if self.tier == 2:
                wave = QPainterPath(QPointF(x + 9, 72))
                wave.cubicTo(x + 64, 77, end - 88, 53, end - 10, 69)
                p.drawPath(wave)
                pen.setColor(QColor(_GOLD))
                p.setPen(pen)
                if self._symbol is not None:
                    p.drawArc(QRectF(self.x - 40, 6, 80, 80), 100 * 16, 102 * 16)
        return _outlined(layer, min(self._outline, 1.6), self._ink)

    def set_count(self, count):
        if count == self._count:
            return
        label = _blank(90, 60, self.dpr)
        font = _font(32, italic=True)
        text = f"×{count}"
        with QPainter(label) as p:
            p.setRenderHint(QPainter.TextAntialiasing)
            p.setFont(font)
            p.translate(6, 40)
            p.scale(min(1, 70 / QFontMetricsF(font).horizontalAdvance(text)), 1)
            p.setPen(QPen(_gradient(-23, 24, [(0, _LIGHT), (.58, self._gold), (1, self._gold.darker(116))]), 1))
            p.drawText(QPointF(), text)
        self._number = _outlined(label, self._outline, self._ink)
        self._count = count

    def draw(self, p: QPainter, age: float, remaining: float, pulse: float):
        """外层负责整条位移及退场裁切。内部按秒计算，跳帧不会改变动画节奏。"""
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        strength = self.intensity * min(1, max(0, remaining / .6))
        jump = strength * max(0, 1 - pulse / .42) ** 2 * math.sin(13 * pulse)
        p.drawImage(0, 0, self._base)
        # 数字以左边缘为轴轻弹，连击不重新播放整条入场。
        p.drawImage(QRectF(self.right + 2, 11 - 10 * jump, 90, 60 + 9 * jump), self._number)
        if self._symbol is not None:
            size = 68 + jump * 10 - strength * 25 * math.exp(-7 * age) * math.cos(12 * age)
            p.drawImage(QRectF(self.x - size / 2, 46 - size / 2, size, size), self._symbol)
        if strength:
            self._ornaments(p, age, strength)
        p.restore()

    def _ornaments(self, p, age, strength):
        # 三档均有弧线尾星与图标旁的高光，靠变大缩小闪烁，避免淡出残绿。
        first_star = self.x - 23 if self._symbol is not None else self.left + 4
        for x, y, phase in ((first_star, 25, 0), (self.right + 49, 64, 2.4)):
            r = (7 + 2.5 * math.sin(age * 4.5 + phase)) * strength
            p.drawImage(QRectF(x - r, y - r, 2 * r, 2 * r), self._star)
        # 流光顺着弧线移动，与文字扫光同拍。
        phase = (age - .42) % 2.65
        if phase < .93:
            point = self._wave.pointAtPercent(phase / .93)
            r = 9 * strength * math.sin(math.pi * phase / .93)
            if r > 1.5:
                p.drawImage(QRectF(point.x() - r, point.y() - r, r * 2, r * 2), self._star)
        if not self.tier:
            return
        # 白色扫光仅限文字的实色部分。用已有字形遮罩裁切，不对绿幕整体做透明叠加。
        if phase < .93:
            x = self.left - 36 + (self.right - self.left + 60) * phase / .93
            width = 25 * strength
            cut = QPainterPath(QPointF(x, 21))
            cut.lineTo(x + width, 21)
            cut.lineTo(x + width - 22, 62)
            cut.lineTo(x - 22, 62)
            p.save()
            p.setClipPath(cut, Qt.IntersectClip)
            p.drawImage(0, 15, self._gloss)
            p.restore()
        # 错峰的星点和音符从文字上沿升起。礼物价值越高，分布越宽、数量越多。
        for i in range(self.tier * 3):
            f = (age * .57 - i * .37) % 1
            r = 8.5 * math.sin(math.pi * f) * strength
            if r < 2:
                continue
            x = self.left + (self.right - self.left) * ((.2 + i * .618) % 1) + math.sin(5 * f) * 5
            y = 25 - 18 * f
            p.drawImage(QRectF(x - r, y - r, r * 2, r * 2), self._note if i % 3 == 0 else self._star)
        if self._symbol is not None and self.tier == 2 and .22 < age < 1.15:
            # 大礼物在滑入末段绽放，只在首次入场扩散一次。
            t = (age - .22) / .93
            r = 7 * strength * math.sin(math.pi * t)
            radius = 36 - 17 * (1 - t) ** 3
            for i in range(5):
                a = 1.1 + i * .94 + t * .3
                x, y = self.x + radius * math.cos(a), 46 + radius * math.sin(a)
                p.drawImage(QRectF(x - r, y - r, r * 2, r * 2), self._note if i % 3 else self._star)
