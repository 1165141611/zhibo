"""Windows 直播遥控桌面组件。Tk 资源随各自解释器释放，所有尺寸使用 96 DPI 逻辑像素。"""
import ctypes
import sys
import tkinter as tk
from functools import cache
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk

from desktop_dpi import desktop_dpi_scale


BG = "#10141E"
CARD = "#191F2D"
FIELD = "#101620"
LINE = "#2B3548"
TEXT = "#F2F6FF"
MUTED = "#A5B3C9"
ACCENT = "#64DFCD"
INK = "#09231F"
ACTIVE = "#163A3D"
BUTTON = "#283348"
HOVER = "#34425B"
OK = "#6DE0B4"
WARN = "#F4C782"
DANGER = "#FF929F"
DIM = "#778599"
ROSE = "#482733"
LILAC = "#B8B2FF"
BLUE = "#83B9FF"


def px(widget, n):
    root = widget._root()
    if not hasattr(root, "_desktop_scale"):
        root._desktop_scale = desktop_dpi_scale(widget)
    return round(n * root._desktop_scale)


def font(widget, size=13, bold=False):
    return "Microsoft YaHei UI", -px(widget, size), "bold" if bold else "normal"


# 24 × 24 线性图标，统一线宽。按目标 DPI 超采样一次，避免依赖系统字体或表情字形。
_PATHS = {
    "music": ((9, 17, 9, 6, 20, 3, 20, 15), (9, 10, 20, 7)),
    "list": ((8, 6, 21, 6), (8, 12, 21, 12), (8, 18, 21, 18),
             (3, 6, 4, 6), (3, 12, 4, 12), (3, 18, 4, 18)),
    "search": ((15, 15, 21, 21),),
    "plus": ((4, 12, 20, 12), (12, 4, 12, 20)),
    "edit": ((4, 15, 16, 3, 21, 8, 9, 20, 3, 21, 4, 15), (13, 6, 18, 11)),
    "play": ((6, 3, 21, 12, 6, 21, 6, 3),),
    "pause": ((8, 5, 8, 19), (16, 5, 16, 19)),
    "close": ((5, 5, 19, 19), (5, 19, 19, 5)),
    "check": ((3, 12, 9, 18, 21, 5),),
    "trash": ((3, 6, 21, 6), (9, 6, 9, 3, 15, 3, 15, 6), (5, 6, 7, 21, 17, 21, 19, 6),
              (10, 10, 10, 17), (14, 10, 14, 17)),
    "import": ((12, 2, 12, 15), (7, 10, 12, 15, 17, 10), (3, 15, 3, 21, 21, 21, 21, 15)),
    "settings": ((3, 7, 6, 7), (12, 7, 21, 7), (3, 17, 12, 17), (18, 17, 21, 17)),
    "phone": ((10, 18, 14, 18),),
    "link": ((9, 15, 15, 9), (7, 10, 3, 14, 3, 18, 6, 21, 10, 21, 14, 17),
             (10, 7, 14, 3, 18, 3, 21, 6, 21, 10, 17, 14)),
    "scan": ((3, 8, 3, 3, 8, 3), (16, 3, 21, 3, 21, 8), (21, 16, 21, 21, 16, 21),
             (3, 16, 3, 21, 8, 21), (5, 12, 19, 12)),
    "gift": ((3, 12, 3, 8, 21, 8, 21, 12, 3, 12), (5, 12, 5, 21, 19, 21, 19, 12),
             (12, 21, 12, 8, 9, 3, 6, 3, 5, 5, 7, 8), (12, 8, 15, 3, 18, 3, 19, 5, 17, 8)),
    "style": ((4, 8, 4, 4, 20, 4, 20, 8), (12, 4, 12, 20), (8, 20, 16, 20)),
    "up": ((5, 15, 12, 8, 19, 15),),
    "down": ((5, 9, 12, 16, 19, 9),),
    "right": ((9, 5, 16, 12, 9, 19),),
    "reset": ((3, 3, 3, 10, 10, 10),),
    "refresh": ((16, 9, 21, 9, 21, 4), (8, 15, 3, 15, 3, 20)),
    "wave": ((3, 10, 3, 14), (7.5, 6, 7.5, 18), (12, 3, 12, 21),
             (16.5, 6, 16.5, 18), (21, 10, 21, 14)),
    "window": ((3, 9, 21, 9),),
    "lyrics": ((6, 8, 18, 8), (6, 12, 13, 12), (6, 16, 16, 16)),
    "copy": ((6, 16, 3, 16, 3, 3, 16, 3, 16, 6),),
    "exit": ((11, 3, 4, 3, 4, 21, 11, 21), (10, 12, 21, 12), (16, 7, 21, 12, 16, 17)),
    "user": ((4, 21, 4, 18, 6, 15, 9, 14, 15, 14, 18, 15, 20, 18, 20, 21),),
    "mic": ((4, 11, 5, 14, 8, 17, 12, 18, 16, 17, 19, 14, 20, 11), (12, 18, 12, 22)),
    "web": ((3, 12, 21, 12),),
    "folder": ((2, 5, 9, 5, 12, 8, 22, 8, 22, 20, 2, 20, 2, 5),),
    "grid": (),
}
_CIRCLES = {
    "music": ((6, 18, 3), (17, 16, 3)), "search": ((10, 10, 7),),
    "settings": ((9, 7, 3), (15, 17, 3)), "user": ((12, 7, 4),), "web": ((12, 12, 10),),
}
_BOXES = {
    "mic": ((8, 2, 16, 14, 4),), "phone": ((6, 2, 18, 22, 2),),
    "window": ((2, 4, 22, 20, 3),), "lyrics": ((2, 3, 22, 21, 3),),
    "copy": ((8, 8, 21, 21, 2),),
    "grid": tuple((x, y, x + 7, y + 7, 1.5) for x in (3, 14) for y in (3, 14)),
}


