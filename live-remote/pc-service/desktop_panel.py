"""直播遥控的固定尺寸面板。内容区和各操作热区均使用 96 DPI 设计坐标。"""
import tkinter as tk
from tkinter import messagebox, ttk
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
_STAGE_STATUS = {
    "idle": ("未打开", ui.MUTED), "starting": ("正在打开", ui.WARN),
    "profile": ("个人主页", ui.BLUE), "room": ("等待推送", ui.WARN),
    "connected": ("已连接", ui.OK), "disconnected": ("已断开", ui.WARN),
    "stopping": ("正在关闭", ui.MUTED), "error": ("打开失败", ui.DANGER),
}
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
        self._icon_spec = (icon, 17 if vertical else 14, color) if icon else None
        if icon:
            self.configure(compound="top" if vertical else "left")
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


class _WordEditor(tk.Toplevel):
    """独立编辑草稿，面板自动收成球时仍可保存或取消。"""

    def __init__(self, parent, protection, save):
        from mate_requests import DEFAULT_FLY_THRESHOLD
        from song_vote import DEFAULT_EXCLUSIONS, DEFAULT_GIFT_THRESHOLD

        super().__init__(parent)
        self.withdraw()
        ui.install(self)
        self.title("互动设置与复盘")
        self.attributes("-topmost", True)
        self._protection = protection
        self._save = save
        pad = ui.px(self, 16)
        gap = ui.px(self, 8)
        ui.header(self, self.title(), "按 Ctrl + 回车可将所有页签的设置保存到本机。", icon="settings").pack(fill="x")
        footer = tk.Frame(self)
        footer.pack(side="bottom", fill="x", padx=pad, pady=pad)
        ui.button(footer, "打开复盘目录", self._open_review, icon="folder").pack(side="left")
        ui.button(footer, "保存", self._commit, kind="primary").pack(side="right")
        ui.button(footer, "取消", self.destroy).pack(side="right", padx=gap)
        # 去掉 clam 对选中页签的固定像素边距和亮边，切页时保持暗色主题的 DPI 尺寸。
        ttk.Style(self).map("Rules.TNotebook.Tab", padding=[], lightcolor=[])
        self.tabs = ttk.Notebook(self, style="Rules.TNotebook")
        self.tabs.pack(fill="both", expand=True, padx=pad)
        self.editor = self._page(
            "演唱屏蔽词", "开启保护后，演唱时隐藏命中评论。留空仅隐藏人数。\n"
            "命中评论始终记入复盘，标为疑似恶意。", protection.words)
        self.exclusion_editor = self._page(
            "点歌排除词", "含任一排除词的评论不计票，也不进入送礼点歌。\n"
            "留空关闭过滤。匹配歌名的原评论会记入复盘。", protection.exclusions, DEFAULT_EXCLUSIONS)
        self.gift_page = tk.Frame(self.tabs, bg=ui.CARD, padx=pad, pady=gap)
        self.tabs.add(self.gift_page, text="礼物门槛")
        self.display_threshold = self._threshold_row(
            "收到礼物", "gift", protection.gift_display_threshold,
            "填 0 显示全部。连续小额礼物合并后超过门槛就会显示。")
        tk.Frame(self.gift_page, height=ui.px(self, 1), bg=ui.LINE).pack(fill="x", pady=gap)
        self.threshold = self._threshold_row(
            "送礼点歌", "music", protection.gift_threshold,
            f"默认 {DEFAULT_GIFT_THRESHOLD} 抖币。礼物即使隐藏，达标后仍可触发点歌提醒。")
        tk.Frame(self.gift_page, height=ui.px(self, 1), bg=ui.LINE).pack(fill="x", pady=gap)
        self.fly_threshold = self._threshold_row(
            "送礼飘屏", "wave", protection.fly_threshold,
            f"默认 {DEFAULT_FLY_THRESHOLD} 抖币，填 0 全部飘屏。可在「绿幕样式」里模拟送礼。")
        self.bind("<Escape>", lambda event: self.destroy())
        # 点击页签后焦点留在 Notebook，仍要响应窗口内的保存快捷键。
        self.bind("<Control-Return>", self._commit)
        self.update_idletasks()
        # 小屏幕允许压缩文本区，保留完整的礼物设置和底部按钮。
        spare = max(0, self.editor.master.winfo_reqheight() - self.gift_page.winfo_reqheight())
        shrink = min(spare, self.editor.winfo_reqheight() // 2)
        self.minsize(self.winfo_reqwidth(), self.winfo_reqheight() - shrink)
        self.deiconify()
        self.editor.focus_set()

    def _threshold_row(self, title, icon, value, hint):
        gap = ui.px(self, 8)
        row = tk.Frame(self.gift_page, bg=ui.CARD)
        row.pack(fill="x", expand=True)
        head = tk.Frame(row, bg=ui.CARD)
        head.pack(fill="x")
        tk.Label(head, text="  " + title, image=ui.icon(self, icon, 16, ui.ACCENT), compound="left",
                 bg=ui.CARD, font=ui.font(self, 14, True)).pack(side="left")
        tk.Label(head, text="抖币", bg=ui.CARD).pack(side="right")
        entry = ttk.Entry(head, width=10, justify="center")
        entry.insert(0, str(value))
        entry.pack(side="right", padx=gap)
        entry.bind("<Control-Return>", self._commit)
        tk.Label(head, text="合并后总价大于", bg=ui.CARD, fg=ui.MUTED).pack(side="right")
        tk.Label(row, text=hint, bg=ui.CARD, fg=ui.MUTED, font=ui.font(self, 12)).pack(anchor="w", pady=(gap, 0))
        return entry

    def _page(self, title, hint, words, defaults=None):
        gap = ui.px(self, 8)
        body = tk.Frame(self.tabs, bg=ui.CARD, padx=ui.px(self, 12), pady=gap)
        self.tabs.add(body, text=title)
        tools = tk.Frame(body, bg=ui.CARD)
        tools.pack(fill="x", pady=(0, gap))
        tk.Label(tools, text=hint + "\n每行一个词，忽略大小写。", justify="left",
                 font=ui.font(self, 12), bg=ui.CARD, fg=ui.MUTED).pack(side="left")
        scroll = ttk.Scrollbar(body)
        scroll.pack(side="right", fill="y")
        editor = tk.Text(body, width=44, height=6, font=ui.font(self, 14), undo=True,
                         bd=0, padx=gap, pady=gap, highlightthickness=1, yscrollcommand=scroll.set)
        scroll.configure(command=editor.yview)
        editor.pack(fill="both", expand=True)
        editor.insert("1.0", "\n".join(words))
        editor.edit_reset()
        editor.bind("<Control-Return>", self._commit)

        def replace(items):
            editor.replace("1.0", "end-1c", "\n".join(items))
            editor.focus_set()

        if defaults is not None:
            ui.button(tools, "恢复内置", partial(replace, defaults)).pack(side="right")
        ui.button(tools, "清空", partial(replace, ()), kind="quiet").pack(side="right")
        return editor

    def _open_review(self):
        from mate_review import open_review_folder

        try:
            open_review_folder()
        except OSError as exc:
            messagebox.showerror("无法打开复盘目录", str(exc), parent=self)

    def _commit(self, event=None):
        from song_vote import MAX_GIFT_THRESHOLD

        thresholds = {}
        for key, title, entry in (("gift_display_threshold", "收到礼物", self.display_threshold),
                                  ("gift_threshold", "送礼点歌", self.threshold),
                                  ("fly_threshold", "送礼飘屏", self.fly_threshold)):
            value = entry.get().strip()
            if not value.isdecimal() or len(value) > len(str(MAX_GIFT_THRESHOLD)) or int(value) > MAX_GIFT_THRESHOLD:
                self.tabs.select(self.gift_page)
                messagebox.showerror(title, f"请输入 0 到 {MAX_GIFT_THRESHOLD} 之间的整数。", parent=self)
                entry.focus_set()
                entry.selection_range(0, "end")
                return "break"
            thresholds[key] = int(value)
        # 编辑期间仍可在面板上切换保护，保存时沿用当前开关。
        self._save(self._protection.enabled, self.editor.get("1.0", "end-1c").splitlines(),
                   exclusions=self.exclusion_editor.get("1.0", "end-1c").splitlines(), **thresholds)
        self.destroy()
        return "break"


class DesktopPanelView(tk.Frame):
    def __init__(self, parent, *, url, invoke, on_toggle_pin, scale=1.0, can_activate=None,
                 pinned_windows=None, protection=None, save_protection=None, votes=None, fly=None, pending=None):
        from mate_review import ReviewLog
        from mate_stage import SingingProtection, StageControl

        ui.install(parent)
        super().__init__(parent, bg=ui.BG)
        self._url = url
        self._invoke = invoke
        self._can_activate = can_activate
        self.pinned_windows = pinned_windows
        self._protection = protection or SingingProtection()
        self._save_protection = save_protection
        self._fly = fly
        self._stage_connected = False
        self._word_editor = None
        self._scale = scale
        self._root()._desktop_scale = scale
        self._copy_timer = None
        self._layout = []
        self._labels = []
        self._buttons = []
        self._managed = []
        self._style = ttk.Style(self)
        self._switch_styles = {}
        self._live_tab = self._button(self, "直播", partial(self._select_page, "live"), 10, 8, 43, 29)
        self._manage_tab = self._button(self, "管理", partial(self._select_page, "manage"), 56, 8, 43, 29)
        self._stage_tab = self._button(self, "场控", partial(self._select_page, "stage"), 102, 8, 43, 29)
        self._tabs = {"live": self._live_tab, "manage": self._manage_tab, "stage": self._stage_tab}
        self._service = self._label(self, "", 148, 8, 65, 29, bg=ui.BG, anchor="e")
        self._pin = _Switch(self, "置顶", on_toggle_pin)
        self._place(self._pin, 219, 8, 67, 29)
        self._pages = {"live": self._make_live_page(), "manage": self._make_manage_page(),
                       "stage": self._make_stage_page()}
        self._selected = "live"
        # 各页常驻，切换只改变叠放顺序。隐藏页跳过 Tab 焦点，避免键盘误操作。
        self._page_controls = {
            "live": (self._midi, *self._scenes.values(), *self._windows.values()),
            "manage": (*(button for button, _ in self._managed), self._copy, self._refresh_ip),
            "stage": (*self._stage_buttons.values(), self._protection_switch, self._fly_switch, self._edit_words),
        }
        for name, controls in self._page_controls.items():
            for control in controls:
                control.configure(takefocus=lambda path, key=name: key == self._selected and
                                  not self.nametowidget(path).instate(["disabled"]))
        self.set_scale(scale)
        self.update_chrome(False)
        self._last_state = None
        self.render({})
        self._stage = StageControl(self, self._render_stage, self._protection, votes, review_factory=ReviewLog,
                                   fly=fly, pending=pending)
        self._render_stage({})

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
        self._labels.append((label, size, bold, icon))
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
        web = self._button(remote, "打开网页", partial(self._invoke, "web"), 10, 32, 90, 32, icon="web")
        self._managed.append((web, "打开网页"))
        self._copy = self._button(remote, "复制地址", self._copy_address, 105, 32, 90, 32, icon="copy")
        self._copy.present("复制地址", tone="action")
        self._refresh_ip = self._button(remote, "刷新", partial(self._invoke, "refresh_ip"),
                                        200, 32, 66, 32, icon="refresh")
        return page

    def _make_stage_page(self):
        page = tk.Frame(self, bg=ui.BG)
        web = self._card(page, "抖音网页", 0, 100, "web")
        self._stage_status = self._label(web, "", 122, 6, 143, 21, anchor="e")
        self._stage_hint = self._label(web, "", 11, 29, 254, 21, size=12)
        board = self._card(page, "直播互动", 107, 105, "wave")
        self._interaction_hint = self._label(board, "", 113, 6, 152, 21, anchor="e")
        self._protection_switch = _Switch(board, "演唱保护", partial(self._stage_action, "protect"))
        self._place(self._protection_switch, 6, 29, 125, 27)
        self._protection_switch.present(self._protection.enabled)
        self._fly_switch = _Switch(board, "送礼飘屏", partial(self._stage_action, "fly"))
        self._place(self._fly_switch, 145, 29, 125, 27)
        self._stage_buttons = {
            "open": self._button(web, "", partial(self._stage_action, "open"), 10, 58, 108, 32),
            "refresh": self._button(web, "", partial(self._stage_action, "refresh"),
                                    124, 58, 60, 32, icon="refresh"),
            "stop": self._button(web, "", partial(self._stage_action, "stop"), 190, 58, 76, 32),
            "board": self._button(board, "", partial(self._stage_action, "board"), 10, 63, 148, 32),
        }
        self._edit_words = self._button(board, "", partial(self._stage_action, "words"),
                                        164, 63, 102, 32, icon="settings")
        self._edit_words.present("互动设置", tone="action")
        return page

    def _stage_action(self, action):
        if self._selected != "stage" or (self._can_activate and not self._can_activate()):
            return
        if action == "protect":
            self._update_protection(not self._protection.enabled, self._protection.words)
        elif action == "fly":
            if self._fly is not None:
                self._fly.set_enabled(not self._fly.enabled)
                self.sync_gift_fly()
        elif action == "words":
            if self._word_editor is None or not self._word_editor.winfo_exists():
                self._word_editor = _WordEditor(self, self._protection, self._update_protection)
            else:
                self._word_editor.deiconify()
                self._word_editor.lift()
                self._word_editor.focus_lastfor().focus_set()
        else:
            self._stage.action(action)

    def sync_gift_fly(self):
        """手机或电脑改开关后只更新控件，不能回发指令。允许连网页前预先打开。"""
        enabled = self._fly is not None and self._fly.enabled
        self._fly_switch.present(enabled, enabled=self._fly is not None)
        if not enabled:
            _text(self._interaction_hint, "演唱时隐藏人数和指定评论", ui.MUTED)
        elif not self._stage_connected:
            _text(self._interaction_hint, "飘屏等待抖音网页连接", ui.WARN)
        else:
            limit = self._protection.fly_threshold
            _text(self._interaction_hint, f"超过 {limit} 抖币飘屏" if limit else "全部礼物飘屏", ui.ACCENT)

    def _update_protection(self, enabled, words, *, exclusions=None, gift_threshold=None,
                           gift_display_threshold=None, fly_threshold=None):
        self._protection.configure(enabled, words, exclusions=exclusions, gift_threshold=gift_threshold,
                                   gift_display_threshold=gift_display_threshold, fly_threshold=fly_threshold)
        self._protection_switch.present(self._protection.enabled)
        self.sync_gift_fly()
        self._stage.refresh_board()
        if self._save_protection:
            self._save_protection(self._protection.settings())

    def _render_stage(self, state):
        """场控独立于音频和曲库服务，切页或刷新主面板不重置网页状态。"""
        phase = state.get("phase", "idle")
        self._stage_connected = phase == "connected"
        self.sync_gift_fly()
        status, color = _STAGE_STATUS[phase]
        _text(self._stage_status, "● " + status, color)
        _text(self._stage_hint, state.get("hint") or "开播后刷新个人主页，点头像进直播间")
        closed = phase in ("idle", "error")
        busy = phase in ("starting", "stopping")
        buttons = self._stage_buttons
        buttons["open"].present("打开个人主页" if closed else "显示网页",
                                tone="active" if closed else "regular", enabled=not busy)
        buttons["refresh"].present("刷新", tone="action", enabled=not closed and not busy)
        buttons["stop"].present("关闭网页", tone="action", enabled=not closed and phase != "stopping")
        board_open = state.get("board_open", False)
        can_open = phase == "connected" and not board_open
        buttons["board"].present("关闭看板" if board_open else "打开单屏看板",
                                 tone="active" if can_open else "regular", enabled=board_open or can_open)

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
        for label, size, bold, icon in self._labels:
            label.configure(font=ui.font(self, size, bold))
            if icon:
                label.configure(image=ui.icon(self, icon, 16, ui.ACCENT))
        self._remote_address.configure(font=("Consolas", -self._px(12)))
        for button in self._buttons:
            if button._icon_spec:
                button.configure(image=ui.icon(self, *button._icon_spec))
            button.apply_style()
        for switch in (*self._windows.values(), self._protection_switch, self._fly_switch):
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

    def close_stage(self):
        self._stage.close()

    def destroy(self):
        if self._copy_timer is not None:
            self.after_cancel(self._copy_timer)
        self.close_stage()
        super().destroy()

    def select_stage(self):
        """只展开场控页，等待用户手动打开网页。"""
        self._select_page("stage")

    def _select_page(self, selected):
        previous = self._selected
        self._selected = selected
        self._pages[selected].tkraise()
        if previous != selected and self.focus_get() in self._page_controls[previous]:
            self._tabs[selected].focus_set()
        for name, button in self._tabs.items():
            button.present(button.cget("text"), tone="tabOn" if selected == name else "tab")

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
