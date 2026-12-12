"""桌面控制台窗口、显示器工作区和边缘吸附。"""

import ctypes
import logging
import sys
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass
from time import monotonic


_LOG = logging.getLogger(__name__)
_PANEL_WIDTH, _PANEL_HEIGHT = 296, 267
_POLL_MS, _SETTLE_MS = 250, 220
_HOVER_MS, _LEAVE_MS = 175, 360
_FADE_IN_MS, _FADE_OUT_MS, _FRAME_MS = 120, 100, 15
_HANDLE_SIZE, _HANDLE_GAP, _LAYOUT_VERSION = 44, 3, 2
_BALL_BG = "#102841"
_EDGES = ("left", "right", "top", "bottom")


@dataclass(frozen=True)
class _Bounds:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self):
        return self.x + self.width

    @property
    def bottom(self):
        return self.y + self.height

    def as_list(self):
        return [self.x, self.y, self.width, self.height]


@dataclass
class _BallDrag:
    x: int
    y: int
    origin: _Bounds
    work: _Bounds
    moved: bool = False


def _stored_bounds(value):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    if not all(type(coord) is int for coord in value):
        return None
    bounds = _Bounds(*value)
    if not (-2**31 <= bounds.x < bounds.right < 2**31 and
            -2**31 <= bounds.y < bounds.bottom < 2**31):
        return None
    return bounds


def _fit_to_work_area(bounds, work, dock_side=None):
    width = min(bounds.width, work.width)
    height = min(bounds.height, work.height)
    right_x = work.right - width
    if dock_side == "left":
        x = work.x
    elif dock_side == "right":
        x = right_x
    else:
        x = min(max(bounds.x, work.x), right_x)
    bottom_y = work.bottom - height
    if dock_side == "top":
        y = work.y
    elif dock_side == "bottom":
        y = bottom_y
    else:
        y = min(max(bounds.y, work.y), bottom_y)
    return _Bounds(x, y, width, height)


def _near_edge(bounds, work, threshold):
    left_distance = abs(bounds.x - work.x)
    right_distance = abs(bounds.right - work.right)
    if min(left_distance, right_distance) > threshold:
        return None
    return "left" if left_distance <= right_distance else "right"


def _snap_ball(bounds, work, threshold):
    bounds = _fit_to_work_area(bounds, work)
    distances = (bounds.x - work.x, work.right - bounds.right,
                 bounds.y - work.y, work.bottom - bounds.bottom)
    nearest = min(range(len(_EDGES)), key=distances.__getitem__)
    side = _EDGES[nearest] if distances[nearest] <= threshold else None
    return _fit_to_work_area(bounds, work, side), side


def _flyout_layout(bounds, ball, work, side, gap, offset):
    """在球旁选择仍可用的工作区，停靠时朝屏幕内侧展开。"""
    regions = {
        "left": _Bounds(ball.right + gap, work.y, work.right - ball.right - gap, work.height),
        "right": _Bounds(work.x, work.y, ball.x - work.x - gap, work.height),
        "top": _Bounds(work.x, ball.bottom + gap, work.width, work.bottom - ball.bottom - gap),
        "bottom": _Bounds(work.x, work.y, work.width, ball.y - work.y - gap),
    }
    if side is None or min(regions[side].width, regions[side].height) <= 0:
        side = max(regions, key=lambda edge: min(regions[edge].width / bounds.width,
                                                 regions[edge].height / bounds.height))
    area = regions[side]
    if min(area.width, area.height) <= 0:
        return _fit_to_work_area(bounds, work), side
    preferred = _Bounds(ball.x + (ball.width - bounds.width) // 2, ball.y - offset,
                        bounds.width, bounds.height)
    return _fit_to_work_area(preferred, area, side), side


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


