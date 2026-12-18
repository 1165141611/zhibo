"""绿幕样式的出厂值，供托管服务和独立播放器共用。"""
import unicodedata

VOTE_TEXT_LIMITS = {"vote_title": 20, "vote_subtitle": 36}
FLY_RANGES = {
    "fly_scale": (.4, 1.5),
    "fly_duration": (2.5, 10.0),
    "fly_outline": (1.0, 6.0),
    "fly_intensity": (0.0, 1.5),
}
FLY_COLORS = ("fly_name_color", "fly_gift_color", "fly_color")

# 绿幕画布内的逻辑坐标。窗口在电脑桌面的位置单独记忆。
DEFAULT_GREEN_SCREEN_LAYOUT = {
    "setlist_y": 392,
    "gift_x": 0,
    "gift_y": 419,
    "song_vote_pos": (4, 440),
    "fly_pos": None,  # 自动靠右，跟随歌单下沿。主动拖动后才使用固定坐标。
}

DEFAULT_GREEN_SCREEN_STYLE = {
    "gift_scale": 0.7,
    "gift_outline": 1.9,
    "gift_gap": 0,
    "gift_color": "#333333",
    "setlist_pt": 20,
    "setlist_outline": 4.0,
    "setlist_color": "#000000",
    "setlist_margin": 8,
    "vote_scale": 0.66,
    "vote_title": "想听什么你来选",
    "vote_subtitle": "评论发送歌名 · 每人每首限3票",
    "fly_scale": .72,
    "fly_duration": 4.0,
    "fly_outline": 3.0,
    "fly_intensity": 1.0,
    "fly_name_color": "#fff5e3",
    "fly_gift_color": "#ffd47a",
    "fly_color": "#291b24",
    "lyric_pt": 24,
    "lyric_outline": 6.0,
    "lyric_color": "#000000",
    "lyric_margin": 48,
}


def clean_vote_text(key, value):
    """缓存、编辑框和单行 IPC 共用。保留组合表情的连接符，剔除孤立的 UTF-16 代理项。"""
    if key not in VOTE_TEXT_LIMITS or not isinstance(value, str):
        return None
    text = "".join(c for c in value if c in "\u200c\u200d" or
                   unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp"))
    text = text.strip()[:VOTE_TEXT_LIMITS[key]].rstrip()
    # 组合表情中的连接符和变体选择符要保留，但整行只有附标、连接符或空白填充时视为留空。
    if not any(unicodedata.category(c)[0] in "LNPS" and c not in "\u115f\u1160\u2800\u3164\uffa0"
               for c in text):
        return DEFAULT_GREEN_SCREEN_STYLE[key]
    return text
