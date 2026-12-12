# -*- coding: utf-8 -*-
"""紧凑的桌面直播面板。显示宿主快照，把用户操作交回宿主。"""
import tkinter as tk
from itertools import count
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk


_BG = "#10141C"
_CARD = "#191F2B"
_LINE = "#2D394A"
_TEXT = "#F1F5FB"
_MUTED = "#AAB8CB"
_ACCENT = "#67D8F7"
_ACTIVE = "#163441"
_BUTTON = "#253040"
_HOVER = "#303D50"
_OK = "#79DCAF"
_WARN = "#FFD194"
_DANGER = "#FFADB2"
_DANGER_BG = "#432831"

_PANEL_STYLES = count()
_SCENES = {1: "聊天", 2: "湿唱", 3: "干唱", 4: "喇叭", 5: "闭麦"}
_WINDOW_ACTIONS = (
    ("lyrics", "绿幕歌词", "player_visible"),
    ("studio", "Studio One", "studio_visible"),
    ("gifts", "礼物菜单", "gifts_visible"),
)


def _activate_on_return(event):
    event.widget.invoke()
    return "break"


def _text(widget, text, foreground=None):
    if widget.cget("text") != text:
        widget.configure(text=text)
    if foreground is not None and widget.cget("foreground") != foreground:
        widget.configure(foreground=foreground)


class _Button(tk.Button):
    def __init__(self, parent, text, command, font):
        super().__init__(
            parent, text=text, command=command, font=font, takefocus=True,
            relief="flat", overrelief="flat", borderwidth=0,
            fg=_TEXT, bg=_BUTTON, activebackground=_HOVER, activeforeground=_TEXT,
            disabledforeground="#7F8CA1", highlightbackground=_LINE, highlightcolor=_ACCENT,
            highlightthickness=1, cursor="hand2",
        )
        self._presentation = None
        self.bind("<Return>", _activate_on_return)

    def present(self, text, *, tone="regular", enabled=True):
        presentation = (text, tone, enabled)
        if presentation == self._presentation:
            return
        self._presentation = presentation
        background, color = {
            "regular": (_BUTTON, _TEXT),
            "active": (_ACTIVE, _ACCENT),
            "warning": (_BUTTON, _WARN),
            "danger": (_BUTTON, _DANGER),
            "danger-active": (_DANGER_BG, _DANGER),
        }[tone]
        self.configure(
            text=text, background=background if enabled else _BUTTON, foreground=color,
            highlightbackground=_ACCENT if enabled and tone == "active" else _LINE,
            state="normal" if enabled else "disabled", takefocus=enabled,
            cursor="hand2" if enabled else "arrow",
        )


class _Switch(tk.Frame):
    """整行是一个原生复选控件，最终档位以上报状态为准。"""

    def __init__(self, parent, label, command, *, background):
        super().__init__(parent, background=background, highlightbackground=background, highlightthickness=1)
        self._background = background
        self._command = command
        self._checked = False
        self._enabled = True
        self.value = tk.BooleanVar(self, False)
        self.control = ttk.Checkbutton(
            self, text=label, variable=self.value, command=self._request, takefocus=True, cursor="hand2",
        )
        self.control.pack(fill="both", expand=True)
        self.control.bind("<Return>", _activate_on_return)
        self.control.bind("<FocusIn>", lambda _event: self.configure(highlightbackground=_ACCENT))
        self.control.bind("<FocusOut>", lambda _event: self.configure(highlightbackground=self._background))

    def _request(self):
        self.value.set(self._checked)
        self._command()

    def present(self, checked, enabled=True):
        if checked != self._checked:
            self._checked = checked
            self.value.set(checked)
        if enabled != self._enabled:
            self._enabled = enabled
            self.control.state(["!disabled" if enabled else "disabled"])
            self.control.configure(takefocus=enabled, cursor="hand2" if enabled else "arrow")