class _WindowsPlacement:
    def __init__(self, window):
        self._window = window
        self._user = ctypes.WinDLL("user32")
        self._user.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self._user.GetAncestor.restype = wintypes.HWND
        self._user.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        self._user.GetWindowRect.restype = wintypes.BOOL
        self._user.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        self._user.GetClientRect.restype = wintypes.BOOL
        self._user.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        self._user.SetWindowPos.restype = wintypes.BOOL
        self._user.RedrawWindow.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT),
                                           wintypes.HANDLE, wintypes.UINT)
        self._user.RedrawWindow.restype = wintypes.BOOL
        self._user.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
        self._user.SystemParametersInfoW.restype = wintypes.BOOL
        self._user.MonitorFromRect.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD)
        self._user.MonitorFromRect.restype = wintypes.HANDLE
        self._user.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        self._user.MonitorFromPoint.restype = wintypes.HANDLE
        self._user.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MonitorInfo))
        self._user.GetMonitorInfoW.restype = wintypes.BOOL
        self._user.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        self._user.GetCursorPos.restype = wintypes.BOOL
        self._user.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        self._user.GetAsyncKeyState.restype = ctypes.c_short

    def _hwnd(self):
        hwnd = self._window.winfo_id()
        return self._user.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT: 取含标题栏的外层窗口。

    @staticmethod
    def _bounds(rect):
        return _Bounds(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    def bounds(self):
        rect = wintypes.RECT()
        if self._user.GetWindowRect(self._hwnd(), ctypes.byref(rect)):
            return self._bounds(rect)
        return None

    def frame_size(self):
        hwnd = self._hwnd()
        outer, client = wintypes.RECT(), wintypes.RECT()
        if (self._user.GetWindowRect(hwnd, ctypes.byref(outer)) and
                self._user.GetClientRect(hwnd, ctypes.byref(client))):
            return (max(0, outer.right - outer.left - client.right),
                    max(0, outer.bottom - outer.top - client.bottom))
        return 0, 0

    def work_area(self, bounds=None):
        if bounds is None:
            point = wintypes.POINT()
            self._user.GetCursorPos(ctypes.byref(point))
            monitor = self._user.MonitorFromPoint(point, 2)  # MONITOR_DEFAULTTONEAREST
        else:
            rect = wintypes.RECT(bounds.x, bounds.y, bounds.right, bounds.bottom)
            monitor = self._user.MonitorFromRect(ctypes.byref(rect), 2)
        info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
        if monitor and self._user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = self._bounds(info.work)
            if work.width > 0 and work.height > 0:
                return work
        return None

    def place(self, bounds):
        # 直接传虚拟桌面的绝对坐标，避免 Tk 把负坐标解释为「距右/下边缘」。
        no_zorder_or_activation = 0x0004 | 0x0010 | 0x0200
        return self._user.SetWindowPos(self._hwnd(), None, *bounds.as_list(), no_zorder_or_activation)

    def pointer(self):
        point = wintypes.POINT()
        return (point.x, point.y) if self._user.GetCursorPos(ctypes.byref(point)) else None

    def dragging(self):
        return bool(self._user.GetAsyncKeyState(0x01) & 0x8000)  # VK_LBUTTON

    def animations_enabled(self):
        enabled = wintypes.BOOL(1)
        self._user.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)  # SPI_GETCLIENTAREAANIMATION
        return bool(enabled.value)

    def redraw(self):
        # 透明期间同步准备标题栏和子控件，避免合成器先拿到空白帧。
        flags = 0x0001 | 0x0080 | 0x0100 | 0x0400  # INVALIDATE | ALLCHILDREN | UPDATENOW | FRAME
        self._user.RedrawWindow(self._hwnd(), None, None, flags)

    def dark_title(self):
        try:
            dwm = ctypes.WinDLL("dwmapi")
            set_attribute = dwm.DwmSetWindowAttribute
        except (OSError, AttributeError):
            return
        set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        set_attribute.restype = ctypes.c_long
        dark = wintypes.BOOL(1)
        for option in (20, 19):  # Win 10/11 的深色原生标题栏属性。
            if set_attribute(self._hwnd(), option, ctypes.byref(dark), ctypes.sizeof(dark)) == 0:
                break

    def disable_maximize(self):
        hwnd = self._hwnd()
        get_style = self._user.GetWindowLongW
        get_style.argtypes = (wintypes.HWND, ctypes.c_int)
        get_style.restype = ctypes.c_long
        set_style = self._user.SetWindowLongW
        set_style.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
        set_style.restype = ctypes.c_long
        style = get_style(hwnd, -16)  # GWL_STYLE
        caption_boxes = 0x00010000 | 0x00020000  # WS_MAXIMIZEBOX、WS_MINIMIZEBOX
        if style & caption_boxes:
            set_style(hwnd, -16, style & ~caption_boxes)
            # 刷新标题栏，同时保留位置、大小、层级和激活状态。
            self._user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0237)
        self._user.GetSystemMenu.argtypes = (wintypes.HWND, wintypes.BOOL)
        self._user.GetSystemMenu.restype = wintypes.HMENU
        menu = self._user.GetSystemMenu(hwnd, False)
        if menu:
            self._user.EnableMenuItem.argtypes = (wintypes.HMENU, wintypes.UINT, wintypes.UINT)
            self._user.EnableMenuItem(menu, 0xF030, 1)  # SC_MAXIMIZE, MF_GRAYED

    def round_window(self, size):
        gdi = ctypes.WinDLL("gdi32")
        gdi.CreateEllipticRgn.argtypes = (ctypes.c_int,) * 4
        gdi.CreateEllipticRgn.restype = wintypes.HANDLE
        gdi.DeleteObject.argtypes = (wintypes.HANDLE,)
        self._user.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HANDLE, wintypes.BOOL)
        region = gdi.CreateEllipticRgn(0, 0, size, size)
        if region and not self._user.SetWindowRgn(self._hwnd(), region, True):
            gdi.DeleteObject(region)


