"""在现有 Tk 线程上按 Windows DPI 原生绘制桌面控件。"""

import ctypes
import sys
from ctypes import wintypes
from functools import cache


_STANDARD_DPI = 96
_SYSTEM_AWARE = -2


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


@cache
def _user32():
    return ctypes.WinDLL("user32")


def _win_function(name, restype, *argtypes):
    function = getattr(_user32(), name)
    function.restype = restype
    function.argtypes = argtypes
    return function


def enable_desktop_dpi_awareness():
    """在创建 Tk 根之前调用，保留其他线程的 Windows 坐标和表现。"""
    if sys.platform != "win32":
        return False
    try:
        context = ctypes.c_void_p
        current = _win_function("GetThreadDpiAwarenessContext", context)
        awareness = _win_function("GetAwarenessFromDpiAwarenessContext", ctypes.c_int, context)
        if awareness(current()) > 0:
            return True
        set_awareness = _win_function("SetThreadDpiAwarenessContext", context, context)
        return bool(set_awareness(_SYSTEM_AWARE))
    except (AttributeError, OSError):
        return False


def desktop_dpi_scale(widget):
    """返回 96 DPI 设计像素转为该 Tk 窗口像素的比例。"""
    if sys.platform != "win32":
        return 1.0
    try:
        get_dpi = _win_function("GetDpiForWindow", wintypes.UINT, wintypes.HWND)
        return (get_dpi(widget.winfo_id()) or _STANDARD_DPI) / _STANDARD_DPI
    except (AttributeError, OSError):
        return 1.0


def _editor_work_area_limits(dpi):
    if sys.platform != "win32":
        return None
    try:
        get_cursor = _win_function("GetCursorPos", wintypes.BOOL, ctypes.POINTER(wintypes.POINT))
        get_monitor = _win_function("MonitorFromPoint", wintypes.HMONITOR, wintypes.POINT, wintypes.DWORD)
        get_info = _win_function("GetMonitorInfoW", wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(_MonitorInfo))
        metric = _win_function("GetSystemMetricsForDpi", ctypes.c_int, ctypes.c_int, wintypes.UINT)
        pointer = wintypes.POINT()
        info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
        monitor = get_monitor(pointer, 2) if get_cursor(ctypes.byref(pointer)) else None
        if monitor and get_info(monitor, ctypes.byref(info)):
            padding = metric(92, dpi)  # SM_CXPADDEDBORDER
            frame_x = 2 * (metric(32, dpi) + padding)  # SM_CXFRAME
            frame_y = 2 * (metric(33, dpi) + padding) + metric(4, dpi)  # SM_CYFRAME, SM_CYCAPTION
            return (max(1, info.work.right - info.work.left - frame_x),
                    max(1, info.work.bottom - info.work.top - frame_y))
    except (AttributeError, OSError):
        return None


def set_editor_geometry(widget, width, height, *, minimum):
    """配置工具窗的初始尺寸和缩放下限，均限制在显示器工作区内。"""
    scale = desktop_dpi_scale(widget)
    client_width, client_height = round(width * scale), round(height * scale)
    limits = _editor_work_area_limits(round(scale * _STANDARD_DPI))
    if limits is not None:
        client_width = min(client_width, limits[0])
        client_height = min(client_height, limits[1])
    min_width, min_height = minimum
    widget.minsize(min(client_width, round(min_width * scale)),
                   min(client_height, round(min_height * scale)))
    widget.geometry(f"{client_width}x{client_height}")
