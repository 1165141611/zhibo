"""只读核对 Windows 应用程序日志，给异常中断的电脑服务补充退出线索。"""
from contextlib import closing
from datetime import datetime
import re
from xml.etree import ElementTree


_QUERY = ("*[System[(EventID=1002 and Provider[@Name='Application Hang']) or "
          "(EventID=1000 and Provider[@Name='Application Error'])]]")


def _summary(xml, pid, started):
    root = ElementTree.fromstring(xml)
    system = root.find("{*}System")
    event_id = system.findtext("{*}EventID")
    provider = system.find("{*}Provider").get("Name")
    if (event_id, provider) == ("1002", "Application Hang"):
        kind, start_key = "无响应后被关闭", "StartTime"
    elif (event_id, provider) == ("1000", "Application Error"):
        kind, start_key = "崩溃", "ProcessCreationTime"
    else:
        return None

    # System/Execution 指向记录事件的进程。出错程序的 PID 和创建时间在 EventData。
    data = {d.get("Name"): d.text or "" for d in root.findall("{*}EventData/{*}Data")}
    if data["AppName"].lower() not in ("python.exe", "pythonw.exe") or int(data["ProcessId"], 0) != pid:
        return None
    # Windows FILETIME 从 1601 年起按 100 ns 计数。光比对 PID 可能碰上进程号复用。
    created = int(data[start_key], 0) - 116444736000000000
    if abs(created - round(started * 10_000_000)) > 10_000_000:
        return None

    when = datetime.fromisoformat(system.find("{*}TimeCreated").get("SystemTime")).astimezone()
    record = int(system.findtext("{*}EventRecordID"))
    result = f"{when:%Y-%m-%d %H:%M:%S} {kind}（事件 {event_id}，记录号 {record}）"
    # 只输出诊断字段，跳过可能包含本机路径、用户名或换行的内容。
    if event_id == "1002":
        hang = data.get("HangType", "")
        if re.fullmatch(r"[a-zA-Z0-9_ .-]{1,80}", hang):
            result += f" HangType={hang}"
    else:
        module = data.get("ModuleName", "")
        code = data.get("ExceptionCode", "")
        if re.fullmatch(r"[\w .+-]{1,100}", module):
            result += f" 故障模块={module}"
        if re.fullmatch(r"(?:0[xX])?[\da-fA-F]{1,8}", code):
            result += f" 异常码=0x{int(code, 16):08X}"
    return result


def find_exit_event(pid: int, started: float) -> str | None:
    """按进程号和创建时间（Unix 秒）查最新一批崩溃、挂起记录，查不到时不推断原因。"""
    try:
        import win32evtlog as evt
    except ImportError:
        return None
    flags = evt.EvtQueryChannelPath | evt.EvtQueryReverseDirection
    try:
        with closing(evt.EvtQuery("Application", flags, _QUERY)) as query:
            for event in evt.EvtNext(query, 64, 1000, 0):
                try:
                    result = _summary(evt.EvtRender(event, evt.EvtRenderEventXml), pid, started)
                except (evt.error, ElementTree.ParseError, AttributeError, KeyError, TypeError,
                        ValueError, OverflowError, OSError):
                    continue  # 缺字段、旧版事件或个别损坏记录不影响下一条。
                if result:
                    return result
    except (evt.error, OSError):
        pass  # 无权读取或日志服务不可用时不影响启动。
    return None