class DesktopPanelWindow:
    """常驻 Tk 窗口，所有操作由现有 UI 线程执行。"""

    def __init__(self, master, *, url, invoke, read_state, preferences, save_preferences,
                 on_visibility, icon=None):
        from desktop_dpi import desktop_dpi_scale
        from desktop_panel import DesktopPanelView

        self._master = master
        self._dpi_scale = desktop_dpi_scale
        self._scale = self._dpi_scale(master)
        self._read_state = read_state
        self._save_preferences = save_preferences
        self._on_visibility = on_visibility
        preferences = preferences or {}
        side = preferences.get("dock_side")
        side = side if side in _EDGES else None
        floating = preferences.get("floating", side is not None) is True
        # 老版本的位置是大窗口及 DPI 虚拟化坐标，不能当作当前显示器物理坐标恢复。
        bounds = (_stored_bounds(preferences.get("bounds"))
                  if preferences.get("layout_version") == _LAYOUT_VERSION else None)
        ball = _stored_bounds(preferences.get("ball_bounds"))
        self._preferences = {
            "layout_version": _LAYOUT_VERSION,
            "visible": preferences.get("visible") is not False,
            "pinned": preferences.get("pinned") is True,
            "floating": floating,
            "dock_side": side if floating else None,
            "bounds": bounds.as_list() if bounds else None,
            "ball_bounds": ball.as_list() if ball else None,
        }
        self._visible = False
        self._expanded = False
        self._reported_visible = False
        self._poll_job = self._restore_job = self._geometry_job = self._focus_job = None
        self._hover_job = self._leave_job = self._ball_job = None
        self._fade_job = None
        self._opacity = 1.0
        self._closing_on_leave = False
        self._hover_armed = self._hover_blocked = False
        self._last_bounds = None
        self._ball = self._ball_native = self._ball_bounds = self._ball_image = None
        self._ball_image_size = None
        self._ball_drag = None

        self._window = tk.Toplevel(master)
        self._window.withdraw()
        self._window.title("直播遥控")
        self._window.geometry(f"{self._px(_PANEL_WIDTH)}x{self._px(_PANEL_HEIGHT)}")
        self._window.resizable(False, False)
        self._window.attributes("-topmost", self._preferences["pinned"])
        if icon is not None:
            from PIL import ImageTk

            self._icon = ImageTk.PhotoImage(icon, master=self._window)
            self._window.iconphoto(False, self._icon)
        self._native = None
        if sys.platform == "win32":
            try:
                self._native = _WindowsPlacement(self._window)
            except (OSError, AttributeError):
                _LOG.debug("原生窗口定位不可用", exc_info=True)
        self._view = DesktopPanelView(self._window, url=url, invoke=invoke,
                                      on_toggle_pin=self._toggle_pin, scale=self._scale)
        self._window.configure(background=self._view.cget("background"))
        self._view.pack(fill="both", expand=True)
        self._update_chrome()
        self._window.protocol("WM_DELETE_WINDOW", self._dismiss)
        self._window.bind("<Escape>", self._escape)
        self._window.bind("<Configure>", self._on_configure)
        self._window.bind("<Map>", self._on_map)
        self._window.bind("<Unmap>", self._on_unmap)
        self._window.bind("<Destroy>", self._on_destroy)
        self._window.bind("<Enter>", self._pointer_enter)
        self._window.bind("<Leave>", self._pointer_leave)

    def _px(self, logical):
        return max(1, round(logical * self._scale))

    def _update_scale(self):
        scale = self._dpi_scale(self._window)
        if scale == self._scale:
            return False
        self._scale = scale
        self._view.set_scale(scale)
        return True

    @property
    def visible(self):
        return self._visible

    def show(self, *, activate=True):
        if self._visible:
            if not self._expanded:
                if activate:
                    self._expand(activate=True)
                return
            if self._window.state() == "iconic":
                self._set_opacity(0.0)
                self._window.deiconify()
            if activate:
                self._schedule_focus()
            return
        self._visible = True
        if self._preferences["floating"] and not activate:
            self._show_ball()
        else:
            self._expand(activate=activate)
        self._persist(visible=True)
        self._report_visibility(True)

    def _expand(self, *, activate=False, by_hover=False):
        if not self._visible or self._expanded:
            return
        self._expanded = True
        self._closing_on_leave = False
        self._hover_armed = by_hover
        self._cancel("_hover_job")
        self._cancel("_leave_job")
        self._cancel("_fade_job")
        self._render()
        mapped = self._window.winfo_viewable()
        if not mapped:
            self._set_opacity(0.0)
        bounds, _ = self._restored_target()
        self._request_bounds(bounds)
        self._restore_job = self._window.after_idle(self._restore_placement)
        if not mapped:
            self._window.deiconify()
        if activate:
            self._schedule_focus()

    def _collapse(self, *, on_leave=False):
        self._expanded = False
        self._closing_on_leave = on_leave
        self._hover_armed = False
        self._cancel_window_jobs()
        self._show_ball()
        self._fade_to(0.0)

    def _dismiss(self):
        if not self._visible:
            return
        if not self._preferences["floating"]:
            panel = self._current_bounds()
            self._persist(floating=True, dock_side=None, bounds=panel.as_list())
        self._collapse()

    def hide(self):
        if not self._visible:
            return
        if self._expanded and self._window.winfo_viewable() and self._restore_job is None:
            self._settle_placement(collapse=False)
        self._visible = False
        self._expanded = False
        self._closing_on_leave = False
        self._ball_drag = None
        self._cancel_window_jobs()
        self._hide_ball()
        self._fade_to(0.0)
        self._persist(visible=False)
        self._report_visibility(False)

    def _set_opacity(self, opacity):
        if self._opacity != opacity:
            self._window.attributes("-alpha", opacity)
            self._opacity = opacity

    def _fade_to(self, target):
        self._cancel("_fade_job")
        origin = self._opacity

        def finish():
            self._set_opacity(target)
            if target == 0.0:
                closed_by_leave = self._closing_on_leave
                self._closing_on_leave = False
                self._window.withdraw()
                self._hover_blocked = not closed_by_leave and self._visible and self._pointer_region() == "ball"

        if (origin == target or not self._window.winfo_viewable() or
                (self._native is not None and not self._native.animations_enabled())):
            finish()
            return
        started = monotonic()
        duration_ms = _FADE_IN_MS if target > origin else _FADE_OUT_MS
        duration = max(_FRAME_MS, duration_ms * abs(target - origin)) / 1000

        def step():
            self._fade_job = None
            if self._reverse_leave():
                return
            progress = (monotonic() - started) / duration
            if progress >= 1.0:
                finish()
            else:
                eased = progress * progress * (3 - 2 * progress)
                self._set_opacity(origin + (target - origin) * eased)
                self._fade_job = self._window.after(_FRAME_MS, step)

        self._fade_job = self._window.after(_FRAME_MS, step)

    def toggle(self):
        if self._visible and self._window.state() != "iconic":
            self.hide()
        else:
            self.show()

    def _schedule_focus(self):
        if self._focus_job is None:
            self._focus_job = self._window.after_idle(self._focus)

    def _focus(self):
        self._focus_job = None
        if self._visible and self._window.winfo_viewable():
            self._window.lift()
            self._window.focus_force()

    def _report_visibility(self, visible):
        if self._reported_visible != visible:
            self._reported_visible = visible
            self._on_visibility(visible)

    def _escape(self, _event):
        self._dismiss()
        return "break"

    def _persist(self, **updates):
        if all(self._preferences[key] == value for key, value in updates.items()):
            return
        self._preferences.update(updates)
        self._save_preferences(dict(self._preferences))

    def _update_chrome(self):
        self._view.update_chrome(self._preferences["pinned"])

    def _toggle_pin(self):
        pinned = not self._preferences["pinned"]
        self._window.attributes("-topmost", pinned)
        self._persist(pinned=pinned)
        self._update_chrome()

    def _make_ball(self):
        self._ball = tk.Toplevel(self._master, background=_BALL_BG)
        self._ball.withdraw()
        self._ball.overrideredirect(True)
        self._ball.attributes("-topmost", True)
        self._ball_canvas = tk.Canvas(self._ball, bg=_BALL_BG, bd=0, highlightthickness=0,
                                      takefocus=True, cursor="hand2")
        self._ball_canvas.pack(fill="both", expand=True)
        self._ball_item = self._ball_canvas.create_image(0, 0, anchor="nw")
        self._ball_label = self._ball_canvas.create_text(0, 0, text="控", fill="#f1fdff")
        if self._native is not None:
            self._ball_native = _WindowsPlacement(self._ball)
        self._ball.bind("<Enter>", self._ball_enter)
        self._ball.bind("<Leave>", self._ball_leave)
        self._ball.bind("<Map>", self._ball_map)
        self._ball.bind("<ButtonPress-1>", self._ball_press)
        self._ball.bind("<B1-Motion>", self._ball_motion)
        self._ball.bind("<ButtonRelease-1>", self._ball_release)
        self._ball.bind("<Button-3>", self._ball_context)
        for sequence in ("<Return>", "<KP_Enter>", "<space>"):
            self._ball.bind(sequence, self._ball_activate)
        self._ball_menu = tk.Menu(self._ball, tearoff=False)
        self._ball_menu.add_command(label="退出悬浮", command=self._exit_floating)
        self._ball.bind("<Escape>", lambda _event: self.hide())

    def _draw_ball(self, size):
        from PIL import Image, ImageDraw, ImageTk

        n = size * 4
        image = Image.new("RGB", (n, n), _BALL_BG)
        draw = ImageDraw.Draw(image)
        draw.ellipse((0, 0, n - 1, n - 1), fill="#62dded")
        inset = max(1, round(n * .05))
        draw.ellipse((inset, inset, n - 1 - inset, n - 1 - inset), fill="#153b56")
        image = image.resize((size, size), Image.Resampling.LANCZOS)
        self._ball_image = ImageTk.PhotoImage(image, master=self._ball)
        self._ball_canvas.itemconfigure(self._ball_item, image=self._ball_image)
        self._ball_canvas.coords(self._ball_label, size / 2, size / 2)
        self._ball_canvas.itemconfigure(
            self._ball_label, font=("Microsoft YaHei UI", -max(1, round(size * .52)), "bold"),
        )

    def _show_ball(self):
        if not self._visible or not self._preferences["floating"]:
            return
        if self._ball is None:
            self._make_ball()
        bounds, _ = self._ball_target()
        self._persist(ball_bounds=bounds.as_list())
        changed = bounds != self._ball_bounds
        self._ball_bounds = bounds
        if self._ball_image_size != bounds.width:
            self._draw_ball(bounds.width)
            self._ball_image_size = bounds.width
            changed = True
        was_viewable = self._ball.winfo_viewable()
        if changed or not was_viewable:
            self._ball.geometry(f"{bounds.width}x{bounds.height}+{bounds.x}+{bounds.y}")
            if was_viewable:
                self._schedule_ball_placement()
            else:
                self._ball.deiconify()

    def _ball_map(self, event):
        if event.widget is self._ball:
            self._schedule_ball_placement()

    def _schedule_ball_placement(self):
        if self._ball_native is not None:
            self._cancel("_ball_job")
            self._ball_job = self._window.after_idle(self._place_ball)

    def _place_ball(self):
        self._ball_job = None
        if self._ball.winfo_viewable():
            self._ball_native.place(self._ball_bounds)
            self._ball_native.round_window(self._ball_bounds.width)

    def _hide_ball(self):
        self._cancel("_hover_job")
        self._cancel("_ball_job")
        if self._ball is not None and self._ball.state() != "withdrawn":
            self._ball.withdraw()

    def _ball_enter(self, _event):
        if self._expanded:
            self._pointer_enter(_event)
        elif (self._visible and self._ball_drag is None and not self._hover_blocked and
              self._hover_job is None):
            self._hover_job = self._window.after(_HOVER_MS, self._ball_hover)

    def _ball_leave(self, event):
        self._cancel("_hover_job")
        if self._pointer_region() != "ball":
            self._hover_blocked = False
        self._pointer_leave(event)

    def _ball_hover(self):
        self._hover_job = None
        if not self._drag_in_progress() and not self._hover_blocked and self._pointer_region() == "ball":
            self._expand(by_hover=True)

    def _ball_activate(self, _event):
        if self._visible:
            self.show()
        return "break"

    def _ball_press(self, event):
        self._cancel("_hover_job")
        self._cancel("_leave_job")
        bounds = self._ball_bounds
        if self._visible and bounds is not None:
            self._ball_drag = _BallDrag(event.x_root, event.y_root, bounds, self._work_area(bounds))
        return "break"

    def _ball_motion(self, event):
        drag = self._ball_drag
        if drag is None:
            return "break"
        dx, dy = event.x_root - drag.x, event.y_root - drag.y
        if not drag.moved:
            if max(abs(dx), abs(dy)) < self._px(4):
                return "break"
            drag.moved = True
            if self._expanded:
                self._collapse()
        if not (drag.work.x <= event.x_root < drag.work.right and
                drag.work.y <= event.y_root < drag.work.bottom):
            drag.work = self._work_area(_Bounds(event.x_root, event.y_root, 1, 1))
        origin = drag.origin
        bounds = _fit_to_work_area(_Bounds(origin.x + dx, origin.y + dy, origin.width, origin.height), drag.work)
        if bounds != self._ball_bounds:
            self._ball_bounds = bounds
            if self._ball_native is None or not self._ball_native.place(bounds):
                self._ball.geometry(f"+{bounds.x}+{bounds.y}")
        return "break"

    def _ball_release(self, event):
        drag = self._ball_drag
        if drag is not None:
            self._ball_motion(event)
            self._ball_drag = None
            if drag.moved:
                bounds, side = _snap_ball(self._ball_bounds, drag.work, self._px(18))
                self._hover_blocked = self._point_on_ball(event.x_root, event.y_root, bounds)
                self._persist(ball_bounds=bounds.as_list(), dock_side=side)
                self._show_ball()
                return "break"
        return self._ball_activate(event)

    def _ball_context(self, event):
        self._cancel("_hover_job")
        self._hover_blocked = True
        try:
            self._ball_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._ball_menu.grab_release()
        return "break"

    def _exit_floating(self):
        self._ball_drag = None
        self._cancel("_leave_job")
        self._hide_ball()
        self._persist(floating=False, dock_side=None)
        if not self._expanded:
            self._expand(activate=True)
        else:
            self._cancel("_restore_job")
            self._restore_job = self._window.after_idle(self._restore_placement)
            self._schedule_focus()

    @staticmethod
    def _point_on_ball(x, y, ball):
        radius = ball.width / 2
        return (x - ball.x - radius) ** 2 + (y - ball.y - radius) ** 2 <= radius ** 2

    def _pointer_region(self):
        point = self._native.pointer() if self._native is not None else None
        x, y = point if point is not None else self._window.winfo_pointerxy()
        if self._window.winfo_viewable():
            panel = self._current_bounds()
            if panel.x <= x < panel.right and panel.y <= y < panel.bottom:
                return "panel"
        ball = self._ball_bounds
        if ball is not None and self._point_on_ball(x, y, ball):
            return "ball"
        return None

    def _drag_in_progress(self):
        return self._ball_drag is not None or (self._native is not None and self._native.dragging())

    def _reverse_leave(self):
        if self._closing_on_leave and self._pointer_region() == "panel" and not self._drag_in_progress():
            self._expand(by_hover=True)
            return True
        return False

    def _pointer_enter(self, _event):
        if not self._reverse_leave() and self._expanded and self._opacity > 0 and self._preferences["floating"]:
            self._track_hover()

    def _pointer_leave(self, _event):
        if self._expanded and self._preferences["floating"] and self._hover_armed:
            self._queue_leave()

    def _track_hover(self):
        if not self._preferences["floating"] or self._window.state() != "normal":
            return
        region = self._pointer_region()
        if region:
            self._hover_armed = True
            self._cancel("_leave_job")
            if region == "panel":
                self._hide_ball()
            elif self._ball is not None and self._ball.state() == "withdrawn":
                self._show_ball()
        elif self._hover_armed:
            self._queue_leave()

    def _queue_leave(self):
        if self._leave_job is None:
            self._leave_job = self._window.after(_LEAVE_MS, self._finish_leave)

    def _finish_leave(self):
        self._leave_job = None
        if not self._expanded or not self._preferences["floating"] or self._window.state() != "normal":
            return
        if self._pointer_region() is not None:
            return
        if self._window.grab_current() is not None or self._drag_in_progress():
            self._queue_leave()
        else:
            self._collapse(on_leave=True)

    def _current_bounds(self):
        if self._native is not None:
            bounds = self._native.bounds()
            if bounds is not None and bounds.width > 1 and bounds.height > 1:
                return bounds
        return _Bounds(self._window.winfo_x(), self._window.winfo_y(),
                       max(1, self._window.winfo_width()), max(1, self._window.winfo_height()))

    def _work_area(self, bounds):
        if self._native is not None:
            work = self._native.work_area(bounds)
            if work is not None:
                return work
        return _Bounds(0, 0, self._window.winfo_screenwidth(), self._window.winfo_screenheight())

    def _frame_size(self):
        return self._native.frame_size() if self._native is not None else (0, 0)

    def _panel_size(self):
        frame_width, frame_height = self._frame_size()
        return self._px(_PANEL_WIDTH) + frame_width, self._px(_PANEL_HEIGHT) + frame_height

    def _request_bounds(self, bounds):
        frame_width, frame_height = self._frame_size()
        width = max(1, bounds.width - frame_width)
        height = max(1, bounds.height - frame_height)
        self._window.geometry(f"{width}x{height}+{bounds.x}+{bounds.y}")

    def _move_to(self, bounds):
        if self._current_bounds() != bounds:
            self._request_bounds(bounds)
            if self._native is not None:
                self._native.place(bounds)
        self._last_bounds = bounds

    def _ordinary_target(self):
        saved = _stored_bounds(self._preferences["bounds"])
        anchor = _Bounds(saved.x, saved.y, 1, 1) if saved is not None else None
        work = self._work_area(anchor)
        width, height = self._panel_size()
        if saved is not None:
            x, y = saved.x, saved.y
        else:
            x, y = work.right - width - self._px(18), work.y + self._px(24)
        return _fit_to_work_area(_Bounds(x, y, width, height), work), work

    def _ball_target(self):
        saved = _stored_bounds(self._preferences["ball_bounds"])
        if saved is None:
            ordinary, work = self._ordinary_target()
            side = self._preferences["dock_side"]
            size = self._px(_HANDLE_SIZE)
            x = ordinary.right - size - self._px(5)
            y = ordinary.y + self._px(5 if side is None else 34)
            saved = _Bounds(x, y, size, size)
        else:
            work = self._work_area(saved)
        size = min(self._px(_HANDLE_SIZE), work.width, work.height)
        return _fit_to_work_area(_Bounds(saved.x, saved.y, size, size),
                                 work, self._preferences["dock_side"]), work

    def _restored_target(self):
        if not self._preferences["floating"]:
            return self._ordinary_target()
        ball, work = self._ball_target()
        width, height = self._panel_size()
        target, _ = _flyout_layout(_Bounds(0, 0, width, height), ball, work, self._preferences["dock_side"],
                                    self._px(_HANDLE_GAP), self._px(34))
        return _fit_to_work_area(_Bounds(target.x, target.y, width, height), work), work

    def _restore_placement(self):
        self._restore_job = None
        if not self._visible or not self._expanded or not self._window.winfo_viewable():
            return
        self._update_scale()
        if self._window.state() != "normal":
            return
        if self._native is not None:
            self._native.dark_title()
            self._native.disable_maximize()
        bounds, _ = self._restored_target()
        self._move_to(bounds)
        if self._preferences["floating"]:
            if self._pointer_region() != "panel":
                self._show_ball()
        else:
            self._persist(bounds=bounds.as_list())
        if self._opacity < 1.0:
            if self._native is not None:
                self._native.redraw()
            self._fade_to(1.0)
        self._schedule_poll()

    def _on_configure(self, event):
        if event.widget is self._window and self._expanded and self._restore_job is None:
            if self._window.state() == "zoomed":
                self._window.state("normal")
                return
            self._cancel("_geometry_job")
            self._geometry_job = self._window.after(_SETTLE_MS, self._settle_placement)

    def _settle_placement(self, *, collapse=True):
        self._cancel("_geometry_job")
        if not self._expanded or self._window.state() != "normal" or not self._window.winfo_viewable():
            return
        if self._native is not None and self._native.dragging():
            self._geometry_job = self._window.after(_SETTLE_MS, self._settle_placement)
            return
        dpi_changed = self._update_scale()
        bounds = self._current_bounds()
        previous = self._last_bounds
        if previous is None or (bounds == previous and not dpi_changed):
            return
        work = self._work_area(bounds)
        width, height = self._panel_size()
        fixed = _fit_to_work_area(_Bounds(bounds.x, bounds.y, width, height), work)
        self._move_to(fixed)
        bounds = fixed
        travel = max(abs(bounds.x - previous.x), abs(bounds.y - previous.y))
        if travel:
            side = _near_edge(bounds, work, self._px(24))
            if side is not None:
                size = self._px(_HANDLE_SIZE)
                ball = _fit_to_work_area(_Bounds(bounds.x, bounds.y + self._px(34), size, size), work, side)
                self._persist(floating=True, dock_side=side, bounds=bounds.as_list(), ball_bounds=ball.as_list())
                if collapse:
                    self._collapse()
                return
        if not self._preferences["floating"]:
            self._persist(bounds=bounds.as_list())
        elif travel >= self._px(24):
            self._hide_ball()
            self._cancel("_leave_job")
            self._persist(floating=False, dock_side=None, bounds=bounds.as_list())

    def _render(self):
        try:
            self._view.render(self._read_state())
        except Exception:
            _LOG.exception("刷新桌面控制台状态失败")

    def _schedule_poll(self):
        if self._poll_job is None:
            self._poll_job = self._window.after(_POLL_MS, self._poll)

    def _poll(self):
        self._poll_job = None
        if self._expanded and self._window.winfo_viewable():
            self._render()
            self._track_hover()
            if self._expanded:
                self._schedule_poll()

    def _on_map(self, event):
        if event.widget is self._window and self._expanded:
            # Tk 映射后才有最终装饰边框的 HWND。
            self._cancel("_restore_job")
            self._restore_job = self._window.after_idle(self._restore_placement)
            self._report_visibility(True)

    def _on_unmap(self, event):
        if event.widget is self._window:
            self._cancel("_poll_job")
            self._cancel("_fade_job")
            self._closing_on_leave = False
            if self._visible and self._preferences["floating"]:
                if self._expanded and self._window.state() == "iconic":
                    self._collapse()
            else:
                self._report_visibility(False)

    def _on_destroy(self, event):
        if event.widget is self._window:
            self._cancel_window_jobs()

    def _cancel_window_jobs(self):
        for attr in ("_poll_job", "_restore_job", "_geometry_job", "_focus_job",
                     "_hover_job", "_leave_job", "_ball_job", "_fade_job"):
            self._cancel(attr)

    def _cancel(self, attr):
        job = getattr(self, attr)
        if job is not None:
            setattr(self, attr, None)
            self._window.after_cancel(job)
