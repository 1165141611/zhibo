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
        self._next = 0
        self._pending = False

    def due(self, changes, *, force=False):
        if not force and not changes and not self._pending:
            return False
        now = monotonic()
        if not force and changes and (changes > 1 or self._pending) and now < self._next:
            self._pending = True
            return False
        self._pending = False
        self._next = now + .050
        return True


class DyRows(deque):
    """每栏只索引仍在本栏的抖音礼物或待补标评论。管理员评论在两栏独立淘汰。"""

    def __init__(self, rows=(), maxlen=80):
        super().__init__(maxlen=maxlen)
        self.by_viewer = {}
        self.extend(rows)

    def __reduce__(self):
        # 复制历史时只复制行，按新行重建索引。
        return type(self), (list(self), self.maxlen)

    def clear(self):
        self.by_viewer.clear()
        super().clear()

    def _discard(self, row, end):
        viewer = row.get("viewer")
        matches = self.by_viewer.get(viewer)
        if matches and matches[end] is row:
            matches.pop(end)
            if not matches:
                del self.by_viewer[viewer]
        return row

    def pop(self):
        return self._discard(super().pop(), 0)

    def popleft(self):
        return self._discard(super().popleft(), -1)

    def _track(self, row, left):
        # 索引与本栏顺序相反，常用的队首新消息在列表尾部追加。
        if self.maxlen == 0:
            return
        if len(self) == self.maxlen:
            if left:
                self._discard(self[-1], 0)
            else:
                self._discard(self[0], -1)
        viewer = row.get("viewer")
        if viewer and row.get("source") == "dy-bot" and (
                row["kind"] == "gift" or row["kind"] == "comment" and not row.get("both_in_web")):
            matches = self.by_viewer.setdefault(viewer, [])
            if left:
                matches.append(row)
            else:
                matches.insert(0, row)

    def appendleft(self, row):
        self._track(row, True)
        super().appendleft(row)

    def append(self, row):
        self._track(row, False)
        super().append(row)

    def extend(self, rows):
        for row in rows:
            self.append(row)

    def extendleft(self, rows):
        for row in rows:
            self.appendleft(row)


def board_history(*, dy):
    """仅抖音推送带有可靠的管理员标识。各栏独立淘汰旧行。"""
    if dy:
        return {kind: DyRows() for kind in ("comment", "gift", "admin")}
    return {kind: deque(maxlen=80) for kind in ("comment", "gift")}


def comment_rows(events):
    """两处共用同一条管理员评论，补图和演唱保护只需处理一次。"""
    return {id(row): row for kind in ("comment", "admin") for row in events.get(kind, ())}.values()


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
