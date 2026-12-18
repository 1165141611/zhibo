"""只解析用户授权提供的 dy-bot 事件，按房间和会话隔离。"""

import re
from collections import OrderedDict
from functools import lru_cache
from hashlib import blake2s
from secrets import token_bytes
from time import monotonic

from mate_events import song_candidate
from mate_web import room_number


# 若评论只带红色「管」徽章，就用已核对的静态图标键识别，兼容 CDN 分片和签名变化。
_ADMIN_BADGE_KEY = "8efbf8dbdaea61bd88f5986e0f2a7a2a"


def _display_text(value, limit):
    if (isinstance(value, str) and 0 < len(value) <= limit
            and not re.search(r"[\x00-\x1f\ud800-\udfff]", value)):
        return value.strip()
    return ""


def sticker_update(event):
    """网页补图只允许更新原有方括号表情，不接受替换任意评论文字的指令。"""
    if not isinstance(event, dict) or event.get("type") != "emotes":
        return None
    from mate_art import image_url
    items = event.get("emotes")
    if not isinstance(items, list):
        return None
    icons = {}
    for item in items[:16]:
        if isinstance(item, dict):
            token = _display_text(item.get("text"), 42)
            if re.fullmatch(r"\[[^\[\]]{1,40}\]", token) and (url := image_url(item.get("image"))):
                icons[token] = url
    return dict(kind="emotes", emotes=icons) if icons else None


def _is_admin_badge(url):
    from mate_art import asset_key
    return asset_key(url) == _ADMIN_BADGE_KEY


def _appearance(user, event, text, image_url, is_admin_badge):
    """只保留该条互动展示所需的内容，不传入整份用户资料。"""
    extra = {}
    level = user.get("payLevel")
    if type(level) is int and 0 < level <= 999:
        extra["pay_level"] = level
    if icon := image_url(user.get("payIcon")):
        extra["pay_icon"] = icon
    if isinstance(user.get("badges"), list):
        badges = dict.fromkeys(url for raw in user["badges"][:8] if (url := image_url(raw)))
        if badges:
            extra["badges"] = list(badges)
    if event["type"] == "chat":
        badges = extra.get("badges", ())
        admin_badge = next((url for url in badges if is_admin_badge(url)), None)
        if admin_badge:
            extra["admin_badge"] = admin_badge
        if user.get("isAdmin") is True or admin_badge:
            extra["is_admin"] = True
    club = user.get("fansClub")
    if isinstance(club, dict):
        level = club.get("level")
        level = level if type(level) is int and 0 < level <= 999 else 0
        name = _display_text(club.get("name"), 32)
        if level or name:
            extra["club"] = {"level": level, "name": name, "icon": image_url(club.get("icon"))}
    if event["type"] == "gift":
        if image := image_url(event["gift"].get("image")):
            extra["gift_image"] = image
    elif event["type"] == "chat" and isinstance(event.get("emotes"), list):
        emotes = {}
        for item in event["emotes"][:24]:
            if not isinstance(item, dict):
                continue
            token = _display_text(item.get("text"), 64)
            if token and token in text and (image := image_url(item.get("image"))):
                emotes[token] = image
        if emotes:
            extra["emotes"] = emotes
    return extra


def _identifier(value):
    # 禁止浮点转换，避免长整数失去精度后把不同观众合并。
    if type(value) is int:
        return str(value) if value > 0 and value.bit_length() <= 256 else ""
    if (not isinstance(value, str) or not value or len(value) > 256
            or not value.isprintable() or re.search(r"\s", value)
            or value.lower() in {"0", "-1", "anonymous", "null", "undefined"}):
        return ""
    return value


