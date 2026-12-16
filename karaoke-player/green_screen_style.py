"""绿幕样式的出厂值，供托管服务和独立播放器共用。"""
import unicodedata

VOTE_TEXT_LIMITS = {"vote_title": 20, "vote_subtitle": 36}

# 绿幕画布内的逻辑坐标。窗口在电脑桌面的位置单独记忆。
DEFAULT_GREEN_SCREEN_LAYOUT = {
    "setlist_y": 392,
    "gift_x": 0,
    "gift_y": 419,
    "song_vote_pos": (4, 440),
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
    return text.strip()[:VOTE_TEXT_LIMITS[key]].rstrip() or DEFAULT_GREEN_SCREEN_STYLE[key]
