"""独立启动回归。模拟 Explorer、进程及监听端口，不操作真实桌面。"""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import launch_desktop as launcher


class ExplorerTests(unittest.TestCase):
    def test_dispatch_uses_the_desktop_window_application(self):
        # 避免退回到直接调用新建 Shell.Application 的 ShellExecute。
        shell = Mock()
        desktop = Mock()

        def find_window(location, root, kind, hwnd, flags):
            self.assertEqual(kind, launcher.shellcon.SWC_DESKTOP)
            self.assertEqual(flags, launcher.shellcon.SWFO_NEEDDISPATCH)
            hwnd.value = 88
            return desktop

        shell.Windows.return_value.FindWindowSW.side_effect = find_window
        with patch.object(launcher, "Dispatch", return_value=shell), \
                patch.object(launcher.win32process, "GetWindowThreadProcessId", return_value=(11, 1200)) as owner, \
                patch.object(launcher.psutil, "Process") as proc:
            proc.return_value.exe.return_value = str(Path(launcher.os.environ["SystemRoot"]) / "explorer.exe")
            self.assertEqual(launcher._desktop(), (desktop.Document.Application, 1200))
            owner.assert_called_once_with(88)
            proc.return_value.exe.return_value = r"C:\其他程序.exe"
            with self.assertRaises(RuntimeError):
                launcher._desktop()


class DesktopLaunchTests(unittest.TestCase):
    def setUp(self):
        self.server = Path(r"C:\直播 工具\pc-service\server.py")
        self.pythonw = Path(r"C:\Python 环境\pythonw.exe")
        self.app = Mock(spec=["ShellExecute"])
        self.desktop = Mock(return_value=(self.app, 1200))
        self.listener = Mock(side_effect=[None, 3456])
        self.verify = Mock(return_value=None)
        self.enterContext(patch.multiple(
            launcher, SERVER=self.server, windowed_python=Mock(return_value=self.pythonw),
            _desktop=self.desktop, _listener=self.listener, _verify=self.verify,
        ))
        self.popen = self.enterContext(patch("subprocess.Popen"))
        self.enterContext(patch("builtins.print"))

    def check_launch(self, options):
        self.app.ShellExecute.assert_called_once_with(
            str(self.pythonw), f'"{self.server}" {options}', str(self.server.parent), "open", 1)
        self.verify.assert_called_once_with(3456, 1200, self.pythonw)
        self.popen.assert_not_called()

    def test_default_opens_panel_with_spaces_in_paths(self):
        self.assertEqual(launcher.launch(), 3456)
        self.check_launch("--open-panel")

    def test_stage_with_paused_song(self):
        launcher.launch(open_stage=True, resume_paused=("song 01", "32819"))
        self.check_launch('--open-stage --resume-paused "song 01" 32819')

    def test_existing_listener_prevents_duplicate(self):
        self.listener.side_effect = [7890]
        with self.assertRaises(RuntimeError):
            launcher.launch()
        self.app.ShellExecute.assert_not_called()
        self.popen.assert_not_called()

    def test_desktop_unavailable_does_not_fall_back_to_local_process(self):
        self.desktop.side_effect = RuntimeError("资源管理器不可用")
        with self.assertRaises(RuntimeError):
            launcher.launch()
        self.app.ShellExecute.assert_not_called()
        self.popen.assert_not_called()

    def test_failed_verification_does_not_retry_launch(self):
        self.verify.side_effect = RuntimeError("端口由其他进程占用")
        with self.assertRaises(RuntimeError):
            launcher.launch()
        self.check_launch("--open-panel")

    def test_timeout_does_not_start_a_second_service(self):
        with patch.object(launcher.time, "monotonic", side_effect=[0, 31]), self.assertRaises(RuntimeError):
            launcher.launch()
        self.app.ShellExecute.assert_called_once()
        self.verify.assert_not_called()
        self.popen.assert_not_called()


class ProcessOwnerTests(unittest.TestCase):
    def setUp(self):
        self.pythonw = Path(r"C:\Python 环境\pythonw.exe")
        self.proc = self.enterContext(patch.object(launcher.psutil, "Process")).return_value
        self.proc.name.return_value = "pythonw.exe"
        self.proc.exe.return_value = str(self.pythonw)
        self.proc.cmdline.return_value = [str(self.pythonw), str(launcher.SERVER), "--open-panel"]
        self.proc.parent.return_value = Mock(pid=1200)

    def test_direct_explorer_child_or_virtualenv_redirect(self):
        launcher._verify(3456, 1200, self.pythonw)
        venv = launcher.SERVER.parent / ".venv" / "Scripts" / "pythonw.exe"
        redirect = Mock(pid=2345)
        redirect.exe.return_value = str(venv)
        redirect.parent.return_value = self.proc.parent.return_value
        self.proc.parent.return_value = redirect
        launcher._verify(3456, 1200, venv)

    def test_other_interpreter_rejected(self):
        self.proc.exe.return_value = r"C:\其他环境\pythonw.exe"
        with self.assertRaises(RuntimeError):
            launcher._verify(3456, 1200, self.pythonw)

    def test_other_script_or_unrelated_parent_rejected(self):
        self.proc.cmdline.return_value[1] = r"C:\其他项目\server.py"
        with self.assertRaises(RuntimeError):
            launcher._verify(3456, 1200, self.pythonw)
        self.proc.cmdline.return_value[1] = str(launcher.SERVER)
        self.proc.parent.return_value = Mock(pid=8888)
        self.proc.parent.return_value.exe.return_value = r"C:\其他程序.exe"
        with self.assertRaises(RuntimeError):
            launcher._verify(3456, 1200, self.pythonw)
