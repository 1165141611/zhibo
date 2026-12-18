"""看板互动记录与浮窗识别结果的增量处理。"""

import re
from collections import Counter, deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from queue import Empty
from time import monotonic


def event_batch(inbox):
    """按原顺序消费，约每 5 毫秒或最多 512 项把控制权交回 Tk。"""
    deadline = monotonic() + .005
    for i in range(512):
        try:
            item = inbox.get_nowait()
        except Empty:
            break
        yield item
        if i % 16 == 15 and monotonic() >= deadline:
            break


class BoardRefresh:
    """低频互动直接画。连刷时合并相邻批次，空闲轮询送出最后一帧。"""

    def __init__(self):
        self._last = None
        self._pending = 0
        self._finished = 0

    def drawn(self):
        # 画布本身在慢机上可能耗尽整个刷新周期。给下一轮收件留出时间，避免每批都重绘。
        self._finished = monotonic()

    def due(self, changes, *, force=False):
        if not force and not changes and not self._pending:
            return False
        now = monotonic()
        self._pending += changes
        if not force and changes and self._pending > 1 and self._last is not None:
            # 密集时一次常替换整个可见区。只合并绘制，不延迟收件、计票或空闲末帧。
            interval = .090 if self._pending >= 40 else .075 if self._pending >= 5 else .050
            if now - self._last < interval or now - self._finished < .035:
                return False
        self._pending = 0
        self._last = now
        return True


def board_history(*, dy):
    """仅抖音推送带有可靠的管理员标识。各栏独立淘汰旧行。"""
    columns = ("comment", "gift", "admin") if dy else ("comment", "gift")
    return {kind: deque(maxlen=80) for kind in columns}


def comment_rows(events):
    """两处共用同一条管理员评论，补图和演唱保护只需处理一次。"""
    return {id(row): row for kind in ("comment", "admin") for row in events.get(kind, ())}.values()


def gift_visible(row, threshold):
    """只筛选右上栏的显示。0 表示显示所有礼物，含免费和价格不明的礼物。"""
    if not threshold:
        return True
    unit = row.get("unit_price")
    return type(unit) is int and unit * row["count"] > threshold


@dataclass(frozen=True)
class Reading:
    kind: str
    name: str
    text: str
    count: int = 0


_REQUEST = re.compile(r"(?:想听|点歌|点播|求唱|(?:来|唱|点|求)一?首)\s*(?:一?首)?[：:，,、\s]*(.+)")


def song_candidate(text):
    """只提取带点歌意图的候选歌名，留给主播确认。"""
    match = _REQUEST.search(text)
    if not match:
        return ""
    title = match[1].strip()
    if title.startswith("《") and "》" in title:
        return title[1:title.index("》")].strip()
    return title.rstrip(" 。，,！!？?～~")


class Tracker:
    def __init__(self):
        self._history = {}
        self._visible = {}

    def reset(self, kind: str):
        """浮窗重连或确认清空后，仅让该栏下一帧重新建立快照。"""
        self._history.pop(kind, None)
        self._visible.pop(kind, None)

    def update(self, kind: str, rows: list[Reading]) -> list[dict]:
        """两栏独立建立首帧快照。仅上报末尾新行及已匹配礼物的连击增量。"""
        snapshot = kind not in self._history
        history = self._history.setdefault(kind, [])
        if not rows:
            return []

        previous = self._visible.get(kind, [])
        self._visible[kind] = list(rows)
        if rows == previous:
            return []
        # 整屏仅改变排列时同步顺序，不重复提醒。Counter 保留相同行的份数。
        if Counter(rows) == Counter(previous):
            if history[-len(rows):] == previous:
                history[-len(rows):] = rows
            return []

        # 按顺序匹配，保留重复行的个数。漏识别或滚出视野的行暂留在历史中。
        def key(row):
            return row.name, row.text

        current = [key(row) for row in rows]
        prior = [key(row) for row in history]
        # 重复昵称和礼物名优先对齐最近一屏，避免把最新连击与旧数量比较。
        if current == prior[-len(rows):]:
            blocks = [(0, len(prior) - len(rows), len(rows))]
        else:
            blocks = SequenceMatcher(None, current, prior, autojunk=False).get_matching_blocks()
        events = []

        def emit(row, count):
            events.append(dict(kind=kind, name=row.name, text=row.text, count=count,
                               snapshot=snapshot, song=song_candidate(row.text) if kind == "comment" else ""))

        start = 0
        for i, j, length in blocks:
            if not length:
                break
            start = i + length
            if kind == "gift":
                for offset in range(length):
                    row = rows[i + offset]
                    delta = row.count - history[j + offset].count
                    if delta > 0:
                        emit(row, delta)
                        history[j + offset] = row

        visible_counts = {key(row): row.count for row in previous}
        for row in rows[start:]:
            count = row.count
            if kind == "gift" and current.count(key(row)) == 1:
                # 有的连击会移到末尾。旧行若仍同时可见，应把新行当作另一份礼物。
                count -= visible_counts.get(key(row), 0)
                if count <= 0:
                    continue
            emit(row, count)
            history.append(row)
        del history[:-max(128, len(rows))]
        return events
