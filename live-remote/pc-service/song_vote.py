"""场控本机的评论点歌。手机指令和评论在同一个收件队列中排序，只有 Tk 线程计票。"""

from collections import defaultdict
from dataclasses import dataclass
import re
from secrets import token_hex
from time import monotonic
import unicodedata


DEFAULT_GIFT_THRESHOLD = 20
MAX_GIFT_THRESHOLD = 999999999
DEFAULT_EXCLUSIONS = (
    "不听", "不想听", "不想再听", "不要听", "不爱听", "不喜欢", "听腻了",
    "别唱", "别再唱", "不要唱", "不要再唱", "别放", "不要放", "难听",
)


def _key(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def exclusion_terms(words):
    """保留首个写法供编辑和复盘，按与歌名相同的规则匹配。"""
    terms = {}
    for word in words:
        if isinstance(word, str) and (key := _key(word)):
            terms.setdefault(key, word.strip())
    return tuple(terms.items())


_DEFAULT_TERMS = exclusion_terms(DEFAULT_EXCLUSIONS)


@dataclass(frozen=True, slots=True)
class SongMatch:
    title: str = ""
    excluded: str = ""
    counted: bool = False


_NO_SONG = SongMatch()


def ballot(songs):
    """按勾选顺序合并观众看到的同名版本，保留首个版本用于确认入队。"""
    entries = {}
    for mid, name in songs:
        key = _key(name)
        if key:
            entries.setdefault(key, (mid, name))
    return entries


@dataclass(frozen=True)
class VoteCommand:
    action: str
    token: str


class SongVote:
    def __init__(self, publish, schedule):
        self._publish = publish
        self._schedule = schedule
        self.inbox = None
        # 曲库线程只替换整个字典。每轮锁定一份，避免改名、增删歌曲改变已有票数。
        self.catalog = {}
        self._matched_catalog = None
        self.clear()
        self.remote, self.board = self._snapshot()

    def submit(self, action, token):
        """WS 线程只能投递控制指令，歌名、曲目 ID 和票数都由电脑决定。"""
        target = self.inbox
        if (target is None or action not in ("show", "hide", "lock", "reset", "schedule")
                or not isinstance(token, str) or token != self.remote.get("token")):
            return False
        target.put(VoteCommand(action, token))
        return True

    def _reset(self, catalog):
        self._songs = catalog
        # 按歌名分组，每份限额只保存匿名观众和票数，避免每人每曲常驻一个元组和歌名副本。
        self._limits = defaultdict(dict)
        self._counts = {}
        self._total = 0
        self._dirty = False
        self._next_update = 0
        self.locked = self.scheduled = False
        self.hint = ""

    def clear(self):
        self.connected = self.visible = False
        self.round = 0
        # 旧推送可能在开榜或换轮后重发。只记匿名标识，离房时统一释放。
        self._seen_comments = set()
        self._reset({})
        self._changed()

    def _changed(self):
        # 每次控制操作更换令牌。连点、重试或上一轮遗留的指令不能再次清票或入队。
        self._token = token_hex(12)
        self._force = True

    def connect(self, connected):
        if self.connected != connected:
            self.connected = connected
            self._changed()

    def apply(self, command):
        if command.token != self._token:
            return
        action = command.action
        if (action == "show" and not self.round) or (action == "reset" and self.round):
            catalog = self.catalog
            if not self.connected or not catalog:
                return
            self._reset(catalog)
            self.round += 1
            self.visible = True
        elif action == "show" and self.round and not self.visible:
            self.visible = True
        elif action == "hide" and self.visible:
            self.visible = False
        elif action == "lock" and self.visible and self._counts and not self.locked:
            self.locked = True
        elif action == "schedule" and self.visible and self.locked and not self.scheduled:
            winner = min(self._counts, key=self._counts.get)
            mid, title = self._songs[winner]
            self.scheduled = self._schedule(mid, title)
            self.hint = "" if self.scheduled else "榜首曲目已删除或改名，请重新开一轮"
        else:
            return
        self._changed()

    def comment(self, row, *, blocked=False, exclusions=_DEFAULT_TERMS):
        """只识别一次，提醒和复盘共用结果。返回 None 表示快照或重发。"""
        viewer = row.get("viewer")
        message = row.get("_vote_id")
        if row.get("snapshot") or row.get("kind") != "comment":
            return
        if message:
            if message in self._seen_comments:
                return
            self._seen_comments.add(message)
        # 收票期间以本轮锁定歌单为准。关榜、截止及独立看板按当前勾选歌单识别。
        voting = self.connected and self.visible and not self.locked
        catalog = self._songs if voting else self.catalog
        if catalog is not self._matched_catalog:
            # search 取最左匹配。同一位置先试长歌名，避免「晴天娃娃」给「晴天」加票。
            keys = sorted(catalog, key=len, reverse=True)
            self._matcher = re.compile("|".join(map(re.escape, keys))) if keys else None
            self._matched_catalog = catalog
        text = _key(row.get("text", ""))
        match = self._matcher.search(text) if self._matcher else None
        for term, excluded in exclusions:
            if term in text:
                break
        else:
            excluded = ""
        if not match:
            return SongMatch(excluded=excluded) if excluded else _NO_SONG
        key = match.group()
        title = catalog[key][1]
        if blocked or excluded or not voting or not viewer or not message:
            return SongMatch(title, excluded)
        limits = self._limits[key]
        used = limits.get(viewer, 0)
        if used >= 3:
            return SongMatch(title)
        limits[viewer] = used + 1
        # 票多在前，同票时先达到该票数的在前。序号只在真正加票时增长。
        negative, _ = self._counts.get(key, (0, 0))
        self._total += 1
        self._counts[key] = negative - 1, self._total
        self._dirty = True
        return SongMatch(title, counted=True)

    def _snapshot(self):
        top = [dict(title=self._songs[key][1], count=-self._counts[key][0])
               for key in sorted(self._counts, key=self._counts.get)[:5]]
        remote = dict(connected=self.connected, available=bool(self.catalog), visible=self.visible,
                      locked=self.locked, round=self.round, title=top[0]["title"] if top else "",
                      scheduled=self.scheduled, token=self._token, hint=self.hint)
        board = dict(visible=self.visible, locked=self.locked, round=self.round,
                     paused=not self.connected and not self.locked, top=top)
        return remote, board

    def flush(self):
        """控制指令立即生效。连刷时最多每 125 ms 重排一次，空闲轮询也会送出最后一帧。"""
        now = monotonic()
        if (not self._force and bool(self.catalog) == self.remote["available"]
                and (not self._dirty or now < self._next_update)):
            return False
        self._dirty = self._force = False
        self._next_update = now + .125
        remote, board = self._snapshot()
        changed = board != self.board
        if changed or remote != self.remote:
            self.remote, self.board = remote, board
            self._publish(remote, board)
        return changed
