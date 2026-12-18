"""单屏看板的表情、灯牌和礼物图。只取公开图片，不使用浏览器登录信息。"""

from base64 import b64encode
from collections import OrderedDict
from functools import lru_cache
from hashlib import blake2s
from http.client import HTTPSConnection, HTTPException
from io import BytesIO
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
from tempfile import NamedTemporaryFile
import threading
from time import perf_counter
import tkinter as tk
from urllib.parse import unquote, urlsplit

from PIL import Image, ImageDraw, ImageFont, ImageTk


_CDNS = ("douyinpic.com", "douyincdn.com", "byteimg.com", "pstatp.com",
         "douyinstatic.com", "byted-static.com")
_MAX_BYTES = 1024 * 1024
_MAX_PENDING = 512
_MAX_IMAGES = 512
_MAX_PNG = 64 * 1024
_WORKERS = 3
_RETRY_AFTER = 30
_BOX = (512, 128)
_CACHE_DIR = (Path(os.environ["LOCALAPPDATA"]) / "LiveRemote" / "StageArt" / "v1"
              if os.environ.get("LOCALAPPDATA") else None)
_LOCAL = re.compile(r"cached:([a-f0-9]{32})")
_FANS = re.compile(r"fans[_-]?club.*level", re.I)


def image_url(value):
    """仅接受带路径的 HTTPS 静态资源地址。保留 CDN 原有的转义和查询串。"""
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048
            or not value.isascii() or not value.isprintable() or re.search(r"[ #\\]", value)):
        return ""
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if (parts.scheme != "https" or parts.netloc.lower() not in (host, host + ":443")
            or len(parts.path) < 2 or len(host) > 253
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in host.split("."))):
        return ""
    return value if any(host == suffix or host.endswith("." + suffix) for suffix in _CDNS) else ""


def _static(parts):
    """只有已知的图标目录能写入磁盘。头像、个人资料等不在此列。"""
    path = unquote(parts.path).lower()
    if re.search(r"avatar|user[_-]?info|profile|head[_-]?img|/users?/|/\.\./", path):
        return False
    return bool(re.fullmatch(r"/obj/tos-cn-i-tsj2vxp0zn/[a-z0-9_.~-]+", path)
                or re.fullmatch(r"/img/webcast/[a-f0-9]{24,64}(?:[.~][a-z0-9_.~-]+)?", path)
                or re.search(r"(?:^|[/_.~-])(?:grade|fans[_-]?club|badge|gift|emoji|emote|sticker)", path))


def asset_key(url):
    """相同静态图片的分片域名和临时签名可变化。缓存名不含地址、令牌或用户信息。"""
    if isinstance(url, str) and (match := _LOCAL.fullmatch(url)):
        return match[1]
    if not image_url(url):
        return ""
    parts = urlsplit(url)
    if _static(parts):
        host = re.sub(r"^p[0-9]+-(webcast|pc-sign)\.", r"p-\1.", parts.hostname)
        url = host + parts.path
    return blake2s(url.encode("ascii"), digest_size=16).hexdigest()


def _compact(url, image):
    """长灯牌中间预留了粉丝团文字位。保留左侧完整等级标和右端圆角，不缩放图标。"""
    w, h = image.size
    if w < h * 2 or not _FANS.search(unquote(urlsplit(url).path)):
        return image
    tail = max(1, round(h / 4))
    result = image.crop((0, 0, h + tail, h))
    result.paste(image.crop((w - tail, 0, w, h)), (h, 0))
    return result


