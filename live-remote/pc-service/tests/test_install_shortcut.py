"""只在临时目录读写 Windows 快捷方式，用合成图片代替真实托盘图标。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import install_shortcut as shortcut


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.desktop = root / "桌面"
        self.desktop.mkdir()
        launcher = root / "服务" / "run_server.bat"
        launcher.parent.mkdir()
        launcher.touch()
        self.enterContext(patch.object(shortcut, "LAUNCHER", launcher))
        self.link = self.desktop / "直播遥控.lnk"
        self.wsh = shortcut.Dispatch("WScript.Shell")
        self.notify = self.enterContext(patch.object(shortcut.shell, "SHChangeNotify"))

    def install(self):
        shortcut.install(self.wsh, self.desktop, Image.new("RGBA", (64, 64), "#66d9ef"))

    def test_create_multi_size_icon_and_reinstall(self):
        self.install()
        self.install()
        link = self.wsh.CreateShortcut(str(self.link))
        self.assertEqual(Path(link.TargetPath), shortcut.LAUNCHER)
        self.assertEqual(Path(link.WorkingDirectory), shortcut.LAUNCHER.parent)
        icon, = (shortcut.LAUNCHER.parent / ".shortcut-icons").glob("*.ico")
        self.assertEqual(link.IconLocation, f"{icon.resolve()},0")
        flags = shortcut.shellcon.SHCNF_PATHW | shortcut.shellcon.SHCNF_FLUSH
        self.notify.assert_any_call(shortcut.shellcon.SHCNE_UPDATEITEM, flags, str(self.link), None)
        self.notify.assert_called_with(shortcut.shellcon.SHCNE_UPDATEDIR, flags, str(self.desktop), None)
        with Image.open(icon) as image:
            self.assertTrue({(16, 16), (32, 32), (48, 48), (64, 64)} <= image.ico.sizes())

    def test_update_only_icon_on_renamed_shortcut(self):
        path = self.desktop / "手机控制后台.lnk"
        link = self.wsh.CreateShortcut(str(path))
        link.TargetPath = str(shortcut.LAUNCHER)
        link.WorkingDirectory = str(self.desktop)
        link.Arguments = "--open-stage"
        link.WindowStyle = 7
        link.Description = "我的启动项"
        link.Save()
        self.install()
        updated = self.wsh.CreateShortcut(str(path))
        self.assertEqual(list(self.desktop.glob("*.lnk")), [path])
        for field in ("TargetPath", "WorkingDirectory", "Arguments", "WindowStyle", "Description"):
            self.assertEqual(getattr(updated, field), getattr(link, field))
        self.assertNotEqual(updated.IconLocation, link.IconLocation)

    def test_other_target_with_same_name_is_untouched(self):
        link = self.wsh.CreateShortcut(str(self.link))
        link.TargetPath = str(self.desktop)
        link.Save()
        original = self.link.read_bytes()
        with self.assertRaises(FileExistsError):
            self.install()
        self.assertEqual(self.link.read_bytes(), original)
