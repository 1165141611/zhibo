"""电脑维护待唱顺序，安卓只按版本读取用于兑现点歌的摘要。"""

from dataclasses import dataclass
import json
from secrets import token_hex
from time import monotonic


@dataclass(frozen=True, slots=True)
class RemovePending:
    token: str


def _short_name(name):
    from mate_feed import fragments
    left, parts = 5, []
    for kind, text in fragments(" ".join(name.split()), {}):
        if kind == "emoji":
            parts.append(text)
            left -= 1
        else:
            parts.append(text[:left])
            left -= len(parts[-1])
        if not left:
            break
    return "".join(parts).strip() or "观众"


class PendingSongs:
    """Tk 单写，HTTP 读取发布时的快照。已发布的摘要和歌名元组不再原地修改。"""

    def __init__(self, publish):
        self._publish = publish
        self.inbox = None
        self._snapshot = (token_hex(16), {}, ())
        self._dirty = False
        self._next = 0

    @property
    def version(self):
        return self._snapshot[0]

    def changed(self, row):
        # 令牌标识这份清单的这一次内容，不能按昵称、数组下标或跨场重复的序号删除。
        row["_summary"] = dict(id=token_hex(16), number=row["number"], name=_short_name(row["name"]),
                               time=row["time"], songs=tuple(row["songs"]), truncated=bool(row.get("truncated")))
        self._dirty = True

    def flush(self, ordered, *, force=False):
        if not force and (not self._dirty or monotonic() < self._next):
            return
        items = {}
        for row in ordered:
            item = row["_summary"]
            items[item["id"]] = item
        # 手机发起 GET 到请求到达可能跨越数次更新。只复用近期版本的只读引用，
        # 不保留整份 JSON。移除、切房和清空时同时撤销旧版本的读取资格。
        now = monotonic()
        version, previous, recent = self._snapshot
        recent = () if force or not previous else (
            (version, previous, now + 1), *(entry for entry in recent[:3] if entry[2] > now))
        self._snapshot = (token_hex(16), items, recent)
        self._dirty = False
        self._next = now + .15
        self._publish(self.version)

    def clear(self):
        if self._snapshot[1]:
            self.flush((), force=True)
        self._dirty = False
        self._next = 0

    def read(self, version):
        current, items, recent = self._snapshot
        if current != version:
            for previous, snapshot, expires in recent:
                if previous == version and expires > monotonic():
                    items = snapshot
                    break
            else:
                return None
        return json.dumps(dict(version=version, items=list(items.values())), ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")

    def submit(self, token):
        # 从网页消息同一条队列进入 Tk，避免移除越过刚收到的补歌。
        target = self.inbox
        if (target is None or not isinstance(token, str) or len(token) != 32
                or token not in self._snapshot[1]):
            return False
        target.put(RemovePending(token))
        return True
