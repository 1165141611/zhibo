"""按实际礼物行关联后续点歌。按达标礼物顺序维护本场待唱，原始互动留在电脑。"""

from bisect import bisect_left
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
import json
from operator import itemgetter
from pathlib import Path

from song_vote import DEFAULT_EXCLUSIONS, DEFAULT_GIFT_THRESHOLD, SongVote, ballot, exclusion_terms


@dataclass(slots=True)
class Donor:
    """同一账号的各份清单共享本场累计值，单份清单仍保留自己的礼物金额。"""
    total: int = 0


_IDENTITY_FIELDS = ("badges", "club", "pay_level", "pay_icon", "is_admin", "admin_badge")
# 首次打开看板前还没有字体和栏宽，限量暂存开头，等 Tk 接管后按两行裁剪。
_PENDING_SONGS = 64
DEFAULT_FLY_THRESHOLD = 20


class RequestRows(deque):
    """看板只绘制队首窗口。总数包含尚未进入窗口的待唱。"""
    total = 0


@dataclass(frozen=True)
class RequestRules:
    watch: tuple = ()
    exclusions: tuple = exclusion_terms(DEFAULT_EXCLUSIONS)
    threshold: int = DEFAULT_GIFT_THRESHOLD
    display_threshold: int = 0
    fly_threshold: int = DEFAULT_FLY_THRESHOLD

    def watch_hit(self, text):
        if not self.watch:
            return ""
        folded = text.casefold()
        return next((word for key, word in self.watch if key in folded), "")


