"""控制台送礼飘屏。网页接收线程只读 generation，开关、合并和发布由 Tk 线程执行。"""

from collections import OrderedDict
from dataclasses import dataclass
import json
from secrets import token_hex
from time import monotonic
import unicodedata


@dataclass(slots=True)
class _Run:
    session: int
    number: int
    count: int = 0
    sent: bool = False


@dataclass(slots=True)
class _Candidate:
    run: _Run
    count: int
    tier: int
    name: str
    gift: str
    image: str | None
    wait_until: float = 0

    @property
    def rank(self):
        return self.tier, self.run.sent


_BATCH_LIMIT = 10
_MAX_WAIT = 8


def _label(value, limit, fallback):
    if not isinstance(value, str):
        return fallback
    text = "".join(c for c in value[:limit] if c in "\u200c\u200d" or
                   unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))
    return text.strip() or fallback


class GiftFly:
    """看板合并行和同一连击共享流水号。只向本机绿幕发送上屏必需字段。"""

    def __init__(self, send, publish):
        self._send = send
        self._publish = publish
        self.enabled = self.connected = False
        self.generation = self._session = self._serial = 0
        self._combos = OrderedDict()
        self._pending = {}
        self._waiting = {}
        self._next = 0
        self._token = token_hex(12)

    @property
    def remote(self):
        return dict(enabled=self.enabled, connected=self.connected, token=self._token)

    def _changed(self, *, save):
        self._token = token_hex(12)
        self._session += 1
        self._combos.clear()
        self._pending.clear()
        self._waiting.clear()
        self._next = 0
        if (save and not self.enabled) or (not save and not self.connected and self.enabled):
            self._send("gift_fly clear")
        self._publish(self.remote, save)

    def set_enabled(self, enabled, *, token=None):
        if type(enabled) is not bool or (token is not None and token != self._token):
            return False
        if enabled == self.enabled:
            return False
        self.enabled = enabled
        self.generation += 1
        self._changed(save=True)
        return True

    def connect(self, connected):
        if connected != self.connected:
            self.connected = connected
            self._changed(save=False)

    def gift(self, row, *, added, threshold, generation):
        if (not self.enabled or not self.connected or generation != self.generation
                or row.get("source") != "dy-bot" or row.get("snapshot")
                or type(added) is not int or added <= 0):
            return
        # 仅累计本次打开后收到的增量。重开时看板上已有的小额礼物仍可能继续合并。
        combo = row.get("_fly_combo")
        # 交错连击重新接上时，已有组优先于当前合并行，避免把甲组增量算给乙组。
        run = self._combos.get(combo) or row.get("_fly_run")
        if run is not None and run.session != self._session:
            run = None
        if run is None:
            self._serial += 1
            run = _Run(self._session, self._serial)
        row["_fly_run"] = run
        if combo is not None:
            self._combos[combo] = run
            self._combos.move_to_end(combo)
            if len(self._combos) > 4096:
                self._combos.popitem(last=False)
        run.count += added
        unit = row.get("unit_price")
        amount = unit * run.count if type(unit) is int and unit > 0 else 0
        if threshold and amount <= threshold:
            return
        # 高峰时先筛选，再处理文字和图标。一个发布周期最多 10 个候选，连击原位替换。
        tier = 2 if amount >= 1000 else 1 if amount >= 100 else 0
        target = self._waiting if run.number in self._waiting else self._pending
        previous = target.get(run.number)
        if previous is None and len(target) >= _BATCH_LIMIT:
            lowest = min(target, key=lambda k: target[k].rank)
            if target[lowest].rank >= (tier, run.sent):
                return
            del target[lowest]
        image = row.get("gift_image")
        if not image and previous:
            image = previous.image  # 连击结束帧可能不再带图
        # 等图过程中门槛可能上调。件数与档位必须同取最后一次达标时的值。
        target[run.number] = _Candidate(run, run.count, tier, row.get("name"), row["text"], image,
                                        previous.wait_until if previous else 0)

    def flush(self, art=None):
        if not self._pending and not self._waiting:
            return
        now = monotonic()
        if now < self._next:
            return
        from mate_art import asset_key
        self._next = now + .08
        # 等图不占下一批新礼物的名额。最多保留一批待图或已就绪但本次未排到的礼物。
        candidates = sorted((*self._waiting.values(), *self._pending.values()), key=lambda c: c.rank, reverse=True)
        self._waiting.clear()
        self._pending.clear()
        batch, sending = [], []
        for candidate in candidates:
            run, image = candidate.run, candidate.image
            if len(batch) >= _BATCH_LIMIT:
                # 高档礼物持续占满时，旧候选不在高峰过后集中补播。
                candidate.wait_until = candidate.wait_until or now + _MAX_WAIT
                if now < candidate.wait_until:
                    self._waiting[run.number] = candidate
                continue
            icon = ""
            if image and not run.sent:
                icon = art.fly_icon(image) if art is not None else asset_key(image)
                if icon is None:
                    # 只等这一组的首图。其他已就绪的组可先发，连击继续原位累加。
                    candidate.wait_until = candidate.wait_until or now + _MAX_WAIT
                    if now < candidate.wait_until:
                        if len(self._waiting) < _BATCH_LIMIT:
                            self._waiting[run.number] = candidate
                        continue
                    icon = ""
            sending.append(run)
            batch.append(dict(id=run.number, count=candidate.count, tier=candidate.tier, update=run.sent,
                              name=_label(candidate.name, 48, "观众"), gift=_label(candidate.gift, 40, "礼物"),
                              icon=icon))
        if not batch:
            return
        accepted = self._send("gift_fly " + json.dumps(batch, ensure_ascii=False, separators=(",", ":")))
        # 写队列暂满时首帧并未投递。后续有新件数时仍能起一条，不会只发找不到对象的更新。
        if accepted is not False:
            for run in sending:
                run.sent = True
