"""单屏看板的评论、管理员评论、点歌榜和礼物。互动记录按从旧到新的顺序排列。"""

from dataclasses import dataclass, field
from functools import lru_cache
import re
from time import monotonic
import tkinter as tk
from tkinter import font as tkfont
from urllib.parse import urlsplit

import desktop_theme as ui
from mate_art import ArtCache, image_url


_GLYPH = r"[\U0001f000-\U0001faff\u2600-\u27bf\u2300-\u23ff]\ufe0f?[\U0001f3fb-\U0001f3ff]?"
_EMOJI = (r"[\U0001f1e6-\U0001f1ff]{2}|[0-9#*]\ufe0f?\u20e3|"
          + _GLYPH + r"(?:\u200d" + _GLYPH + r")*")


def fragments(text, emotes):
    """优先按本条消息的抖音图片切分，再识别 Unicode 表情和普通文本。"""
    names = sorted((name for name in emotes if name), key=len, reverse=True)
    pattern = "|".join([*(re.escape(name) for name in names), _EMOJI, r"\n"])
    start = 0
    for match in re.finditer(pattern, text):
        if start < match.start():
            yield "text", text[start:match.start()]
        token = match.group()
        yield ("image" if token in emotes else "break" if token == "\n" else "emoji"), token
        start = match.end()
    if start < len(text):
        yield "text", text[start:]


def placements(kind, heights, top, floor, offset):
    """不足一屏时评论贴底，礼物贴顶。溢出后两栏都让最新一条的底边对齐可用区。"""
    total = sum(heights)
    offset = max(0, min(offset, total - (floor - top)))
    cursor = min(top + total, floor) if kind == "gift" else floor
    cursor += offset
    positions = []
    for height in heights:
        cursor -= height
        positions.append(cursor)
    return positions, offset


@lru_cache(maxsize=1)
def _gift_icons():
    """部分礼物推送只带名称，可用已有的直播伴侣礼物目录补图。"""
    from mate_gifts import catalog_rows
    return {item["name"]: url for item in catalog_rows() if (url := image_url(item.get("icon_url")))}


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


@dataclass
class _Row:
    """同一条消息在队列中的下标会变。画布以消息对象为准，只保留可见区和滑动余量。"""
    event: dict
    key: tuple | None
    height: int = 0
    index: int | None = None
    y: int = 0
    photos: list = field(default_factory=list)
    pending: set = field(default_factory=set)

    @property
    def tag(self):
        return f"row{id(self)}"

    def hide(self, canvas):
        if self.index is not None:
            canvas.delete(self.tag)
            self.photos.clear()
            self.pending.clear()
            self.index = None


