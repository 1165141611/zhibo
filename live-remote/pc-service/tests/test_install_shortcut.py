"""只在临时目录读写 Windows 快捷方式，用合成脚本及图片代替真实服务和托盘图标。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import win32event

import install_shortcut as shortcut


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desktop = root / "桌面"
        self.desktop.mkdir()
        self.server = root / "服务 入口" / "server.py"
        self.server.parent.mkdir()
        self.server.touch()
        self.legacy = self.server.with_name("run_server.bat")
        self.legacy.touch()
        self.enterContext(patch.object(shortcut, "SERVER", self.server))
        self.link = self.desktop / "直播遥控.lnk"
        self.wsh = shortcut.Dispatch("WScript.Shell")
        self.notify = self.enterContext(patch.object(shortcut.shell, "SHChangeNotify"))

    def install(self):
        shortcut.install(self.wsh, self.desktop, Image.new("RGBA", (64, 64), "#66d9ef"))

    def test_create_multi_size_icon_and_reinstall(self):
        self.install()
        self.install()
        link = self.wsh.CreateShortcut(str(self.link))
        self.assertEqual(Path(link.TargetPath), Path(sys.executable).with_name("pythonw.exe"))
        self.assertEqual(link.Arguments, f'"{self.server}" --open-panel')
        self.assertEqual(Path(link.WorkingDirectory), self.server.parent)
        icon, = (self.server.parent / ".shortcut-icons").glob("*.ico")
        self.assertEqual(link.IconLocation, f"{icon.resolve()},0")
        flags = shortcut.shellcon.SHCNF_PATHW | shortcut.shellcon.SHCNF_FLUSH
        self.notify.assert_any_call(shortcut.shellcon.SHCNE_UPDATEITEM, flags, str(self.link), None)
        self.notify.assert_called_with(shortcut.shellcon.SHCNE_UPDATEDIR, flags, str(self.desktop), None)
        with Image.open(icon) as image:
            self.assertTrue({(16, 16), (32, 32), (48, 48), (64, 64)} <= image.ico.sizes())

    def test_migrate_renamed_shortcut_preserves_custom_options(self):
        path = self.desktop / "手机控制后台.lnk"
        link = self.wsh.CreateShortcut(str(path))
        link.TargetPath = str(self.legacy)
        link.WorkingDirectory = str(self.desktop)
        link.Arguments = "--open-stage"
        link.WindowStyle = 7
        link.Description = "我的启动项"
        link.Save()
        self.install()
        self.install()
        updated = self.wsh.CreateShortcut(str(path))
        self.assertEqual(list(self.desktop.glob("*.lnk")), [path])
        self.assertEqual(Path(updated.TargetPath), shortcut.windowed_python())
        self.assertEqual(Path(updated.WorkingDirectory), self.server.parent)
        self.assertEqual(updated.Arguments, f'"{self.server}" --open-stage')
        for field in ("WindowStyle", "Description"):
            self.assertEqual(getattr(updated, field), getattr(link, field))
        self.assertNotEqual(updated.IconLocation, link.IconLocation)

    def test_open_migrated_link_without_terminal(self):
        # 通过 Windows Shell 打开真实 .lnk，检查初始状态，不在脚本里隐藏或脱离控制台。
        self.server.write_text('''
import ctypes, json, sys
from pathlib import Path
result = [ctypes.windll.kernel32.GetConsoleWindow(), sys.argv[1:], str(Path.cwd())]
Path(__file__).with_suffix(".json").write_text(json.dumps(result), encoding="utf-8")
''', encoding="utf-8")
        link = self.wsh.CreateShortcut(str(self.link))
        link.TargetPath = str(self.legacy)
        link.Save()
        self.install()
        info = shortcut.shell.ShellExecuteEx(fMask=shortcut.shellcon.SEE_MASK_NOCLOSEPROCESS,
                                            lpFile=str(self.link), nShow=1)
        process = info["hProcess"]
        try:
            self.assertEqual(win32event.WaitForSingleObject(process, 10000), win32event.WAIT_OBJECT_0)
        finally:
            process.Close()
        result = json.loads(self.server.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(result, [0, ["--open-panel"], str(self.server.parent)])

    def test_local_environment_takes_precedence_and_requires_pythonw(self):
        scripts = self.server.parent / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        (scripts / "python.exe").touch()
        with self.assertRaises(FileNotFoundError):
            self.install()
        self.assertFalse(self.link.exists())
        pythonw = scripts / "pythonw.exe"
        pythonw.touch()
        self.install()
        self.assertEqual(Path(self.wsh.CreateShortcut(str(self.link)).TargetPath), pythonw)

    def test_other_target_with_same_name_is_untouched(self):
        link = self.wsh.CreateShortcut(str(self.link))
        link.TargetPath = str(self.desktop)
        link.Save()
        original = self.link.read_bytes()
        with self.assertRaises(FileExistsError):
            self.install()
        self.assertEqual(self.link.read_bytes(), original)