class DesktopPanelView(tk.Frame):
    """直播页仅保留声卡场景和窗口显隐，管理项共用现有编辑器。"""

    def __init__(self, parent, *, url, invoke, on_toggle_pin, scale=1.0):
        super().__init__(parent, bg=_BG)
        self._url = url
        self._invoke = invoke
        self._scale = 1.0
        self._applied_scale = None
        self._copy_timer = None
        self._layout = []
        self._buttons = []
        self._switch_styles = {}
        self._managed = []
        self._style = ttk.Style(self)
        self._style_token = f"DesktopPanel{next(_PANEL_STYLES)}"
        self._font_sizes = {"heading": 13, "button": 12, "detail": 11, "address": 12}
        self._fonts = {
            name: tkfont.Font(
                root=self,
                family="Consolas" if name == "address" else "Microsoft YaHei UI",
                size=-size,
                weight="bold" if name in ("heading", "button") else "normal",
            )
            for name, size in self._font_sizes.items()
        }
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = tk.Frame(self, bg=_BG)
        self._place(header.grid, row=0, column=0, sticky="ew", pady=(0, 9))
        header.columnconfigure(2, weight=1)
        self._live_tab = self._button(header, "直播", lambda: self._select_page("live"), compact=True)
        self._live_tab.grid(row=0, column=0)
        self._manage_tab = self._button(header, "管理", lambda: self._select_page("manage"), compact=True)
        self._place(self._manage_tab.grid, row=0, column=1, padx=(4, 0))
        self._service = self._label(header)
        self._place(self._service.grid, row=0, column=3, padx=(8, 5), sticky="e")
        self._pin = _Switch(header, "置顶", on_toggle_pin, background=_BG)
        self._pin.grid(row=0, column=4, sticky="e")

        self._pages = {"live": self._make_live_page(), "manage": self._make_manage_page()}
        for page in self._pages.values():
            page.grid(row=1, column=0, sticky="new")
        self._select_page("live")

        self.set_scale(scale)
        self.update_chrome(False)
        self.render({})

    def _px(self, logical):
        return round(logical * self._scale)

    def _place(self, arrange, *, padx=0, pady=0, **options):
        def scaled(value):
            return tuple(map(self._px, value)) if isinstance(value, tuple) else self._px(value)

        def apply():
            arrange(padx=scaled(padx), pady=scaled(pady), **options)

        self._layout.append(apply)
        apply()

    def _label(self, parent, text="", kind="detail", *, bg=_BG, fg=_MUTED):
        return tk.Label(
            parent, text=text, font=self._fonts[kind], bg=bg, fg=fg, anchor="w",
            padx=0, pady=0, borderwidth=0,
        )

    def _button(self, parent, text, command, *, compact=False):
        button = _Button(parent, text, command, self._fonts["button"])
        self._buttons.append((button, compact))
        return button

    def _action(self, parent, text, key, *, manage=False):
        button = self._button(parent, text, lambda: self._invoke(key))
        if manage:
            self._managed.append((button, text))
        return button

    def _card(self, parent, title, *, dense=False, last=False):
        card = tk.Frame(parent, bg=_CARD, highlightbackground=_LINE, borderwidth=0, highlightthickness=1)
        gap = 5 if dense else 7
        self._place(card.pack, fill="x", pady=(0, 0 if last else gap))
        heading = tk.Frame(card, bg=_CARD)
        self._place(heading.pack, fill="x", padx=8, pady=(4, 4) if dense else (6, 5))
        self._label(heading, title, "heading", bg=_CARD, fg=_TEXT).pack(side="left")
        content = tk.Frame(card, bg=_CARD)
        self._place(content.pack, fill="x", padx=7, pady=(0, gap))
        return heading, content

    def _button_row(self, parent, buttons):
        for column, button in enumerate(buttons):
            parent.columnconfigure(column, weight=1, uniform="controls")
            self._place(button.grid, row=0, column=column, sticky="nsew", padx=(4 if column else 0, 0))

    def _make_live_page(self):
        page = tk.Frame(self, bg=_BG)
        heading, scenes = self._card(page, "声卡场景")
        self._midi = self._label(heading, bg=_CARD)
        self._midi.pack(side="right")
        self._scenes = {sid: self._action(scenes, label, f"scene:{sid}") for sid, label in _SCENES.items()}
        self._button_row(scenes, self._scenes.values())

        _, windows = self._card(page, "直播窗口", last=True)
        self._windows = {}
        for key, label, _ in _WINDOW_ACTIONS:
            control = _Switch(windows, label, lambda action=key: self._invoke(action), background=_CARD)
            self._place(control.pack, fill="x", pady=(1, 0))
            self._windows[key] = control
        return page

    def _make_manage_page(self):
        page = tk.Frame(self, bg=_BG)
        heading, library = self._card(page, "曲库", dense=True)
        self._library_count = self._label(heading, bg=_CARD)
        self._library_count.pack(side="right")
        self._button_row(library, (
            self._action(library, "曲库管理", "library", manage=True),
            self._action(library, "扫描导入", "scan", manage=True),
        ))

        _, settings = self._card(page, "直播设置", dense=True)
        self._button_row(settings, (
            self._action(settings, "绿幕样式", "style", manage=True),
            self._action(settings, "礼物配置", "gift_config", manage=True),
            self._action(settings, "设置演唱者", "performer", manage=True),
        ))

        heading, remote = self._card(page, "局域网遥控", dense=True, last=True)
        address = self._url.partition("://")[2] or self._url
        self._remote_address = self._label(heading, address, "address", bg=_CARD)
        self._remote_address.pack(side="right")
        self._copy = self._button(remote, "复制地址", self._copy_address)
        self._refresh_ip = self._action(remote, "刷新", "refresh_ip")
        self._button_row(remote, (self._action(remote, "打开网页", "web", manage=True), self._copy, self._refresh_ip))
        return page

    @staticmethod
    def _switch_bitmap(size, gap, checked, disabled):
        width, height = size
        resolution = 4
        w, h, lead = (width + gap) * resolution, height * resolution, gap * resolution
        art = Image.new("RGBA", (w, h))
        draw = ImageDraw.Draw(art)
        track, thumb = {
            (False, False): ("#49576A", "#E7EDF5"),
            (True, False): (_ACCENT, "#153541"),
            (False, True): ("#333C49", "#A3B6BE"),
            (True, True): ("#34515D", "#A3B6BE"),
        }[(checked, disabled)]
        draw.rounded_rectangle((lead, 0, w - 1, h - 1), radius=h // 2, fill=track)
        inset = max(2 * resolution, h // 7)
        left = w - h + inset if checked else lead + inset
        diameter = h - 2 * inset
        draw.ellipse((left, inset, left + diameter - 1, inset + diameter - 1), fill=thumb)
        return art.resize((width + gap, height), Image.Resampling.LANCZOS)

    def _switch_style(self, compact):
        size = (self._px(23 if compact else 31), self._px(13 if compact else 17))
        gap = self._px(5) if compact else 0
        padding = (self._px(4 if compact else 7), self._px(4))
        cache_key = (compact, size, gap, padding)
        if cache_key not in self._switch_styles:
            token = f"{self._style_token}_{len(self._switch_styles)}"
            indicator = token + ".indicator"
            name = token + ".TCheckbutton"
            images = tuple(
                ImageTk.PhotoImage(self._switch_bitmap(size, gap, selected, disabled), master=self)
                for selected, disabled in ((False, False), (True, False), (False, True), (True, True))
            )
            self._style.element_create(
                indicator, "image", images[0],
                ("disabled", "selected", images[3]), ("disabled", images[2]), ("selected", images[1]),
            )
            self._style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Checkbutton.label", {"side": "left", "sticky": "w"}),
                (indicator, {"side": "right", "sticky": "e"}),
            ]})])
            background = _BG if compact else _CARD
            active = "#212A37" if compact else _BUTTON
            self._style.configure(
                name, font=self._fonts["detail" if compact else "button"],
                background=background, foreground=_TEXT, padding=padding,
            )
            self._style.map(name, background=[("active", active)], foreground=[("disabled", "#8390A2")])
            self._switch_styles[cache_key] = (name, images)
        return self._switch_styles[cache_key][0]

    def set_scale(self, scale):
        """宿主按显示器 DPI 调用，直接重绘该尺寸的开关。"""
        scale = float(scale or 1.0)
        if scale == self._applied_scale:
            return
        self._scale = self._applied_scale = scale
        self.configure(padx=self._px(9), pady=self._px(8))
        for name, size in self._font_sizes.items():
            self._fonts[name].configure(size=-self._px(size))
        for layout in self._layout:
            layout()
        for button, compact in self._buttons:
            button.configure(
                padx=self._px(7 if compact else 5), pady=self._px(3 if compact else 4),
                highlightthickness=max(1, self._px(1)),
            )
        row_style = self._switch_style(False)
        pin_style = self._switch_style(True)
        for switch in self._windows.values():
            switch.control.configure(style=row_style)
        self._pin.control.configure(style=pin_style)

    def _copy_address(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self._url)
            outcome = "已复制"
        except tk.TclError:
            outcome = "复制失败"
        self._copy.present(outcome)
        if self._copy_timer is not None:
            self.after_cancel(self._copy_timer)
        self._copy_timer = self.after(1500, self._reset_copy_label)

    def _reset_copy_label(self):
        self._copy_timer = None
        self._copy.present("复制地址")

    def destroy(self):
        if self._copy_timer is not None:
            self.after_cancel(self._copy_timer)
        super().destroy()

    def _select_page(self, selected):
        for name, page in self._pages.items():
            if name == selected:
                page.grid()
            else:
                page.grid_remove()
        self._live_tab.present("直播", tone="active" if selected == "live" else "regular")
        self._manage_tab.present("管理", tone="active" if selected == "manage" else "regular")

    def update_chrome(self, pinned):
        self._pin.present(bool(pinned))

    def render(self, state):
        ready = bool(state.get("service_ready"))
        midi = bool(state.get("studio_connected"))
        scene = state.get("scene")
        active_scene = _SCENES.get(scene, "未选场景")
        _text(self._service, "● 服务就绪" if ready else "● 正在启动", _OK if ready else _WARN)
        _text(self._midi, f"{active_scene} · MIDI 已连接" if midi else "MIDI 未连接", _OK if midi else _WARN)
        for sid, label in _SCENES.items():
            active = midi and scene == sid
            tone = ("danger-active" if active else "danger") if sid == 5 else ("active" if active else "regular")
            self._scenes[sid].present(label, tone=tone, enabled=ready and midi)

        for action, _, key in _WINDOW_ACTIONS:
            self._windows[action].present(bool(state.get(key)), ready)
        _text(self._library_count, f"{state.get('lib_count', 0)} 首" if ready else "等待服务")
        for button, label in self._managed:
            button.present(label, enabled=ready)

        url = state.get("remote_url")
        if url and url != self._url:
            self._url = url
            _text(self._remote_address, url.partition("://")[2] or url)
            if self._copy_timer is not None:
                self.after_cancel(self._copy_timer)
                self._reset_copy_label()
        refreshing = bool(state.get("remote_url_refreshing"))
        if refreshing:
            self._refresh_ip.present("刷新中", enabled=False)
        elif state.get("remote_url_error"):
            self._refresh_ip.present("失败 · 重试", tone="warning", enabled=ready)
        else:
            self._refresh_ip.present("刷新", enabled=ready)
