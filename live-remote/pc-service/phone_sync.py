# -*- coding: utf-8 -*-
"""手机直播模式:曲库下发接口(手机 App 把整个曲库同步到本机,离线独立播放)。

- GET /library/manifest            曲库清单 + 四件套尺寸/mtime(手机做增量同步比对)+ 每首 setlist_pos
                                   (在 PC 歌单里的勾选次序,-1=未勾选;手机只读,用来"导出歌单")
- GET /song/{mid}/pcm/{acc|vocal}  伴奏/原唱 PCM,**边读边解 XOR** 发明文(密钥不出 PC),支持 HTTP Range 续传

两条路由都是同步 `def`:FastAPI 把它们丢线程池跑,StreamingResponse 的同步生成器也走
`iterate_in_threadpool`——磁盘 IO 绝不碰 pc-service 的事件循环(项目红线)。
XOR 用 Python 大整数一次整块异或(C 速度,≥200 MB/s),不引 numpy。
"""
import os
import sys
import time

from fastapi import Header
from fastapi.responses import JSONResponse, StreamingResponse

import config
import library

sys.path.append(config.KARAOKE_DIR)
from wesing_pcm_key import PCM_XOR_KEY  # noqa: E402

_KEY = bytes(PCM_XOR_KEY)
assert len(_KEY) == 256

CHUNK = 1 << 20                              # 1 MiB,256 的倍数 → 块内密钥相位恒定
_KS_FULL = _KEY * (CHUNK // 256 + 1)         # 1 MiB + 256 B 密钥流,按相位切片

_TRACKS = {"acc": "_accompany.pcm", "vocal": "_kongsinger.pcm"}

# 取 PC 歌单(STATE["setlist"] 的 mid 列表)的回调,由 server.register 注入;本模块不 import server(循环)。
_get_setlist = lambda: []  # noqa: E731


def _song_dir(mid):
    return os.path.join(config.KARAOKE_LIBRARY_DIR, mid)


def _stat(path):
    try:
        st = os.stat(path)
        return st.st_size, int(st.st_mtime)
    except OSError:
        return None


# ---------------------------------------------------- 清单
def build_manifest():
    """{"version", "count", "setlist_count", "songs":[{mid,title,artist,key,plays,has_notes,setlist_pos,
    acc_size,acc_mtime,vocal_size,vocal_mtime,lyr_mtime}]};缺任一 PCM 的歌不列(导入中/不完整)。
    setlist_pos = 该曲在 PC 歌单(曲库管理页勾选)里的次序,-1 = 未勾选;手机端只读不改。"""
    songs = []
    try:
        setlist_pos = {str(m): i for i, m in enumerate(_get_setlist() or [])}
    except Exception:
        setlist_pos = {}
    for mid, v in library.manifest().items():
        d = _song_dir(mid)
        acc = _stat(os.path.join(d, mid + "_accompany.pcm"))
        voc = _stat(os.path.join(d, mid + "_kongsinger.pcm"))
        if not acc or not voc:
            continue
        note = _stat(os.path.join(d, mid + ".note"))
        qrc = _stat(os.path.join(d, mid + ".qrc"))
        songs.append({
            "mid": mid,
            "title": v.get("title", ""),
            "artist": v.get("artist", ""),
            "key": int(v.get("key", 0)),
            "plays": int(v.get("plays", 0)),
            "has_notes": bool(note and note[0] > 0),
            "setlist_pos": setlist_pos.get(mid, -1),
            "acc_size": acc[0], "acc_mtime": acc[1],
            "vocal_size": voc[0], "vocal_mtime": voc[1],
            "lyr_mtime": max((qrc or (0, 0))[1], (note or (0, 0))[1]),
        })
    try:
        version = int(os.stat(config.LIBRARY_JSON).st_mtime * 1000)
    except OSError:
        version = int(time.time() * 1000)
    return {"version": version, "count": len(songs),
            "setlist_count": sum(1 for x in songs if x["setlist_pos"] >= 0), "songs": songs}


# ---------------------------------------------------- 解密流
def xor_stream(path, start, length):
    """同步生成器:产出 [start, start+length) 区间解密后的字节。密钥相位 = 绝对文件偏移 % 256。"""
    phase = start % 256
    ks = _KS_FULL[phase:phase + CHUNK]
    ks_int = int.from_bytes(ks, "little")
    with open(path, "rb", buffering=0) as f:
        f.seek(start)
        left = length
        while left > 0:
            buf = f.read(min(CHUNK, left))
            if not buf:
                break
            n = len(buf)
            if n == CHUNK:
                out = (int.from_bytes(buf, "little") ^ ks_int).to_bytes(n, "little")
            else:
                out = (int.from_bytes(buf, "little") ^ int.from_bytes(ks[:n], "little")).to_bytes(n, "little")
            left -= n
            yield out


def _parse_range(header, size):
    """只认单段 `bytes=S-[E]`;返回 (start, end) 闭区间,None=整文件,False=416。"""
    if not header or not header.startswith("bytes="):
        return None
    spec = header[6:].strip()
    if "," in spec:
        return None                      # 多段:退化整文件
    s, _, e = spec.partition("-")
    try:
        if s == "":                      # bytes=-N  尾部 N 字节
            n = int(e)
            if n <= 0:
                return False
            return max(0, size - n), size - 1
        start = int(s)
        end = int(e) if e else size - 1
    except ValueError:
        return None
    if start >= size or start < 0:
        return False
    return start, min(end, size - 1)


# ---------------------------------------------------- 路由
def register(app, get_setlist=None):
    """get_setlist: 无参回调 → PC 歌单 mid 列表(server 传 `lambda: STATE["setlist"]`)。"""
    global _get_setlist
    if get_setlist is not None:
        _get_setlist = get_setlist

    @app.get("/library/manifest")
    def get_manifest():
        return build_manifest()

    @app.get("/song/{mid}/pcm/{track}")
    def get_pcm(mid: str, track: str, range: str = Header(None)):  # noqa: A002  Range 请求头
        suffix = _TRACKS.get(track)
        if suffix is None or mid not in library.manifest():
            return JSONResponse({"error": "not found"}, status_code=404)
        path = os.path.join(_song_dir(mid), mid + suffix)
        st = _stat(path)
        if not st:
            return JSONResponse({"error": "not found"}, status_code=404)
        size = st[0]
        rng = _parse_range(range, size)
        headers = {"Accept-Ranges": "bytes"}
        if rng is False:
            headers["Content-Range"] = f"bytes */{size}"
            return JSONResponse({"error": "range"}, status_code=416, headers=headers)
        if rng is None:
            start, end, status = 0, size - 1, 200
        else:
            start, end = rng
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = end - start + 1
        headers["Content-Length"] = str(length)
        return StreamingResponse(xor_stream(path, start, length), status_code=status,
                                 media_type="application/octet-stream", headers=headers)
