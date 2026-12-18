"""送礼飘屏的两条显示位置、有限等待队列与离线模拟。只复用播放器的绘制时钟。"""

from base64 import b64decode
from dataclasses import dataclass
from functools import lru_cache
import json
from math import ceil
import os
from pathlib import Path
import re
from time import monotonic

from PySide6 import QtCore, QtGui

from gift_fly_art import BASE_H, BASE_W, GiftArt
from green_screen_style import DEFAULT_GREEN_SCREEN_STYLE, FLY_COLORS, FLY_RANGES


@lru_cache(maxsize=32)
def _icon(key):
    """只读取场控已准备的缩略图。IPC 不接收路径，不在播放器联网。"""
    if key.startswith("png:") and len(key) <= 24580:
        data = b64decode(key[4:], validate=True)
    elif (root := os.getenv("LOCALAPPDATA")) and re.fullmatch("[a-f0-9]{32}", key):
        path = Path(root) / "LiveRemote" / "StageArt" / "v1" / (key + ".png")
        with path.open("rb") as f:
            data = f.read(65537)
    else:
        return None
    if len(data) <= 65536 and data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 24:
        if 0 < int.from_bytes(data[16:20]) <= 512 and 0 < int.from_bytes(data[20:24]) <= 128:
            image = QtGui.QImage.fromData(data)
            if not image.isNull():
                return image
    raise ValueError("无效的飘屏缩略图")


@dataclass(slots=True)
class _Card:
    number: int
    name: str
    gift: str
    count: int
    tier: int
    icon: str
    queued: float
    start: float | None = None  # 等待中的卡片尚未开始计时
    pulse: float = 0
    art: GiftArt | None = None
    picture: QtGui.QImage | None = None

    @property
    def priority(self):
        return self.tier if self.number > 0 else -1

    def update(self, count, tier, now):
        if count <= self.count:
            return
        self.count = count
        self.pulse = now
        if self.tier != tier:
            self.tier = tier
            self.art = None
        elif self.art:
            self.art.set_count(count)

    def remaining(self, now, duration):
        # 追加件数延长停留，整条只入场一次，长连击也给下一位留出机会。
        lifetime = duration + (1.8 if self.tier == 2 else 0)
        end = max(self.start + lifetime, min(self.start + lifetime + 5, self.pulse + 2.3))
        return end - now

    def prepare(self, win, dpr):
        if self.art is None or self.art.dpr < dpr:
            style = {k: getattr(win, k) for k in (*FLY_COLORS, *FLY_RANGES)}
            self.art = GiftArt(self.name, self.gift, self.count, self.tier, self.picture, style, dpr,
                               demo=self.number < 0)


_DEMOS = {
    "normal": ("模拟·小雨", "小心心", 21, 0),
    "combo": ("模拟·星晴", "小心心", 21, 0),
    "shine": ("模拟·初夏", "玫瑰花束", 1, 1),
    "grand": ("模拟·海风", "银河之心", 1, 2),
}