class GiftRequests:
    """一人一份当前清单。尚未点歌的礼物不占提醒区，旧清单仍可回看。"""

    def __init__(self, votes, review_factory=None, rules=RequestRules(), *, pending=None, standalone=False):
        self.votes = votes
        self.pending = pending
        self._standalone = standalone
        self.rules = rules
        self._review_factory = review_factory
        self._review = None
        self.rows = RequestRows(maxlen=80)
        self._ordered = []
        self._donors = defaultdict(Donor)
        self._current = {}
        self._sequence = 0

    def clear(self):
        self.votes.clear()
        self.rows.clear()
        self.rows.total = 0
        self._ordered.clear()
        if self.pending:
            self.pending.clear()
        self._donors.clear()
        self._current.clear()
        self._sequence = 0
        if self._review is not None:
            self._review.close()
            self._review = None

    def gift(self, gift, rules=None, *, added):
        """本场累计只计去重后的新增件数。开单门槛仍看上栏合并后的整行金额。"""
        viewer, unit = gift.get("viewer"), gift.get("unit_price")
        if (not viewer or gift.get("source") != "dy-bot" or gift.get("snapshot")
                or type(unit) is not int or unit <= 0):
            return
        donor = self._donors[viewer]
        donor.total += unit * added
        amount = unit * gift["count"]
        if gift.get("_request_started"):
            # 已兑现的那一行即使又收到连击，也只增加本场累计，不重新开单。
            entry = self._current.get(viewer)
            if entry is not None and entry["number"] == gift["_request_started"]:
                entry.update(count=gift["count"], amount=amount)
        elif amount > (rules or self.rules).threshold:
            self._sequence += 1
            gift["_request_started"] = self._sequence
            # 尚未点歌的账号只留关联字段，首次有效点歌时再分配歌曲列表和显示字段。
            self._current[viewer] = dict(
                number=self._sequence, gift_name=gift["text"], count=gift["count"],
                amount=amount, name=gift.get("name", ""), time=gift.get("time") or datetime.now().strftime("%H:%M"),
            )

    def _insert(self, entry):
        # 首次点歌可以晚于后送礼的人，入列按首次达标的接收序号，精度不依赖显示的分钟。
        index = bisect_left(self._ordered, entry["number"], key=itemgetter("number"))
        self._ordered.insert(index, entry)
        if self._standalone and len(self._ordered) > self.rows.maxlen:
            # 独立看板没有手机移除入口，沿用最近 80 份的滚动窗口。
            expired = self._ordered.pop(0)
            for key in (*_IDENTITY_FIELDS, "_song_layout"):
                expired.pop(key, None)
            expired["text"] = ""
            index = 0
        self.rows.total = len(self._ordered)
        if index < self.rows.maxlen:
            if index == len(self.rows):
                self.rows.append(entry)
            else:
                self._refill()

    def _refill(self):
        self.rows.clear()
        self.rows.extend(self._ordered[:self.rows.maxlen])
        self.rows.total = len(self._ordered)

    def _sync_layout(self):
        # 首次开板或改变栏宽时，绘图可能把之前暂存的曲目裁到两行。
        for row in self.rows:
            shown = row["_summary"]
            if len(row["songs"]) != len(shown["songs"]) or bool(row.get("truncated")) != shown["truncated"]:
                self.pending.changed(row)

    def flush(self):
        if self.pending:
            self._sync_layout()
            self.pending.flush(self._ordered)

    def remove(self, token):
        """只兑现手机刚确认的整份清单。换房、追加、重复确认都不会误删别的单。"""
        if not self.pending:
            return False
        self._sync_layout()
        for i, row in enumerate(self._ordered):
            if row["_summary"]["id"] == token:
                self._ordered.pop(i)
                if self._current.get(row["_owner"]) is row:
                    del self._current[row["_owner"]]
                self._refill()
                self.pending.flush(self._ordered, force=True)
                return True
        # 操作前已有追加但尚在合并发布的间隔内，优先让手机拿到这条更新。
        self.pending.flush(self._ordered, force=True)
        return False

    def _append(self, row, title, offset, fit_songs):
        if row.get("source") != "dy-bot":
            return
        viewer = row.get("viewer")
        entry = self._current.get(viewer)
        if entry is None:
            return
        # 封顶后只保留复盘关联，不再更新清单顺序、身份和滚动位置。
        if entry.get("truncated"):
            return entry
        first = "songs" not in entry
        if first:
            entry.update(kind="request", donor=self._donors[viewer], songs=[], text="", _owner=viewer)
        if len(entry["songs"]) >= _PENDING_SONGS and fit_songs is None:
            entry["truncated"] = True
            if self.pending:
                self.pending.changed(entry)
            return entry
        entry["name"] = row.get("name") or entry["name"] or "观众"
        # 只复用本次有效点歌的身份字段。撤掉旧标识，不持有整条评论。
        for key in _IDENTITY_FIELDS:
            if key in row:
                entry[key] = row[key]
            else:
                entry.pop(key, None)
        entry["songs"].append(title)
        if fit_songs is not None:
            # 在本批下一条评论之前确定是否已满，未绘制或刚滚出视野的清单也受限。
            fit_songs(entry)
        if first:
            self._insert(entry)
        if self.pending:
            self.pending.changed(entry)
        return entry

    def comment(self, row, *, blocked=False, rules=None, offset=None, fit_songs=None):
        """返回是否可加入看板历史。已处理的重发不能恢复旧评论、提示或票数。"""
        rules = rules or self.rules
        match = self.votes.comment(row, blocked=blocked, exclusions=rules.exclusions)
        row.pop("_vote_id", None)
        if match is None:
            return bool(row.get("snapshot")) and not blocked
        entry = None
        if match.excluded or blocked:
            row["song"] = ""  # 过滤后不保留原始的点歌候选。
        elif match.title:
            row["song"] = match.title
            entry = self._append(row, match.title, offset, fit_songs)

        if self._review_factory is None:
            return not blocked
        text = row.get("text", "")
        hit = rules.watch_hit(text)
        if not (match.title or hit or blocked):
            return True
        if self._review is None:
            self._review = self._review_factory()
        categories = []
        if match.title and not blocked:
            categories.append("点歌排除" if match.excluded else "点歌")
        if hit or blocked:
            categories.append("疑似恶意")
        record = {"分类": "、".join(categories), "原评论": text, "歌名": match.title,
                  "排除词": match.excluded, "屏蔽词": hit, "演唱拦截": blocked,
                  "轮次": self.votes.round, "计票": match.counted}
        if entry is not None:
            record.update({"送礼清单": entry["number"], "礼物": entry["gift_name"], "抖币": entry["amount"]})
        self._review.write(record)
        return not blocked


def standalone_requests(settings_file, library_file, review_factory):
    """独立看板只读启动时的本机歌单及词表，不启动服务、曲库扫描或播放器。"""
    import sys
    from mate_stage import SingingProtection

    def read(path):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    player_dir = str(Path(__file__).resolve().parents[2] / "karaoke-player")
    if player_dir not in sys.path:
        sys.path.append(player_dir)
    from song_title import viewer_title

    saved = read(settings_file)
    panel = saved.get("desktop_panel")
    protection = SingingProtection(settings=panel.get("singing_protection") if isinstance(panel, dict) else None)
    manifest = read(library_file)
    selected = saved.get("setlist")
    votes = SongVote(None, None)  # 独立模式只识别歌名，未接入开榜和排歌。
    if isinstance(selected, list):
        votes.catalog = ballot((str(mid), viewer_title(meta["title"])) for mid in selected
                               if isinstance(meta := manifest.get(str(mid)), dict)
                               and isinstance(meta.get("title"), str))
    return GiftRequests(votes, review_factory, protection.rules, standalone=True)
