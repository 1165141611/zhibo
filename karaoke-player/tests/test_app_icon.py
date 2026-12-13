"""在离屏环境验证 Tk、Qt 使用与托盘一致的图标。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_icon


class AppIconTests(unittest.TestCase):
    def setUp(self):
        # 测试不读取开发机自定义图标，也不把模拟图片留在模块缓存中。
        self.ico = self.enterContext(patch.object(app_icon, "_ICON_FILE"))
        self.ico.is_file.return_value = False
        app_icon.tray_image.cache_clear()
        self.addCleanup(app_icon.tray_image.cache_clear)

    def test_custom_icon_uses_the_same_source_for_all_sizes(self):
        self.ico.is_file.return_value = True
        custom = Image.new("RGBA", (256, 256), "#132433")
        custom.paste("#66d9ef", (29, 32, 155, 170))
        with patch("PIL.Image.open") as load:
            load.return_value.__enter__.return_value = custom
            frames = list(app_icon._frames())
            self.assertEqual(app_icon.tray_image(), custom)
            load.assert_called_once_with(self.ico)
        self.assertTrue(frames)
        for frame in frames:
            self.assertEqual(frame, custom.resize(frame.size, Image.Resampling.LANCZOS))

    def test_tk_sets_inherited_icon_for_new_windows(self):
        with patch("tkinter.Tk") as create, patch("PIL.ImageTk.PhotoImage", side_effect=lambda frame, master: frame):
            root = app_icon.create_tk_root()
        self.assertIs(root, create.return_value)
        default, *frames = root.iconphoto.call_args.args
        self.assertTrue(default)
        sizes = {frame.size for frame in frames}
        self.assertTrue({(16, 16), (32, 32), (64, 64)} <= sizes)
        self.assertEqual(frames[-1], app_icon.tray_image())

    def test_qt_top_level_inherits_without_forcing_native_window(self):
        from PySide6.QtWidgets import QApplication, QWidget

        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        self.addCleanup(app.setWindowIcon, app.windowIcon())
        app_icon.set_qt_icon(app)
        window = QWidget()
        self.addCleanup(window.deleteLater)
        self.assertIsNone(window.windowHandle())
        icon = window.windowIcon()
        self.assertFalse(icon.isNull())
        self.assertIn(32, [size.width() for size in icon.availableSizes()])
        image = icon.pixmap(64, 64).toImage()
        tray = app_icon.tray_image()
        for x, y in ((8, 32), (32, 32)):
            self.assertEqual(image.pixelColor(x, y).getRgb(), tray.getpixel((x, y)))