def _draw_icon(name, size, color):
    res = max(96, size * 4)
    scale = res / 24
    width = round(1.95 * scale)
    art = Image.new("RGBA", (res, res))
    draw = ImageDraw.Draw(art)
    for path in _PATHS[name]:
        draw.line([round(v * scale) for v in path], width=width, fill=color, joint="curve")
        for x, y in (path[:2], path[-2:]):
            r = width / 2
            draw.ellipse((x * scale - r, y * scale - r, x * scale + r, y * scale + r), fill=color)
    for x, y, r in _CIRCLES.get(name, ()):
        radius = scale * (r + .8)
        draw.ellipse((x * scale - radius, y * scale - radius, x * scale + radius, y * scale + radius),
                     outline=color, width=width)
    for *box, radius in _BOXES.get(name, ()):
        draw.rounded_rectangle([v * scale for v in box], radius=radius * scale, outline=color, width=width)
    if name == "web":
        draw.ellipse((8 * scale, 2 * scale, 16 * scale, 22 * scale), outline=color, width=width)
    if name in ("refresh", "reset"):
        rect = tuple(v * scale for v in (2, 2, 22, 22))
        if name == "reset":
            draw.arc(rect, 205, 520, fill=color, width=width)
        else:
            for start in (20, 200):
                draw.arc(rect, start, start + 140, fill=color, width=width)
    return art.resize((size, size), Image.Resampling.LANCZOS)


def _icon(widget, name, size=16, color=MUTED):
    root = widget._root()
    cache = vars(root).setdefault("_desktop_icons", {})
    pixels = px(widget, size)
    key = name, pixels, color
    if key not in cache:
        cache[key] = ImageTk.PhotoImage(_draw_icon(*key), master=root)
    return cache[key]


icon = _icon


def _title(widget):
    if sys.platform != "win32":
        return
    try:
        hwnd = ctypes.c_void_p(int(widget.wm_frame(), 0))
        attr = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        for code, value in ((20, 1), (35, 0x1E1410), (34, 0x48352B)):
            attr(hwnd, code, ctypes.byref(ctypes.c_int(value)), 4)
    except (AttributeError, OSError, tk.TclError, ValueError):
        pass


