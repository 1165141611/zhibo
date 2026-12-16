"""绿幕歌单、标题卡和场控点歌共用的观众版歌名。"""

import re


def viewer_title(title: str) -> str:
    """只剥掉结尾的内部标记，如分段变调的 [副歌-2]。可叠层，保留歌名中间的方括号。"""
    title = (title or "").strip()
    while True:
        clean = re.sub(r"\s*\[[^\[\]]*\]$", "", title).strip()
        if clean == title:
            return title
        title = clean