class DyEvents:
    def __init__(self, room: str, key: bytes | None = None):
        if not isinstance(room, str) or not re.fullmatch(r"[0-9]{1,24}", room):
            raise ValueError("请指定抖音直播网页的数字房间号")
        if key is not None and (not isinstance(key, bytes) or not 1 <= len(key) <= 32):
            raise ValueError("临时密钥应为 1 至 32 字节")
        self.room = room
        self._key = token_bytes(32) if key is None else key
        self._seen = OrderedDict()
        self._combos = OrderedDict()
        self._combo_serial = 0
        self.combo_serial = None
        self._catalog = None
        self._images = {}
        self._is_admin_badge = lru_cache(maxsize=128)(_is_admin_badge)

    def _image_url(self, raw):
        """仅在本次会话复用已验证的完整地址。签名变化仍需重新校验。"""
        if not isinstance(raw, str):
            return ""
        if cached := self._images.get(raw):
            return cached
        from mate_art import image_url
        if url := image_url(raw):
            if len(self._images) >= 512:
                self._images.pop(next(iter(self._images)))
            self._images[url] = url
        return url

    def _catalog_gift(self, gid):
        """只信任本机公开目录中唯一的礼物 ID。重复 ID 无法确定是哪一档。"""
        if self._catalog is None:
            from mate_gifts import catalog_rows

            self._catalog = {}
            for row in catalog_rows():
                key = str(row["id"])
                self._catalog[key] = row if key not in self._catalog else None
        return self._catalog.get(gid)

    def _gift_details(self, gift, name, extra):
        """单价按推送优先、目录补缺。同名礼物可能属于不同价位，禁止只按名称推断。"""
        gid = _identifier(gift.get("id"))
        price = gift.get("diamondCount")
        if type(price) is int and 0 <= price <= 2**31 - 1:
            extra["unit_price"] = price
        if not gid:
            return
        extra["gift_id"] = gid
        if "unit_price" in extra and "gift_image" in extra:
            return
        match = self._catalog_gift(gid)
        if not match or match["name"].strip() != name.strip():
            return
        # 旧目录将未知单价记作 0，因此只有推送显式给 0 才显示免费。
        cached = match.get("diamond")
        if type(cached) is int and 0 < cached <= 2**31 - 1:
            extra.setdefault("unit_price", cached)
        if "gift_image" not in extra and (image := self._image_url(match.get("icon_url"))):
            extra["gift_image"] = image

    def viewer_id(self, uid) -> str:
        """同一会话内使用相同密钥关联已确认的用户 ID，缺失时不能按昵称合并。"""
        uid = _identifier(uid)
        return blake2s(uid.encode(), key=self._key, digest_size=8).hexdigest() if uid else ""

    def _gift_delta(self, viewer, gift, total):
        self.combo_serial = None
        completed = gift.get("completed")
        if not viewer or type(completed) is not bool:
            return total
        gid = _identifier(gift.get("id"))
        group = _identifier(gift.get("groupId"))
        key = viewer, gid, "" if gid else gift["name"], group
        now = monotonic()
        previous, at, serial = self._combos.pop(key, (0, now, None))
        # 有组号时，即使结束帧丢失或乱序也按各组最大累计数去重。
        # 旧版事件没有组号，只能通过结束帧、时间间隔和数量回退推断新组。
        if not group and (now - at > 5 or total < previous):
            previous = 0
        if not previous:
            self._combo_serial += 1
            serial = self._combo_serial
        # 连击在右栏可能分行，飘屏仍应更新同一条。只提供本场流水号，不传平台组号。
        if group or not completed or previous:
            self.combo_serial = serial
        if group or not completed:
            self._combos[key] = max(total, previous), now, serial
            if len(self._combos) > 4096:
                self._combos.popitem(last=False)
        return max(0, total - previous)

    def decode(self, payload: dict) -> dict | None:
        if (not isinstance(payload, dict) or payload.get("source") != "dy-live-companion"
                or payload.get("kind") != "event"):
            return None
        room, event = payload.get("room"), payload.get("event")
        url = room.get("url") if isinstance(room, dict) else None
        if not isinstance(url, str) or room_number(url) != self.room or not isinstance(event, dict):
            return None
        mid = _identifier(event.get("id"))
        if not mid or mid in self._seen:
            return None

        if event.get("type") == "chat":
            kind, text, count = "comment", event.get("content"), 0
        elif event.get("type") == "gift" and isinstance(event.get("gift"), dict):
            gift = event["gift"]
            kind, text, count = "gift", gift.get("name"), gift.get("count")
            if type(count) is not int or not 0 < count <= 2**31 - 1:
                return None
            # 有些帧只有礼物 ID，旧网页脚本还会填「礼物」占位。具名推送仍须核对名称。
            if text is None or (isinstance(text, str) and text.strip() in ("", "礼物")):
                if (gid := _identifier(gift.get("id"))) and (match := self._catalog_gift(gid)):
                    text = _display_text(match["name"], 128) or text
        elif event.get("type") == "like" and isinstance(event.get("like"), dict):
            kind, text, count = "like", "为主播点赞", event["like"].get("count", 0)
            if type(count) is not int or not 0 <= count <= 2**31 - 1:
                return None
        elif event.get("type") == "follow":
            kind, text, count = "follow", "关注了主播", 0
        else:
            return None
        if not isinstance(text, str) or not text.strip():
            return None

        user = event.get("user")
        user = user if isinstance(user, dict) else {}
        viewer = self.viewer_id(user.get("id"))
        name = user.get("nickname") if isinstance(user.get("nickname"), str) else ""
        if kind in ("like", "follow") and not (viewer or name.strip()):
            return None
        # JSON 可以包含孤立的 UTF-16 代理项，避免一条损坏记录中断 UTF-8 输出。
        try:
            name.encode()
            text.encode()
        except UnicodeEncodeError:
            return None
        self._seen[mid] = None
        if len(self._seen) > 4096:
            self._seen.popitem(last=False)
        if kind == "gift":
            count = self._gift_delta(viewer, gift, count)
            if not count:
                return None
        details = _appearance(user, event, text, self._image_url, self._is_admin_badge)
        if kind == "gift":
            self._gift_details(gift, text, details)
        return dict(kind=kind, name=name, text=text,
                    count=count, song=song_candidate(text) if kind == "comment" else "",
                    viewer=viewer, snapshot=False, source="dy-bot", **details)
