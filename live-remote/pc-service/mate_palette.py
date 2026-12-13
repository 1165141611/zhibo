"""复用抖音直播页自带的表情目录。磁盘上只有公开表情名和静态缩略图的键。"""

import json
import os
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from mate_art import _CACHE_DIR, asset_key, image_url


_NAME = re.compile(r"\[[^\[\]\s\x00-\x1f\ud800-\udfff]{1,40}\]")
_FIRST = ("[捂脸]", "[比心]", "[看]", "[流泪]", "[爱心]", "[微笑]", "[赞]", "[鼓掌]")
_LIMIT = 480


class _Fallback(str):
    """标记后来补齐的图片链接，原消息的富文本链接始终优先。"""


def attach_emotes(row, images):
    """只查本条评论用到的表情，优先使用推送自带的富文本图。"""
    text = row.get("text", "")
    if not images or "[" not in text:
        return
    for token in _NAME.findall(text):
        url = images.get(token)
        if url:
            icons = row.setdefault("emotes", {})
            old = icons.get(token)
            if old != url and (not old or isinstance(old, _Fallback) or old.startswith("cached:")):
                icons[token] = _Fallback(url)


class StickerPalette:
    def __init__(self, directory=_CACHE_DIR):
        self.path = directory / "emoji-index.json" if directory else None
        self.items = {}
        self._keys = {}

    def restore(self):
        """进房前预读已有缩略图。缺失的图片留待当前网页补齐。"""
        if not self.path:
            return {}
        try:
            if self.path.stat().st_size > 128 * 1024:
                return {}
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or len(data) > _LIMIT:
                return {}
            for name, key in data.items():
                if (_NAME.fullmatch(name) and isinstance(key, str) and re.fullmatch("[a-f0-9]{32}", key)
                        and self.path.with_name(key + ".png").is_file()):
                    self._keys[name] = key
                    self.items[name] = "cached:" + key
        except (ValueError, OSError, RecursionError):
            pass
        return self.items.copy()

    def consume(self, catalog):
        """新签名也要通知旧评论。缓存按资源键复用，键不变时不重写目录。"""
        if not isinstance(catalog, dict) or len(catalog) > _LIMIT:
            return {}
        changes = {}
        for name in dict.fromkeys((*_FIRST, *catalog)):
            url = image_url(catalog.get(name))
            if not (url and isinstance(name, str) and _NAME.fullmatch(name)
                    and urlsplit(url).hostname.endswith(".douyinpic.com")):
                continue
            old = self.items.get(name, "")
            self.items[name] = url
            if old != url:
                changes[name] = url
        if len(self.items) > _LIMIT:
            # 新目录优先，空位保留旧目录里仍可用的表情。
            names = dict.fromkeys((*catalog, *self.items))
            self.items = {k: self.items[k] for k in names if k in self.items}
            self.items = dict(list(self.items.items())[:_LIMIT])
        if changes:
            keys = {name: asset_key(url) for name, url in self.items.items()}
            if keys != self._keys:
                self._save(keys)
                self._keys = keys
        return changes

    def _save(self, keys):
        if not self.path:
            return
        temp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf-8", delete=False) as file:
                temp = file.name
                json.dump(keys, file, ensure_ascii=False, separators=(",", ":"))
            os.replace(temp, self.path)
        except OSError:
            if temp:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
