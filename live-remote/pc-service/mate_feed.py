"""单屏看板的评论、管理员评论、点歌榜、礼物和送礼点歌。互动记录从旧到新排列。"""

from dataclasses import dataclass, field
from functools import lru_cache, partial
import re
from time import monotonic
import tkinter as tk
from tkinter import font as tkfont
from urllib.parse import urlsplit

import desktop_theme as ui
from mate_art import ArtCache, asset_key, image_url
from mate_events import gift_visible

_COMMENT_NAME = "#78E1F4"
_GIFT_BG = "#25232E"
_GIFT_NAME = "#D3CFD7"
_GIFT_TEXT = "#FFC0CE"


_GLYPH = r"[\U0001f000-\U0001faff\u2600-\u27bf\u2300-\u23ff]\ufe0f?[\U0001f3fb-\U0001f3ff]?"
_EMOJI = (r"[\U0001f1e6-\U0001f1ff]{2}|[0-9#*]\ufe0f?\u20e3|"
          + _GLYPH + r"(?:\u200d" + _GLYPH + r")*")
_PLAIN = re.compile(_EMOJI + r"|\n")


def fragments(text, emotes):
    """优先按本条消息的抖音图片切分，再识别 Unicode 表情和普通文本。"""
    pattern = _PLAIN
    if emotes:
        names = sorted((name for name in emotes if name), key=len, reverse=True)
        pattern = re.compile("|".join([*(re.escape(name) for name in names), _PLAIN.pattern]))
    start = 0
    for match in pattern.finditer(text):
        if start < match.start():
            yield "text", text[start:match.start()]
        token = match.group()
        yield ("image" if token in emotes else "break" if token == "\n" else "emoji"), token
        start = match.end()
    if start < len(text):
        yield "text", text[start:]


def right_divider(height):
    """礼物占右栏上方 3/5，超宽预览缩小时分界不跟着上移。每栏至少 100 像素。"""
    return min(round(height * 3 / 5), height - 100) if height >= 200 else height


def placements(kind, heights, top, floor, offset):
    """送礼点歌从最早一份向下排。其他栏从最新一条向上排，礼物不足一屏时贴顶。"""
    total = sum(heights)
    offset = max(0, min(offset, total - (floor - top)))
    positions = []
    if kind == "request":
        cursor = top - offset
        for height in heights:
            positions.append(cursor)
            cursor += height
        return positions, offset
    cursor = min(top + total, floor) if kind == "gift" else floor
    cursor += offset
    for height in heights:
        cursor -= height
        positions.append(cursor)
    return positions, offset


@lru_cache(maxsize=1)
def _gift_icons():
    """只有名称的礼物仅在目录能唯一确定图标时补图。同名的不同档位可能使用不同图标。"""
    from mate_gifts import catalog_rows
    icons = {}
    for item in catalog_rows():
        name = item["name"].strip()
        url = image_url(item.get("icon_url"))
        if name in icons and asset_key(icons[name]) != asset_key(url):
            # 一旦发现冲突就保留空值，后面的同名记录也不能覆盖。
            icons[name] = ""
        else:
            icons[name] = url
    return {name: url for name, url in icons.items() if url}


def gift_icon_url(row):
    if row.get("gift_image") or row.get("gift_id"):
        return row.get("gift_image")
    return _gift_icons().get(row["text"].strip())


def reset_gift_icons():
    """和 DyEvents 的 ID 索引一样，纯名称索引在新房间首次需要时重读目录。"""
    _gift_icons.cache_clear()


def _fit(font, text, width):
    """用真实字体测量，长评论按可用行宽折行。"""
    # 先找当前行的上界，避免长消息每折一行都测量整个剩余段。
    lo, hi = 0, min(len(text), 32)
    while hi and font.measure(text[:hi]) <= width:
        if hi == len(text):
            return hi
        lo, hi = hi, min(len(text), hi * 2)
    while hi - lo > 1:
        mid = (hi + lo) // 2
        if font.measure(text[:mid]) <= width:
            lo = mid
        else:
            hi = mid
    return lo


def _request_lines(face, width, row):
    """先按完整歌名换行，单首过长才拆开。超过两行的清单封顶，只留显示用的前缀。"""
    songs = row["songs"]
    # 歌名只会在末尾追加。保留排版结果，累计金额或其他栏变化时不用重复量字。
    # 清单可跨看板重开，只存字体名称，避免持有上一窗口的 Tk 对象。
    layout = width, str(face)
    if row.get("_song_layout") == (layout, len(songs), row.get("truncated")):
        return row["text"]
    lines = [""]
    for i, title in enumerate(songs):
        title = " ".join(title.split())
        prefix = lines[-1] + " · " if lines[-1] else ""
        joined = prefix + title
        if face.measure(joined) <= width:
            lines[-1] = joined
            continue
        if len(lines) == 1:
            if not prefix:
                # 单个歌名比整行还长，从第一行开始排。
                cut = max(1, _fit(face, title, width))
                lines[0], title = title[:cut], title[cut:]
            lines.append(title)
            if face.measure(title) <= width:
                continue
            prefix = ""
        else:
            lines[-1] = joined
        row["truncated"] = True
        # 完全放不下的下一首也不留在清单中。单条评论及完整歌名仍照常复盘。
        keep = i if prefix and face.measure(prefix + title[:1] + "...") > width else i + 1
        del songs[keep:]
        break
    if row.get("truncated"):
        cut = _fit(face, lines[-1], width - face.measure("..."))
        lines[-1] = lines[-1][:cut].rstrip(" ·") + "..."
    row["_song_layout"] = layout, len(songs), row.get("truncated")
    row["text"] = "\n".join(lines)
    return row["text"]


