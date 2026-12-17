"""日志接管和硬退出都在临时目录里的独立进程测试，不运行正式服务。"""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import server


class LogTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.folder / "server.log"
        self.marker = self.folder / "server.running.json"

    def execute(self, script, code=0, setup=""):
        program = """
import os, sys, threading, time, logging
from pathlib import Path
import service_log
folder = Path(sys.argv[1])
session = service_log.ServiceLog(folder)
""" + textwrap.dedent(setup) + "\nsession.install()\n" + textwrap.dedent(script)
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", program, str(self.folder)],
                                cwd=Path(server.__file__).parent, capture_output=True,
                                text=True, encoding="utf-8", timeout=12)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_immediate_writes_and_clean_exit_before_hard_stop(self):
        result = self.execute("""
            print("启动提示")
            session.detach_console()
            session.track(time.time())
            print("本机", "中文日志")
            sys.stderr.write("错误输出")
            sys.stderr.flush()
            logging.getLogger("mate_stage").warning("场控警告")
            assert "场控警告" in (folder / "server.log").read_text(encoding="utf-8")
            session.finish("用户确认托盘退出")
            session.finish("托盘消息循环意外结束")
            os._exit(0)
        """)
        self.assertIn("启动提示", result.stdout)
        self.assertNotIn("本机", result.stdout)
        text = self.log.read_text(encoding="utf-8")
        self.assertRegex(text, r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} \[PID=\d+ MainThread\]")
        self.assertIn("本机 中文日志", text)
        self.assertIn("错误输出", text)
        self.assertEqual(text.count("服务退出 原因="), 1)
        self.assertIn("用户确认托盘退出", text)
        self.assertFalse(self.marker.exists())

    def test_pythonw_exceptions_are_recorded_with_stacks(self):
        self.execute("""
            import asyncio, tkinter, faulthandler
            session.track(time.time())
            assert faulthandler.is_enabled()
            def fail():
                raise RuntimeError("线程测试")
            t = threading.Thread(target=fail, name="测试线程")
            t.start()
            t.join()
            root = tkinter.Tcl()
            root.report_callback_exception = service_log.tk_exception
            root.after(0, fail)
            root.eval("update")
            async def run():
                loop = asyncio.get_running_loop()
                loop.set_exception_handler(service_log.async_exception)
                loop.call_soon(fail)
                await asyncio.sleep(0)
            asyncio.run(run())
            raise ValueError("主线程测试")
        """, code=1, setup="sys.stdout = sys.stderr = None")
        text = self.log.read_text(encoding="utf-8")
        for value in ("测试线程", "后台线程意外结束", "Tk 界面回调异常", "异步任务异常",
                      "ValueError: 主线程测试", "原因=未处理异常 ValueError"):
            self.assertIn(value, text)
        self.assertGreaterEqual(text.count("Traceback (most recent call last)"), 4)
        self.assertFalse(self.marker.exists())
        self.assertIn("PID=", (self.folder / "server-fault.log").read_text(encoding="utf-8"))

    def test_interrupted_session_survives_duplicate_start_and_is_checked_once(self):
        self.execute("""
            service_log.HEARTBEAT_SECONDS = 0.02
            session.track(123.5)
            for _ in range(200):
                if "心跳" in (folder / "server.log").read_text(encoding="utf-8"):
                    os._exit(23)
                time.sleep(0.01)
        """, code=23)
        prior = json.loads(self.marker.read_text(encoding="utf-8"))
        self.execute('session.finish("端口已占用")')
        self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8")), prior)
        self.execute(f"""
            import exit_events
            def lookup(pid, started):
                assert (pid, started) == ({prior['pid']}, 123.5)
                return '模拟事件 1002'
            exit_events.find_exit_event = lookup
            session.track(time.time())
            for _ in range(200):
                if "模拟事件 1002" in (folder / "server.log").read_text(encoding="utf-8"):
                    break
                time.sleep(0.01)
            session.finish("结束测试")
        """)
        self.assertFalse(self.marker.exists())
        text = self.log.read_text(encoding="utf-8")
        self.assertEqual(text.count("上次服务未记录退出原因"), 1)
        self.assertIn("最后存活=", text)
        self.assertIn("模拟事件 1002", text)

    def test_child_stderr_and_exit_code_without_stdout_payload(self):
        self.execute("""
            import subprocess
            program = "import sys; print(sys.argv[1]); raise RuntimeError('oops')"
            child = subprocess.Popen([sys.executable, "-c", program, "PRIVATE"],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            reader = service_log.watch_child(child, "TEST", lambda: False)
            assert child.stdout.read().strip() == "PRIVATE"
            reader.join(4)
            assert not reader.is_alive()
        """)
        text = self.log.read_text(encoding="utf-8")
        self.assertIn("RuntimeError: oops", text)
        self.assertIn("退出码=1 (0x00000001)", text)
        self.assertNotIn("PRIVATE", text)

    def test_rotation_and_redaction(self):
        self.log.write_bytes(b"x" * (5 * 1024**2))
        self.execute("""
            try:
                raise ValueError("https://test.invalid/?signature=TOPSECRET")
            except ValueError:
                logging.exception("Cookie: TOPSECRET")
            print("访问https://test.invalid/?signature=TOPSECRET")
            print("请求Cookie：TOPSECRET")
            print("请求Authorization: Bearer TOPSECRET")
            sys.stderr.write("Cookie: " + "x" * 9000)
            sys.stderr.write("TOPSECRET\\n下一行\\n")
            session.finish("正常")
        """)
        self.assertTrue((self.folder / "server.log.1").is_file())
        text = self.log.read_text(encoding="utf-8")
        self.assertNotIn("TOPSECRET", text)
        self.assertIn("ValueError", text)
        self.assertIn("下一行", text)

    def test_unwritable_directory_does_not_recurse(self):
        self.execute("""
            session.detach_console()
            print("无文件")
            logging.warning("不可写")
            session.finish("退出")
        """, setup='session.directory = folder / "missing"')