class Feed:
    def __init__(self, owner, art=None):
        self.owner = owner
        self._own_art = art is None
        self.art = ArtCache(owner.root, None) if art is None else art
        self.art.on_ready = self._ready
        self._closed = False
        self.fonts = {}
        self._sizes = {}
        self._rows = {kind: {} for kind in owner.panels}
        self._headings = {}
        self._shift = dict.fromkeys(owner.panels, 0)
        self._arrivals = {}
        self._animating = set()
        self._bindings = []
        self._vote_canvas = self._vote_key = None
        self.last = {}
        for kind, canvas in owner.panels.items():
            def latest(event, key=kind):
                owner.offset[key] = 0
                owner.draw()
            self._bindings.append((canvas, "latest", canvas.tag_bind("latest", "<Button-1>", latest)))
            if kind == "gift":
                self._bindings.append((canvas, "exit", canvas.tag_bind("exit", "<Button-1>", owner.close)))

    @property
    def images(self):
        return [photo for rows in self._rows.values() for row in rows.values() for photo in row.photos]

    def _ready(self):
        """预热、徽章、表情共用缓存。只重画本次等到图片或确认失败的行。"""
        if self._closed:
            return
        dirty = False
        for rows in self._rows.values():
            for row in rows.values():
                if any(not self.art.is_pending(url) for url in row.pending):
                    row.key = None
                    dirty = True
        if dirty:
            self.owner.draw()

    def _image(self, url, height, width):
        photo = self.art.get(url, height, width)
        if photo is None and self.art.is_pending(url):
            self._painting.pending.add(url)
        return photo

    def reset_room(self):
        """独立看板切房不销毁窗口。丢弃上一房间的短文本和各栏行引用。"""
        for face in self.fonts.values():
            face._widths.clear()
        self.last.clear()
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
        self.owner.offset[kind] = max(0, self.owner.offset[kind] + (step if delta > 0 else -step))
        self.owner.draw()

    def picture(self, c, tag, x, y, photo):
        self._painting.photos.append(photo)
        c.create_image(x, y, image=photo, anchor="w", tags=(tag, "feed"))
        return x + photo.width()

    def text(self, c, tag, x, y, text, font, color):
        c.create_text(x, y, text=text, font=font, fill=color, anchor="w", tags=(tag, "feed"))
        return x + font.measure(text)

    def badge(self, c, tag, x, y, text, color):
        face = self.font(13, True)
        radius = self.px(10)
        right = x + face.measure(text) + 2 * radius
        c.create_line(x + radius, y, right - radius, y, width=radius * 2, capstyle="round",
                      fill=color, tags=(tag, "feed"))
        self.text(c, tag, x + radius, y, text, face, "white")
        return right

    def identity(self, c, tag, row, y, gift):
        """使用推送的原始徽章顺序。图片缺失或还未载入时显示对应的等级数字。"""
        x, gap = self.pad, self.px(4)
        end = self.w - self.pad
        stamp = row.get("time", "")
        if self.w > self.px(275) and stamp:
            face = self.font(12)
            end -= face.measure(stamp)
            self.text(c, tag, end, y, stamp, face, ui.DIM)
            end -= self.px(8)
        club = row.get("club") or {}
        badges = row.get("badges") or []
        images = []
        has_grade = has_club = False
        for url in badges:
            photo = self._image(url, self.px(21), self.px(85))
            if photo:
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
        for image in images:
            size = (self.font(13, True).measure(image[0]) + self.px(20)
                    if isinstance(image, tuple) else image.width())
            if x + size + self.px(43) > end:
                break
            if isinstance(image, tuple):
                x = self.badge(c, tag, x, y, *image) + gap
            else:
                x = self.picture(c, tag, x, y, image) + gap
        if club.get("name"):
            face = self.font(13, True)
            if x + face.measure(club["name"]) + self.px(55) <= end:
                x = self.text(c, tag, x, y, club["name"], face, "#FF93AC") + self.px(7)
        name = (row.get("name") or "观众").replace("\n", " ")
        x = self.nickname(c, tag, x, y, end, name, ui.WARN if gift else "#91C7FF")
        return x, end

    def nickname(self, c, tag, x, y, end, name, color):
        """先测量昵称的混排宽度，省略号只截断普通文字，不拆开组合表情。"""
        face = self.font(17, True)
        width, runs = 0, []
        for kind, text in fragments(name, {}):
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
                        x = self.text(c, tag, x, y, text[:count], face, color)
                break
            if photo:
                self.picture(c, tag, x, y, photo)
            else:
                self.text(c, tag, x, y, text, face, color)
            x += size
        if clipped:
            x = self.text(c, tag, x, y, "…", face, color)
        return x

    def body(self, c, tag, row, top):
        face, height = self.font(22, True), self.px(33)
        x, y, end = self.pad, top + height // 2, self.w - self.pad
        emotes = row.get("emotes", {})
        gift = row["kind"] == "gift"
        if gift:
            url = row.get("gift_image")
            if not url and not row.get("gift_id"):
                url = _gift_icons().get(row["text"])
            icon = self._image(url, self.px(32), self.px(46)) if url else None
            if icon:
                x = self.picture(c, tag, x, y, icon) + self.px(8)
        for kind, text in fragments(row["text"], emotes):
            if kind == "break":
                x, y = self.pad, y + height
                continue
            photo = None
            if kind == "image":
                size = self.px(29)
                photo = self._image(emotes[text], size, size)
                if photo or emotes[text] in self._painting.pending:
                    if x + size > end:
                        x, y = self.pad, y + height
                    if photo:
                        self.picture(c, tag, x + (size - photo.width()) // 2, y, photo)
                    else:
                        # 下载中留出与成图相同的方格，确认失败后才恢复原文。
                        center, r = x + size // 2, self.px(4)
                        c.create_oval(center - r, y - r, center + r, y + r, fill=ui.LINE, outline="",
                                      tags=(tag, "feed"))
                    x += size + self.px(3)
                    continue
            elif kind == "emoji":
                photo = self.art.emoji(text, self.px(25))
            if photo:
                if x + photo.width() > end:
                    x, y = self.pad, y + height
                x = self.picture(c, tag, x, y, photo) + self.px(3)
                continue
            while text:
                count = _fit(face, text, end - x)
                if x == self.pad:
                    count = max(1, count)
                if count:
                    x = self.text(c, tag, x, y, text[:count], face, ui.TEXT)
                    text = text[count:]
                if text:
                    x, y = self.pad, y + height
        if gift:
            count = f'×{row["count"]}'
            # 按这一行去重、合并后的件数计算总价，合并门槛仍按单价判断。
            unit = row.get("unit_price")
            price = ""
            if type(unit) is int and unit >= 0:
                price = f"{unit * row['count']} 抖币" if unit else "免费"
                price_face = self.font(15, True)
                end -= price_face.measure(price) + self.px(10)
            x += self.px(9)
            if x + face.measure(count) > end:
                x, y = self.pad, y + height
            x = self.text(c, tag, x, y, count, face, ui.WARN)
            if price:
                if x > end:
                    y += height
                c.create_text(self.w - self.pad, y, text=price, font=price_face,
                              fill=ui.WARN, anchor="e", tags=(tag, "feed"))
        return y + height - height // 2

    def row(self, c, tag, row, highlight):
        kind = row["kind"]
        y = self.px(10)
        center = y + self.px(12)
        x, end = self.identity(c, tag, row, center, kind == "gift")
        c.create_line(self.pad, 0, self.w - self.pad, 0, fill=ui.LINE, tags=(tag, "feed"))
        if kind in ("like", "follow"):
            # 只按推送类型区分互动。昵称后放不下时整段换行，保留右侧时间。
            text = row["text"]
            if kind == "like" and row.get("count", 0) > 1:
                text += f' ×{row["count"]}'
            face = self.font(16, True)
            x += self.px(9)
            if x + face.measure(text) > end:
                x, center = self.pad, center + self.px(25)
            color = "#FFA2BC" if kind == "like" else ui.ACCENT
            c.create_text(x, center, text=text, font=face, fill=color, anchor="w", tags=(tag, "feed"))
            return center + self.px(22)
        y += self.px(27)
        if highlight:
            self.text(c, tag, self.pad, y + self.px(11), highlight, self.font(14, True), ui.WARN)
            y += self.px(23)
        return self.body(c, tag, row, y) + self.px(10)

    def heading(self, c, kind, top, online):
        gift = kind == "gift"
        connected = kind in self.owner.ready
        c.create_rectangle(0, 0, self.w, top, fill=ui.BG, outline="", tags="heading")
        y = top // 2
        if kind == "admin":
            # 中间区域沿用“管”字徽章的颜色，不重复绘制人数和两侧的连接状态。
            r = self.px(12)
            x = self.pad + r
            c.create_oval(x-r, y-r, x+r, y+r, fill="#F53369", outline="", tags="heading")
            c.create_text(x, y, text="管", font=self.font(15, True), fill="white", tags="heading")
            title_x = x + r + self.px(8)
            title = "管理员评论" if self.w >= self.px(180) else "管理员"
            face = self.font(19, True)
            c.create_text(title_x, y, text=title, font=face,
                          fill=ui.TEXT, anchor="w", tags="heading")
            if self.owner.offset[kind]:
                action = "回到底部 ↓"
                if title_x + face.measure(title) + self.px(8) + self.font(13).measure(action) > self.w - self.pad:
                    action = "↓"
                c.create_text(self.w - self.pad, y, text=action, font=self.font(13),
                              fill=ui.ACCENT, anchor="e", tags=("heading", "latest"))
            c.create_line(self.pad, top - 1, self.w - self.pad, top - 1, fill=ui.LINE, tags="heading")
            return
        title = "收到礼物" if gift else "互动评论"
        face = self.font(19, True)
        x = self.pad + face.measure(title) + self.px(13)
        radius = self.px(3)
        status = "已连接" if connected else "等待连接"
        if self.owner.offset[kind]:
            status = "回到底部 ↓"
        sx, sy = x + self.px(8), y
        status_width = self.font(13).measure(status) + self.px(2)
        end = self.w - self.pad
        if gift:
            label = "退出看板  Esc"
            btn = self.font(13)
            c.create_text(end, y, text=label, font=btn, fill=ui.MUTED, anchor="e", tags=("heading", "exit"))
            end -= btn.measure(label) + self.px(8)
        elif online:
            count_face = self.font(15, True)
            if count_face.measure(online) > end - sx:
                count_face = self.font(12)
            c.create_text(end, y, text=online, font=count_face, fill=ui.ACCENT,
                          anchor="e", tags="heading")
            end -= count_face.measure(online) + self.px(8)
            if sx + status_width >= end:
                # 窄栏把状态放到标题下方，仍可点击回到底部。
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

    def draw(self, donor_label):
        if self._closed:
            return
        w, h = self.owner.width, self.owner.h
        side = w, h, max(.54, min(w / 370, h / 875))
        sizes = dict.fromkeys(self.owner.panels, side)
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
            self._column(c, kind, self.px(54), height - self.px(5), donor_label)
            if kind == "admin" and vote_width:
                self._draw_vote(vote, vote_width, height)

    def _column(self, c, kind, top, floor, donor_label):
        events = self.owner.events[kind]
        if kind in ("comment", "admin") and self.owner.hide_online:
            # 先排除演唱前已在列表里的命中行，滚动范围、行号和动画都只按可见内容计算。
            events = [event for event in events if not event.get("_hidden")]
        wanted = self.owner.offset[kind]
        old, rows = self._rows[kind], {}
        # 向上滑入新消息时，最上面原本可见的行要跟随移出，不能先把它删掉。
        limit = floor - top + wanted + (0 if wanted else self.px(88))
        total, painted = 0, False
        for i, event in enumerate(events):
            label = donor_label(event, self.owner.events["gift"]) if event["kind"] == "comment" else ""
            # 推送后仍会补表情映射、送礼点歌高亮。快照不能直接引用可变字典。
            key = (event["kind"], event.get("name"), event["text"], event.get("count"), event.get("time"), label,
                   tuple(event.get("emotes", {}).items()), tuple(event.get("badges", ())),
                   tuple((event.get("club") or {}).items()), event.get("pay_level"),
                   event.get("pay_icon"), event.get("gift_image"), event.get("unit_price"))
            ident = id(event)
            if ident in rows:
                ident = (ident, i)
            row = old.pop(ident, None)
            if row is None or row.key != key:
                if row:
                    row.hide(c)
                row = _Row(event, key)
            rows[ident] = row
            # 翻看旧消息时，仅保留下方不可见行的高度，回到可视区才重新创建图元。
            if row.index is None and (not row.height or total + row.height > wanted):
                self._painting = row
                row.height = self.row(c, row.tag, event, label)
                self._painting = None
                row.y = -self._shift[kind]
                row.index = i
                c.addtag_withtag(f"event{i}", row.tag)
                painted = True
            elif row.index is not None and row.index != i:
                c.dtag(row.tag, f"event{row.index}")
                c.addtag_withtag(f"event{i}", row.tag)
                row.index = i
            total += row.height
            if total >= limit:
                break
        for row in old.values():
            row.hide(c)
        self._rows[kind] = rows
        heights = [r.height for r in rows.values()]
        positions, offset = placements(kind, heights, top, floor, wanted)
        self.owner.offset[kind] = offset
        if offset < wanted and any(r.index is None and y < floor for r, y in zip(rows.values(), positions)):
            # 到达历史开头时实际滚动距离可能比请求短，补回刚进入屏幕的行。
            return self._column(c, kind, top, floor, donor_label)

        prev, prev_y = self.last.get(kind, (None, 0))
        old_shift = self._shift[kind]
        shift = old_shift if events and prev is events[0] and not offset else 0
        if events and prev is not None and prev is not events[0]:
            # 持续刷屏时直接就位，避免每次新消息都重启整栏十余次的滑入重绘。
            now = monotonic()
            quiet = now - self._arrivals.get(kind, 0) >= .20
            self._arrivals[kind] = now
            if quiet and len(positions) > 1 and prev is events[1] and not offset and prev_y > positions[1]:
                shift = min(self.px(88), prev_y - positions[1] + old_shift)
        for row, y in zip(rows.values(), positions):
            if y >= floor:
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
            "comment": "暂无评论", "gift": "暂无礼物", "admin": "暂无管理员评论",
        }[kind]
        online = ""
        if kind == "comment" and self.owner.dy and not self.owner.hide_online:
            n = self.owner.online
            online = f"在线 {n} 人" if n is not None else "在线 —"
        heading = (kind in self.owner.ready, bool(offset), empty, online)
        if self._headings.get(kind) != heading:
            self._headings[kind] = heading
            c.delete("heading")
            if empty:
                c.create_text(self.pad, top + self.pad, anchor="nw", font=self.font(15),
                              fill=ui.MUTED, text=empty, width=self.w - 2 * self.pad, tags="heading")
            self.heading(c, kind, top, online)
        elif painted:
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
