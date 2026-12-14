"""只读直播伴侣业务日志中的礼物连击结束记录，独立运行时输出本机 JSONL。"""

import hashlib
import json
import os
import sys
from collections import OrderedDict
from pathlib import Path
from threading import Event


def catalog_rows(path=None):
    """只读取本机已有的公开礼物目录，不为直播消息额外联网。"""
    if path is None:
        path = Path(__file__).with_name("gift_cache") / "gifts_catalog.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return []
    return [item for item in data if isinstance(item, dict) and "id" in item
            and isinstance(item.get("name"), str) and item["name"].strip()] if isinstance(data, list) else []


def _tail(stream, pos):
    """用偏移前的一小段校验原文件是否被截断再写长，不保留日志原文。"""
    size = min(pos, 1024)
    stream.seek(pos - size)
    chunk = stream.read(size)
    return hashlib.blake2s(chunk).digest(), bool(chunk and not chunk.endswith(b"\n"))


class GiftTail:
    def __init__(self, log_dir=None, catalog=None):
        self.directory = (Path(log_dir) if log_dir is not None else
                          Path(os.environ["APPDATA"]) / "webcast_mate" / "biz-logs")
        self._names = {str(item["id"]): item["name"].strip()
                       for item in catalog_rows(Path(catalog) if catalog else None)}
        self._salt = os.urandom(32)
        self._seen = OrderedDict()
        self._files = {}
        self._scan(startup=True)

    def parse(self, line: str | bytes) -> dict | None:
        """仅认已结束的礼物组。匿名编号在本实例内稳定，不对外提供原始 ID。"""
        if isinstance(line, bytes):
            if b"[centerConsoleGiftDebug]" not in line or b"repeatEnd" not in line:
                return None
            line = line.decode("utf-8", errors="replace")
        _, marker, body = line.partition("[centerConsoleGiftDebug]")
        if not marker or "repeatEnd" not in body:
            return None
        try:
            data, _ = json.JSONDecoder().raw_decode(body[body.index("{"):])
            if str(data["repeatEnd"]) != "1":
                return None
            gift = str(data["giftId"])
            user, group = data["userId"], data["groupId"]
            if not gift.isdecimal() or not all(
                    type(v) in (int, str) and str(v).strip() for v in (user, group)):
                return None
            viewer = hashlib.blake2s(str(user).encode(), key=self._salt, digest_size=12).hexdigest()
            count = next((int(data[k]) for k in ("totalCount", "repeatCount", "comboCount", "groupCount")
                          if str(data.get(k)).isdecimal() and int(data[k]) > 0), 0)
        except (KeyError, TypeError, ValueError):
            return None
        key = viewer, gift, str(group)
        if not count or key in self._seen:
            return None
        self._seen[key] = None
        if len(self._seen) > 4096:
            self._seen.popitem(last=False)
        return dict(kind="gift", source="log", name="观众 " + viewer[:4], viewer=viewer,
                    text=self._names.get(gift, "礼物 #" + gift), count=count, song="", snapshot=False)

    def poll(self) -> list[dict]:
        """按文件位置增量读取，不持续占用文件句柄，允许客户端正常轮转。"""
        return self._scan(startup=False)

    def watch(self, stop):
        """监听日志目录写入通知。间隔补查，防止文件暂时被独占时漏掉末尾。"""
        import win32con
        import win32event
        import win32file

        flags = (win32con.FILE_NOTIFY_CHANGE_SIZE | win32con.FILE_NOTIFY_CHANGE_FILE_NAME
                 | win32con.FILE_NOTIFY_CHANGE_LAST_WRITE)
        while not stop.is_set():
            change = None
            try:
                change = win32file.FindFirstChangeNotification(str(self.directory), False, flags)
                yield from self.poll()
                idle = 0
                while not stop.is_set():
                    result = win32event.WaitForSingleObject(change, 500)
                    if result == win32event.WAIT_OBJECT_0:
                        win32file.FindNextChangeNotification(change)
                        # 同一批日志常连续写多行，合并短时间内的通知。
                        if stop.wait(0.15):
                            break
                    else:
                        idle += 1
                        if idle < 6:
                            continue
                    idle = 0
                    yield from self.poll()
            except win32file.error:
                yield from self.poll()
                stop.wait(1)
            finally:
                if change is not None:
                    win32file.FindCloseChangeNotification(change)

    def _scan(self, startup):
        events = []
        for path in sorted(self.directory.glob("*.log")):
            try:
                info = path.stat()
                identity = info.st_dev, info.st_ino or path
                stamp = info.st_size, info.st_mtime_ns
                last = self._files.get(identity)
                if last and last[0] == stamp:
                    continue
                if startup:
                    # 即使启动时文件被独占，也先记下起点，解锁后不重放整份日志。
                    self._files[identity] = None, info.st_size, None
                with path.open("rb") as stream:
                    pos = info.st_size if startup else 0
                    if (last and info.st_size >= last[1]
                            and (last[2] is None or _tail(stream, last[1])[0] == last[2])):
                        pos = last[1]
                    digest, discard = _tail(stream, pos)
                    if not startup:
                        # 启动前的半行直接丢弃。新半行留待换行后从行首重读。
                        while line := stream.readline():
                            if not line.endswith(b"\n"):
                                break
                            pos = stream.tell()
                            if not discard and (event := self.parse(line)):
                                events.append(event)
                            discard = False
                        digest, _ = _tail(stream, pos)
                    self._files[identity] = stamp, pos, digest
            except OSError:
                # 正在切换文件或临时被独占时，下次轮询重试。
                continue
        return events


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    tail = GiftTail()
    try:
        for event in tail.watch(Event()):
            print(json.dumps(event, ensure_ascii=False), flush=True)
    except KeyboardInterrupt:
        pass