class GiftFlyLayer:
    MAX_WAITING = 6
    MAX_AGE = 12

    def __init__(self):
        self.active = {}
        self.waiting = []
        self._demo_steps = []
        self._hold = None
        self._rect = None
        self._layout_key = None

    def clear(self):
        self.active.clear()
        self.waiting.clear()
        self._demo_steps.clear()
        self._hold = self._rect = self._layout_key = None

    def invalidate(self):
        for card in self.active.values():
            card.art = None

    def _stop_demo(self):
        self._demo_steps.clear()
        for slot in list(self.active):
            if self.active[slot].number < 0:
                del self.active[slot]
        self.waiting[:] = [c for c in self.waiting if c.number > 0]

    def _queue(self, card):
        # 同档按到达次序。队满时高档可以替换排在最后的低档，不中断已经上屏的礼物。
        if len(self.waiting) == self.MAX_WAITING:
            last = min(reversed(self.waiting), key=lambda c: c.priority)
            if last.priority >= card.priority:
                return
            self.waiting.remove(last)
        self.waiting.append(card)

    def command(self, arg, duration=DEFAULT_GREEN_SCREEN_STYLE["fly_duration"]):
        if arg == "clear":
            self.clear()
            return
        now = monotonic()
        if arg.startswith("demo "):
            mode = arg[5:]
            self._stop_demo()
            if mode not in _DEMOS and mode != "pair":
                return
            # 预览不挤掉真实礼物，双条演示错开入场。
            modes = ("combo", "grand") if mode == "pair" else (mode,)
            for i, kind in enumerate(modes):
                card = _Card(-1-i, *_DEMOS[kind], "", now)
                if len(self.active) < 2 and not self.waiting:
                    self._start(card, now + i * .45)
                elif len(self.waiting) < self.MAX_WAITING:
                    self.waiting.append(card)
            if modes[0] == "combo":
                self._demo_steps = [(.85, 35), (1.55, 66), (2.25, 128)]
            return
        try:
            batch = json.loads(arg)
        except (ValueError, RecursionError):
            return
        if not isinstance(batch, list):
            return
        self._expire(now)
        # 拖动只暂停在屏卡片。队列按真实时间淘汰，连击动效与画面共用暂停时刻。
        frame_time = self._hold if self._hold is not None else now
        existing = {c.number: c for c in (*self.active.values(), *self.waiting)}
        for item in batch[:10]:
            if not isinstance(item, dict):
                continue
            number, count, tier = (item.get(k) for k in ("id", "count", "tier"))
            if (type(number) is not int or number <= 0 or type(count) is not int or count <= 0
                    or type(tier) is not int or tier not in (0, 1, 2)):
                continue
            card = existing.get(number)
            if card:
                # 帧间隔内可能已经到期，不能因下次重绘尚未执行而重新续上。
                if card.start is None or card.remaining(frame_time, duration) > 0:
                    card.update(count, tier, frame_time)
            elif item.get("update") is False:
                name, gift, icon = (item.get(k, "") for k in ("name", "gift", "icon"))
                if not (isinstance(name, str) and isinstance(gift, str) and isinstance(icon, str)):
                    continue
                card = _Card(number, name[:48], gift[:40], count, tier, icon if len(icon) <= 24580 else "", now)
                existing[number] = card
                self._queue(card)
        # 新条目只入队，入场前再准备贴图。

    def _start(self, card, now):
        # 场控已等到缩略图就绪。入场前确定图标，之后即使连击、跨档或改样式也不切换图片。
        if card.icon:
            try:
                card.picture = _icon(card.icon)
            except (OSError, ValueError):
                pass
        card.start = card.pulse = now
        self.active[0 if 0 not in self.active else 1] = card

    def _expire(self, now):
        self.waiting[:] = [c for c in self.waiting if now - c.queued <= self.MAX_AGE]

    def advance(self, duration):
        """在画帧前调用，使用单调时钟。暂停伴奏或跳过若干帧都不改变动效时长。"""
        if self._hold is not None:
            return
        now = monotonic()
        for slot, card in list(self.active.items()):
            if card.number == -1 and self._demo_steps:
                # 跳帧时只更新到最新一档，按预定时刻计时，防止过期演示重新出现。
                latest = None
                while self._demo_steps and self._demo_steps[0][0] <= now - card.start:
                    latest = self._demo_steps.pop(0)
                if latest:
                    offset, count = latest
                    card.update(count, int(count >= 100), card.start + offset)
            if card.remaining(now, duration) <= 0:
                del self.active[slot]
        if self.waiting and len(self.active) < 2:
            self._expire(now)
            while self.waiting and len(self.active) < 2:
                card = max(self.waiting, key=lambda c: c.priority)
                self.waiting.remove(card)
                self._start(card, now)

    def hold(self, dragging):
        if dragging:
            self._hold = monotonic()
        elif self._hold is not None:
            shift = monotonic() - self._hold
            for card in self.active.values():
                card.start += shift
                card.pulse += shift
            self._hold = None

    def bounds(self, win):
        """给两条预留固定空间。优先歌单下方靠右，在榜单或礼物菜单旁寻找最近的空位。"""
        if not self.active:
            return None
        band = win._setlist_band(win.width())
        floor = win._layout()[0] - 8
        vote, menu = win._song_vote_bbox(), win._gift_bbox()
        key = (win.width(), floor, band, vote, menu, win.fly_scale, win.fly_pos)
        if key == self._layout_key:
            return self._rect
        self._layout_key = key
        height = BASE_H * 2
        width = win.width()
        # 直播伴侣通常从歌单开始裁剪。先在原侧找空间，整侧被遮挡才换到另一侧。
        prefer_above = bool(win.fly_pos and win.fly_pos[1] < band.top())
        regions = [(0, band.bottom(), width, floor), (0, 0, width, min(floor, band.top()))]
        for block in (vote, menu):
            if not block:
                continue
            # 外框留两个逻辑像素，避免非整数缩放下描边与相邻组件挤到同一物理像素。
            block = block.adjusted(-2, -2, 2, 2)
            split = []
            for l, t, r, b in regions:
                if block.top() >= b or block.bottom() <= t or block.left() >= r or block.right() <= l:
                    split.append((l, t, r, b))
                    continue
                split.extend(((l, t, block.left(), b), (block.right(), t, r, b),
                              (l, t, r, block.top()), (l, block.bottom(), r, b)))
            regions = split
        candidates = []
        for l, t, r, b in regions:
            scale = min(win.fly_scale, (r-l)/BASE_W, (b-t)/height)
            if scale < .30:
                continue
            w, h = BASE_W * scale, height * scale
            above = b <= band.top()
            x, y = win.fly_pos or (width - w - 6, band.top() - h if above else band.bottom())
            left, upper = min(r-w, max(l, x)), min(b-h, max(t, y))
            rank = (above == prefer_above, round(scale, 4), -abs(left-x)-abs(upper-y))
            candidates.append((rank, QtCore.QRectF(left, upper, w, h)))
        self._rect = max(candidates, key=lambda v: v[0])[1] if candidates else None
        return self._rect

    def hit(self, win, point):
        rect = self.bounds(win)
        if rect and rect.contains(point):
            slot = int(point.y() >= rect.center().y())
            if slot in self.active:
                return point - rect.topLeft()
        return None

    def draw(self, p, win):
        rect = self.bounds(win)
        if not rect:
            return
        now = self._hold if self._hold is not None else monotonic()
        scale = rect.width() / BASE_W
        # 按避让后的实际大小备图。放大按四分之一档提升采样，缩小复用这条已有的高清贴图。
        dpr = min(3., max(1., ceil(4 * win.devicePixelRatioF() * max(1., scale)) / 4))
        for slot, card in self.active.items():
            age = max(0, now - card.start)
            remaining = max(0., card.remaining(now, win.fly_duration))
            if self._hold is not None:
                age, remaining = max(.42, age), max(.6, remaining)
            elif now < card.start:
                continue
            card.prepare(win, dpr)
            p.save()
            p.translate(rect.left(), rect.top() + slot * BASE_H * scale)
            p.scale(scale, scale)
            # 从右向左减速入场，退场沿金色尾星上扬收束，避免整层透明产生绿边。
            p.setClipRect(QtCore.QRectF(0, 0, BASE_W, BASE_H), QtCore.Qt.IntersectClip)
            enter = max(0., 1 - age / .42) ** 4
            exit_t = max(0., 1 - remaining / .6) ** 2
            p.translate(BASE_W * enter + 16 * exit_t, -16 * exit_t)
            if remaining < .36:
                fraction = 1 - remaining / .36
                x = BASE_W * fraction * fraction * (3 - 2 * fraction)
                p.setClipRect(QtCore.QRectF(x, 0, BASE_W-x, BASE_H), QtCore.Qt.IntersectClip)
            card.art.draw(p, age, remaining, max(0, now - card.pulse))
            p.restore()
