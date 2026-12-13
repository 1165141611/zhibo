"""把已授权直播伴侣插件收到的 OPEN_LIVE_DATA 回调转为本机互动事件。"""

from collections import OrderedDict
from hashlib import blake2s
from secrets import token_bytes

from mate_events import song_candidate


class OpenFeed:
    """每场直播共用一个实例。gifts 来自 getOpenGiftPools 的 sec_gift_id → gift_name。"""

    def __init__(self, gifts: dict[str, str] | None = None):
        self.gifts = gifts or {}
        self._key = token_bytes(32)
        self._seen = OrderedDict()

    def decode(self, message: dict) -> list[dict]:
        if not isinstance(message, dict) or message.get("eventName") != "OPEN_LIVE_DATA":
            return []
        params = message.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("payload"), list):
            return []
        events = []
        for item in params["payload"]:
            if not isinstance(item, dict):
                continue
            mid = item.get("msg_id")
            if not isinstance(mid, str) or not mid or mid in self._seen:
                continue
            msg = item.get("msg_type_str")
            if msg == "live_comment":
                text = item.get("content")
                if not isinstance(text, str) or not text.strip():
                    continue
                kind, count, song = "comment", 0, song_candidate(text)
            elif msg == "live_gift":
                count = item.get("gift_num")
                if type(count) is not int or count <= 0:
                    continue
                gid = item.get("sec_gift_id")
                text = self.gifts.get(gid) if isinstance(gid, str) else None
                kind, text, song = "gift", text or "礼物", ""
            else:
                continue

            uid, name = item.get("sec_open_id"), item.get("nickname")
            # 缺少用户 ID 时留空，不能仅凭同名认定送礼人。
            viewer = ""
            if isinstance(uid, str) and uid:
                viewer = blake2s(uid.encode(), key=self._key, digest_size=8).hexdigest()
            events.append(dict(kind=kind, name=name if isinstance(name, str) else "",
                               text=text, count=count, song=song, snapshot=False,
                               viewer=viewer, source="open"))
            self._seen[mid] = None
            if len(self._seen) > 4096:
                self._seen.popitem(last=False)
        return events
