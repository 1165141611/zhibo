"""只用合成事件验证进程匹配和摘要脱敏，不依赖本机事件记录。"""
from datetime import datetime
import sys
import unittest
from unittest.mock import Mock, patch

from exit_events import find_exit_event


STARTED = 1_750_000_000.125
FILETIME = int(STARTED * 10_000_000) + 116444736000000000


def event(hang=True, **fields):
    provider, number, key = (("Application Hang", 1002, "StartTime") if hang else
                             ("Application Error", 1000, "ProcessCreationTime"))
    data = {"AppName": "python.exe", "ProcessId": "0x11", key: hex(FILETIME),
            "HangType": "Quiesce", "ModuleName": "tcl86t.dll", "ExceptionCode": "c0000005",
            "AppPath": r"C:\Users\Secret\python.exe", **fields}
    body = "".join(f'<Data Name="{k}">{v}</Data>' for k, v in data.items())
    return f"""<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
    <System><Provider Name="{provider}"/><EventID>{number}</EventID><EventRecordID>88</EventRecordID>
    <Execution ProcessID="17"/><TimeCreated SystemTime="2026-01-02T10:11:12.1234567Z"/></System>
    <EventData>{body}</EventData></Event>"""


class ExitEventsTests(unittest.TestCase):
    def setUp(self):
        self.evt = Mock(EvtQueryChannelPath=1, EvtQueryReverseDirection=0x200, error=OSError)
        self.evt.EvtRender.side_effect = lambda xml, mode: xml
        self.enterContext(patch.dict(sys.modules, win32evtlog=self.evt))

    def test_hang_newest_first(self):
        self.evt.EvtNext.return_value = [event(), event(False)]
        when = datetime.fromisoformat("2026-01-02T10:11:12+00:00").astimezone()
        self.assertEqual(find_exit_event(17, STARTED + 0.5),
                         f"{when:%Y-%m-%d %H:%M:%S} 无响应后被关闭（事件 1002，记录号 88） HangType=Quiesce")
        self.assertEqual(self.evt.EvtQuery.call_args.args[:2], ("Application", 0x201))
        self.evt.EvtQuery.return_value.close.assert_called_once()

    def test_crash_and_incomplete_records(self):
        self.evt.EvtNext.return_value = ["<Event>", event(StartTime=""),
                                         event(False, AppName="PYTHONW.EXE", ProcessId="17")]
        line = find_exit_event(17, STARTED)
        self.assertIn("崩溃（事件 1000，记录号 88） 故障模块=tcl86t.dll 异常码=0xC0000005", line)
        self.assertNotIn("Secret", line)

    def test_never_match_by_pid_or_name_alone(self):
        self.evt.EvtNext.return_value = [
            event(ProcessId="18"), event(AppName="other.exe"), event(StartTime=hex(FILETIME - 10_000_001)),
            event(False, ProcessCreationTime=hex(FILETIME + 20_000_000)),
            event().replace("Application Hang", "Other")]
        self.assertIsNone(find_exit_event(17, STARTED))

    def test_optional_fields_cannot_inject_paths_or_lines(self):
        self.evt.EvtNext.return_value = [event(False, ModuleName=r"C:\Users\Secret", ExceptionCode="x\ny")]
        self.assertTrue(find_exit_event(17, STARTED).endswith("记录号 88）"))

    def test_log_unavailable(self):
        self.evt.EvtQuery.side_effect = PermissionError()
        self.assertIsNone(find_exit_event(17, STARTED))
