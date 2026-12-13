"""仅定位直播伴侣窗口，使用桌面合成器的物理像素坐标。"""

import ctypes
from dataclasses import dataclass

import psutil
import win32gui
import win32process


@dataclass(frozen=True)
class Window:
    hwnd: int
    rect: tuple[int, int, int, int]
    preview: tuple[int, int, int, int] | None
    dpi: int


def _window(hwnd):
    # DWM 裁切的原点包含不可见的缩放边框。用客户区原点会让画面左上偏移。
    rect = win32gui.GetWindowRect(hwnd)
    left, top, right, bottom = rect
    views = []

    def visit(child, _):
        if win32gui.IsWindowVisible(child) and win32gui.GetClassName(child).startswith("View_{"):
            x, y, r, b = win32gui.GetWindowRect(child)
            if left <= x < r <= right and top <= y < b <= bottom:
                views.append((x - left, y - top, r - left, b - top))

    win32gui.EnumChildWindows(hwnd, visit, None)
    return Window(hwnd, rect, max(views, key=area, default=None),
                  ctypes.windll.user32.GetDpiForWindow(hwnd) or 96)


def area(rect):
    x, y, r, b = rect
    return (r - x) * (b - y)


def windows():
    found = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowText(hwnd) != "直播伴侣":
            return
        try:
            if win32gui.IsIconic(hwnd) or win32gui.GetWindowLong(hwnd, -20) & 0x20:
                return  # 跳过最小化窗口和鼠标穿透的全屏特效层
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if psutil.Process(pid).name() == "直播伴侣.exe":
                found.append(_window(hwnd))
        except (psutil.Error, win32gui.error, RuntimeError):
            pass  # 枚举期间关闭的浮窗

    win32gui.EnumWindows(visit, None)
    return found


def find_main():
    return max((w for w in windows() if w.preview), key=lambda w: area(w.preview), default=None)


def panels():
    """只选独立置顶互动栏，跳过主窗、设置对话框和全屏特效层。"""
    result = []
    for w in windows():
        try:
            if (not w.preview and win32gui.GetWindowLong(w.hwnd, -20) & 8
                    and win32gui.GetClassName(w.hwnd) == "Chrome_WidgetWin_1"
                    and w.rect[3] - w.rect[1] > w.dpi * 2):
                result.append(w)
        except win32gui.error:
            continue
    return sorted(result, key=lambda w: w.rect[0])
