"""直播遥控的固定尺寸面板。内容区和各操作热区均使用 96 DPI 设计坐标。"""
import tkinter as tk
from tkinter import ttk
from functools import partial

from PIL import Image, ImageDraw, ImageTk

import desktop_theme as ui


_SCENES = {1: "聊天", 2: "湿唱", 3: "干唱", 4: "喇叭", 5: "闭麦"}
_WINDOW_ACTIONS = (
    ("lyrics", "绿幕歌词", "player_visible", "lyrics", ui.ACCENT),
    ("studio", "Studio One", "studio_visible", "wave", ui.BLUE),
    ("gifts", "礼物菜单", "gifts_visible", "gift", ui.LILAC),
)
_TOOLS = (
    ("library", "曲库管理", "music", ui.ACCENT), ("scan", "扫描导入", "import", ui.BLUE),
    ("style", "绿幕样式", "style", ui.LILAC), ("gift_config", "礼物配置", "gift", ui.LILAC),
    ("performer", "演唱者", "mic", ui.ACCENT), ("settings", "设置", "settings", ui.BLUE),
)
# 同一色系内区分当前场景、普通操作和闭麦。键盘焦点由主题绘制。
_TONES = {
    "tab": (ui.CARD, ui.BUTTON, ui.MUTED, 13, True),
    "tabOn": (ui.ACTIVE, "#204849", ui.ACCENT, 13, True),
    "regular": (ui.BUTTON, ui.HOVER, ui.TEXT, 12, True),
    "active": (ui.ACCENT, "#8CEBDB", ui.INK, 12, True),
    "danger": (ui.ROSE, "#623744", ui.DANGER, 12, True),
    "dangerOn": (ui.DANGER, "#FFB9C2", ui.INK, 12, True),
    "action": (ui.BUTTON, ui.HOVER, ui.TEXT, 12, False),
    "warning": (ui.ROSE, "#623744", ui.WARN, 12, False),
    "link": (ui.CARD, ui.BUTTON, ui.OK, 11, False),
    "offline": (ui.CARD, ui.BUTTON, ui.WARN, 11, False),
}


def _activate_on_return(event):
    event.widget.invoke()
    return "break"


def _text(widget, text, foreground=None):
    if widget.cget("text") != text:
        widget.configure(text=text)
    if foreground is not None and widget.cget("foreground") != foreground:
        widget.configure(foreground=foreground)


class _Button(ttk.Button):
    def __init__(self, parent, text, command, *, icon=None, color=ui.MUTED, vertical=False):
        super().__init__(parent, text=text, command=command, takefocus=True, cursor="hand2")
        if icon:
            self.configure(image=ui.icon(self, icon, 17 if vertical else 14, color),
                           compound="top" if vertical else "left")
        self._presentation = None
        self.bind("<Return>", _activate_on_return)

    def present(self, text, *, tone="regular", enabled=True):
        presentation = (text, tone, enabled)
        if presentation != self._presentation:
            self._presentation = presentation
            self.configure(text=text, cursor="hand2" if enabled else "arrow")
            self.state(["!disabled" if enabled else "disabled"])
            self.apply_style()

    def apply_style(self):
        if self._presentation:
            tone = self._presentation[1]
            color, over, fg, size, bold = _TONES[tone]
            self.configure(style=ui.rounded(self, tone, color, over=over, fg=fg, size=size,
                                            bold=bold, pressed=over if fg == ui.INK else ui.ACTIVE))


class _Switch(ttk.Checkbutton):
    """整个标签和轨道都可点击，选中状态以宿主回报为准。"""
    def __init__(self, parent, label, command, icon=None, color=None):
        self._command = command
        self._checked = False
        self._enabled = True
        self.value = tk.BooleanVar(parent, False)
        super().__init__(parent, text=label, variable=self.value, command=self._request, takefocus=True,
                         cursor="hand2")
        if icon:
            self.configure(image=ui.icon(self, icon, 17, color), compound="left", text="  " + label)
        self.bind("<Return>", _activate_on_return)

    def _request(self):
        self.value.set(self._checked)
        self._command()

    def present(self, checked, enabled=True):
        if checked != self._checked:
            self._checked = checked
            self.value.set(checked)
        if enabled != self._enabled:
            self._enabled = enabled
            self.state(["!disabled" if enabled else "disabled"])
            self.configure(cursor="hand2" if enabled else "arrow")


