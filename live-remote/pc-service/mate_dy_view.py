"""在独立静音窗口接收自己直播间的 dy-bot 事件，只向本地输出匿名化结果。"""

import argparse
import base64
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import subprocess
import sys
import threading
from time import monotonic

from mate_dy_events import DyEvents, sticker_update
from mate_events import board_history

ROOT = Path(__file__).resolve().parent
VIEW = ROOT / "dy_view"


def bundle(room="", *, include_activity=True):
    """把两个上游模块分开封装，避免协议类型 Response 覆盖浏览器同名类型。"""
    if room != "":
        DyEvents(room)  # 指定房间时只允许纯数字
    def source(file):
        return (VIEW / file).read_text(encoding="utf-8").replace("export ", "")

    protocol = source("vendor/protobuf.js")
    decoder = source("vendor/douyin.js").replace(
        "import { decodeMessage, toBytes, isGzip, gunzip } from './protobuf.js';", "")
    return "\n".join((
        "(() => {", "'use strict';",
        "if (window !== window.top || location.origin !== 'https://live.douyin.com') return;",
        "const room = location.pathname.match(/^\\/([0-9]{1,24})\\/?$/)?.[1];",
        "if (!room" + (" || room !== '" + room + "'" if room else "") + ") return;",
        "const inRoom = () => window === window.top && location.origin === 'https://live.douyin.com'"
        " && location.pathname.replace(/\\/$/,'') === '/' + room;",
        "if (!inRoom()) return;",
        "const includeActivity = " + ("true" if include_activity else "false") + ";",
        "const notify = value => {if(inRoom()) window.chrome.webview.postMessage(value);};",
        "const {decodeMessage,toBytes,isGzip,gunzip}=(() => {", protocol,
        "return {decodeMessage,toBytes,isGzip,gunzip};})();",
        "const decodeFrame=(() => {", decoder, "return decodeFrame;})();",
        source("receive.js"), "notify({status:'ready'});", "})();"))


def previous_gifts(feed, since):
    """仅显式核对时扫描本机最新日志的指定时间段，结果不保存原 ID。"""
    directory = Path(os.environ["APPDATA"]) / "webcast_mate" / "biz-logs"
    latest = max(directory.glob("*.log"), key=lambda f: f.stat().st_mtime, default=None)
    records = {}
    if latest:
        with latest.open("rb") as data:
            for line in data:
                if (b"[centerConsoleGiftDebug]" not in line or b'"repeatEnd"' not in line
                        or line[1:20] < since.encode("ascii")):
                    continue
                try:
                    entry = json.JSONDecoder().raw_decode(line[line.index(b"{"):].decode())[0]
                    user = feed.viewer_id(entry["userId"])
                    if user and str(entry["repeatEnd"]) == "1":
                        records.setdefault(user, set()).add((entry["giftId"], entry["groupId"]))
                except (ValueError, KeyError, TypeError):
                    continue
    return {key: len(rows) for key, rows in records.items()}


class RoomFeed:
    """仅保留本次窗口内的匿名观众标识。核对日志和网页推送使用同一临时密钥。"""

    def __init__(self, room, compare_since=None, *, diagnostics=True):
        self.feed = DyEvents(room)
        self.known = previous_gifts(self.feed, compare_since) if compare_since else None
        # 只有命令行核对需要双向交集。看板不再为每个发言者常驻一份身份记录。
        self.types = {"gift": set(), "comment": set()} if diagnostics else None

    def event(self, item):
        event = self.feed.decode(dict(source="dy-live-companion", kind="event",
                                      room={"url": "https://live.douyin.com/" + self.feed.room},
                                      event=item))
        if not event:
            return None
        if event["kind"] in ("like", "follow"):
            return event
        ident = event["viewer"]
        if self.known is not None:
            event["prior_gift_groups"] = self.known.get(ident, 0)
        if self.types is not None:
            if ident:
                self.types[event["kind"]].add(ident)
            event["both_in_web"] = bool(ident and ident in self.types["gift"] and ident in self.types["comment"])
        return event


