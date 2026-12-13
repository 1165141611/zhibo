"""直播遥控托盘、Tk 工具窗和 Qt 歌词窗共用的 Windows 图标。"""

import ctypes
import sys
from functools import cache
from pathlib import Path


_APP_ID = "LiveRemote.Desktop"
_ICON_FILE = Path(__file__).resolve().parents[1] / "live-remote" / "pc-service" / "ico.ico"


def set_taskbar_identity():
    """在创建第一个窗口前设置应用标识，让任务栏按直播遥控归组。"""
    if sys.platform == "win32":
        try:
            set_id = ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID
            set_id.argtypes = [ctypes.c_wchar_p]
            set_id.restype = ctypes.c_long
            set_id(_APP_ID)
        except (OSError, AttributeError):
            pass


@cache
def tray_image():
    """只缓存与窗口无关的 RGBA 像素。兼容已有的自定义 ico.ico。"""
    from PIL import Image, ImageDraw

    if _ICON_FILE.is_file():
        try:
            with Image.open(_ICON_FILE) as source:
                return source.convert("RGBA")
        except OSError:
            pass

    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 61, 61), radius=15, fill="#15232f", outline="#42617a", width=2)
    for x, height in ((16, 16), (24, 26), (32, 36), (40, 25), (48, 14)):
        draw.rounded_rectangle((x - 2, 32 - height // 2, x + 2, 32 + height // 2),
                               radius=2, fill="#66d9ef")
    return image


def _frames():
    from PIL import Image

    image = tray_image()
    for size in (16, 20, 24, 28, 32, 40, 48, 56, 64):
        yield image.resize((size, size), Image.Resampling.LANCZOS)


def create_tk_root():
    """一次设置整个 Tk 解释器的默认大小图标，后续 Toplevel 均继承。"""
    import tkinter as tk
    from PIL import ImageTk

    root = tk.Tk()
    icons = [ImageTk.PhotoImage(frame, master=root) for frame in _frames()]
    root.iconphoto(True, *icons)  # Tk 拷贝像素，不跨线程保留 PhotoImage
    return root


def set_qt_icon(app):
    """使用应用级图标，绿幕销毁并重建原生窗口后也会继续生效。"""
    from PySide6.QtGui import QIcon, QImage, QPixmap

    icon = QIcon()
    for frame in _frames():
        pixels = frame.tobytes()
        image = QImage(pixels, frame.width, frame.height, QImage.Format.Format_RGBA8888)
        icon.addPixmap(QPixmap.fromImage(image))
    app.setWindowIcon(icon)
