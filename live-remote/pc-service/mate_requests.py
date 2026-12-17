"""按实际礼物行关联后续点歌。仅保存本场需要的清单，不向遥控端传递互动。"""

from collections import defaultdict, deque
from dataclasses import dataclass
import json
from pathlib import Path

from song_vote import DEFAULT_EXCLUSIONS, DEFAULT_GIFT_THRESHOLD, SongVote, ballot, exclusion_terms


@dataclass(slots=True)
class Donor:
    """同一账号的各份清单共享本场累计值，单份清单仍保留自己的礼物金额。"""
    total: int = 0


_IDENTITY_FIELDS = ("badges", "club", "pay_level", "pay_icon", "is_admin", "admin_badge")
# 首次打开看板前还没有字体和栏宽，限量暂存开头，等 Tk 接管后按两行裁剪。
_PENDING_SONGS = 64


@dataclass(frozen=True)
class RequestRules:
    watch: tuple = ()
    exclusions: tuple = exclusion_terms(DEFAULT_EXCLUSIONS)
    threshold: int = DEFAULT_GIFT_THRESHOLD
    display_threshold: int = 0

    def watch_hit(self, text):
        if not self.watch:
            return ""
        folded = text.casefold()
        return next((word for key, word in self.watch if key in folded), "")


class GiftRequests:
    """一人一份当前清单。尚未点歌的礼物不占提醒区，旧清单仍可回看。"""

    def __init__(self, votes, review_factory=None, rules=RequestRules()):
        self.votes = votes
        self.rules = rules
        self._review_factory = review_factory
        self._review = None
        self.rows = deque(maxlen=80)
        self._donors = defaultdict(Donor)
        self._current = {}
        self._sequence = 0

    def clear(self):
        self.votes.clear()
        self.rows.clear()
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
            self._current[viewer].update(count=gift["count"], amount=amount)
        elif amount > (rules or self.rules).threshold:
            gift["_request_started"] = True
            self._sequence += 1
            # 尚未点歌的账号只留关联字段，首次有效点歌时再分配歌曲列表和显示字段。
            self._current[viewer] = dict(
                number=self._sequence, gift_name=gift["text"], count=gift["count"],
                amount=amount, name=gift.get("name", ""),
            )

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
        if "songs" not in entry:
            entry.update(kind="request", donor=self._donors[viewer], songs=[], text="")
        if len(entry["songs"]) >= _PENDING_SONGS and fit_songs is None:
            entry["truncated"] = True
            return entry
        entry["name"] = row.get("name") or entry["name"] or "观众"
        # 只复用本次有效点歌的身份字段。撤掉旧标识，不持有整条评论。
        for key in _IDENTITY_FIELDS:
            if key in row:
                entry[key] = row[key]
            else:
                entry.pop(key, None)
        at_front = bool(self.rows) and self.rows[0] is entry
        if not at_front and entry["songs"]:
            # 同名同歌也分别归档。已滚出提醒区的清单仍可继续追加。
            for i, shown in enumerate(self.rows):
                if shown is entry:
                    del self.rows[i]
                    break
        entry["songs"].append(title)
        if fit_songs is not None:
            # 在本批下一条评论之前确定是否已满，未绘制或刚滚出视野的清单也受限。
            fit_songs(entry)
        if not at_front:
            if len(self.rows) == self.rows.maxlen:
                # 滚出窗口的当前清单仍能追加，下次点歌时再取身份，避免长期保留徽章地址。
                expired = self.rows[-1]
                for key in _IDENTITY_FIELDS:
                    expired.pop(key, None)
                expired.pop("_song_layout", None)
                expired["text"] = ""
            self.rows.appendleft(entry)
        if offset is not None:
            offset["request"] = 0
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
    return GiftRequests(votes, review_factory, protection.rules)