class _FeedFont(tkfont.Font):
    """同一字号和字重的短文本复用 Tk 实测宽度。随看板字体一起释放。"""

    def __init__(self, **options):
        super().__init__(**options)
        self._widths = {}

    def measure(self, text, displayof=None):
        if displayof is not None or len(text) > 32:
            return super().measure(text, displayof)
        if text not in self._widths:
            if len(self._widths) >= 128:
                self._widths.pop(next(iter(self._widths)))
            self._widths[text] = super().measure(text)
        return self._widths[text]


@dataclass(slots=True)
class _Row:
    """同一条消息在队列中的下标会变。画布以消息对象为准，只保留可见区和滑动余量。"""
    event: dict
    key: tuple | None
    tag: str
    height: int = 0
    index: int | None = None
    y: int = 0
    parts: list = field(default_factory=list)
    ids: list = field(default_factory=list)
    pending: set | None = None

    def add(self, kind, coords, *options):
        # 行内坐标与滚动位置无关。options 本身持有图片引用。
        self.parts.append((kind, coords, options))

    @staticmethod
    def _place(coords, top):
        if len(coords) == 2:
            return coords[0], coords[1] + top
        return tuple(value + top if i % 2 else value for i, value in enumerate(coords))

    def draw(self, canvas, previous, y, shift):
        """同位置旧行已经退出视口时，复用结构相同的图元。只提交实际变化的属性。"""
        call, widget = canvas.tk.call, canvas._w
        if (previous and previous.event["kind"] == self.event["kind"]
                and len(previous.parts) == len(self.parts)
                and all(a[0] == b[0] for a, b in zip(previous.parts, self.parts))):
            self.ids, self.tag, self.y = previous.ids, previous.tag, previous.y
            for item, old, new in zip(self.ids, previous.parts, self.parts):
                if old[1] != new[1]:
                    call(widget, "coords", item, *self._place(new[1], self.y + shift))
                if old[2] != new[2]:
                    options = new[2]
                    if new[0] == "text" and old[2][:-2] == options[:-2]:
                        options = options[-2:]
                    call(widget, "itemconfigure", item, *options)
            return False
        if previous:
            previous.hide(canvas)
        self.y = y
        tags = (self.tag, "feed", f"event{self.index}")
        for kind, coords, options in self.parts:
            item = call(widget, "create", kind, *self._place(coords, y + shift), *options, "-tags", tags)
            self.ids.append(item)
        return True

    def hide(self, canvas):
        if self.index is not None:
            if self.ids:
                canvas.delete(self.tag)
                self.ids.clear()
            self.parts.clear()
            self.pending = None
            self.index = None


