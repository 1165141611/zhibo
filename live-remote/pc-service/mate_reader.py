"""本机互动浮窗 OCR。仅在窗口有新画面且文字区域变化时送入 Windows 中文识别。"""

import argparse
import asyncio
import json
import re
import sys
from contextlib import suppress
from threading import Lock
from time import monotonic

import cv2
import numpy as np
from windows_capture import WindowsCapture
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter

from desktop_dpi import enable_desktop_dpi_awareness
from mate_events import Reading, Tracker
from mate_source import panels


class Capture:
    """只保留指定浮窗的最新一帧，不截整个显示器、不存图。"""

    def __init__(self, win):
        self.dpi = win.dpi
        self.kind = None
        self.last = None
        self.closed = False
        self.next_check = 0
        self.lock = Lock()
        self.image = None
        capture = WindowsCapture(window_hwnd=win.hwnd, cursor_capture=False,
                                 minimum_update_interval=450)

        @capture.event
        def on_frame_arrived(frame, control):
            with self.lock:
                self.image = frame.frame_buffer.copy()

        @capture.event
        def on_closed():
            self.closed = True

        self.control = capture.start_free_threaded()

    def take(self):
        with self.lock:
            img, self.image = self.image, None
        return img

    def close(self):
        with suppress(RuntimeError, OSError):
            self.control.stop()


async def recognize(engine, gray):
    with DataWriter() as data:
        data.write_bytes(gray.tobytes())
        with SoftwareBitmap.create_copy_from_buffer(
                data.detach_buffer(), BitmapPixelFormat.GRAY8, gray.shape[1], gray.shape[0]) as bitmap:
            result = await engine.recognize_async(bitmap)
    words = [word for line in result.lines for word in line.words]
    return "".join(w.text for w in sorted(words, key=lambda w: w.bounding_rect.x))


async def panel_kind(engine, image, scale):
    header = image[:round(45 * scale), :round(200 * scale)]
    title = await recognize(engine, cv2.cvtColor(header, cv2.COLOR_BGRA2GRAY))
    if "互动消息" in title:
        if "礼物" in title:
            return "gift"
        if "评论" in title:
            return "comment"
    return ""


def groups(projection, gap):
    positions = np.flatnonzero(projection)
    if len(positions):
        for run in np.split(positions, np.flatnonzero(np.diff(positions) > gap) + 1):
            yield int(run[0]), int(run[-1] + 1)


def layers(image, kind):
    """按深色浮窗的文字色分开昵称和消息，移除勋章、彩色表情和礼物图标。"""
    b, g, r, _ = cv2.split(image)
    neutral = cv2.inRange(cv2.absdiff(b, r) | cv2.absdiff(b, g), 0, 0)
    if kind == "gift":
        name = neutral & cv2.inRange(image, (110, 110, 110, 140), (226, 226, 226, 254))
        text = (cv2.inRange(image, (150, 142, 180, 198), (203, 195, 255, 255))
                & cv2.inRange(cv2.subtract(r, g), 43, 60)
                & cv2.inRange(cv2.subtract(b, g), 5, 8))
    else:
        name = (cv2.inRange(image, (160, 140, 75, 160), (255, 235, 146, 255))
                & cv2.inRange(cv2.subtract(b, g), 11, 29)
                & cv2.inRange(cv2.subtract(g, r), 48, 96))
        text = neutral & cv2.inRange(image, (160, 160, 160, 205), (255, 255, 255, 255))
    return name, text


def strips(image, kind, scale):
    """只拼接同一行文字。昵称颜色是评论行的起点，避免把系统通知当成评论。"""
    image = image[round(51 * scale):] if kind == "gift" else image[round(98 * scale):]
    if not image.size:
        return
    name, text = layers(image, kind)
    guide = text if kind == "gift" else name
    for y, bottom in groups(guide.max(axis=1), round(6 * scale)):
        if bottom - y < 8 * scale:
            continue
        line_height = bottom - y
        pad = round(0.43 * line_height)
        rows = slice(max(0, y - pad), bottom + pad)
        n, t = name[rows], text[rows].copy()
        cols = np.flatnonzero(n.max(axis=0))
        if not len(cols):
            continue
        if kind == "comment":
            t[:, :cols[-1] + 1] = 0
        if cv2.countNonZero(t) < 12 * scale:
            continue
        ink = n | t
        # 给笔画补回抗锯齿边缘，同时压缩移除图标后过长的空白。
        gray = cv2.cvtColor(image[rows], cv2.COLOR_BGRA2GRAY)
        gray[cv2.dilate(ink, np.ones((5, 5), np.uint8)) == 0] = 0
        gap = np.zeros((len(gray), round(line_height * 0.38)), dtype=np.uint8)
        pieces = [gap]
        for left, right in groups(ink.max(axis=0), round(line_height * 0.24)):
            pieces.extend([gray[:, left:right], gap])
        yield np.column_stack(pieces)


