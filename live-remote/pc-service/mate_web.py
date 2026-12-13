"""从主播当前打开的抖音直播网页读取无障碍文字，不接管浏览器、不读取登录信息。"""

import argparse
from collections import OrderedDict
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

from mate_events import Reading, song_candidate


def room_number(address):
    try:
        url = urlsplit(address)
    except ValueError:
        return ""
    if url.scheme != "https" or url.netloc != "live.douyin.com":
        return ""
    match = re.fullmatch(r"/([0-9]{1,24})/?", url.path)
    return match[1] if match else ""


def messages(groups):
    """网页将昵称和正文放在相邻的两个组里，进房提示没有单独的冒号。"""
    for i, (node, header) in enumerate(groups[:-1]):
        if len(header) != 2 or header[1].strip() not in {"：", ":"}:
            continue
        name = header[0].strip()
        body = [part.strip() for part in groups[i + 1][1] if part.strip()]
        if not name or not body:
            continue
        # 礼物组件的动词、名称、乘号、数量分开显示。普通评论即使写了同样的字也不算送礼。
        if body[0] == "送出了" and len(body) > 1:
            if (len(body) == 4 and body[2] in {"×", "x", "X"}
                    and re.fullmatch(r"[1-9][0-9]{0,8}", body[3])):
                yield node, Reading("gift", name, body[1], int(body[3]))
        elif body != ["送出了"]:
            yield node, Reading("comment", name, "".join(body))


class WebFeed:
    """网页节点号只用于去重，不是观众 ID。首屏和重连数据不触发新消息提醒。"""

    def __init__(self):
        self.seen = OrderedDict()
        self.snapshot = True

    def update(self, groups):
        events = []
        for node, row in messages(groups):
            key = node, row.kind, row.name, row.text
            prior = self.seen.get(key)
            if prior is not None and prior >= row.count:
                continue
            self.seen[key] = row.count
            self.seen.move_to_end(key)
            if len(self.seen) > 2048:
                self.seen.popitem(last=False)
            events.append(dict(kind=row.kind, name=row.name, text=row.text,
                               count=row.count - (prior or 0), snapshot=self.snapshot,
                               song=song_candidate(row.text) if row.kind == "comment" else "",
                               source="web", viewer=""))
        self.snapshot = False
        return events


class BrowserRoom:
    """限定当前直播文档。在同一线程使用 UIA 批量缓存，避免逐字跨进程调用。"""

    def __init__(self, room=""):
        import comtypes.client as client

        if room and not re.fullmatch(r"[0-9]{1,24}", room):
            raise ValueError("请填写抖音直播网页链接末尾的房间号")
        self.ua = ua = client.GetModule("UIAutomationCore.dll")
        self.ui = ui = client.CreateObject(ua.CUIAutomation, interface=ua.IUIAutomation)
        self.document = ui.CreatePropertyCondition(ua.UIA_AutomationIdPropertyId, "RootWebArea")
        self.anchor = ui.CreatePropertyCondition(ua.UIA_NamePropertyId, "在线观众")
        self.request = ui.CreateCacheRequest()
        for prop in (ua.UIA_NamePropertyId, ua.UIA_ControlTypePropertyId, ua.UIA_RuntimeIdPropertyId):
            self.request.AddProperty(prop)
        self.request.TreeScope = ua.TreeScope_Element | ua.TreeScope_Descendants
        self.room = room
        self.hwnd = self.page = self.panel = None

    @staticmethod
    def candidates():
        import psutil
        import win32gui
        import win32process

        found = []

        def visit(hwnd, _):
            try:
                if (win32gui.IsWindowVisible(hwnd)
                        and win32gui.GetClassName(hwnd) == "Chrome_WidgetWin_1"
                        and "的抖音直播间 - 抖音直播" in win32gui.GetWindowText(hwnd)):
                    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                    if psutil.Process(pid).name().lower() in {"msedge.exe", "chrome.exe"}:
                        found.append(hwnd)
            except (psutil.Error, win32gui.error):
                pass

        win32gui.EnumWindows(visit, None)
        return found

    def number(self, page):
        return room_number(page.GetCurrentPropertyValue(self.ua.UIA_ValueValuePropertyId) or "")

    def locate(self):
        pages = []
        for hwnd in self.candidates():
            root = self.ui.ElementFromHandle(hwnd)
            page = root.FindFirst(self.ua.TreeScope_Descendants, self.document)
            if not page:
                continue
            number = self.number(page)
            if number and (not self.room or self.room == number):
                pages.append((hwnd, number, page))
        if len(pages) != 1:
            return False
        hwnd, number, page = pages[0]
        anchor = page.FindFirst(self.ua.TreeScope_Descendants, self.anchor)
        if not anchor:
            return False
        self.panel = self.ui.ControlViewWalker.GetParentElement(anchor)
        self.hwnd, self.room, self.page = hwnd, number, page
        return True

    def texts(self, element):
        role = element.CachedControlType
        if role == self.ua.UIA_TextControlTypeId:
            return [element.CachedName or ""]
        if role in (self.ua.UIA_DocumentControlTypeId, self.ua.UIA_ImageControlTypeId,
                    self.ua.UIA_EditControlTypeId):
            return []
        children = element.GetCachedChildren()
        if not children:
            return []
        return [s for i in range(children.Length) for s in self.texts(children.GetElement(i))]

    def snapshot(self):
        if not self.page and not self.locate():
            return None
        if self.hwnd not in self.candidates() or self.number(self.page) != self.room:
            return None
        ua = self.ua
        items = self.panel.FindAllBuildCache(ua.TreeScope_Children, self.ui.CreateTrueCondition(), self.request)
        groups = []
        started = False
        for i in range(items.Length):
            item = items.GetElement(i)
            if item.CachedControlType == ua.UIA_TextControlTypeId and item.CachedName == "在线观众":
                started = True
            if not started:
                continue
            values = self.texts(item)
            if values and values[0].startswith("与大家互动"):
                break
            if item.CachedControlType == ua.UIA_GroupControlTypeId:
                node = item.GetCachedPropertyValue(ua.UIA_RuntimeIdPropertyId)
                groups.append((tuple(node), values))
            else:
                groups.append(((), []))
        # 切换标签、退出房间时拒绝交付跨页读取的结果。
        if not started or self.number(self.page) != self.room:
            return None
        return groups