class _Thumbnails:
    """后台读写可重建的 PNG。文件数和单文件大小同时限制，总量不超过 32 MiB。"""

    def __init__(self, directory):
        self.directory = directory
        self._lock = threading.Lock()
        self._files = None

    def evicted(self, key):
        # 后台首次写盘才建立文件索引。Tk 仅读已发布的索引，不访问磁盘或等待写锁。
        files = self._files
        return files is not None and self.directory / (key + ".png") not in files

    def load(self, key):
        if self.directory is None:
            return None
        try:
            with (self.directory / (key + ".png")).open("rb") as file:
                data = file.read(_MAX_PNG + 1)
            if len(data) <= _MAX_PNG:
                with Image.open(BytesIO(data), formats=("PNG",)) as image:
                    if image.width <= _BOX[0] and image.height <= _BOX[1]:
                        return image.convert("RGBA")
        except Exception:
            pass  # 本地文件受损时，可从真实 CDN 地址重新下载。
        return None

    def save(self, key, image):
        if self.directory is None:
            return
        # 重新编码像素，去掉原图的注释、EXIF 和其它元数据。
        png = BytesIO()
        clean = image.copy()
        clean.info.clear()
        clean.save(png, "PNG", compress_level=2)
        if png.tell() > _MAX_PNG:
            return
        with self._lock:
            if self._files is None:
                self.directory.mkdir(parents=True, exist_ok=True)
                files = (p for p in self.directory.glob("*.png")
                         if re.fullmatch(r"[a-f0-9]{32}\.png", p.name))
                self._files = OrderedDict.fromkeys(sorted(files, key=lambda p: p.stat().st_mtime_ns))
            target = self.directory / (key + ".png")
            tmp = NamedTemporaryFile(dir=self.directory, suffix=".part", delete=False)
            try:
                with tmp:
                    tmp.write(png.getbuffer())
                Path(tmp.name).replace(target)
            except OSError:
                Path(tmp.name).unlink(missing_ok=True)
                raise
            self._files[target] = None
            self._files.move_to_end(target)
            while len(self._files) > _MAX_IMAGES:
                old, _ = self._files.popitem(last=False)
                old.unlink(missing_ok=True)
            return True


def _download(url, pool=None):
    # 线程独占小型连接池，只有完整读取 200 响应后才复用连接。无 Cookie、无重定向。
    parts = urlsplit(url)
    conn = pool.pop(parts.hostname, None) if pool is not None else None
    if conn is None:
        conn = HTTPSConnection(parts.hostname, timeout=4)
    try:
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn.request("GET", path, headers={"Accept": "image/*"})
        with conn.getresponse() as response:
            if response.status != 200 or (response.length or 0) > _MAX_BYTES:
                return None
            data = response.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                return None
            if pool is not None and not response.will_close:
                if len(pool) >= 2:
                    pool.popitem(last=False)[1].close()
                pool[parts.hostname] = conn
                conn = None
    finally:
        if conn is not None:
            conn.close()
    # 动图只解码第一帧，保留透明度。限制源像素和缩略图尺寸，避免长时间直播时占满内存。
    with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF")) as image:
        if max(image.size) > 2048 or image.width * image.height > 2_000_000:
            return None
        image.thumbnail(_BOX, Image.Resampling.LANCZOS)
        return _compact(url, image.convert("RGBA"))


class _Jobs:
    """尚未执行的任务可以原地升优先级，不重复入队。"""

    def __init__(self):
        self.condition = threading.Condition()
        self.urgent = OrderedDict()
        self.background = OrderedDict()
        self.closed = False

    def put(self, key, url, priority, *, update=False, full=False):
        with self.condition:
            if update and key not in self.background and key not in self.urgent:
                return None  # 工作线程已接手
            if full and not (priority and self.background):
                return key
            removed = self.background.popitem(last=True)[0] if full else None
            if priority or key in self.urgent:
                self.background.pop(key, None)
                self.urgent[key] = url
            else:
                self.background[key] = url
            self.condition.notify()
            return removed

    def take(self):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.urgent or self.background)
            if not self.closed:
                return (self.urgent or self.background).popitem(last=False)

    def close(self):
        with self.condition:
            self.closed = True
            self.urgent.clear()
            self.background.clear()
            self.condition.notify_all()


def _worker(jobs, results, store):
    # 线程只持有队列和 PIL 图片，不能持有 Tk 窗口或 PhotoImage 的最后一个引用。
    pool = OrderedDict()
    try:
        while task := jobs.take():
            key, url = task
            disk = url.startswith("cached:") or _static(urlsplit(url))
            image = store.load(key) if disk else None
            if image is None and not jobs.closed and not url.startswith("cached:"):
                try:
                    try:
                        image = _download(url, pool)
                    except (TimeoutError, ConnectionError, HTTPException):
                        # 短暂超时或复用连接已失效，只补试一次。
                        image = None if jobs.closed else _download(url, pool)
                except Exception:
                    # 图片插件对损坏文件抛出的异常不统一。仍需交付失败结果，才能结束轮询。
                    image = None
                if image is not None and not jobs.closed:
                    persisted = False
                    try:
                        persisted = disk and store.save(key, image)
                    except (OSError, ValueError):
                        pass  # 只读目录等情况下仍可使用内存中的图标
                    if not persisted:
                        image.info["_memory_only"] = True
            if not jobs.closed:
                results.put((key, url, image))
    finally:
        for conn in pool.values():
            conn.close()