class HostMessages:
    """只信任宿主根据顶层地址确定的房间，切房时更换匿名密钥和去重记录。"""

    def __init__(self, room, emit, status, compare_since=None, *, update_images=False):
        self.requested = room
        self.emit = emit
        self.status = status
        self.since = compare_since
        self.update_images = update_images
        if update_images:
            from mate_palette import StickerPalette
            self.palette = StickerPalette()
        self.stream = None
        if room:
            self._enter(room)

    def warm(self):
        if self.update_images and (icons := self.palette.restore()):
            self.emit(dict(kind="palette", emotes=icons))

    def _enter(self, number):
        if self.stream and self.stream.feed.room == number:
            return
        if self.stream:
            self.status("reset")
        self.stream = RoomFeed(number, self.since, diagnostics=not self.update_images)
        if self.stream.known is not None:
            known = self.stream.known
            self.status(f"先前日志共 {sum(known.values())} 组礼物，{len(known)} 个送礼账号")
        self.status("room")

    def accept(self, obj):
        if not isinstance(obj, dict):
            return
        if obj.get("status") == "room" and set(obj) == {"status", "room"}:
            number = obj["room"]
            if (isinstance(number, str) and re.fullmatch("[0-9]{1,24}", number)
                    and (not self.requested or self.requested == number)):
                self._enter(number)
            else:
                self.accept({"status": "profile"})
            return
        if len(obj) != 1:
            return
        flag = obj.get("status")
        if flag in ("profile", "not_in_room"):
            if self.stream:
                self.stream = None
                self.status("reset")
            self.status(flag)
        elif flag in ("init_error", "close_board") or (self.stream and flag in (
                "ready", "connected", "disconnected", "page", "decode_error", "board")):
            self.status(flag)
        elif self.stream and self.update_images and "palette" in obj:
            if icons := self.palette.consume(obj["palette"]):
                self.emit(dict(kind="palette", emotes=icons))
        elif self.stream and "event" in obj:
            item = obj["event"]
            if isinstance(item, dict) and item.get("type") == "online":
                count = item.get("count")
                if self.update_images and type(count) is int and 0 <= count <= 2**31 - 1:
                    self.emit(dict(kind="online", count=count))
                return
            if self.update_images and (update := sticker_update(obj["event"])):
                self.emit(update)
                return
            event = self.stream.event(obj["event"])
            if event:
                if not self.update_images and event["kind"] in ("like", "follow"):
                    return  # 保持命令行已有的两类事件约定
                if self.update_images and event["kind"] == "comment":
                    from mate_palette import attach_emotes
                    # 复用本场密钥匿名化消息 ID，计票时可去除超出短期重发窗口的旧消息。
                    # 保留 8 字节摘要即可，无需为每条评论长期持有十六进制字符串。
                    event["_vote_id"] = bytes.fromhex(self.stream.feed.viewer_id(item.get("id")))
                    attach_emotes(event, self.palette.items)
                if self.update_images and event["kind"] == "gift":
                    # 独立模式等用户打开看板时可能已积攒多条消息，按接收时间判断是否相邻。
                    event["_gift_at"] = monotonic()
                    event["_fly_combo"] = self.stream.feed.combo_serial
                self.emit(event)


def _control_window(pipe, stopped, commands):
    """只发送操作名称。关闭管道会通知宿主自行退出。"""
    try:
        if commands is None:
            stopped.wait()
        else:
            while not stopped.is_set():
                try:
                    command = commands.get(timeout=0.15)
                except Empty:
                    continue
                if command in ("show", "profile", "refresh", "board", "board_open", "board_closed"):
                    pipe.write(command.encode("ascii") + b"\n")
                    pipe.flush()
    except (OSError, ValueError):
        pass  # 用户已关闭网页
    finally:
        pipe.close()


def listen(room, emit, status, compare_since=None, *, board_stop=None, commands=None):
    from dy_view.build import build

    stream = HostMessages(room, emit, status, compare_since, update_images=board_stop is not None)
    stream.warm()
    cmd = [str(build()), room or "--self"]
    if board_stop is not None and board_stop.is_set():
        return
    if board_stop is not None:
        cmd.append("--board")
    script = bundle(room, include_activity=board_stop is not None)
    code = base64.b64encode(script.encode("utf-8")) + b"\n"
    # 托盘进程已 FreeConsole，继承它的标准错误句柄可能触发 WinError 6。
    # 宿主状态和启动错误都由标准输出管道返回。
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as host:
        try:
            host.stdin.write(code)
            host.stdin.flush()
            if board_stop is not None:
                threading.Thread(target=_control_window, args=(host.stdin, board_stop, commands),
                                 daemon=True, name="dy-window-commands").start()
            for raw in host.stdout:
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                stream.accept(obj)
        finally:
            host.stdin.close()
            if host.poll() is None and not host.stdout.closed:
                try:
                    host.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    host.terminate()