class Feed:
    def __init__(self, owner, art=None):
        self.owner = owner
        self._own_art = art is None
        if self._own_art:
            # 控制台在进房时已更新目录。独立看板没有 StageControl，由自己处理。
            reset_gift_icons()
        self.art = ArtCache(owner.root, None) if art is None else art
        self.art.on_ready = self._ready
        self._closed = False
        self.fonts = {}
        self._sizes = {}
        self.fit_songs = None
        self._rows = {kind: {} for kind in owner.panels}
        # 翻看时记录可见范围两端的消息及下方的内容高度，不复制消息队列。
        self._reading = {}
        self._headings = {}
        self._shift = dict.fromkeys(owner.panels, 0)
        self._arrivals = {}
        self._animating = set()
        self._bindings = []
        self._vote_canvas = self._vote_key = None
        self.last = {}
        for kind, canvas in owner.panels.items():
            def latest(event, key=kind):
                self._reading.pop(key, None)
                owner.offset[key] = 0
                owner.draw()
            self._bindings.append((canvas, "latest", canvas.tag_bind("latest", "<Button-1>", latest)))
            if kind == "gift":
                self._bindings.append((canvas, "exit", canvas.tag_bind("exit", "<Button-1>", owner.close)))

    @property
    def images(self):
        return [options[-1] for rows in self._rows.values() for row in rows.values()
                for kind, _, options in row.parts if kind == "image"]

    def _ready(self):
        """预热、徽章、表情共用缓存。只重画本次等到图片或确认失败的行。"""
        if self._closed:
            return
        dirty = False
        for rows in self._rows.values():
            for row in rows.values():
                if row.pending and any(not self.art.is_pending(url) for url in row.pending):
                    row.key = None
                    dirty = True
        if dirty:
            self.owner.draw()

    def _image(self, url, height, width):
        photo = self.art.get(url, height, width)
        if photo is None and self.art.is_pending(url):
            if self._painting.pending is None:
                self._painting.pending = set()
            self._painting.pending.add(url)
        return photo

    def reset_room(self):
        """独立看板切房不销毁窗口。丢弃上一房间的短文本和各栏行引用。"""
        reset_gift_icons()
        for face in self.fonts.values():
            face._widths.clear()
        self.last.clear()
        self._reading.clear()
        self._arrivals.clear()
        for kind, rows in self._rows.items():
            self.owner.panels[kind].delete("feed")
            rows.clear()
            self._shift[kind] = 0

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self.art.on_ready == self._ready:
            self.art.on_ready = None
        if self._own_art:
            self.art.close()
        self._hide_vote()
        for canvas, tag, callback in self._bindings:
            canvas.tag_unbind(tag, "<Button-1>", callback)
        for canvas in self.owner.panels.values():
            canvas.delete("feed")
            canvas.delete("heading")
        self._bindings.clear()
        self._rows.clear()
        self._reading.clear()
        self.fit_songs = None
        self.fonts.clear()
        self.last.clear()

    def px(self, size):
        return max(1, round(size * self.unit))

    def font(self, size, bold=False):
        key = self.px(size), bold
        if key not in self.fonts:
            self.fonts[key] = _FeedFont(root=self.owner.root, family="Microsoft YaHei UI",
                                        size=-key[0], weight="bold" if bold else "normal")
        return self.fonts[key]

    def scroll(self, kind, delta):
        step = round(85 * self._sizes[kind][2])
        if kind == "request":
            step = -step  # 待唱清单从顶部计算偏移，向下滚看后来的点歌。
        self.owner.offset[kind] = max(0, self.owner.offset[kind] + (step if delta > 0 else -step))
        self.owner.draw()

    def picture(self, x, y, photo):
        self._painting.add("image", (x, y), "-anchor", "w", "-image", photo)
        return x + photo.width()

    def text(self, x, y, text, font, color):
        self._painting.add("text", (x, y), "-anchor", "w", "-font", font, "-fill", color, "-text", text)
        return x + font.measure(text)

    def badge(self, x, y, text, color):
        face = self.font(13, True)
        radius = self.px(10)
        right = x + face.measure(text) + 2 * radius
        self._painting.add("line", (x + radius, y, right - radius, y), "-width", radius * 2,
                           "-capstyle", "round", "-fill", color)
        self.text(x + radius, y, text, face, "white")
        return right

    def identity(self, row, y, reserve=0):
        """使用推送的原始徽章顺序。图片缺失或还未载入时显示对应的等级数字。"""
        x, gap = self.pad, self.px(4)
        end = self.w - self.pad - reserve
        comment = row["kind"] == "comment"
        gift = row["kind"] == "gift"
        request = row["kind"] == "request"
        if comment:
            # 评论为冒号和首个表情留位。其他行按实际内容预留动作或金额的宽度。
            end -= self.font(18, True).measure("：") + self.px(30)
        if not request and row.get("snapshot") and self.w > self.px(275) and end - x >= self.px(75):
            x = self.text(x, y, "已有", self.font(12), ui.DIM) + gap
        club = row.get("club") or {}
        badges = row.get("badges") or []
        images = []
        admin = row.get("is_admin") is True
        admin_photo = None
        has_grade = has_club = False
        for url in badges:
            photo = self._image(url, self.px(21), self.px(85))
            if photo:
                if admin and url == row.get("admin_badge"):
                    admin_photo = photo
                    continue
                path = urlsplit(url).path.lower()
                has_grade |= "grade" in path or url == row.get("pay_icon")
                has_club |= "fans" in path or url == club.get("icon")
                images.append(photo)
        for present, url, level, color in (
                (has_grade, row.get("pay_icon"), row.get("pay_level"), "#477AC6"),
                (has_club, club.get("icon"), club.get("level"), "#C34864")):
            if present or not (level or url):
                continue
            photo = self._image(url, self.px(21), self.px(80)) if url else None
            if photo:
                images.append(photo)
            elif level:
                images.append((str(level) if color == "#477AC6" else f"粉丝 {level}", color))
        # 管理员图标优先留位。只有身份标记或图片还在下载时，先画本地「管」。
        radius = self.px(10)
        name_space = self.px(39 if gift or request else 43)
        if request and admin_photo and end - x < name_space + admin_photo.width() + gap:
            admin_photo = None
        admin_width = (admin_photo.width() if admin_photo else 2 * radius) + gap if admin else 0
        if not comment and end - x < name_space + admin_width:
            admin = False
            admin_width = 0
        for image in images:
            size = (self.font(13, True).measure(image[0]) + self.px(20)
                    if isinstance(image, tuple) else image.width())
            if x + size + name_space + admin_width > end:
                break
            if isinstance(image, tuple):
                x = self.badge(x, y, *image) + gap
            else:
                x = self.picture(x, y, image) + gap
        if admin:
            if admin_photo:
                self.picture(x, y, admin_photo)
            else:
                self._painting.add("oval", (x, y-radius, x+2*radius, y+radius), "-fill", "#F53369", "-outline", "")
                self._painting.add("text", (x+radius, y), "-anchor", "center", "-font", self.font(13, True),
                                   "-fill", "white", "-text", "管")
            x += admin_width
        if comment:
            # 长昵称适当截短，通常首行至少能读到五个字的评论。
            name_end = min(end, max(x + self.px(90), end - self.px(63)))
        else:
            name_end = end
        if not request and club.get("name"):
            face = self.font(13, True)
            if x + face.measure(club["name"]) + self.px(85) <= name_end:
                x = self.text(x, y, club["name"], face, "#FF93AC") + self.px(7)
        name = (row.get("name") or "观众").replace("\n", " ").replace("\r", " ")
        color = ui.WARN if request else _GIFT_NAME if gift else _COMMENT_NAME
        return self.nickname(x, y, name_end, name, color,
                             self.font(17 if gift or request else 18, True), limit=5 if request else None)

    def nickname(self, x, y, end, name, color, face, *, limit=None):
        """先测量昵称的混排宽度，省略号只截断普通文字，不拆开组合表情。"""
        width, runs = 0, []
        for kind, text in fragments(name, {}):
            if limit is not None:
                if not limit:
                    break
                if kind == "text":
                    text = text[:limit]
                limit -= 1 if kind == "emoji" else len(text)
            photo = self.art.emoji(text, self.px(19)) if kind == "emoji" else None
            size = photo.width() + self.px(2) if photo else face.measure(text)
            runs.append((text, photo, size))
            width += size
            if x + width > end:
                break
        clipped = x + width > end
        if clipped:
            end -= face.measure("…")
        for text, photo, size in runs:
            if x + size > end:
                if not photo:
                    count = _fit(face, text, end - x)
                    if count:
                        x = self.text(x, y, text[:count], face, color)
                break
            if photo:
                self.picture(x, y, photo)
            else:
                self.text(x, y, text, face, color)
            x += size
        if clipped:
            x = self.text(x, y, "…", face, color)
        return x

    def body(self, row, top):
        face, height = self.font(18, True), self.px(29)
        y, end = top + height // 2, self.w - self.pad
        if row["kind"] in ("like", "follow"):
            # 点赞、关注和单行评论等高。先给动作及合并次数留位，长昵称在同一行截短。
            like = row["kind"] == "like"
            action = row["text"]
            if like and row.get("count", 0) > 1:
                action += f' ×{row["count"]}'
            gap = self.px(8)
            for size in (17, 15, 13, 11):
                action_face = self.font(size, True)
                reserve = gap + action_face.measure(action)
                if end - self.pad - reserve >= self.px(43):
                    break
            x = self.identity(row, y, reserve)
            self.text(x + gap, y, action, action_face, "#FFA2BC" if like else ui.ACCENT)
            return top + height
        emotes = row.get("emotes", {})
        x = self.identity(row, y)
        x = self.text(x, y, "：", face, _COMMENT_NAME)
        for kind, text in fragments(row["text"], emotes):
            if kind == "break":
                x, y = self.pad, y + height
                continue
            photo = None
            if kind == "image":
                size = self.px(29)
                photo = self._image(emotes[text], size, size)
                if photo or (self._painting.pending and emotes[text] in self._painting.pending):
                    if x + size > end:
                        x, y = self.pad, y + height
                    if photo:
                        self.picture(x + (size - photo.width()) // 2, y, photo)
                    else:
                        # 下载中留出与成图相同的方格，确认失败后才恢复原文。
                        center, r = x + size // 2, self.px(4)
                        self._painting.add("oval", (center - r, y - r, center + r, y + r),
                                           "-fill", ui.LINE, "-outline", "")
                    x += size + self.px(3)
                    continue
            elif kind == "emoji":
                photo = self.art.emoji(text, self.px(25))
            if photo:
                if x + photo.width() > end:
                    x, y = self.pad, y + height
                x = self.picture(x, y, photo) + self.px(3)
                continue
            while text:
                count = _fit(face, text, end - x)
                if x == self.pad:
                    count = max(1, count)
                if count:
                    x = self.text(x, y, text[:count], face, ui.TEXT)
                    text = text[count:]
                if text:
                    x, y = self.pad, y + height
        return y + height - height // 2

    def gift(self, row):
        """礼物信息共用一条中心线。先保留数量和总价，剩下的宽度由身份和礼物名分享。"""
        height = self.px(39)
        y = height // 2
        left, top, r = self.px(8), self.px(2), self.px(7)
        right, bottom = self.w - left, height - top
        self._painting.add("polygon", (left+r, top, right-r, top, right, top, right, top+r,
                           right, bottom-r, right, bottom, right-r, bottom, left+r, bottom,
                           left, bottom, left, bottom-r, left, top+r, left, top),
                           "-smooth", True, "-fill", _GIFT_BG, "-outline", "")

        title = "送出" + " ".join(row["text"].splitlines())
        count = f'×{row["count"]}'
        unit = row.get("unit_price")
        price = ""
        if type(unit) is int and unit >= 0:
            price = f"{unit * row['count']} 抖币" if unit else "免费"
        width = self.w - 2 * self.pad
        # 一般沿用评论区字号。极窄栏遇到较大的数字时，先缩小礼物文字再省略明细。
        for size, price_size, spacing in ((17, 14, 6), (15, 12, 5), (13, 11, 5)):
            face, price_face = self.font(size, True), self.font(price_size, True)
            gap = max(3, self.px(4 if len(title) >= 7 else spacing))
            price_width = price_face.measure(price) + gap if price else 0
            room = width - price_width - face.measure(count) - 2 * gap
            minimum = face.measure("送出礼…") + self.px(40)
            if room >= minimum:
                break
        if room < face.measure("送出礼…") + self.font(17, True).measure("…") and price:
            room += price_width
            price = ""

        url = gift_icon_url(row)
        icon = self._image(url, self.px(26), self.px(34)) if url else None
        if icon and room - icon.width() - gap >= minimum:
            room -= icon.width() + gap
        else:
            icon = None

        # 给「送出」及前五个字优先留位。先缩短昵称，极窄栏仍保留昵称和数量。
        desired = min(face.measure(title[:7]), room - self.px(40))
        title_width = min(face.measure(title), max(face.measure("送出礼…"), room * 2 // 5, desired))
        x = self.identity(row, y, width - room + title_width)
        available = self.pad + room - x
        if face.measure(title) > available:
            title = title[:_fit(face, title, available - face.measure("…"))] + "…"
        x = self.text(x + gap, y, title, face, _GIFT_TEXT) + gap
        if icon:
            x = self.picture(x, y, icon) + gap
        self.text(x, y, count, face, _GIFT_TEXT)
        if price:
            self._painting.add("text", (self.w - self.pad, y), "-anchor", "e", "-font", price_face,
                               "-fill", "#E6AEBD", "-text", price)
        return height

    def request(self, row, y):
        """右边的两笔金额共用一条基线，左侧身份只占用余下空间。"""
        width = self.w - 2 * self.pad
        total, amount = row["donor"].total, row["amount"]
        gap = self.px(10)
        # 正常宽度保留抖币单位。大额或窄栏先缩小字，再省略单位以保留数字。
        for size, unit in ((14, " 抖币"), (13, " 抖币"), (12, " 抖币"), (12, ""), (10, "")):
            face = self.font(size, True)
            cumulative, current = f"累计 {total}{unit}", f"本次 {amount}{unit}"
            reserve = face.measure(cumulative) + face.measure(current) + 2 * gap
            if reserve + self.px(180) <= width:
                break
        if reserve + self.px(39) > width:
            # 极窄视口遇到两笔十多位数的金额时，仍给昵称留位。
            cumulative, current = f"累计 {total:.3g}", f"本次 {amount:.3g}"
            reserve = face.measure(cumulative) + face.measure(current) + 2 * gap
        self.identity(row, y, reserve)
        end = self.w - self.pad
        for label, color in ((current, ui.MUTED), (cumulative, ui.ACCENT)):
            self._painting.add("text", (end, y), "-anchor", "e", "-font", face, "-fill", color, "-text", label)
            end -= face.measure(label) + gap

        head = y + self.px(16)
        text, face = row["text"], self.font(21, True)
        self._painting.add("text", (self.pad, head), "-anchor", "nw", "-font", face, "-fill", ui.TEXT, "-text", text)
        return head + (1 + text.count("\n")) * face.metrics("linespace") + self.px(10)

    def row(self, row):
        kind = row["kind"]
        if kind in ("comment", "like", "follow"):
            gap = self.px(4)
            return self.body(row, gap) + gap
        if kind == "gift":
            return self.gift(row)
        # 只有独立的送礼点歌清单使用分隔线和多行布局。
        self._painting.add("line", (self.pad, 0, self.w - self.pad, 0), "-fill", ui.LINE)
        return self.request(row, self.px(10) + self.px(12))

    def heading(self, c, kind, top, detail):
        gift = kind == "gift"
        connected = kind in self.owner.ready
        c.create_rectangle(0, 0, self.w, top, fill=ui.BG, outline="", tags="heading")
        y = top // 2
        if kind in ("admin", "request"):
            # 下方两栏不重复绘制人数和连接状态。
            if kind == "request":
                title, icon, bg, fg = "送礼点歌", "♪", ui.WARN, ui.INK
                c.create_line(0, 0, self.w, 0, fill=ui.LINE, tags="heading")
            else:
                title = "管理员评论" if self.w >= self.px(180) else "管理员"
                icon, bg, fg = "管", "#F53369", "white"
            r = self.px(12)
            x = self.pad + r
            c.create_oval(x-r, y-r, x+r, y+r, fill=bg, outline="", tags="heading")
            c.create_text(x, y, text=icon, font=self.font(15, True), fill=fg, tags="heading")
            title_x = x + r + self.px(8)
            face = self.font(19, True)
            c.create_text(title_x, y, text=title, font=face,
                          fill=ui.TEXT, anchor="w", tags="heading")
            end = self.w - self.pad
            start = title_x + face.measure(title) + self.px(8)
            if kind == "request":
                count_face = self.font(14)
                if count_face.measure(detail) + self.px(22) > end - start:
                    count_face = self.font(11)
                c.create_text(end, y, text=detail, font=count_face, fill=ui.MUTED,
                              anchor="e", tags="heading")
                end -= count_face.measure(detail) + self.px(12)
            if self.owner.offset[kind] or kind in self._reading:
                action = "回到顶部 ↑" if kind == "request" else "回到底部 ↓"
                if start + self.font(13).measure(action) > end:
                    action = action[-1]
                c.create_text(end, y, text=action, font=self.font(13),
                              fill=ui.ACCENT, anchor="e", tags=("heading", "latest"))
            c.create_line(self.pad, top - 1, self.w - self.pad, top - 1, fill=ui.LINE, tags="heading")
            return
        title = "收到礼物" if gift else "互动评论"
        face = self.font(19, True)
        x = self.pad + face.measure(title) + self.px(13)
        radius = self.px(3)
        status = "已连接" if connected else "等待连接"
        if self.owner.offset[kind] or kind in self._reading:
            status = "回到底部 ↓"
        sx, sy = x + self.px(8), y
        status_width = self.font(13).measure(status) + self.px(2)
        end = self.w - self.pad
        if gift:
            label = "退出看板  Esc"
            btn = self.font(13)
            c.create_text(end, y, text=label, font=btn, fill=ui.MUTED, anchor="e", tags=("heading", "exit"))
            end -= btn.measure(label) + self.px(8)
        elif detail:
            count_face = self.font(15, True)
            if count_face.measure(detail) > end - sx:
                count_face = self.font(12)
            c.create_text(end, y, text=detail, font=count_face, fill=ui.ACCENT,
                          anchor="e", tags="heading")
            end -= count_face.measure(detail) + self.px(8)
        if sx + status_width >= end:
            # 窄栏把状态放到标题下方，给人数或退出按钮留位，仍可点击回到底部。
            y = self.px(16)
            sx, sy = self.pad, self.px(39)
        c.create_text(self.pad, y, text=title, fill=ui.TEXT, font=face, anchor="w", tags="heading")
        c.create_oval(x - radius, y - radius, x + radius, y + radius, outline="",
                      fill=ui.OK if connected else ui.WARN, tags="heading")
        if sx + status_width < end:
            c.create_text(sx, sy, text=status, font=self.font(13), fill=ui.MUTED,
                          anchor="w", tags=("heading", "latest"))
        c.create_line(self.pad, top - 1, self.w - self.pad, top - 1, fill=ui.LINE, tags="heading")

    def _hide_vote(self):
        if self._vote_canvas is not None:
            self._vote_canvas.destroy()
            self._vote_canvas = self._vote_key = None

    def _draw_vote(self, vote, width, height):
        """榜单单独绘制，投票变化不触发评论重排，也不参与评论的滚动动画。"""
        rows = tuple((r["title"], r["count"]) for r in vote["top"][:5])
        status = "已截止" if vote["locked"] else "已暂停" if vote["paused"] else "投票中"
        key = self.w, width, height, self.unit, vote["round"], status, rows
        if self._vote_key == key:
            return
        if self._vote_canvas is None:
            self._vote_canvas = tk.Canvas(self.owner.panels["admin"], bg=ui.BG, highlightthickness=0)
        c = self._vote_canvas
        c.place(x=self.w, y=0, width=width, height=height)
        c.delete("all")
        px = self.px
        pad, end = px(14), width - px(14)
        top = px(54)
        c.create_line(0, 0, 0, height, fill=ui.LINE)
        c.create_line(pad, top - 1, end, top - 1, fill=ui.LINE)
        face, small = self.font(19, True), self.font(14)
        label = "点歌 TOP 5"
        note = f'第 {vote["round"]} 轮 · {status}'
        room = end - pad - face.measure(label) - px(8)
        if small.measure(note) > room:
            note = status
        stacked = small.measure(note) > room
        c.create_text(pad, px(14) if stacked else top // 2, anchor="w", text=label, font=face, fill=ui.TEXT)
        c.create_text(pad if stacked else end, px(41) if stacked else top // 2, anchor="w" if stacked else "e",
                      text=note, font=small, fill=ui.ACCENT if status == "投票中" else ui.WARN)
        if not rows:
            c.create_text(width // 2, (top + height) // 2, text="暂无投票", font=self.font(16), fill=ui.MUTED)
        step = (height - top) / 5
        r = px(12)
        start = pad + 2 * r + px(8)
        count_face = self.font(16, True)
        best = max(1, rows[0][1]) if rows else 1
        # 按榜首票数预留一列，窄屏把整列下移，所有进度条始终共用同一个满格宽度。
        limit = end - count_face.measure(f"{best} 票") - px(8)
        compact = limit - start < px(64)
        bar_x, bar_end = (pad, limit) if compact else (start, end)
        available = (end if compact else limit) - start
        for i, (title, count) in enumerate(rows):
            color = ui.WARN if i == 0 else ui.ACCENT
            y = round(top + (i + .5) * step) - px(15 if compact else 8)
            bar_y = y + px(30 if compact else 22)
            c.create_oval(pad, y - r, pad + 2 * r, y + r, fill=ui.WARN if i == 0 else ui.BUTTON, outline="")
            c.create_text(pad + r, y, text=str(i + 1), font=count_face, fill=ui.INK if i == 0 else ui.TEXT)
            c.create_text(end, bar_y if compact else y, anchor="e", text=f"{count} 票", font=count_face, fill=color)
            title = " ".join(title.split())
            if face.measure(title) > available:
                title = title[:_fit(face, title, available - face.measure("…"))] + "…"
            c.create_text(start, y, anchor="w", text=title, font=face, fill=ui.WARN if i == 0 else ui.TEXT)
            if bar_end > bar_x:
                c.create_line(bar_x, bar_y, bar_end, bar_y, width=px(5), fill=ui.LINE, capstyle="round")
                c.create_line(bar_x, bar_y, bar_x + (bar_end - bar_x) * count / best, bar_y,
                              width=px(5), fill=color, capstyle="round", tags="progress")
        self._vote_key = key

    def draw(self):
        if self._closed:
            return
        w, h = self.owner.width, self.owner.h
        side = w, h, max(.54, min(w / 370, h / 875))
        sizes = dict.fromkeys(self.owner.panels, side)
        if "request" in sizes:
            divider = right_divider(h)
            sizes["gift"] = w, divider, side[2]
            sizes["request"] = w, h - divider, max(.54, min(side[2], (h - divider) / 390))
        vote_width = 0
        if "admin" in sizes:
            left, _, right, bottom = self.owner.preview_rect
            width, height = right - left, h - bottom
            vote = self.owner.song_vote
            if vote and vote.get("visible") and width >= 140 and height >= 100:
                vote_width = width // 2
                width -= vote_width
                scale = min(max(.54, width / 245), height / 390, h / 875)
            else:
                self._hide_vote()
                scale = max(.54, min(width / 370, height / 390, h / 875))
            sizes["admin"] = width, height, scale
        if sizes != self._sizes:
            if self._sizes.get("comment") != side:
                self.art.prepare(round(29 * side[2]))
                self.fonts.clear()
            for kind, rows in self._rows.items():
                if sizes[kind] == self._sizes.get(kind):
                    continue
                if kind == "request":
                    self.fit_songs = None
                self.last.pop(kind, None)
                self._headings.pop(kind, None)
                self._arrivals.pop(kind, None)
                self._shift[kind] = 0
                for row in rows.values():
                    row.hide(self.owner.panels[kind])
                rows.clear()
            self._sizes = sizes
        for kind, c in self.owner.panels.items():
            self.w, height, self.unit = sizes[kind]
            panel_width = self.w + vote_width if kind == "admin" else self.w
            if panel_width < 140 or height < 100:
                continue
            self.pad = self.px(17)
            if kind == "request" and self.fit_songs is None:
                self.fit_songs = partial(_request_lines, self.font(21, True), self.w - 2 * self.pad)
                # 首次开板或变更尺寸时，未在首屏出现的清单也按同一宽度封顶。
                for entry in self.owner.events[kind]:
                    self.fit_songs(entry)
            self._column(c, kind, self.px(54), height - self.px(5))
            if kind == "admin" and vote_width:
                self._draw_vote(vote, vote_width, height)

    def _column(self, c, kind, top, floor):
        events = self.owner.events[kind]
        if kind in ("comment", "admin") and self.owner.hide_online:
            # 先排除演唱前已在列表里的命中行，滚动范围、行号和动画都只按可见内容计算。
            events = [event for event in events if not event.get("_hidden")]
        if kind == "gift" and self.owner.gift_display_threshold:
            events = [event for event in events if gift_visible(event, self.owner.gift_display_threshold)]
        wanted = self.owner.offset[kind]
        old, rows = self._rows[kind], {}
        # Tk 会保留用过的标签名。按栏复用有限编号，避免随整场消息不断引入新标签。
        used_tags = {row.tag for row in old.values()}
        slot = 0
        anchor, previous_below, oldest = self._reading.get(kind, (None, 0, None))
        reading = oldest is not None
        if reading:
            # 只在正在阅读的记录被实际淘汰时恢复跟随。保护临时隐藏不算淘汰。
            if not any(e is oldest for e in self.owner.events[kind]):
                del self._reading[kind]
                wanted, anchor, reading = 0, None, False
            elif self.owner.hide_online and anchor.get("_hidden"):
                anchor = None
        prev, prev_y = self.last.get(kind, (None, 0))
        old_shift = self._shift[kind]
        # 送礼点歌始终按达标顺序排列，移除或插入队首时直接补位，不播新消息滑入动画。
        arrival = bool(kind != "request" and events and prev is not None and prev is not events[0])
        slide = False
        if arrival:
            now = monotonic()
            slide = (len(events) > 1 and prev is events[1]
                     and now - self._arrivals.get(kind, 0) >= .20)
        # 只有正在滑动或即将滑动时，才需要保留会从顶部移出的额外行。
        limit = floor - top
        if not wanted and not reading and (slide or (old_shift and not arrival)):
            limit += self.px(88)
        total, painted = 0, False
        for i, event in enumerate(events):
            if event is anchor:
                # 批量到达、换行和补图都会改变下方总高度，按实测差补偿，保留手动滚动量。
                wanted = max(0, wanted + total - previous_below)
                anchor = None
            # 后续可能补表情或合并礼物，缓存键只取影响绘制的值。
            if kind == "request":
                self.fit_songs(event)
            key = (event["kind"], event.get("name"), event["text"], event.get("count"), event.get("snapshot"),
                   tuple(event.get("emotes", {}).items()), tuple(event.get("badges", ())),
                   tuple((event.get("club") or {}).items()), event.get("pay_level"),
                   event.get("pay_icon"), event.get("gift_image"), event.get("unit_price"),
                   event.get("is_admin"), event.get("admin_badge"))
            if kind == "request":
                key += (event["amount"], event["donor"].total)
            ident = id(event)
            if ident in rows:
                ident = (ident, i)
            row = old.get(ident)
            if row is not None and row.key == key:
                del old[ident]
            else:
                # 连击、补图等也先留下旧图元，重新布局后按同一位置复用。
                while f"row{slot}" in used_tags:
                    slot += 1
                row = _Row(event, key, f"row{slot}")
                slot += 1
            rows[ident] = row
            # 翻页时只保留已滚出视野的行高，回到可视区才重新创建图元。
            if row.index is None and (not row.height or total + row.height > wanted):
                self._painting = row
                row.height = self.row(event)
                self._painting = None
                row.index = i
                painted = True
            elif row.index is not None and row.index != i:
                c.dtag(row.tag, f"event{row.index}")
                c.addtag_withtag(f"event{i}", row.tag)
                row.index = i
            total += row.height
            if anchor is None and total >= limit + wanted:
                break
        self._rows[kind] = rows
        heights = [r.height for r in rows.values()]
        positions, offset = placements(kind, heights, top, floor, wanted)
        # 先按消息对象保留仍在屏上的行，余下的旧图元才能给同一位置的新消息使用。
        spare = {r.index: r for r in old.values() if r.index is not None}
        created = False
        if painted:
            for row, y in zip(rows.values(), positions):
                if row.index is not None and not row.ids:
                    if y >= floor or (kind == "request" and y + row.height <= top):
                        row.hide(c)
                    else:
                        created |= row.draw(c, spare.pop(row.index, None), y, old_shift)
        for row in spare.values():
            row.hide(c)
        # 整栏评论暂时被演唱保护隐藏时，保留原阅读位置供解除保护后恢复。
        self.owner.offset[kind] = wanted if reading and not rows else offset
        if kind in ("comment", "admin") and (offset or reading):
            for row, y in zip(rows.values(), positions):
                if y < floor:
                    below = floor + offset - y - row.height
                    self._reading[kind] = (row.event, below, next(reversed(rows.values())).event)
                    break
        if offset < wanted or reading:
            # 清单缩短或行被临时隐藏时，补回滚动距离缩短后进入屏幕的行。
            if any(r.index is None and y < floor and (kind != "request" or y + r.height > top)
                   for r, y in zip(rows.values(), positions)):
                return self._column(c, kind, top, floor)

        browsing = bool(offset) or kind in self._reading
        shift = old_shift if events and prev is events[0] and not browsing else 0
        if arrival:
            # 持续刷屏时直接就位，避免每次新消息都重启整栏十余次的滑入重绘。
            self._arrivals[kind] = now
            if slide and len(positions) > 1 and not browsing and prev_y > positions[1]:
                shift = min(self.px(88), prev_y - positions[1] + old_shift)
        for row, y in zip(rows.values(), positions):
            if y >= floor or (kind == "request" and y + row.height <= top):
                row.hide(c)
                continue
            dy = y + shift - row.y - old_shift
            if dy:
                c.move(row.tag, 0, dy)
            row.y = y
        self.last[kind] = (events[0], positions[0]) if positions else (None, 0)
        self._shift[kind] = shift
        if shift and kind not in self._animating:
            self._animating.add(kind)
            self.owner._later(16, lambda: self._slide(kind))

        empty = "" if rows else self.owner.error or {
            "comment": "暂无评论", "gift": "暂无礼物", "admin": "暂无管理员评论", "request": "暂无送礼点歌",
        }[kind]
        if kind == "gift" and empty and not self.owner.error and self.owner.gift_display_threshold:
            empty = f"暂无超过 {self.owner.gift_display_threshold} 抖币的礼物"
        detail = ""
        if kind == "comment" and self.owner.dy and not self.owner.hide_online:
            n = self.owner.online
            detail = f"在线 {n} 人" if n is not None else "在线 —"
        elif kind == "request":
            detail = f"{getattr(events, 'total', len(events))} 份待唱"
        heading = (kind in self.owner.ready, browsing, empty, detail)
        if self._headings.get(kind) != heading:
            self._headings[kind] = heading
            c.delete("heading")
            if empty:
                c.create_text(self.pad, top + self.pad, anchor="nw", font=self.font(15),
                              fill=ui.MUTED, text=empty, width=self.w - 2 * self.pad, tags="heading")
            self.heading(c, kind, top, detail)
        elif created:
            c.tag_raise("heading")

    def _slide(self, kind):
        # 每栏只保留一条动画计时链，下载完成或另一栏更新都不会中断当前位移。
        if self._closed:
            return
        left = self._shift[kind]
        if left:
            step = (left + 2) // 3
            self.owner.panels[kind].move("feed", 0, -step)
            self._shift[kind] -= step
        if self._shift[kind]:
            self.owner._later(16, lambda: self._slide(kind))
        else:
            self._animating.discard(kind)