@lru_cache(maxsize=4)
def _font(size):
    return ImageFont.truetype("seguiemj.ttf", size)


def _emoji(text, height):
    font = _font(min(160, max(48, height * 2)))
    left, top, right, bottom = font.getbbox(text)
    if right <= left or bottom <= top or right - left > 2048:
        return None
    image = Image.new("RGBA", (right - left, bottom - top))
    ImageDraw.Draw(image).text((-left, -top), text, font=font, embedded_color=True, fill="white")
    box = image.getbbox()
    return image.crop(box) if box else None


def _keep(cache, key, value, limit):
    cache[key] = value
    if len(cache) > limit:
        cache.popitem(last=False)
    return value


class ArtCache:
    """Tk 线程提交、取图和回调。预加载本身不触发刷新，仅可见行请求的图完成时通知。"""

    def __init__(self, root, on_ready):
        self.root = root
        self.on_ready = on_ready
        self.ready_urls = frozenset()
        self._sources = OrderedDict()
        self._fly_inline = OrderedDict()
        self._photos = OrderedDict()
        self._keys = OrderedDict()
        self._palette = OrderedDict()
        self._size = self._prime_timer = None
        self._to_prime = OrderedDict()
        self._failed = OrderedDict()
        self._superseded = OrderedDict()
        self._jobs = _Jobs()
        self._store = _Thumbnails(_CACHE_DIR)
        self._results = SimpleQueue()
        self._pending = {}
        self._wanted = {}
        self._running = False
        self._timer = None

    def _key(self, url):
        if not isinstance(url, str):
            return ""
        if url in self._keys:
            return self._keys[url]
        key = asset_key(url)
        return _keep(self._keys, url, key, 1024) if key else ""

    def is_pending(self, url):
        return self._key(url) in self._pending

    def fly_icon(self, url):
        """只取现有预热任务的结果。None 等待、空串失败、正常时直接传本机缓存键。"""
        key = self._key(url)
        if key in self._pending:
            return None
        source = self._sources.get(key)
        if source is None:
            return ""
        if not source.info.get("_memory_only") and not self._store.evicted(key):
            return key
        # 无法落盘或已被磁盘缓存淘汰时走本地管道。只传缩略图，不传原始链接。
        if key not in self._fly_inline:
            clean = source.copy()
            clean.info.clear()
            clean.thumbnail((64, 64), Image.Resampling.LANCZOS)
            data = BytesIO()
            clean.save(data, "PNG", compress_level=1)
            _keep(self._fly_inline, key, "png:" + b64encode(data.getbuffer()).decode("ascii"), 16)
        return self._fly_inline[key]

    def prefetch(self, urls, *, priority=False):
        if self._jobs.closed:
            return
        for url in urls:
            key = self._key(url)
            if key and not priority:
                _keep(self._palette, key, True, _MAX_IMAGES)
                if key in self._sources:
                    self._schedule_photo(key)
            if key and key not in self._sources:
                self._request(key, url, priority)

    def prepare(self, size):
        """看板确定字号后，分批创建真正用于画布的表情图。只有 Tk 线程可以创建 PhotoImage。"""
        if self._jobs.closed or self._size == size:
            return
        self._size = size
        self._to_prime.clear()
        for key in self._palette:
            if key in self._sources:
                self._schedule_photo(key)

    def _schedule_photo(self, key):
        if not self._size or (key, self._size, self._size) in self._photos:
            return
        self._to_prime[key] = True
        if self._prime_timer is None:
            self._prime_timer = self.root.after_idle(self._prime)

    def _prime(self):
        self._prime_timer = None
        deadline = perf_counter() + .003
        while self._to_prime and perf_counter() < deadline:
            key = self._to_prime.popitem(last=False)[0]
            target = key, self._size, self._size
            if key in self._sources and target not in self._photos:
                self._photo(target, self._sources[key], self._size, self._size)
        if self._to_prime:
            self._prime_timer = self.root.after(4, self._prime)

    def get(self, url, height, max_width=None):
        if self._jobs.closed or not (resource := self._key(url)):
            return None
        key = resource, height, max_width
        if key in self._photos:
            self._photos.move_to_end(key)
            return self._photos[key]
        if resource in self._sources:
            self._sources.move_to_end(resource)
            return self._photo(key, self._sources[resource], height, max_width)
        self._request(resource, url, True)
        if resource in self._pending:
            self._wanted.setdefault(resource, set()).add(url)
        return None

    def _request(self, key, url, priority):
        # 重绘旧评论时不要覆盖已更新的地址，也不要在多份失效签名间来回重试。
        failed, retry_at = self._failed.get(key, (None, 0))
        current = self._pending.get(key) or failed
        if current and current != url and not current.startswith("cached:") and not url.startswith("cached:"):
            if url in self._superseded:
                url = current
            else:
                _keep(self._superseded, current, True, 1024)
        if key in self._pending:
            # 本地索引先到，网页稍后才提供有效地址。不能让较晚的本地预取反向覆盖真地址。
            if not url.startswith("cached:"):
                self._pending[key] = url
            self._jobs.put(key, self._pending[key], priority, update=True)
            return
        if failed and (url.startswith("cached:") or (url == failed and perf_counter() < retry_at)):
            return
        removed = self._jobs.put(key, url, priority, full=len(self._pending) >= _MAX_PENDING)
        if removed == key:
            return
        if removed:
            self._pending.pop(removed)
        self._pending[key] = url
        if not self._running:
            for i in range(_WORKERS):
                threading.Thread(target=_worker, daemon=True, name=f"board-image-{i}",
                                 args=(self._jobs, self._results, self._store)).start()
            self._running = True
        if self._timer is None:
            self._timer = self.root.after(20, self._poll)

    def _poll(self):
        self._timer = None
        if self._jobs.closed:
            return
        ready = set()
        while True:
            try:
                key, url, image = self._results.get_nowait()
            except Empty:
                break
            if image is None and url != self._pending[key]:
                self._jobs.put(key, self._pending[key], key in self._wanted)
                continue
            self._pending.pop(key)
            ready.update(self._wanted.pop(key, ()))
            if image is None:
                # 冷却期间不重复请求。到期后有新需求才重试，不开后台重试定时器。
                _keep(self._failed, key, (url, perf_counter() + _RETRY_AFTER), _MAX_IMAGES)
            else:
                self._failed.pop(key, None)
                self._fly_inline.pop(key, None)
                _keep(self._sources, key, image, _MAX_IMAGES)
                if key in self._palette:
                    self._schedule_photo(key)
        if self._pending:
            self._timer = self.root.after(20 if self._wanted else 50, self._poll)
        if ready and self.on_ready:
            self.ready_urls = frozenset(ready)
            self.on_ready()

    def _photo(self, key, image, height, max_width):
        photo = None
        if image is not None:
            width = _BOX[0] if max_width is None else min(max_width, _BOX[0])
            ratio = min(width / image.width, min(height, _BOX[1]) / image.height)
            size = max(1, round(image.width * ratio)), max(1, round(image.height * ratio))
            try:
                photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=self.root)
            except (tk.TclError, RuntimeError, ValueError):
                pass
        # 同时容纳最多 480 个已预热表情，并留出徽章、礼物、昵称图的位置。
        return _keep(self._photos, key, photo, _MAX_IMAGES)

    def emoji(self, text, height):
        if self._jobs.closed or not isinstance(text, str) or not 1 <= len(text) <= 32:
            return None
        key = text, height
        if key in self._photos:
            self._photos.move_to_end(key)
            return self._photos[key]
        try:
            image = _emoji(text, height)
        except (OSError, ValueError):
            image = None
        return self._photo(key, image, height, height * 3)

    def close(self):
        if self._jobs.closed:
            return
        self._jobs.close()
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        if self._prime_timer is not None:
            self.root.after_cancel(self._prime_timer)
            self._prime_timer = None
        self._to_prime.clear()
        self._palette.clear()
        self._keys.clear()
        self.ready_urls = frozenset()
        self._wanted.clear()
        self._pending.clear()
        self._failed.clear()
        self._superseded.clear()
        self._results = SimpleQueue()
        self._sources.clear()
        self._fly_inline.clear()
        self._photos.clear()
        self.on_ready = self.root = None