class EntryPointTests(unittest.TestCase):
    def test_exit_stops_stage_on_ui_thread_before_final_review_flush(self):
        calls = []
        panel = Mock()
        panel.close_stage.side_effect = lambda: calls.append("stage")
        with patch.multiple(server, _desktop_panel=panel, _ui_thread=Mock(),
                            _ui_post=Mock(side_effect=lambda fn: fn())), \
                patch("mate_review.close_review_logs", side_effect=lambda: calls.append("log")):
            server._finish_stage_before_exit()
            server._ui_post.assert_called_once()
            self.assertEqual(calls, ["stage", "log"])

    def test_desktop_shortcut_expands_panel_even_when_last_hidden(self):
        # 截获托盘初始化，不创建真实图标和音频线程。
        tray = Mock()
        tray.Icon.return_value._message_handlers = {}
        tray.Icon.return_value.run.side_effect = lambda setup: setup(tray.Icon.return_value)
        request = Mock()
        with patch.dict(sys.modules, pystray=tray), patch.object(server.app_icon, "tray_image"), \
                patch.multiple(server, _desktop_preferences={"visible": False}, _desktop_remote={},
                               _tray_icon=None, _tray_hwnd=None, _start_ui_thread=Mock(),
                               _request_desktop_panel=request):
            server.run_tray("")
            request.assert_not_called()
            server.run_tray("", open_panel=True)
            request.assert_called_once_with(activate=True)
            request.reset_mock()
            server.run_tray("", open_stage=True)
            request.assert_called_once_with(open_stage=True)

    def test_untrusted_command_does_not_appear_in_traceback(self):
        ws = Mock(receive_text=AsyncMock(side_effect=['{"cmd":"bgm_vol","value":"PRIVATE"}', EOFError]))
        with self.assertLogs("server", "ERROR") as logs, self.assertRaises(EOFError):
            asyncio.run(server._receive_commands(ws))
        self.assertIn("_handle_cmd", logs.output[0])
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("PRIVATE", logs.output[0])

    def test_windows_request_can_be_cancelled(self):
        with patch.object(server, "_session") as session:
            self.assertEqual(server._windows_close_request(0, 1), 1)
            server._windows_close_result(0, 1)
            session.finish.assert_not_called()
            server._windows_close_result(1, 1)
            self.assertIn("Windows 确认关闭应用", session.finish.call_args.args[0])

    def test_busy_port_does_not_track_or_start_devices(self):
        with patch.object(server, "_session") as session, patch.object(server, "_port_in_use", return_value=True), \
                patch.object(server, "_reserve_server") as reserve, \
                patch.object(server.ctypes.windll.user32, "MessageBoxW"), patch.object(server, "_start_studio") as studio, \
                patch.object(sys, "argv", ["server.py", "--headless"]), self.assertLogs("server", "WARNING"):
            self.assertIn("端口", server.main())
            reserve.assert_not_called()
            session.track.assert_not_called()
            studio.assert_not_called()

    def test_duplicate_start_before_port_listens_does_not_touch_devices_or_marker(self):
        # 专用的内核对象名，不探测真实端口，也不占用服务的互斥量。
        port = -uuid4().int
        self.enterContext(patch.object(server, "_server_mutex", None))
        self.assertTrue(server._reserve_server(port))
        first = server._server_mutex
        with patch.object(server.config, "PORT", port), patch.object(server, "_port_in_use", return_value=False), \
                patch.object(server.ctypes.windll.user32, "MessageBoxW") as notify, \
                patch.object(server, "_session") as session, \
                patch.object(server, "_restore_persist", side_effect=AssertionError) as restore, \
                patch.object(sys, "argv", ["server.py", "--headless"]), self.assertLogs("server", "WARNING"):
            self.assertIn("已有服务", server.main())
            notify.assert_called_once()
            session.track.assert_not_called()
            restore.assert_not_called()
            self.assertIs(server._server_mutex, first)
        first.Close()
        self.assertTrue(server._reserve_server(port))
        server._server_mutex.Close()
