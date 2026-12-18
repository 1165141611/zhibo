# -*- coding: utf-8 -*-
"""把一首歌的卡拉OK数据(QRC 逐字时间轴 + .note 音高线)解析成 JSON,推给手机演唱页。
镜像 karaoke-player/assets.load_lyrics + load_notes,但只用 tripledes(不引 numpy),与 library.py 同风格。
音高归一化到 [0,1](全曲 MIDI lo/hi),供手机 KaraokeStage 直接画音符块。"""
import os
import re
import sys
import json
import stat
import threading
import zlib
from collections import OrderedDict

import config

sys.path.append(config.KARAOKE_DIR)
import tripledes  # noqa: E402

_QRC_KEY = b"!@#)(*$%123ZXC!@!@#)(NHL"
# 只保留可直接回送手机的 UTF-8 字节，不让整库同步留下所有逐字字典和音符。
_MAX_SONGS = 12
_MAX_BYTES = 2 * 1024 * 1024
_CACHE = OrderedDict()  # mid -> (来源及文件版本, JSON 字节)
_cache_lock = threading.Lock()
_parse_lock = threading.Lock()

_LINE_RE = re.compile(r"\[(\d+),(\d+)\](.*)")
_WORD_RE = re.compile(r"(.*?)\((\d+),(\d+)\)")


def _stamp(path):
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if stat.S_ISREG(info.st_mode):
        return info.st_mtime_ns, info.st_size, info.st_ino


def _source(mid):
    """优先永久曲库，回退 WeSing 缓存。重导、补音准或修改副歌都要使旧版失效。"""
    for root in (config.KARAOKE_LIBRARY_DIR, config.WESING_RES_DIR):
        directory = os.path.join(root, mid)
        qrc = _stamp(os.path.join(directory, mid + ".qrc"))
        if qrc is not None:
            return (directory, qrc, _stamp(os.path.join(directory, mid + ".note")),
                    _stamp(os.path.join(directory, "meta.json")))


def _qrc_decrypt(raw: bytes) -> str:
    """三种封装:QQ音乐 明文 XML(直接返回)/ 手机 hex 文本 / PC `[offset:0]\\n`+裸密文 → tripledes + zlib → XML。
    镜像 karaoke-player/assets._qrc_decrypt 的明文分支(QQ音乐 导入的 QRC 经 API 已解密,落盘即明文)。"""
    s = raw.lstrip()
    if s[:5] == b"<?xml" or b"<QrcInfos" in raw[:200] or b"LyricContent=" in raw[:400]:
        return raw.decode("utf-8", "replace")
    if all(c in b"0123456789abcdefABCDEF\r\n\t " for c in raw.strip()):
        cipher = bytearray.fromhex(raw.strip().decode("ascii"))
    else:
        nl = raw.find(b"\n")
        cipher = bytearray(raw[nl + 1:] if nl != -1 else raw)
    sch = tripledes.tripledes_key_setup(_QRC_KEY, tripledes.DECRYPT)
    out = bytearray()
    for i in range(0, len(cipher), 8):
        out += tripledes.tripledes_crypt(cipher[i:], sch)
    return zlib.decompress(out).decode("utf-8", "replace")


def _load_lines(qrc_path):
    """→ [{start,end,chars:[{text,start,dur}]}](逐字,绝对 ms)。"""
    with open(qrc_path, "rb") as f:
        xml = _qrc_decrypt(f.read())
    m = re.search(r'LyricContent="(.*?)"\s*/>', xml, re.S)
    content = m.group(1) if m else xml
    lines = []
    for lm in _LINE_RE.finditer(content):
        lstart, ldur, body = int(lm.group(1)), int(lm.group(2)), lm.group(3)
        chars = []
        for wm in _WORD_RE.finditer(body):
            txt, wstart, wdur = wm.group(1), int(wm.group(2)), int(wm.group(3))
            if txt:
                chars.append({"text": txt, "start": wstart, "dur": wdur})
        if not chars:
            txt = re.sub(r"\(\d+,\d+\)", "", body).strip()
            if not txt:
                continue
            chars = [{"text": txt, "start": lstart, "dur": ldur}]
        lines.append({"start": lstart, "end": lstart + ldur, "chars": chars})
    lines.sort(key=lambda ln: ln["start"])
    return lines


def _load_notes(note_path):
    """→ [(start,dur,midi)]。每行 `起始ms 时长ms MIDI`。"""
    notes = []
    try:
        with open(note_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                p = line.split()
                if len(p) >= 3:
                    try:
                        notes.append((int(p[0]), int(p[1]), int(p[2])))
                    except ValueError:
                        pass
    except OSError:
        pass
    notes.sort(key=lambda n: n[0])
    return notes


def _load_chorus(song_dir):
    """副歌区间 [[start_ms,end_ms],...] —— 来自 meta.json 的 `chorus` 键(手动标注,状态机
    唯一无法自动推导的数据;自动切镜用)。无标注则空列表。"""
    try:
        with open(os.path.join(song_dir, "meta.json"), "r", encoding="utf-8") as f:
            meta = json.load(f)
        ch = meta.get("chorus") or []
        return [[int(a), int(b)] for a, b in ch]
    except Exception:
        return []


def _parse_song(mid, d):
    try:
        lines = _load_lines(os.path.join(d, mid + ".qrc"))
    except Exception:
        return None
    raw_notes = _load_notes(os.path.join(d, mid + ".note"))
    # 音高归一化(全曲 lo/hi → [0,1])
    notes = []
    if raw_notes:
        los = min(n[2] for n in raw_notes)
        his = max(n[2] for n in raw_notes)
        span = (his - los) or 1
        notes = [{"start": s, "dur": du, "pitch": round((mi - los) / span, 3)}
                 for (s, du, mi) in raw_notes]
    return {"mid": mid, "lines": lines, "notes": notes, "chorus": _load_chorus(d)}


def _lookup(mid):
    source = _source(mid)
    with _cache_lock:
        cached = _CACHE.get(mid)
        if cached is not None:
            if cached[0] == source:
                _CACHE.move_to_end(mid)
                return source, cached[1]
            del _CACHE[mid]
    return source, None


def song_karaoke_json(mid):
    """缓存命中不等其它歌曲解析，冷读串行合并，避免多台手机同时重复解同一首歌。"""
    if not mid:
        return None
    source, body = _lookup(mid)
    if body is not None or source is None:
        return body
    with _parse_lock:
        # 等锁时可能已有别的请求填好缓存，或者曲库已重新导入。
        for _ in range(2):
            source, body = _lookup(mid)
            if body is not None or source is None:
                return body
            data = _parse_song(mid, source[0])
            if source != _source(mid):
                continue  # 读取期间文件有变，不能缓存不同版本拼出的歌词和音准。
            if data is None:
                return None
            body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(body) <= _MAX_BYTES:
                with _cache_lock:
                    size = sum(len(value) for _, value in _CACHE.values())
                    while _CACHE and (len(_CACHE) >= _MAX_SONGS or size + len(body) > _MAX_BYTES):
                        size -= len(_CACHE.popitem(last=False)[1][1])
                    _CACHE[mid] = source, body
            return body
    return None


def song_karaoke(mid):
    """保留字典接口，调用方修改结果不影响后续请求。缺少或无法解析 QRC 时返回 None。"""
    body = song_karaoke_json(mid)
    return json.loads(body) if body is not None else None