def install(window):
    """在主根预热，工具窗即开即用。每个解释器只设置一次字体和 ttk 元素。"""
    root = window._root()
    if not getattr(root, "_desktop_ready", False):
        base = font(root)
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name, root=root).configure(family=base[0], size=base[1])
        for key, value in {
            "*Font": base, "*Background": BG, "*Foreground": TEXT,
            "*activeBackground": HOVER, "*activeForeground": TEXT,
            "*disabledForeground": DIM, "*highlightColor": ACCENT, "*highlightBackground": LINE,
            "*insertBackground": TEXT, "*selectBackground": ACTIVE, "*selectForeground": TEXT,
            "*Button.background": BUTTON, "*Button.relief": "flat", "*Button.borderWidth": 0,
            "*Button.cursor": "hand2", "*Button.padX": px(root, 10), "*Button.padY": px(root, 5),
            "*Checkbutton.selectColor": FIELD, "*Radiobutton.selectColor": FIELD,
            "*Checkbutton.cursor": "hand2", "*Radiobutton.cursor": "hand2",
            "*Entry.background": FIELD, "*Entry.relief": "flat", "*Entry.highlightThickness": 1,
            "*Entry.borderWidth": px(root, 5), "*Text.background": FIELD,
            "*Listbox.background": FIELD, "*Listbox.relief": "flat", "*Listbox.borderWidth": 0,
            "*Listbox.selectBackground": ACTIVE, "*Listbox.selectForeground": ACCENT,
            "*Label.borderWidth": 0, "*Scale.troughColor": FIELD, "*Scale.background": CARD,
            "*Scale.activeBackground": ACCENT, "*Scale.highlightThickness": 0,
        }.items():
            root.option_add(key, value, 60)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", background=BG, foreground=TEXT, font=base, fieldbackground=FIELD,
                        troughcolor=FIELD, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        selectbackground=ACTIVE, selectforeground=TEXT, focuscolor=ACCENT)
        style.map(".", foreground=[("disabled", DIM)])
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            style.configure(name, padding=px(root, 5), arrowsize=px(root, 14),
                            arrowcolor=MUTED, insertcolor=TEXT, background=BUTTON)
            style.map(name, fieldbackground=[("disabled", CARD), ("readonly", FIELD)],
                      foreground=[("disabled", DIM), ("readonly", TEXT)],
                      bordercolor=[("focus", ACCENT), ("active", MUTED)],
                      lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)],
                      background=[("active", HOVER), ("readonly", BUTTON)])
        style.configure("TButton", background=BUTTON, padding=(px(root, 10), px(root, 5)))
        style.map("TButton", background=[("pressed", ACTIVE), ("active", HOVER)])
        for name in ("TCheckbutton", "TRadiobutton"):
            style.configure(name, indicatorbackground=FIELD, indicatorforeground=ACCENT, padding=px(root, 3))
            style.map(name, background=[("active", BUTTON)], foreground=[("disabled", DIM), ("selected", ACCENT)],
                      indicatorbackground=[("selected", ACTIVE), ("active", HOVER)])
        style.configure("TNotebook", tabmargins=0, borderwidth=0)
        style.configure("TNotebook.Tab", font=font(root, 13, True), background=CARD,
                        padding=(px(root, 18), px(root, 7)), foreground=MUTED)
        style.map("TNotebook.Tab", background=[("selected", ACTIVE), ("active", HOVER)],
                  foreground=[("selected", ACCENT), ("active", TEXT)], expand=[("selected", (0, 0, 0, 0))])
        style.configure("Treeview", rowheight=px(root, 35), background=CARD, borderwidth=0)
        style.map("Treeview", background=[("selected", ACTIVE)], foreground=[("selected", TEXT)])
        style.configure("Treeview.Heading", font=font(root, 12, True), foreground=MUTED,
                        background=BUTTON, padding=px(root, 5), relief="flat")
        style.map("Treeview.Heading", background=[("active", HOVER)])
        style.configure("TScrollbar", background=HOVER, arrowcolor=MUTED, arrowsize=px(root, 13),
                        troughcolor=BG, borderwidth=0, gripcount=0)
        style.map("TScrollbar", background=[("active", DIM), ("pressed", MUTED)])
        style.configure("TProgressbar", background=ACCENT, lightcolor=ACCENT, darkcolor=ACCENT)
        style.configure("TScale", background=ACCENT, sliderlength=px(root, 15))
        style.map("TScale", background=[("disabled", HOVER), ("active", OK)])
        root._desktop_ready = True
    window.configure(background=BG)
    if not getattr(window, "_desktop_title", False):
        window._desktop_title = True
        window.bind("<Map>", lambda event: _title(window) if event.widget is window else None, add="+")


@cache
def _region_functions():
    from ctypes import wintypes
    gdi = ctypes.WinDLL("gdi32")
    create = gdi.CreateRoundRectRgn
    create.argtypes, create.restype = (ctypes.c_int,) * 6, wintypes.HANDLE
    apply = ctypes.WinDLL("user32").SetWindowRgn
    apply.argtypes = (wintypes.HWND, wintypes.HANDLE, wintypes.BOOL)
    release = gdi.DeleteObject
    release.argtypes = (wintypes.HANDLE,)
    return create, apply, release