class BoardSession:
    """网页登录完成、主播主动点击按钮后才打开全屏。事件只在内存队列中传递。"""

    def __init__(self, room, *, requests=None):
        self.room = room
        self.queue = SimpleQueue()
        self.commands = SimpleQueue()
        self.stop = threading.Event()
        self.start_board = threading.Event()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.error = None
        self.requests = requests
        self._history = self._new_history()
        self._online = None
        self._waiting_status = None
        self._warm_icons = {}

    def _new_history(self):
        history = board_history(dy=True)
        if self.requests is not None:
            history["request"] = self.requests.rows
        return history

    def _emit(self, msg):
        # 首次点击前只有接收线程写历史，避免在等候期间积压整场互动。
        if self._history is None:
            self.queue.put(msg)
        elif msg["kind"] == "online":
            self._online = msg["count"]
        else:
            from mate_monitor import record_standalone_event
            record_standalone_event(self._history, msg, self.requests)
            if msg["kind"] == "palette":
                # 同一表情只预热最新签名。目录更新时优先保留刚收到的条目。
                from mate_palette import _LIMIT as palette_limit
                for name, url in msg["emotes"].items():
                    self._warm_icons.pop(name, None)
                    self._warm_icons[name] = url
                while len(self._warm_icons) > palette_limit:
                    del self._warm_icons[next(iter(self._warm_icons))]

    def _connection(self, message):
        if self._history is None:
            self.queue.put(message)
        else:
            self._waiting_status = message

    def _status(self, state):
        if state in ("reset", "profile", "ready", "disconnected", "not_in_room"):
            self._online = None
        if state == "board":
            # 后续互动和换房都排在交接之后。接收线程不再修改已交给 Tk 的历史。
            if self._history is not None:
                if self._waiting_status is not None:
                    self.queue.put(self._waiting_status)
                    self._waiting_status = None
                if self._warm_icons:
                    self.queue.put(dict(kind="palette", emotes=self._warm_icons))
                    self._warm_icons = {}
                if any(self._history.values()) or self._online is not None:
                    self.queue.put(dict(kind="history", rows=self._history, online=self._online))
                self._history = None
            self.commands.put("board_open")
            self.start_board.set()
        elif state == "close_board" and self.start_board.is_set():
            # 独立模式与 Esc 一致，关闭看板时也结束网页会话。
            self.stop.set()
        elif state == "reset":
            if self._history is not None:
                if self.requests is not None:
                    self.requests.clear()
                self._history = self._new_history()
                self._waiting_status = None
                self._warm_icons.clear()
            else:
                self.queue.put({"kind": "reset"})
        elif state == "profile":
            self._connection("开播后刷新个人主页，点击头像进入直播间。")
        elif state == "connected":
            self._connection({"gift", "comment"})
        elif state in ("ready", "disconnected", "not_in_room"):
            self._connection("等待互动推送，请检查独立窗口是否已登录本场直播。")
        elif state == "init_error":
            self.error = RuntimeError("独立窗口初始化失败，请检查 Microsoft Edge WebView2 运行时。")
            self.stop.set()
            self.start_board.set()

    def _run(self):
        try:
            listen(self.room, self._emit, self._status, board_stop=self.stop, commands=self.commands)
        except Exception as error:
            self.error = error
        finally:
            self.queue.put(None)
            self.stop.set()
            self.start_board.set()

    def open(self):
        self.worker.start()
        try:
            while not self.start_board.wait(0.25):
                pass
            if self.error:
                raise self.error
            return not self.stop.is_set()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.stop.set()
        self.worker.join(timeout=4)
        if self.requests is not None and not self.worker.is_alive():
            self.requests.clear()


def console_event(event):
    """本机 JSON 行只输出约定的互动字段，图片地址及其临时签名仅用于绘图。"""
    keys = ("kind", "viewer", "name", "text", "count", "song", "snapshot", "source",
            "both_in_web", "prior_gift_groups", "pay_level")
    row = {key: event[key] for key in keys if key in event}
    if "club" in event:
        row["club"] = {key: event["club"][key] for key in ("level", "name") if key in event["club"]}
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="独立只读直播页，关闭窗口停止，不写原始事件文件")
    parser.add_argument("room", nargs="?", default="", help="默认打开个人主页，可指定直播间网页房间号")
    parser.add_argument("--compare-since", help="核对最新日志从本地 YYYY-MM-DDTHH:MM:SS 起的礼物")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if args.compare_since:
        from datetime import datetime
        datetime.strptime(args.compare_since, "%Y-%m-%dT%H:%M:%S")
    try:
        listen(args.room,
               lambda item: print(json.dumps(console_event(item), ensure_ascii=False), flush=True),
               lambda state: print(state, file=sys.stderr, flush=True), args.compare_since)
    except KeyboardInterrupt:
        pass
