"""让 Windows 桌面合成器直接绘制窗口预览，所有矩形均使用物理像素。"""

import ctypes as ct
import weakref
from ctypes import wintypes as wt
from functools import cache


def _size(rect):
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        raise ValueError("预览矩形的宽高必须大于 0")
    return right - left, bottom - top


def fit_rect(source_rect, bounds_rect):
    """完整保留源画面，在目标区域内等比放大或缩小并居中。"""
    sw, sh = _size(source_rect)
    bw, bh = _size(bounds_rect)
    if sw * bh > sh * bw:
        w, h = bw, max(1, round(bw * sh / sw))
    else:
        w, h = max(1, round(bh * sw / sh)), bh
    x = bounds_rect[0] + (bw - w) // 2
    y = bounds_rect[1] + (bh - h) // 2
    return x, y, x + w, y + h


class _Properties(ct.Structure):
    _fields_ = [
        ("dwFlags", wt.DWORD), ("rcDestination", wt.RECT), ("rcSource", wt.RECT),
        ("opacity", wt.BYTE), ("fVisible", wt.BOOL), ("fSourceClientAreaOnly", wt.BOOL),
    ]


@cache
def _dwm():
    # 四个接口均返回 HRESULT，OleDLL 自动把失败结果转换成 OSError。
    dll = ct.OleDLL("dwmapi")
    dll.DwmRegisterThumbnail.argtypes = [wt.HWND, wt.HWND, ct.POINTER(wt.HANDLE)]
    dll.DwmQueryThumbnailSourceSize.argtypes = [wt.HANDLE, ct.POINTER(wt.SIZE)]
    dll.DwmUpdateThumbnailProperties.argtypes = [wt.HANDLE, ct.POINTER(_Properties)]
    dll.DwmUnregisterThumbnail.argtypes = [wt.HANDLE]
    return dll


class Thumbnail:
    """两个顶层窗口间的实时缩略图。销毁目标窗口前调用 close() 释放。"""

    def __init__(self, dest_hwnd: int, source_hwnd: int):
        dll = _dwm()
        self._handle = wt.HANDLE()
        dll.DwmRegisterThumbnail(dest_hwnd, source_hwnd, ct.byref(self._handle))
        self._release = weakref.finalize(self, dll.DwmUnregisterThumbnail, self._handle)

    @property
    def size(self):
        size = wt.SIZE()
        _dwm().DwmQueryThumbnailSourceSize(self._handle, ct.byref(size))
        return size.cx, size.cy

    def show(self, source_rect, dest_rect):
        """从完整源窗口裁切，绘制到目标客户区内指定位置。"""
        _size(source_rect)
        _size(dest_rect)
        # 同时更新目标矩形、源矩形、不透明度、可见性和源客户区限制。
        props = _Properties(0x1F, wt.RECT(*dest_rect), wt.RECT(*source_rect), 255, True, False)
        _dwm().DwmUpdateThumbnailProperties(self._handle, ct.byref(props))

    def close(self):
        self._release()
        self._handle = None
