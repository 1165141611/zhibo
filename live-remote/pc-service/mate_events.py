"""把按时间从旧到新排列的互动栏识别结果转为增量事件。"""

import re
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher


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