def listen_file(emit, status, stop, room, path):
    """只读用户指定的 dy-bot 本机输出文件。启动时跳过旧记录，保留尚未写完的半行。"""
    from mate_dy_events import DyEvents
    if not re.fullmatch(r"[0-9]{1,24}", room):
        raise ValueError("读取事件文件需要指定直播网页房间号")
    source = Path(path)
    if source.suffix.lower() != ".jsonl" or not source.is_file():
        raise ValueError("请指定已有的本机 events.jsonl")
    feed = DyEvents(room)
    stat = source.stat()
    last_file, pos = stat.st_ino, stat.st_size
    with source.open("rb") as stream:
        stream.seek(max(0, pos - 1))
        partial = bool(pos and stream.read(1) != b"\n")
    ready = None
    while not stop():
        try:
            stat = source.stat()
            if stat.st_ino != last_file or stat.st_size < pos:
                last_file, pos, partial = stat.st_ino, 0, False
            if stat.st_size > pos:
                with source.open("rb") as stream:
                    stream.seek(pos)
                    while not stop() and (line := stream.readline(1 << 20)):
                        if not line.endswith(b"\n"):
                            if len(line) == 1 << 20:
                                pos, partial = stream.tell(), True
                                continue
                            break
                        pos = stream.tell()
                        if partial:
                            partial = False
                            continue
                        try:
                            event = feed.decode(json.loads(line))
                        except (ValueError, RecursionError):
                            continue
                        if event:
                            emit(event)
            present = True
        except OSError:
            present = False
        if ready != present:
            status({"comment", "gift"} if present else set())
            ready = present
        time.sleep(0.35)


def listen(emit, status, stop, room="", once=False):
    import comtypes
    comtypes.CoInitialize()
    try:
        browser = BrowserRoom(room)
        feed = WebFeed()
        previous = None
        while not stop():
            try:
                groups = browser.snapshot()
            except (comtypes.COMError, OSError):
                groups = None
            connected = groups is not None
            if previous != connected:
                status({"comment", "gift"} if connected else set())
                previous = connected
            if connected:
                for event in feed.update(groups):
                    emit(event)
            else:
                browser.page = browser.panel = None
                feed.snapshot = True
            if once:
                return connected
            time.sleep(0.75 if connected else 1)
    finally:
        comtypes.CoUninitialize()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只读当前抖音直播页，按行输出评论和礼物 JSON")
    parser.add_argument("--room", default="", help="可选，指定网页房间号")
    parser.add_argument("--once", action="store_true", help="仅输出一次当前可见消息")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        ok = listen(lambda e: print(json.dumps(e, ensure_ascii=False), flush=True),
                    lambda keys: print("已连接直播网页" if keys else "等待唯一的直播网页", file=sys.stderr),
                    lambda: False, args.room, args.once)
        if not ok:
            sys.exit(1)
    except KeyboardInterrupt:
        pass