class DesktopPanelView(tk.Frame):
    def __init__(self, parent, *, url, invoke, on_toggle_pin, scale=1.0):
        ui.install(parent)
        super().__init__(parent, bg=ui.BG)
        self._url = url
        self._invoke = invoke
        self._scale = scale
        self._copy_timer = None
        self._layout = []
        self._buttons = []
        self._managed = []
        self._style = ttk.Style(self)
        self._switch_styles = {}
        self._live_tab = self._button(self, "直播", partial(self._select_page, "live"), 10, 8, 50, 29)
        self._manage_tab = self._button(self, "管理", partial(self._select_page, "manage"), 62, 8, 50, 29)
        self._service = self._label(self, "", 117, 8, 96, 29, bg=ui.BG, anchor="e")
        self._pin = _Switch(self, "置顶", on_toggle_pin)
        self._place(self._pin, 219, 8, 67, 29)
        self._pages = {"live": self._make_live_page(), "manage": self._make_manage_page()}
        self._selected = "live"
        # 两页常驻，切换只改变叠放顺序。隐藏页跳过 Tab 焦点，避免键盘误操作。
        self._page_controls = {
            "live": (self._midi, *self._scenes.values(), *self._windows.values()),
            "manage": (*(button for button, _ in self._managed), self._copy, self._refresh_ip),
        }
        for name, controls in self._page_controls.items():
            for control in controls:
                control.configure(takefocus=lambda path, key=name: key == self._selected and
                                  not self.nametowidget(path).instate(["disabled"]))
        self.set_scale(scale)
        self.update_chrome(False)
        self._last_state = None
        self.render({})

    def _px(self, n):
        return round(n * self._scale)

    def _place(self, widget, x, y, width, height):
        self._layout.append((widget, x, y, width, height))
        return widget

    def _label(self, parent, text, x, y, w, h, *, bg=ui.CARD, fg=ui.MUTED, size=11, bold=False,
               anchor="w", icon=None):
        label = tk.Label(parent, text=text, font=ui.font(parent, size, bold), bg=bg, fg=fg,
                         anchor=anchor, padx=0, pady=0, bd=0)
        if icon:
            label.configure(text=" " + text, compound="left", image=ui.icon(parent, icon, 16, ui.ACCENT))
        return self._place(label, x, y, w, h)

    def _button(self, parent, text, command, x, y, w, h, **kwargs):
        button = _Button(parent, text, command, **kwargs)
        self._buttons.append(button)
        return self._place(button, x, y, w, h)

    def _card(self, page, title, y, height, icon=None):
        card = ttk.Frame(page, style=ui.rounded(self, "Section", ui.CARD, radius=11, outline=ui.LINE))
        self._place(card, 10, y, 276, height)
        self._label(card, title, 11, 6, 100, 21, size=13, bold=True, fg=ui.TEXT, icon=icon)
        return card

    def _make_live_page(self):
        page = tk.Frame(self, bg=ui.BG)
        scenes = self._card(page, "声卡场景", 0, 73, "wave")
        self._midi = self._button(scenes, "", partial(self._invoke, "midi"), 135, 5, 133, 23)
        self._scenes = {sid: self._button(scenes, label, partial(self._invoke, f"scene:{sid}"),
                                          10 + (sid-1)*52, 32, 48, 31)
                        for sid, label in _SCENES.items()}
        windows = self._card(page, "直播窗口", 80, 132, "window")
        self._windows = {}
        for i, (key, label, _, icon, color) in enumerate(_WINDOW_ACTIONS):
            control = _Switch(windows, label, partial(self._invoke, key), icon, color)
            self._windows[key] = self._place(control, 7, 29 + 32*i, 262, 31)
        return page

    def _make_manage_page(self):
        page = tk.Frame(self, bg=ui.BG)
        tools = self._card(page, "快捷工具", 0, 130, "grid")
        self._library_count = self._label(tools, "", 120, 6, 144, 21, anchor="e")
        for i, (key, label, icon, color) in enumerate(_TOOLS):
            btn = self._button(tools, label, partial(self._invoke, key),
                               10 + 87*(i%3), 31 + 47*(i//3), 82, 42, icon=icon, color=color, vertical=True)
            self._managed.append((btn, label))
        remote = self._card(page, "局域网遥控", 137, 75, "link")
        self._remote_address = self._label(remote, self._url.partition("://")[2] or self._url,
                                           108, 6, 156, 21, anchor="e", size=12, fg=ui.ACCENT)
        self._remote_address.configure(font=("Consolas", -self._px(12)))
        web = self._button(remote, "打开网页", partial(self._invoke, "web"), 10, 32, 90, 32, icon="web")
        self._managed.append((web, "打开网页"))
        self._copy = self._button(remote, "复制地址", self._copy_address, 105, 32, 90, 32, icon="copy")
        self._copy.present("复制地址", tone="action")
        self._refresh_ip = self._button(remote, "刷新", partial(self._invoke, "refresh_ip"),
                                        200, 32, 66, 32, icon="refresh")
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
            (True, False): (ui.ACCENT, ui.INK),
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
        size = (self._px(26 if compact else 33), self._px(15 if compact else 18))
        gap = self._px(3) if compact else 0
        key = (compact, size, gap)
        if key not in self._switch_styles:
            token = f"LiveSwitch{size[0]}x{size[1]}_{int(compact)}"
            indicator = token + ".indicator"
            name = token + ".TCheckbutton"
            cache = vars(self._root()).setdefault("_desktop_switches", {})
            if token not in cache:
                images = tuple(
                    ImageTk.PhotoImage(self._switch_bitmap(size, gap, selected, disabled), master=self._root())
                    for selected, disabled in ((False, False), (True, False), (False, True), (True, True))
                )
                cache[token] = images
                self._style.element_create(indicator, "image", images[0], ("disabled", "selected", images[3]),
                                           ("disabled", images[2]), ("selected", images[1]))
                self._style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                    (indicator, {"side": "right", "sticky": "e"}),
                    ("Checkbutton.label", {"side": "left", "sticky": "w"}),
                ]})])
                self._style.configure(name, font=ui.font(self, 11 if compact else 13),
                                      background=ui.BG if compact else ui.CARD, foreground=ui.TEXT,
                                      padding=(self._px(3 if compact else 6), 0))
                self._style.map(name, background=[("active", ui.BUTTON), ("focus", ui.BUTTON)],
                                foreground=[("disabled", ui.DIM)])
            self._switch_styles[key] = name
        return self._switch_styles[key]

    def set_scale(self, scale):
        self._scale = float(scale or 1.0)
        self._root()._desktop_scale = self._scale
        for widget, x, y, w, h in self._layout:
            widget.place(x=self._px(x), y=self._px(y), width=self._px(w), height=self._px(h))
        for button in self._buttons:
            button.apply_style()
        for switch in self._windows.values():
            switch.configure(style=self._switch_style(False))
        self._pin.configure(style=self._switch_style(True))
        for page in self._pages.values():
            page.place(x=0, y=self._px(45), relwidth=1, height=self._px(212))
        self._select_page(self._selected)

    def _copy_address(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self._url)
            outcome = "已复制"
        except tk.TclError:
            outcome = "复制失败"
        self._copy.present(outcome, tone="action")
        if self._copy_timer is not None:
            self.after_cancel(self._copy_timer)
        self._copy_timer = self.after(1500, self._reset_copy_label)

    def _reset_copy_label(self):
        self._copy_timer = None
        self._copy.present("复制地址", tone="action")

    def destroy(self):
        if self._copy_timer is not None:
            self.after_cancel(self._copy_timer)
        super().destroy()

    def _select_page(self, selected):
        previous = self._selected
        self._selected = selected
        self._pages[selected].tkraise()
        if previous != selected and self.focus_get() in self._page_controls[previous]:
            (self._live_tab if selected == "live" else self._manage_tab).focus_set()
        self._live_tab.present("直播", tone="tabOn" if selected == "live" else "tab")
        self._manage_tab.present("管理", tone="tabOn" if selected == "manage" else "tab")

    def update_chrome(self, pinned):
        self._pin.present(bool(pinned))

    def render(self, state):
        if state == self._last_state:
            return
        self._last_state = dict(state)
        ready = bool(state.get("service_ready"))
        connected = bool(state.get("studio_connected"))
        vst = state.get("studio_mode") == "vst3"
        pending = vst and bool(state.get("studio_pending"))
        mode = "VST3" if vst else "MIDI"
        scene = state.get("scene")
        active_scene = _SCENES.get(scene, "多轨开启" if vst else "未选场景")
        _text(self._service, "● 服务就绪" if ready else "● 正在启动", ui.OK if ready else ui.WARN)
        if not vst and not connected and state.get("studio_error"):
            self._midi.present("MIDI 待归位  ›", tone="offline")
        elif not connected:
            self._midi.present(f"连接 {mode}  ›", tone="offline")
        elif pending:
            self._midi.present("VST3 · 待确认  ›", tone="offline")
        elif vst and state.get("studio_error"):
            self._midi.present("切换失败 · 查看  ›", tone="offline")
        else:
            self._midi.present(f"{active_scene} · {mode} 已连接  ›", tone="link")
        for sid, label in _SCENES.items():
            # 宿主回报后才高亮。等待期间仍能改选场景或立即闭麦。
            active = connected and not pending and not state.get("studio_error") and scene == sid
            tone = ("dangerOn" if active else "danger") if sid == 5 else ("active" if active else "regular")
            self._scenes[sid].present(label, tone=tone, enabled=ready and connected)

        for action, _, key, *_ in _WINDOW_ACTIONS:
            self._windows[action].present(bool(state.get(key)), ready)
        _text(self._library_count, f"曲库  {state.get('lib_count', 0)} 首" if ready else "等待服务")
        for button, label in self._managed:
            button.present(label, tone="action", enabled=ready)

        url = state.get("remote_url")
        if url and url != self._url:
            self._url = url
            _text(self._remote_address, url.partition("://")[2] or url)
            if self._copy_timer is not None:
                self.after_cancel(self._copy_timer)
                self._reset_copy_label()
        refreshing = bool(state.get("remote_url_refreshing"))
        if refreshing:
            self._refresh_ip.present("刷新中", tone="action", enabled=False)
        elif state.get("remote_url_error"):
            self._refresh_ip.present("重试", tone="warning", enabled=ready)
        else:
            self._refresh_ip.present("刷新", tone="action", enabled=ready)