def _round_button(event):
    # 只在尺寸变化时裁剪子窗口，保留原生按钮的焦点、键盘操作和读屏语义。
    widget = event.widget
    if (event.width, event.height) == getattr(widget, "_last_shape", None):
        return
    widget._last_shape = (event.width, event.height)
    diameter = min(px(widget, 11), event.width // 2, event.height // 2)
    create, apply, release = _region_functions()
    region = create(0, 0, event.width + 1, event.height + 1, diameter, diameter)
    if region and not apply(widget.winfo_id(), region, True):
        release(region)


def button(parent, text, command, *, kind="normal", icon=None, **kw):
    bg, fg, over = {
        "primary": (ACCENT, INK, "#92F0E1"), "normal": (BUTTON, TEXT, HOVER),
        "danger": (ROSE, DANGER, "#60323F"), "quiet": (parent.cget("background"), MUTED, BUTTON),
    }[kind]
    opts = dict(text=text, command=command, font=font(parent, 13, kind == "primary"), relief="flat",
                bd=0, highlightthickness=1, highlightbackground=bg, highlightcolor=BLUE, cursor="hand2",
                bg=bg, fg=fg, activebackground=over, activeforeground=fg,
                disabledforeground=DIM, padx=px(parent, 11), pady=px(parent, 6), takefocus=True)
    if icon:
        art = _icon(parent, icon, 15, fg)
        opts.update(image=art, compound="left", text=" " + text if text else "")
    opts.update(kw)
    btn = tk.Button(parent, **opts)
    if sys.platform == "win32":
        btn.bind("<Configure>", _round_button)

    def hover(event):
        if btn.cget("state") == "disabled":
            return
        # 使用原生 active 状态，避免覆盖分段按钮随选择变化的背景颜色。
        btn.configure(state="active" if event.type == tk.EventType.Enter else "normal")

    btn.bind("<Enter>", hover)
    btn.bind("<Leave>", hover)
    btn.bind("<Return>", lambda e: (btn.invoke(), "break")[1])
    return btn


def header(parent, title, subtitle="", icon="music"):
    bar = tk.Frame(parent, bg=BG, padx=px(parent, 18), pady=px(parent, 14))
    badge = ttk.Frame(bar, width=px(bar, 38), height=px(bar, 38),
                      style=rounded(bar, "Badge", ACTIVE, radius=10))
    badge.pack(side="left")
    tk.Label(badge, image=_icon(bar, icon, 21, ACCENT), bg=ACTIVE).place(
        relx=0.5, rely=0.5, anchor="center")
    body = tk.Frame(bar, bg=BG)
    body.pack(side="left", padx=px(bar, 12))
    tk.Label(body, text=title, font=font(bar, 17, True), padx=0, pady=0).pack(anchor="w")
    if subtitle:
        tk.Label(body, text=subtitle, font=font(bar, 12), fg=MUTED, padx=0, pady=0).pack(anchor="w")
    return bar


def rounded(widget, role, fill, *, over=None, pressed=None, fg=TEXT, radius=7, outline=None,
            size=12, bold=False, scale=None):
    """圆角底图的中心采用大块平铺，避免 Tk 在高分屏上逐像素重复合成。"""
    root = widget._root()
    scale = scale or px(root, 96) / 96
    edge = max(2, round(scale * radius))
    control = "TButton" if over else "TFrame"
    token = f"LR{role}{round(scale * 100)}"
    name = f"{token}.{control}"
    cache = vars(root).setdefault("_desktop_surfaces", {})
    if name in cache:
        return name
    side = edge * 2 + 66
    backing = BG if not over or role in ("tab", "tabOn") else CARD

    def art(color, line=outline):
        # 提前合成圆角外侧底色，避开 Tk/Win32 每次重绘的半透明像素读取。
        n = side * 3
        image = Image.new("RGB", (n, n), backing)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((0, 0, n - 1, n - 1), radius=edge * 3,
                               fill=color, outline=line, width=max(3, round(2.25 * scale)))
        return ImageTk.PhotoImage(image.resize((side, side), Image.Resampling.LANCZOS), master=root)

    style = ttk.Style(widget)
    element = token + ".surface"
    normal = art(fill)
    images = [normal]
    layout = {"sticky": "nswe"}
    options = dict(border=edge + 1, sticky="nswe", padding=0)
    if over:
        down, hover, focus = art(pressed or ACTIVE), art(over), art(fill, BLUE)
        images.extend((down, hover, focus))
        style.element_create(element, "image", normal, ("disabled", normal),
                             ("pressed", down), ("active", hover), ("focus", focus), **options)
        layout["children"] = [("Button.label", {"sticky": "nswe"})]
        style.configure(name, anchor="center", padding=0, foreground=fg, background=backing,
                        font=("Microsoft YaHei UI", -round(scale * size), "bold" if bold else "normal"))
        style.map(name, background=[("!disabled", backing), ("disabled", backing)],
                  foreground=[("disabled", DIM)])
    else:
        style.element_create(element, "image", normal, **options)
        style.configure(name, background=BG)
    style.layout(name, [(element, layout)])
    cache[name] = images
    return name