def parse(kind, value):
    if kind == "gift":
        hit = re.fullmatch(r"(.+?)送出(.+?)[xX×]\s*([0-9]+|[lI])[；;]?", value)
        if hit:
            name, gift, count = hit.groups()
            return Reading(kind, name, gift, int(count) if count.isdecimal() else 1)
    else:
        hit = re.fullmatch(r"([^:：]+)[:：](.+)", value)
        if hit:
            return Reading(kind, *hit.groups())


async def read_panel(engine, source, image):
    scale = source.dpi / 96
    if not source.kind:
        if monotonic() < source.next_check:
            return None
        source.kind = await panel_kind(engine, image, scale)
        source.next_check = monotonic() + 1
    kind = source.kind
    if not kind or len(image) < round(120 * scale):
        return None
    # 底部的码率、帧率一直变化，避免这些变化触发 OCR。
    zone = image[round(52 * scale):]
    if kind == "comment":
        zone = zone[:max(1, len(zone) - round(135 * scale))]
    sample = cv2.resize(zone[:, :, 1], (170, 200), interpolation=cv2.INTER_AREA)
    if source.last is not None and np.count_nonzero(cv2.absdiff(sample, source.last) > 18) < 4:
        return None
    rows = []
    for strip in strips(image, kind, scale):
        value = await recognize(engine, strip)
        row = parse(kind, value)
        if row:
            rows.append(row)
    source.last = sample
    return rows[::-1] if kind == "gift" else rows


async def listen(emit, status, stop, once=False):
    engine = OcrEngine.try_create_from_language(Language("zh-CN"))
    if not engine:
        raise RuntimeError("Windows 缺少简体中文 OCR 语言包")
    tracker = Tracker()
    sources = {}
    previous = None
    deadline = monotonic() + 5
    retry = {}
    try:
        while not stop():
            active = {w.hwnd: w for w in panels()}
            for hwnd, source in list(sources.items()):
                if hwnd not in active or source.closed:
                    sources.pop(hwnd).close()
                    tracker.reset(source.kind)
            for hwnd, window in active.items():
                if retry.get(hwnd, 0) > monotonic():
                    continue
                try:
                    if hwnd not in sources:
                        sources[hwnd] = Capture(window)
                    source = sources[hwnd]
                    image = source.take()
                    if image is None:
                        continue
                    rows = await read_panel(engine, source, image)
                except (RuntimeError, OSError, ValueError, cv2.error) as error:
                    if sys.stderr:
                        print("浮窗读取失败，稍后重试", type(error).__name__, file=sys.stderr)
                    if hwnd in sources:
                        sources[hwnd].closed = True
                    retry[hwnd] = monotonic() + 2
                    continue
                if rows is not None:
                    for event in tracker.update(source.kind, rows):
                        emit(event)
            ready = {s.kind for s in sources.values() if s.last is not None and not s.closed}
            if previous != ready:
                status(ready)
                previous = ready
            if once and (not active or len(ready) == len(active) or monotonic() >= deadline):
                return ready
            await asyncio.sleep(0.3)
    finally:
        for source in sources.values():
            source.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="本机读取互动浮窗，每行输出一条 JSON 事件")
    parser.add_argument("--once", action="store_true", help="读取当前可见消息后退出")
    args = parser.parse_args()
    enable_desktop_dpi_awareness()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        result = asyncio.run(listen(lambda e: print(json.dumps(e, ensure_ascii=False), flush=True),
                                    lambda kinds: print("已连接", sorted(kinds), file=sys.stderr, flush=True),
                                    lambda: False, args.once))
        if args.once and result != {"gift", "comment"}:
            print("未识别的浮窗", sorted({"gift", "comment"} - result), file=sys.stderr)
            sys.exit(1)
    except KeyboardInterrupt:
        pass
