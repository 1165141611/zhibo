# -*- coding: utf-8 -*-
"""
直播遥控 · 电脑后台服务
=====================================
职责:
  1. 收手机(悬浮窗 App / 测试网页)通过 WebSocket 发来的指令
  2. 声卡音轨   → 通过 MIDI 或本机 VST3 桥接切换 Studio One 场景
  3. 背景音乐   → 系统媒体键控制 QQ音乐 播放,pycaw 单独调 QQ音乐 音量
  4. 把当前状态实时推回手机(当前场景 / BGM 音量 / 连接状态)

运行: python server.py
依赖: pip install -r requirements.txt  (MIDI 模式需要 MIDI 端口，例如 loopMIDI)
"""

import argparse
import os
import sys
import json
import time
import socket
import ctypes
import asyncio
import threading
import subprocess
import warnings
import gc
import queue
import concurrent.futures
from dataclasses import replace
from functools import cache, wraps
from ipaddress import IPv4Address, IPv4Network
from math import isfinite

import service_log
from service_log import LOG

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_session = None
if __name__ == "__main__":
    # 主服按需导入 NumPy，播放器和试听子进程也继承此默认值。保留自定义并行设置。
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    _session = service_log.ServiceLog(BASE_DIR)
    _session.install()

warnings.filterwarnings("ignore")  # 屏蔽 pycaw 对未接入设备的无害 COMError 警告

import comtypes
import psutil
import win32con
from win32gui import PostMessage
import qq_audio

# ── 关键防崩:全局禁用 comtypes 的 GC 自动 Release ──────────────────────────
# 本进程 comtypes 只用于 pycaw(WASAPI 会话音量)。实测(server.log + Windows 事件日志):
# QQ音乐 暂停/切歌/会话变化后,pycaw 拿到的 COM 指针会悬空,GC 触发 comtypes
# `_compointer_base.__del__ → Release()` 就是对已释放内存读写:
#   - 有时被 ctypes SEH 兜住 → server.log 里 "Exception ignored ... access violation
#     writing ..."(但"写"类 AV 落在可写页上会**静默改坏堆**,之后在随机位置崩——
#     实录 ucrtbase c0000409 failfast);
#   - 有时兜不住 → 进程直接闪退(实录 _ctypes.pyd+0x8535 c0000005,7/13-7/14 四次同签名;
#     开曲库管理窗(大量建 tk 控件触发分代 GC,__del__ 就在 tk 线程执行)或点歌开唱
#     (BGM 联动渐变频繁解析/作废会话)时最易命中)。
# 旧"指针坟场"(_qq_graveyard)只保住了缓存的 ISimpleAudioVolume;每次解析会话还会产生
# 几十个临时包装(设备/SessionManager/枚举器/SessionControl),这里一并兜底:把 __del__
# 换成 no-op,**所有 COM 包装都不再由 GC Release**(故意泄漏,单个几十字节,常驻服务
# 无所谓——稳定性优先,与坟场同一哲学)。
try:
    from comtypes._post_coinit.unknwn import _compointer_base as _ct_ptr_base
    _ct_ptr_base.__del__ = lambda self: None
    print("[COM] 已禁用 comtypes GC Release(防悬空 COM 指针闪退)")
except Exception:      # comtypes 版本升级找不到该私有类时不拦启动,仅提示
    LOG.exception("[COM] 禁用 comtypes GC Release 失败，继续运行")

import audio_settings
from audio_settings import current_settings
from midi_scenes import MidiScenes
from studio_bridge import BridgeClient, BridgeSnapshot
import studio_win
import library
import mobile_import
import karaoke_data
import gifts
import phone_sync
from desktop_dpi import enable_desktop_dpi_awareness, set_editor_geometry
import app_icon
from green_screen_style import (
    DEFAULT_GREEN_SCREEN_LAYOUT, DEFAULT_GREEN_SCREEN_STYLE, VOTE_TEXT_LIMITS, clean_vote_text,
    FLY_COLORS, FLY_RANGES,
)
from gift_fly import GiftFly
from pending_songs import PendingSongs
from song_title import viewer_title
from song_vote import SongVote, ballot
from state_broadcast import StateBroadcaster

from fastapi import FastAPI, Header, Response, WebSocket
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

import config

# ── Tk 对象回收：工具窗打开时暂缓循环 GC ──────────────────────────
# 生产窗口共用一个 GUI 线程。循环 GC 仍可能由服务里的其他线程触发，导致 Tk 对象在非创建线程
# 析构，Windows 上可能触发 Tcl_Panic。工具窗销毁时在 GUI 线程收集，再按引用计数恢复自动 GC。
# 独立自检窗口通过 _tk_window_thread 使用同一套守卫。
_tk_gc_lock = threading.Lock()
_tk_gc_depth = 0


def _tk_gc_enter():
    global _tk_gc_depth
    with _tk_gc_lock:
        if _tk_gc_depth == 0:
            gc.disable()
        _tk_gc_depth += 1


def _tk_gc_exit():
    global _tk_gc_depth
    with _tk_gc_lock:
        _tk_gc_depth = max(0, _tk_gc_depth - 1)
        if _tk_gc_depth == 0:
            gc.enable()


# ── 常驻 UI 根:所有 Tk 窗口共用**一个隐藏根 + 单 mainloop**(自己的守护线程),各窗口都做它的
#    Toplevel。旧版每开一个窗都新建 `tk.Tk()`(冷启动 ~170ms/次 + 首个窗还要付 Tcl/Tk DLL、系统
#    字体枚举的一次性开销),且多 Tk() 根跨解释器易踩坑(故到处 `master=root`)。改为常驻单根后:
#    ①开窗只建 Toplevel(几十 ms),再开近乎瞬时;②全进程只有一个解释器,跨根隐患消失。
#    **跨线程调度只用队列**:托盘线程/后台线程把"建/毁窗口"的可调用丢进 _ui_queue,由 UI 线程
#    自己的周期 after 定时器抽取执行——绝不从别的线程直接碰 Tcl(那正是 Tcl_Panic 的来源)。
#    GC 崩溃防护沿用引用计数(见 _tk_gc_enter/exit):窗口一开就禁 GC、全关了在 UI 线程 collect 再恢复。
_ui_root = None
_ui_thread_id = None
_ui_queue = queue.Queue()
_ui_thread = None
_ui_start_lock = threading.Lock()


def _lower_thread_priority():
    """把**当前线程**优先级降到 BELOW_NORMAL(-1)。在线程体开头调用。
    用于 Tk UI 线程(开窗建几百个控件是整核尖峰)和扫描 worker(纯 Python 3DES 解 QRC 烧核):
    这些突发只配用空闲 CPU,不许挤播放器的音频链(重负载下开窗慢零点几秒,可接受)。
    注意必须显式声明 restype/argtypes:GetCurrentThread 的伪句柄(-2)按 ctypes 默认的
    32 位 int 传参在 64 位下是无效句柄,调用会静默失败(实测 ok=0)。"""
    try:
        k32 = ctypes.WinDLL("kernel32")           # 独立实例,不动全局 windll 的函数签名
        k32.GetCurrentThread.restype = ctypes.c_void_p
        k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
        k32.SetThreadPriority(k32.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL
    except Exception:
        pass


def _ui_thread_main():
    global _ui_root, _ui_thread_id
    enable_desktop_dpi_awareness()
    _lower_thread_priority()   # 开窗尖峰不抢播放器音频(见 DEV_LOG 二十四)
    _ui_root = app_icon.create_tk_root()
    _ui_root.report_callback_exception = service_log.tk_exception
    _ui_root.withdraw()                     # 根本身永不显示,只做所有窗口的宿主
    import desktop_theme
    desktop_theme.install(_ui_root)
    _ui_thread_id = threading.get_ident()

    def _drain(delay=15):
        # 每次处理一个窗口操作，给前一个窗口的映射和绘制留出事件循环。
        try:
            fn = _ui_queue.get_nowait()
        except queue.Empty:
            delay = min(45, delay + 15)
        else:
            delay = 15
            try:
                fn()
            except Exception:
                LOG.exception("[UI] 窗口任务异常")
        _ui_root.after(delay, _drain, delay)

    _ui_root.after(0, _drain)
    try:
        _ui_root.mainloop()
        if not _quitting.is_set():
            LOG.warning("[UI] 界面事件循环意外结束")
    finally:
        _ui_root = None
        _ui_thread_id = None


def _start_ui_thread():
    """只启动一次常驻 UI 线程；请求进队列，无需等待 Tcl 初始化。"""
    global _ui_thread
    with _ui_start_lock:
        if _ui_thread is not None and _ui_thread.is_alive():
            return
        _ui_thread = threading.Thread(target=_ui_thread_main, daemon=True, name="tk-ui")
        _ui_thread.start()


def _ui_post(fn):
    """建/毁窗口只在 Tk 线程执行，其他线程投递后立即返回。"""
    if threading.get_ident() == _ui_thread_id:
        fn()
        return
    _ui_queue.put(fn)
    _start_ui_thread()


def _finish_window_gc():
    # 等 Destroy 回调退栈、Tk 移除子控件和绑定后再收集。此时窗口才真正不可达。
    try:
        gc.collect()
    finally:
        _tk_gc_exit()


def _tk_win_close_guard(root, on_closed):
    """给一个窗口 Toplevel 装"关闭善后":窗一开就 _tk_gc_enter()(禁 GC),真正销毁(root 自身
    <Destroy>)时在**本 UI 线程** gc.collect() 清掉本窗遗留的 tk 循环、再 _tk_gc_exit() 恢复引用计数,
    并跑 on_closed(清全局勾选态 + 刷托盘)。**只认 root 自身的 <Destroy>**(过滤子控件销毁事件)。
    调用时机:窗口所有控件建好后调一次即可。"""
    _tk_gc_enter()
    done = {"v": False}

    def _on_destroy(e):
        if e.widget is not root or done["v"]:
            return
        done["v"] = True
        try:
            on_closed()
        except Exception:
            LOG.exception("[UI] 关窗善后异常")
        if _ui_root is not None:
            _ui_root.after_idle(_finish_window_gc)
        else:
            _finish_window_gc()
    root.bind("<Destroy>", _on_destroy, add="+")


def _load_qq_import(_post, _stopped):
    """只在首次切到在线导入页时，由后台线程加载搜索、下载与音频依赖。"""
    import qqmusic_import
    return qqmusic_import


def _tk_window_thread(fn):
    """把一个建/跑 Tk 根的函数包成守卫线程体:进禁 GC、退恢复(引用计数,多窗口安全)。
    退出时先**在本 Tk 线程上** `gc.collect()`——本窗遗留的 tk 循环在自己线程回收(其 __del__ 有
    _tkinter 的线程守卫、只抛被忽略的 RuntimeError,不会 Tcl_Panic),不留给后台线程去回收(那才会崩)。"""
    def _runner():
        _tk_gc_enter()
        try:
            fn()
        finally:
            try:
                gc.collect()          # 显式 collect 无视 disable;就地清掉本窗 tk 循环
            except Exception:
                pass
            _tk_gc_exit()
    return _runner
STATIC_DIR = os.path.join(BASE_DIR, "static")

# 榜单位置仅保存在电脑端，其他坐标沿用原有的遥控状态字段。
_layout_defaults = {key: DEFAULT_GREEN_SCREEN_LAYOUT[key] for key in ("setlist_y", "gift_x", "gift_y")}
_layout_lock = threading.Lock()
_layout_revision = 0

# ── 全局状态(推给手机)──────────────────────────────────
STATE = {
    "scene": None,             # 当前声卡场景 id
    "bgm_vol": None,           # QQ音乐 音量 0-100
    "studio_mode": current_settings().studio_mode,
    "studio_connected": False, # 当前场景控制方式是否就绪
    "studio_pending": False,   # 插件请求尚未收到宿主回执
    "studio_muted": (),        # 只有 VST3 回读四路静音。通道名称留在本机设置页。
    "studio_error": "",        # 桥接连接或最近一次切换失败的提示
    "bgm_title": "",           # BGM 歌名(来自 winrt 子进程)
    "bgm_artist": "",          # 歌手
    "bgm_pos": 0,              # 播放位置(秒)
    "bgm_dur": 0,              # 总时长(秒)
    "bgm_playing": False,      # 收到 QQ 音乐的媒体快照后再显示播放中
    "studio_visible": True,    # Studio One 窗口是否显示
    "player_visible": False,   # K歌歌词窗口是否显示(初始隐藏,由服务器托管)
    "pitch_visible": True,     # 音准线是否显示(手机遥控 + 跨重启缓存)
    "lib_count": 0,            # 曲库已入库首数
    "watcher_running": False,  # 曲库监听线程是否在跑
    # ── K歌播放器状态(来自播放器 stdout 的 STATE 上报)──
    "k_playing": False, "k_pos": 0, "k_dur": 0, "k_key": 0, "k_vocal": False,
    "k_vol": 100,              # 伴奏音量 0-100(手机音量键同步)
    "k_font": 0,               # 歌词字体索引(播放器 Q 键循环,跨重启缓存)
    "setlist": [],             # 歌单 mid 列表(曲库管理页勾选,跨重启缓存;推给播放器顶端滚动字幕)
    "setlist_visible": True,   # 顶端歌单显隐(播放器 O 键,跨重启缓存)
    # ── 礼物菜单(绿幕左侧竖排"礼物→权益"引导条;托盘配置窗选礼物+自定义文字)──
    "gifts": [],               # [{id, text}] 按显示顺序(配置窗选,跨重启缓存;_push_gifts 解析成图标推播放器)
    "gifts_visible": True,     # 礼物菜单显隐(播放器 G 键 / 手机遥控,跨重启缓存)
    **_layout_defaults,
    **DEFAULT_GREEN_SCREEN_STYLE,
    "player_x": None, "player_y": None,   # K歌播放器窗口桌面位置(拖动记忆,跨重启缓存)
    "performer": "八门官上",   # 演唱者(主播名):开头标题卡"演唱:<名>";托盘可改,跨重启缓存
    "k_mid": "", "k_title": "", "k_artist": "",
    "now": None,               # 正在唱 {mid,title,artist} 或 None(空闲)
    "queue": [],               # 等待队列 [{mid,title,artist}...]
}

# ══════════════════════════════════════════════════════════
#  1) 声卡音轨 —— MIDI 和 VST3 两种互斥的控制方式
# ══════════════════════════════════════════════════════════
_studio_state_lock = threading.Lock()


def _update_studio(mode, connected, scene, pending=False, error="", muted=()):
    values = dict(studio_mode=mode, studio_connected=connected, studio_error=error,
                  studio_muted=muted if mode == "vst3" and connected else (),
                  scene=scene if connected else None, studio_pending=connected and pending)
    # 设置在后台线程切换。模式检查与发布串行，避免旧轮询覆盖新连接。
    with _studio_state_lock:
        if mode != current_settings().studio_mode or all(STATE[k] == v for k, v in values.items()):
            return False
        STATE.update(values)
        return True


def _publish_midi_state():
    if _midi.needs_reset:
        return _update_studio("midi", False, None, error="请先在电脑端确认静音记录归位")
    return _update_studio("midi", _midi.state["studio_connected"], _midi.state["scene"])


def _receive_midi_feedback(sender, note, muted):
    if current_settings().studio_mode == "midi" and _midi.feedback(sender, note, muted):
        changed = _publish_midi_state()
        _save_persist()
        if changed:
            _broadcast()


def _post_midi_feedback(sender, note, muted):
    loop = _loop
    if loop is not None and loop.is_running():
        try:
            loop.call_soon_threadsafe(_receive_midi_feedback, sender, note, muted)
        except RuntimeError:  # 服务正关闭
            pass


# MIDI 的本地静音记录单独持有。其它窗口保存设置时，不能把 VST3 场景写进 MIDI 缓存。
_midi = MidiScenes({"scene": None, "studio_connected": False}, _post_midi_feedback)
_bridge = BridgeClient()
_bridge_snapshot = BridgeSnapshot()
_bridge_timer = None
_bridge_failed_until = 0.0
_bridge_send_lock = threading.Lock()


def _poll_bridge(*, sent=None):
    """服务事件循环内轮询，Tk 只读不可变快照。接到指令后缩短确认间隔。"""
    global _bridge_timer, _bridge_snapshot, _bridge_failed_until
    if _bridge_timer is not None:
        _bridge_timer.cancel()
        _bridge_timer = None
    if current_settings().studio_mode != "vst3" or _quitting.is_set():
        _bridge_snapshot = BridgeSnapshot()
        _bridge_failed_until = 0.0
        return
    snapshot = _bridge.poll()
    if current_settings().studio_mode != "vst3":
        return
    if sent is not None or not snapshot.connected:
        _bridge_failed_until = time.monotonic() + 3 if sent is False and snapshot.connected else 0.0
    if time.monotonic() < _bridge_failed_until:
        snapshot = replace(snapshot, error="场景切换未送达，请重试")
    _bridge_snapshot = snapshot
    changed = _update_studio("vst3", snapshot.connected, snapshot.scene, snapshot.pending,
                             snapshot.error, snapshot.muted)
    if changed or (sent is True and not snapshot.pending):
        _broadcast()
    if _loop is not None and _loop.is_running():
        delay = 0.4 if not snapshot.connected else (0.03 if snapshot.pending else 0.1)
        _bridge_timer = _loop.call_later(delay, _poll_bridge)


def _switch_bridge_mode(settings):
    """工作线程先停用 MIDI，再由服务事件循环接管新模式。切换本身不发场景命令。"""
    if settings.studio_mode == "vst3":
        _midi.disconnect()
    else:
        with _bridge_send_lock:
            _bridge.close()
    if _loop is not None and _loop.is_running():
        _loop.call_soon_threadsafe(_poll_bridge)
    else:
        _poll_bridge()


def _start_studio():
    settings = current_settings()
    if settings.studio_mode == "vst3":
        _switch_bridge_mode(settings)
        return
    for message in _midi.reconnect(settings):
        print(f"[MIDI] {message}")
    _publish_midi_state()


# ── 跨重启持久缓存:声卡场景 + 静音记录 + 演唱(伴奏)音量 ──────────────
# 只缓存 MIDI 的静音记录及归位要求。VST3 在启动时重新从 Studio One 读取。
PERSIST_PATH = os.path.join(BASE_DIR, "state_cache.json")
_persist_lock = threading.Lock()
# 只有走过启动 _restore_persist(把真实状态载入 STATE)之后才允许写盘。防"某进程 import server 后
# 在默认空 STATE 上调到 _save_persist(如测试调 _toggle_studio_visible / set_setlist_member)→
# 用默认空值覆盖掉用户真实 state_cache.json(曾把 setlist 清空)"。生产 main() 必先 _restore_persist。
_persist_ready = False
_desktop_preferences = {}
_song_vote_pos = list(DEFAULT_GREEN_SCREEN_LAYOUT["song_vote_pos"])
_fly_pos = DEFAULT_GREEN_SCREEN_LAYOUT["fly_pos"]


def _valid_coordinate(value):
    return type(value) is int and 0 <= value <= 32767


def _vote_position(value):
    if isinstance(value, list) and len(value) == 2 and all(map(_valid_coordinate, value)):
        return value
    return None


def _save_persist():
    """把需继承的状态写盘(整写小 JSON,先写临时文件再原子替换;失败只打日志不影响运行)。"""
    if not _persist_ready:           # 未经启动恢复就别写盘(防默认空 STATE 覆盖真实缓存)
        return
    try:
        with _persist_lock:
            data = {
                **_midi.snapshot(),
                "k_vol": int(STATE.get("k_vol", 100)),
                "studio_visible": bool(STATE.get("studio_visible", True)),
                "pitch_visible": bool(STATE.get("pitch_visible", True)),
                "k_font": int(STATE.get("k_font", 0)),
                "setlist": list(STATE.get("setlist", [])),
                "setlist_visible": bool(STATE.get("setlist_visible", True)),
                **{key: int(STATE[key]) for key in _layout_defaults},
                "song_vote_pos": _song_vote_pos,
                "fly_pos": _fly_pos,
                "gift_fly_enabled": _gift_fly.enabled,
                "gifts": list(STATE.get("gifts", [])),
                "gifts_visible": bool(STATE.get("gifts_visible", True)),
                **{key: STATE[key] for key in DEFAULT_GREEN_SCREEN_STYLE},
                "player_x": STATE.get("player_x"),
                "player_y": STATE.get("player_y"),
                "performer": STATE.get("performer", "八门官上"),
                "desktop_panel": _desktop_preferences,
            }
            tmp = PERSIST_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, PERSIST_PATH)
    except Exception:
        LOG.exception("[PERSIST] 写入失败")


def _restore_persist():
    """启动时恢复上次的场景/静音记录/演唱音量(文件缺失或损坏则保持默认)。"""
    global _persist_ready, _desktop_preferences, _song_vote_pos, _fly_pos
    _persist_ready = True            # 走过恢复流程(哪怕文件缺失=首次运行),之后才允许写盘
    try:
        with open(PERSIST_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception:
        LOG.exception("[PERSIST] 缓存读取失败，使用默认设置")
        return
    if not isinstance(data, dict):
        return
    panel_preferences = data.get("desktop_panel")
    if isinstance(panel_preferences, dict):
        _desktop_preferences = panel_preferences
    _fly_pos = _vote_position(data.get("fly_pos"))
    _gift_fly.enabled = data.get("gift_fly_enabled") is True
    STATE["gift_fly"] = _gift_fly.remote
    # 旧版缓存中显式的 null 表示自动跟随。缺项或损坏则使用新布局。
    if "song_vote_pos" in data and data["song_vote_pos"] is None:
        _song_vote_pos = None
    else:
        _song_vote_pos = (_vote_position(data.get("song_vote_pos"))
                          or list(DEFAULT_GREEN_SCREEN_LAYOUT["song_vote_pos"]))
    _midi.restore(current_settings(), data)
    if data.get("k_vol") is not None:
        try:
            STATE["k_vol"] = max(0, min(100, int(data["k_vol"])))
        except Exception:
            pass
    if data.get("studio_visible") is not None:
        sv = bool(data["studio_visible"])
        STATE["studio_visible"] = sv
        if not sv:               # 上次是隐藏 → 重新隐藏,保持一致(可见则不动,避免抢焦点)
            try:
                studio_win.hide()
            except Exception:
                pass
    if data.get("pitch_visible") is not None:
        STATE["pitch_visible"] = bool(data["pitch_visible"])   # 播放器拉起后统一下发,见 start_player
    if data.get("k_font") is not None:
        try:
            STATE["k_font"] = int(data["k_font"])              # 播放器拉起后统一下发
        except Exception:
            pass
    if isinstance(data.get("setlist"), list):
        STATE["setlist"] = [str(m) for m in data["setlist"]]
    if data.get("setlist_visible") is not None:
        STATE["setlist_visible"] = bool(data["setlist_visible"])
    if isinstance(data.get("gifts"), list):          # 礼物菜单内容(拉起播放器后统一推,见 start_player)
        valid = []
        for gift in data["gifts"]:
            if not isinstance(gift, dict):
                continue
            try:
                valid.append({"id": int(gift.get("id")), "text": str(gift.get("text", ""))})
            except (TypeError, ValueError, OverflowError):
                continue
        STATE["gifts"] = valid
    if data.get("gifts_visible") is not None:
        STATE["gifts_visible"] = bool(data["gifts_visible"])
    for key, default in _layout_defaults.items():
        value = data.get(key)
        STATE[key] = value if _valid_coordinate(value) else default
    for key in DEFAULT_GREEN_SCREEN_STYLE:
        value = _style_value(key, data.get(key))
        if value is not None:
            STATE[key] = value
    for _k in ("player_x", "player_y"):          # 播放器窗口位置(拉起播放器后统一下发,见 start_player)
        if data.get(_k) is not None:
            try:
                STATE[_k] = int(data[_k])
            except Exception:
                pass
    if isinstance(data.get("performer"), str) and data["performer"].strip():
        STATE["performer"] = data["performer"].strip()
    print(f"[PERSIST] 已恢复: midi_scene={_midi.snapshot().get('scene')} k_vol={STATE['k_vol']} "
          f"studio_visible={STATE['studio_visible']} pitch_visible={STATE['pitch_visible']} "
          f"mute={_midi.snapshot()['mute_state']}")


def reset_mute_state():
    """归位:把记录重置为"全不静音"。配合"把 4 条 M 都关掉"使用,恢复同步。"""
    if current_settings().studio_mode != "midi":
        return
    _midi.reset()
    _publish_midi_state()
    _save_persist()
    # 显式归位即使未改变场景，也需要给请求方发回确认。
    _threadsafe_broadcast()


def reconnect_midi():
    """设置窗口保存后在工作线程调用，也可用同一份设置重连。"""
    settings = current_settings()
    if settings.studio_mode != "midi":
        return []
    messages = _midi.reconnect(settings)
    changed = _publish_midi_state()
    _save_persist()
    if changed:
        _threadsafe_broadcast()
    return messages


# ══════════════════════════════════════════════════════════
#  2) 背景音乐 —— QQ音乐 传输控制(有方向,经 winrt 子进程)
# ══════════════════════════════════════════════════════════
def _smtc_send(cmd):
    """把有方向的传输指令(play/pause/next/prev/toggle)写给 winrt 子进程 stdin。
    子进程按 AUMID 锁定 QQ音乐 会话做 try_play/try_pause 等——**不再用无方向的全局媒体键**:
    老媒体键会被 Windows 路由到"抢占系统当前会话"的 App(WeSing/浏览器/直播伴侣),
    正是"手机控制 QQ音乐 时好时坏、方向反打"的根因。子进程死/重启窗口内丢失一次指令可接受
    (2s 内自动重拉),换来的是有方向、指定目标、绝不打到别的 App。"""
    p = _smtc_proc
    if p is None or p.poll() is not None or p.stdin is None:
        return False
    try:
        p.stdin.write(cmd + "\n")
        p.stdin.flush()
        return True
    except Exception:
        return False


# ══════════════════════════════════════════════════════════
#  3) 背景音乐 —— QQ音乐 单独音量 (pycaw)
# ══════════════════════════════════════════════════════════
_tls = threading.local()


def _ensure_com():
    """pycaw 走 COM,每个线程首次调用前需 CoInitialize(专用线程用 MTA,见 _pycaw_thread_init)。"""
    if not getattr(_tls, "inited", False):
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        _tls.inited = True


# ── 专用 pycaw/COM 工作线程(关键:防段错误) ──────────────────
# 所有 pycaw(Windows Core Audio COM)操作都丢到这**一条**线程串行执行,且该线程用
# **MTA(多线程套间)**初始化。原来 pycaw 直接跑在 uvicorn 异步线程(STA、无消息泵),
# 一旦 QQ音乐 有活跃会话、演唱↔BGM 联动触发音量渐变(连发 20 次 SetMasterVolume),
# 就会因套间/消息泵问题原生崩溃(用户点歌开唱瞬间服务端闪退即此)。丢到独立 MTA 线程后
# COM 调用无需泵消息、无跨套间、天然串行,彻底规避。
def _pycaw_thread_init():
    try:
        comtypes.CoInitializeEx(getattr(comtypes, "COINIT_MULTITHREADED", 0x0))
    except Exception:
        pass   # 已被初始化过(RPC_E_CHANGED_MODE)则沿用现状
    _tls.inited = True


_pycaw_exec = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="pycaw", initializer=_pycaw_thread_init)


def _pycaw_call(fn, *args):
    """把一个 pycaw 操作调度到专用 MTA 线程执行并等结果。异常/超时返回 None,绝不让 COM 崩主进程。"""
    try:
        return _pycaw_exec.submit(fn, *args).result(timeout=8)
    except Exception:
        LOG.exception("[VOL] pycaw 调用异常")
        return None


# 路由与会话缓存只在 pycaw 工作线程切换，正在执行的渐变先完成。
_qq_route = current_settings().qq
_qq_vols = []
_quitting = threading.Event()
# 指针坟场:被丢弃的会话指针**永久持有引用、绝不释放**。QQ暂停/切歌后其 COM 指针悬空,
# 若任由 GC 触发 comtypes __del__→Release(),就是对已释放内存写 → access violation 连环崩
# (2026-07-13 实崩:server.log 连环 "access violation writing ..." 后进程死)。
# 每个指针就几十字节,常驻服务漏这点无所谓,稳定性优先。
_qq_graveyard = []


def _proc_name(pid):
    try:
        return psutil.Process(pid).name().lower()
    except Exception:
        return ""


def _is_qq_pid(pid):
    """该 pid 是否真属于 QQ音乐。**不能只看进程名**:MediaSDK_Server.exe 是腾讯共用进程,
    直播伴侣也用它挂推流麦克风链路的会话(实锤:按名裸匹配把主麦当 BGM 压到 0 = 直播间静音)。
    QQMUSIC_OWNER_CHECK 里的共用进程,必须父链(向上 4 级)含指定归属进程(QQMusic.exe)才算。"""
    name = _proc_name(pid)
    ok = name in [p.lower() for p in config.QQMUSIC_PROCS]
    if ok:
        need = None
        for shared, owner_ in getattr(config, "QQMUSIC_OWNER_CHECK", {}).items():
            if name == shared.lower():
                need = owner_.lower()
                break
        if need:
            ok = False
            try:
                q = psutil.Process(pid)
                for _ in range(4):
                    q = q.parent()
                    if q is None:
                        break
                    if q.name().lower() == need:
                        ok = True
                        break
            except Exception:
                ok = False
    return ok


def _qq_running():
    """QQ音乐 是否在跑(带归属校验)。不在就别去枚举 35 个音频设备(白折腾 COM,还添崩溃面)。"""
    try:
        for p in psutil.process_iter(["name", "pid"]):
            n = (p.info.get("name") or "").lower()
            if n == "qqmusic.exe":
                return True
            if n in [t.lower() for t in config.QQMUSIC_PROCS] and _is_qq_pid(p.info["pid"]):
                return True
    except Exception:
        pass
    return False


def _resolve_qq_sessions():
    if not _qq_running():
        return []
    _ensure_com()
    try:
        # 只在本轮枚举中复用归属结果，避免 Windows 将退出进程的 PID 分给其他应用。
        return qq_audio.session_volumes(_qq_route, cache(_is_qq_pid))
    except Exception:
        LOG.exception("[VOL] 枚举播放设备失败")
        return []


def _apply_qq_route():
    global _qq_route
    _qq_route = current_settings().qq
    _clear_qq_cache()
    _qq_vols_cached()


_QQ_RESOLVE_INTERVAL = 1.5   # 缓存为空时最短重解析间隔(秒)。防高频枚举 35 个设备把 COM 打崩
_qq_resolve_at = 0.0         # 上次解析时刻(monotonic)


def _qq_vols_cached():
    """返回缓存的 QQ音乐 音量会话。为空且距上次解析≥间隔才重解析(限频,防枚举风暴)。"""
    global _qq_vols, _qq_resolve_at
    if not _qq_vols:
        now = time.monotonic()
        if now - _qq_resolve_at >= _QQ_RESOLVE_INTERVAL:
            _qq_resolve_at = now
            _qq_vols = _resolve_qq_sessions()
    return _qq_vols


def _clear_qq_cache(allow_reresolve=True):
    """丢弃缓存的会话指针(QQ暂停/切歌后其 COM 指针会悬空,继续调用会段错误)。
    丢弃 = 移进坟场永久持有,**绝不能让 GC Release 悬空指针**(见 _qq_graveyard 注释)。
    allow_reresolve=True 时顺带清空限频计时,允许下次立即重解析(暂停↔播放切换需要)。"""
    global _qq_vols, _qq_resolve_at
    _qq_graveyard.extend(_qq_vols)
    _qq_vols = []
    if allow_reresolve:
        _qq_resolve_at = 0.0


def _set_qq_volume_impl(pct):
    """设 QQ音乐 音量。**只用缓存会话、单次尝试**;失败即清缓存(交给下次限频重解析),
    绝不在一次调用里反复枚举设备——高频枚举正是段错误根源。"""
    pct = max(0, min(100, pct))
    ok = False
    for v in list(_qq_vols_cached()):
        try:
            v.SetMasterVolume(pct / 100.0, None)
            ok = True
        except Exception:
            _clear_qq_cache(allow_reresolve=False)   # 指针失效 → 清缓存,下次限频再解析
            break
    return ok


def _get_qq_volume_impl(resolve=True):
    """读 QQ音乐 音量。resolve=False 时**只读已有缓存指针,绝不触发设备枚举**——本机 35 个虚拟
    设备,一次全量 _resolve_qq_sessions 可达数秒~25s,会把单条 pycaw 线程整段占死、拖垮所有
    播放/暂停(bgm_vol 周期轮询就必须用 resolve=False,不能每 4s 引发一次枚举风暴)。"""
    vols = _qq_vols_cached() if resolve else list(_qq_vols)
    for v in list(vols):
        try:
            return int(round(v.GetMasterVolume() * 100))
        except Exception:
            _clear_qq_cache(allow_reresolve=False)
            break
    return None


def set_qq_volume(pct):
    """公开接口:调度到专用 pycaw 线程执行(防 COM 段错误)。返回是否成功。"""
    return bool(_pycaw_call(_set_qq_volume_impl, pct))


def get_qq_volume():
    """公开接口:调度到专用 pycaw 线程执行。返回 0-100 或 None。"""
    return _pycaw_call(_get_qq_volume_impl)


# ── 非阻塞音量:coalesced(合并),绝不在事件循环里 .result() 等 pycaw ──────────
# 老写法在 _handle_cmd 里 set_qq_volume(v) 会 .result(timeout=8) 阻塞事件循环;若此刻
# 渐变正占着单线程 pycaw 执行器,整个循环卡死→手机按钮全失灵、状态不再广播。
# 现改为:STATE 乐观更新(UI 立即跟手)+ 把"最新目标值"丢到 pycaw 线程,连拖只应用最后一档。
_qq_vol_lock = threading.Lock()
_qq_vol_target = None      # (目标设备, 最新音量)；切换设备时作废旧请求
_qq_vol_running = False    # pump 是否已在 pycaw 线程上跑


def _qq_vol_pump():
    """在 pycaw 线程上把待办音量应用完(期间又来新值就应用最新的),排空后退出。"""
    global _qq_vol_target, _qq_vol_running
    while True:
        with _qq_vol_lock:
            tgt = _qq_vol_target
            _qq_vol_target = None
            if tgt is None:
                _qq_vol_running = False
                return
        try:
            route, volume = tgt
            if route != current_settings().qq:
                continue
            if route != _qq_route:
                _apply_qq_route()
            _set_qq_volume_impl(volume)
        except Exception:
            pass


_qq_vol_set_at = 0.0       # 最近一次"手机端设音量"的时刻(monotonic);反向轮询据此让路


def schedule_qq_volume(v):
    """把设音量丢到 pycaw 线程(合并高频拖动),不阻塞事件循环。"""
    global _qq_vol_target, _qq_vol_running, _qq_vol_set_at
    v = max(0, min(100, int(v)))
    _qq_vol_set_at = time.monotonic()      # 记一笔,抑制反向轮询回读旧值(见 schedule_qq_volume_read)
    with _qq_vol_lock:
        _qq_vol_target = (current_settings().qq, v)
        if _qq_vol_running:
            return          # pump 还在跑,它会读走最新 target
        _qq_vol_running = True
    try:
        _pycaw_exec.submit(_qq_vol_pump)
    except Exception:
        with _qq_vol_lock:
            _qq_vol_running = False


def schedule_qq_volume_read():
    """异步读一次 QQ音乐 音量,读到就更新 STATE 并推手机。不阻塞事件循环。
    **手机端刚设过音量(3s 内)或还有待应用的设值时不回读**:否则会读到"设置尚未落地的旧值",
    把手机滑条硬拽回旧数字(用户设 40 → 轮询读到旧 100 → 滑条弹回 100)。反向同步只该同步
    "PC 上手动改的",不该和手机自己的前向设置打架。"""
    def work():
        # 暂停渐弱后的会话音量为零，不能把它当成用户设置（手机重连和 ping 也会进来）。
        if (not STATE.get("bgm_playing") or _fading or _qq_vol_target is not None
                or _qq_route != current_settings().qq
                or time.monotonic() - _qq_vol_set_at < 3.0):
            return                               # 有待应用的设值 / 刚设过 → 让路,不回读
        v = _get_qq_volume_impl(resolve=False)   # 只读缓存,绝不引发设备枚举(防拖垮 pycaw 线程)
        # **≥98 的读数不反向同步**:QQ音乐 换歌/恢复时会把会话音量重置回 100,那不是"PC 上手动
        # 改的",若采信会把 STATE.bgm_vol 冲成 100、连累自动切歌接管拿错目标。用户想要满音量走
        # 手机滑条前向设(STATE.bgm_vol 照样能到 100),不影响。
        if v is not None and v < 98 and STATE.get("bgm_vol") != v:
            STATE["bgm_vol"] = v
            _threadsafe_broadcast()
    try:
        _pycaw_exec.submit(work)
    except Exception:
        pass


def _reassert_bgm_vol():
    """自动切歌/换歌后补一次音量接管:QQ 把会话音量重置回 100,这里在 pycaw 专线程把它压回
    用户设定值(STATE.bgm_vol),~1.8s 内反复设几拍盖过 QQ 的重置(重置是一次性的,设后稳)。
    自动切歌时新歌已在播、无法预先静音,只能尽快压回缩短炸响窗(配合 smtc_helper 的快速换歌检测)。"""
    global _qq_vol_set_at
    target = STATE.get("bgm_vol")
    if target is None or _fading:
        return
    _qq_vol_set_at = time.monotonic()   # 抑制反向轮询把 QQ 重置的 100 当 PC 端改动回读
    def work():
        for _ in range(6):
            if _fading or STATE.get("bgm_vol") != target or _qq_route != current_settings().qq:
                break
            _set_qq_volume_impl(target)
            time.sleep(0.3)
    try:
        _pycaw_exec.submit(work)
    except Exception:
        pass


def _start_bgm_vol_poller():
    """后台线程:周期性回读 QQ音乐 音量,把**在 PC 上手动改的**音量反向同步到手机。
    只在 BGM 在播且不在渐变时读(渐变自己会管音量,别插一脚);实际读走安全的 pycaw 专线程
    (schedule_qq_volume_read → 提交给单线程 MTA 执行器),本线程绝不直接碰 COM,与全局
    '不在主线程调 pycaw' 的稳定性纪律一致。间隔见 config.BGM_VOL_POLL_INTERVAL。
    读到变化才更新+广播,静止时零额外流量。"""
    def worker():
        interval = getattr(config, "BGM_VOL_POLL_INTERVAL", 4.0)
        while True:
            time.sleep(interval)
            if _fading or not STATE.get("bgm_playing"):
                continue
            schedule_qq_volume_read()
    threading.Thread(target=worker, daemon=True).start()


# ══════════════════════════════════════════════════════════
#  4) WebSocket 服务
# ══════════════════════════════════════════════════════════
app = FastAPI()
_state_broadcaster = StateBroadcaster()
_loop = None            # uvicorn 的事件循环(供子进程读取线程跨线程广播)
_smtc_proc = None       # winrt 子进程
_player_proc = None     # K歌播放器子进程
_player_audio_error = False
# 专用单线程 IO 执行器:所有发往播放器 stdin 的写都丢到这里 FIFO 有序执行,
# 让事件循环**永不**因阻塞的管道写而卡住(手机连点时尤其关键)。
_player_io_exec = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="player-io")
# 加载歌曲时播放器的管道可能暂时停读，真实飘屏最多占用两个待写批次。
_fly_writes = threading.BoundedSemaphore(2)
_studio_window_exec = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="studio-window")
_tray_icon = None       # pystray 托盘图标(供刷新)
_tray_hwnd = None       # 托盘消息窗 HWND(PostMessage 跨线程唤醒托盘线程刷新用)
_tray_refresh_lock = threading.Lock()
_tray_refresh_pending = False
_desktop_panel = None
_desktop_panel_visible = False
_desktop_remote = {
    "remote_url": f"http://127.0.0.1:{config.PORT}",
    "remote_url_refreshing": False,
    "remote_url_error": False,
}
_lib_root = None        # 曲库管理窗 Tk 根(None=未开)，用于复用已打开的窗口
_scan_root = None       # 扫描导入窗 Tk 根(同上)
_gift_root = None       # 礼物菜单配置窗 Tk 根(同上)
_style_root = None      # 绿幕样式控制窗 Tk 根(同上)
_performer_root = None
_last_import_mid = None  # 最近一首入库的 mid(=当前气泡通知对应的歌;点气泡→改它)
# 自定义窗口消息:WM_USER(0x400) pystray 自用 +10(STOP)/+11(NOTIFY);我们用 +20 触发刷新
WM_TRAY_REFRESH = 0x400 + 20
NIN_BALLOONUSERCLICK = 0x0405   # 用户点了气泡通知(经托盘回调消息 lParam 送达)
_queue = []             # 点歌等待队列(mid 列表)
_now_mid = None         # 正在唱的 mid(None=空闲)
_queue_lock = threading.RLock()


@app.on_event("startup")
async def _capture_loop():
    global _loop
    _loop = asyncio.get_running_loop()
    if _session:
        _loop.set_exception_handler(service_log.async_exception)
    if current_settings().studio_mode == "vst3":
        _poll_bridge()


@app.on_event("shutdown")
async def _release_bridge():
    global _loop, _bridge_timer, _bridge_snapshot
    LOG.info("[WS] 遥控服务正在关闭")
    _loop = None
    if _bridge_timer is not None:
        _bridge_timer.cancel()
        _bridge_timer = None
    _bridge_snapshot = BridgeSnapshot()
    _bridge.close()


def _start_child(name, args, *, cancelled=None, **options):
    # 强制 UTF-8。诊断只读 stderr，stdout 留给播放器和媒体会话的协议。
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if _session:
        env["PYTHONFAULTHANDLER"] = "1"
    proc = subprocess.Popen(
        args, stderr=subprocess.PIPE if _session else subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", env=env, **options)
    if _session:
        service_log.watch_child(proc, name, lambda: _quitting.is_set() or (cancelled and cancelled.is_set()))
    return proc


def start_smtc_reader():
    """启动 winrt 子进程,后台线程读它的 stdout(歌名/进度),更新状态并推给手机。"""
    def worker():
        global _smtc_proc
        helper = os.path.join(BASE_DIR, "smtc_helper.py")
        while not _quitting.is_set():
            try:
                _smtc_proc = _start_child(
                    "SMTC", [sys.executable, helper],
                    stdin=subprocess.PIPE,   # 父进程经 stdin 下发有方向的传输控制(_smtc_send)
                    stdout=subprocess.PIPE,
                    creationflags=0x08000000,  # CREATE_NO_WINDOW
                )
            except Exception:
                LOG.exception("[BGM] 启动 winrt 子进程失败")
                return
            for line in _smtc_proc.stdout:
                line = line.strip()
                if not line:
                    continue
                if line.startswith("#"):   # 诊断日志(如会话 AUMID 列表),只记不解析
                    print(line)
                    continue
                try:
                    snap = json.loads(line)
                except Exception:
                    continue
                # 渐变刚按过媒体键 → 抑制窗内不采信快照里的 bgm_playing(可能是按键前的旧状态,
                # 会把乐观更新翻回去,导致 playpause 方向反打)。窗外恢复 SMTC 权威。
                empty = (snap.get("bgm_playing") is False and not snap.get("bgm_title")
                         and not snap.get("bgm_artist") and not snap.get("bgm_pos") and not snap.get("bgm_dur"))
                if not empty and time.monotonic() < _bgm_smtc_mute_until:
                    snap.pop("bgm_playing", None)
                # 自动切歌检测:歌名变 / 进度大幅回退(且在播、不在渐变=非手机点的 next/prev)。
                # QQ音乐 自动换下一首时同样会把会话音量重置回 100% → 补一次音量接管(手机点的
                # next/prev 走 _bgm_switch,那时 _fading=True,这里不重复插手)。
                old_title = STATE.get("bgm_title")
                old_pos = STATE.get("bgm_pos")
                new_title = snap.get("bgm_title")
                new_pos = snap.get("bgm_pos")
                auto_switch = (
                    new_title and not _fading and STATE.get("bgm_playing") and snap.get("bgm_playing", True)
                    and ((new_title and old_title and new_title != old_title)
                         or (new_pos is not None and old_pos is not None and new_pos < old_pos - 5))
                )
                if old_title and empty:
                    _pycaw_exec.submit(_clear_qq_cache)
                elif new_title and not old_title:
                    _pycaw_exec.submit(_apply_qq_route)
                changed = any(STATE.get(k) != v for k, v in snap.items())
                STATE.update(snap)
                if changed:
                    _threadsafe_broadcast()
                if auto_switch:
                    _reassert_bgm_vol()   # 自动切歌 → 抢回用户音量(不然新歌 100% 炸响)
            # 子进程退出了,稍等重启(time 用模块级导入;函数内**绝不能** import time,
            # 否则 time 变函数局部名,上面 time.monotonic() 会 UnboundLocalError 崩掉读取线程)
            if not _quitting.is_set():
                LOG.warning("[SMTC] 输出管道关闭，2 秒后重启")
                _quitting.wait(2)

    threading.Thread(target=worker, daemon=True, name="smtc-reader").start()


def _broadcast():
    _state_broadcaster.publish(STATE)
    _refresh_panel_on_change()


_fading = False

# SMTC 覆盖抑制窗:渐变刚按下媒体键后,winrt 子进程可能还推来一帧**按键前**的旧快照,
# 把我们乐观更新的 bgm_playing 翻回去 → 之后 playpause 方向判断反打(媒体键本身无方向,
# 反一次后播放/暂停全乱,表现为"手动暂停后自动化失灵")。在窗内丢弃快照里的 bgm_playing。
_bgm_smtc_mute_until = 0.0   # monotonic 时刻;在此之前 SMTC 快照的 bgm_playing 不采信


# QQ 音乐恢复或切歌后可能重置音量。临时静音仅限 QQ 会话，不能连带静音伴奏、系统和麦克风。
def _bgm_target_volume():
    value = STATE.get("bgm_vol")
    if value is None:
        value = _get_qq_volume_impl()
    if STATE.get("bgm_vol") is None:
        # 暂停渐弱前保留原音量，避免下次恢复把会话暂时的 0 当成用户选择。
        STATE["bgm_vol"] = 60 if value is None else value
    return STATE["bgm_vol"]


def _guard_bgm_command(command, volume):
    volumes = _qq_vols_cached()
    if _quitting.is_set():
        return
    guards = qq_audio.mute_sessions(volumes)
    try:
        if command:
            _smtc_send(command)
        # 没有可控会话时不空等 2.5 秒，外层渐变/补设仍可接管新建的会话。
        if volumes:
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                current = _get_qq_volume_impl(resolve=False)
                if current is None or current >= 90:
                    break
                time.sleep(0.1)
        _set_qq_volume_impl(volume)
    finally:
        qq_audio.restore_sessions(guards)


def _bgm_fade_impl(target):
    """在持久的 QQ音乐 会话上做音量渐变。target=True 播放渐强,False 暂停渐弱。返回目标音量 full。"""
    global _bgm_smtc_mute_until
    steps = 20
    dt = config.FADE_SECONDS / steps if config.FADE_SECONDS > 0 else 0
    full = _bgm_target_volume()
    if target:
        _bgm_smtc_mute_until = time.monotonic() + config.FADE_SECONDS + 6.0
        _guard_bgm_command("play", 0)
        for i in range(1, steps + 1):            # 渐强 0→full(QQ 不会再重置,渐强稳稳到位)
            _set_qq_volume_impl(round(full * i / steps))
            if dt:
                time.sleep(dt)
        _set_qq_volume_impl(full)
        for _ in range(2):                       # 补设两拍:盖过任何迟到的重置(极少见)
            time.sleep(0.3)
            _set_qq_volume_impl(full)
    else:
        _bgm_smtc_mute_until = time.monotonic() + config.FADE_SECONDS + 4.0
        levels = qq_audio.pause_levels(_qq_vols_cached()) if full else []
        for i in range(steps - 1, -1, -1):
            _set_qq_volume_impl(round(full * i / steps))
            if dt:
                time.sleep(dt)
        if _smtc_send("pause"):                  # 暂停后只还原已停止输出的原会话
            qq_audio.restore_paused_levels(levels)
        _bgm_smtc_mute_until = time.monotonic() + 4.0
    return full


async def _run_pycaw(fn):
    """把整段(阻塞的)pycaw 渐变丢到专用线程执行,事件循环不阻塞。"""
    return await asyncio.get_running_loop().run_in_executor(_pycaw_exec, fn)


_bgm_desired = None   # 最新期望播放态(True/False);渐变期间来的新指令只更新它,结束后自动续做


async def _bgm_apply(target):
    """把 BGM 收敛到 target(True=播放渐强 / False=暂停渐弱)。bgm_playing **先乐观翻转并广播**
    (手机端按钮/联动立刻看到正确方向),音量渐变在 pycaw 线程做。
    **正在渐变时绝不丢弃后续指令**:只更新期望 _bgm_desired,当前渐变收尾后自动续到最新期望
    ——治老代码"_fading 期间直接 return 把用户后续点击全丢"导致的"暂停后连点播放没反应、
    几秒后又自动回到暂停"(那几秒是老的 ~6s 慢渐变 + 丢指令 + SMTC 抑制窗过期后把真实态翻回)。"""
    global _bgm_desired, _bgm_smtc_mute_until
    _bgm_desired = target
    # ★ 抑制窗必须**在事件循环线程同步设好**(早于把渐变丢进 pycaw 执行器):_pycaw_exec 是单线程
    #   (max_workers=1),被 _reassert_bgm_vol(自动切歌占 1.8s)/音量泵/回读占着时,_bgm_fade_impl
    #   要排队,若抑制窗留到它里面才设,这段排队延迟内 winrt 每 0.35~1s 推来的真实 bgm_playing 快照
    #   会把刚乐观翻转的 STATE["bgm_playing"] 冲回去并广播 → 手机按钮"按了2s又弹回"、要点好几次。
    #   在此同步设窗,快照处理时窗已生效,乐观态不再被冲。用 max 不缩短已有更长的窗。渐变真正开跑时
    #   _bgm_fade_impl 会再按"实际起点"续设(覆盖排队更久的极端情况)。
    _bgm_smtc_mute_until = max(_bgm_smtc_mute_until,
                              time.monotonic() + config.FADE_SECONDS + (6.0 if target else 4.0))
    if STATE.get("bgm_playing") != target:
        STATE["bgm_playing"] = target
        _broadcast()
    await _drive_bgm()


_bgm_switch_again = False


def _bgm_switch_impl(direction):
    """切歌 + 音量接管。direction 给出则有方向切歌;为 None 只补做音量接管(不再切歌)。返回 full。"""
    global _bgm_smtc_mute_until
    full = _bgm_target_volume()
    _bgm_smtc_mute_until = time.monotonic() + 5.0
    _guard_bgm_command(direction, full)
    for _ in range(2):                           # 补设两拍:盖过任何迟到的重置
        time.sleep(0.3)
        _set_qq_volume_impl(full)
    return full


async def _bgm_switch(direction):
    global _bgm_switch_again
    if _fading:
        _smtc_send(direction)
        _bgm_switch_again = True
        return
    await _drive_bgm(direction)


async def _drive_bgm(direction=None):
    """切歌、播放和暂停共用同一条队列。渐变中最新的播放意图优先于补设音量。"""
    global _fading, _bgm_desired, _bgm_switch_again
    if _fading or _quitting.is_set():
        return
    _fading = True
    try:
        if direction:
            await _run_pycaw(lambda: _bgm_switch_impl(direction))
        while not _quitting.is_set() and (_bgm_desired is not None or _bgm_switch_again):
            target, _bgm_desired = _bgm_desired, None
            _bgm_switch_again = False
            if target is None:
                await _run_pycaw(lambda: _bgm_switch_impl(None))
            else:
                await _run_pycaw(lambda t=target: _bgm_fade_impl(t))
            if _bgm_desired == target:
                _bgm_desired = None
    finally:
        _fading = False
    _broadcast()


def _handle_cmd(data):
    cmd = data.get("cmd")
    if cmd == "pending_remove":
        if not _pending_songs.submit(data.get("id")):
            _broadcast()
        return
    if cmd == "gift_fly":
        enabled, token = data.get("enabled"), data.get("token")
        if type(enabled) is bool and isinstance(token, str) and token == STATE["gift_fly"]["token"]:
            # 和桌面开关串行。队列里旧的手机指令不能覆盖用户刚做的修改。
            def change():
                if not _gift_fly.set_enabled(enabled, token=token):
                    _threadsafe_broadcast()
            _ui_post(change)
        else:
            _broadcast()
        return
    if cmd == "song_vote":
        # 与评论同队列排队，截止、清票不会越过之前已收到的评论。处理完再回传新状态。
        if not _song_vote.submit(data.get("action"), data.get("token")):
            _broadcast()
        return
    if cmd == "scene":
        sid = data.get("id")
        # 兼容早期客户端的单个数字字符串，避免把 true 或 1.9 误当成开麦。
        if isinstance(sid, str) and len(sid) == 1 and sid in "12345":
            sid = int(sid)
        if type(sid) is not int or sid not in config.SCENES:
            return
        settings = current_settings()
        if not STATE["studio_connected"] or settings.studio_mode != STATE["studio_mode"]:
            return
        if settings.studio_mode == "vst3":
            # 例如从闭麦切湿唱又立即闭麦，最后一次点击必须覆盖尚未处理的指令。
            with _bridge_send_lock:
                if current_settings().studio_mode != "vst3" or _quitting.is_set():
                    return
                sent = _bridge.send(sid)
            _poll_bridge(sent=sent)
            return
        if STATE["scene"] == sid:
            _broadcast()
            return
        _midi.send(settings, sid)
        _publish_midi_state()
        # 发送中途断开时也要记住已成功切换的音轨。
        _save_persist()
    elif cmd == "bgm":
        action = data.get("action")
        if action == "next":
            asyncio.create_task(_bgm_switch("next"))
        elif action == "prev":
            asyncio.create_task(_bgm_switch("prev"))
        elif action == "playpause":
            # 正在播放→渐弱暂停;已暂停→播放渐强。后台跑,不阻塞;指令永不丢(见 _bgm_apply)。
            asyncio.create_task(_bgm_apply(not STATE.get("bgm_playing")))
        elif action == "pause":
            # 有方向的暂停(演唱↔BGM 联动用)。_bgm_apply 内部幂等 + 合并,重复/连点都安全。
            asyncio.create_task(_bgm_apply(False))
        elif action == "play":
            # 有方向的播放(联动恢复用),同上。
            asyncio.create_task(_bgm_apply(True))
    elif cmd == "reset_scene":
        if _midi.needs_reset:
            return  # 从插件切回时，必须先在电脑端核对混音台，旧客户端不能绕过。
        reset_mute_state()   # 归位:记录重置为全不静音(需你先把 4 条 M 都关掉)
        return
    elif cmd == "studio_toggle":
        _request_studio_toggle()
    elif cmd == "player_toggle":
        toggle_player()
    elif cmd == "pitch_toggle":
        v = not STATE.get("pitch_visible", True)
        STATE["pitch_visible"] = v
        _player_send("pitch " + ("1" if v else "0"))
        _save_persist()          # 音准线显隐跨重启持久(同场景/音量/Studio显隐)
    elif cmd == "setlist_toggle":
        v = not STATE.get("setlist_visible", True)
        STATE["setlist_visible"] = v
        _player_send("setlist_show " + ("1" if v else "0"))
        _save_persist()          # 顶端歌单显隐跨重启持久(同 O 键回读那套)
    elif cmd == "gifts_toggle":
        v = not STATE.get("gifts_visible", True)
        STATE["gifts_visible"] = v
        _player_send("gifts_show " + ("1" if v else "0"))
        _save_persist()          # 礼物菜单显隐跨重启持久(同 G 键回读那套)
    # ── K歌:点歌队列 + 播放控制 ──
    elif cmd == "kqueue_add":
        k_enqueue(data.get("mid"))
    elif cmd == "kqueue_remove":
        k_remove(int(data.get("idx", -1)))
    elif cmd == "kqueue_next":
        k_play_next()
    elif cmd == "kqueue_clear":
        k_clear()
    elif cmd == "kqueue_move":
        k_move(int(data.get("from", -1)), int(data.get("to", -1)))
    elif cmd in ("kplay", "kplaypause"):
        if _player_audio_error and _now_mid:
            _player_load(_now_mid)  # 设备故障后按播放重试当前曲，保留队列
        _player_send("play" if cmd == "kplay" else "playpause")
    elif cmd == "kpause":
        _player_send("pause")
    elif cmd == "kkey":
        _player_send("key " + str(int(data.get("semi", 0))))
    elif cmd == "kvocal":
        _player_send("vocal " + ("1" if data.get("on") else "0"))
    elif cmd == "kvol":
        v = max(0, min(100, int(data.get("value", 100))))
        STATE["k_vol"] = v            # 乐观更新,播放器 STATE 上报会再校正
        _save_persist()
        _player_send("vol " + str(v))
    elif cmd == "kseek":
        _player_send("seek " + str(int(data.get("ms", 0))))
    elif cmd == "kshow":
        _player_send("show")
    elif cmd == "khide":
        _player_send("hide")
    elif cmd == "bgm_vol":
        v = max(0, min(100, int(data.get("value"))))
        STATE["bgm_vol"] = v          # 乐观更新:滑条立即跟手
        schedule_qq_volume(v)         # 实际设音量丢到 pycaw 线程,合并高频拖动,不阻塞循环
    elif cmd == "ping":
        # 异步刷新一下音量读数(QQ音乐 可能刚开),不阻塞事件循环
        schedule_qq_volume_read()
    _broadcast()


async def _receive_commands(ws):
    while True:
        raw = await ws.receive_text()
        try:
            _handle_cmd(json.loads(raw))
        except Exception:
            service_log.private_exception("[WS] 处理指令出错")
        # receive_text 在已有缓冲数据时可能不会让出循环，给状态发送任务一次运行机会。
        await asyncio.sleep(0)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    # 首次连接时异步读一次 QQ音乐 音量(不阻塞握手;读到后会自动再推一帧 state)
    if STATE.get("bgm_vol") is None:
        schedule_qq_volume_read()
    await _state_broadcaster.serve(ws, STATE, _receive_commands)


@app.get("/pending-songs")
def pending_songs(version: str = Header(default="", alias="X-Pending-Version")):
    """安卓按最新版本拉取待唱摘要。无需跟随播放器的高频状态帧重复发送。"""
    content = _pending_songs.read(version)
    return Response(content=content, status_code=200 if content is not None else 409,
                    media_type="application/json", headers={"Cache-Control": "no-store"})


# 曲库列表(手机点歌用):返回 [{mid,title,artist}]。必须在 StaticFiles 挂载前注册。
@app.get("/library")
async def get_library():
    man = library.manifest()
    songs = [{"mid": m, "title": v.get("title", ""), "artist": v.get("artist", ""),
              "plays": int(v.get("plays", 0)), "key": int(v.get("key", 0))}
             for m, v in man.items()]
    # 默认按点歌次数倒序(常点的浮到最前),同次数按歌名升序稳定排列
    songs.sort(key=lambda s: (-s["plays"], s["title"] or ""))
    return {"count": len(songs), "songs": songs}


# 卡拉OK数据(手机演唱页用):某首歌的 QRC 逐字时间轴 + .note 音高线(归一化)。
@app.get("/song/{mid}/karaoke")
def get_song_karaoke(mid: str):
    # 同步路由由 FastAPI 在线程池执行。文件读取、歌词解析和 JSON 编码都不占用 WS 事件循环。
    data = karaoke_data.song_karaoke_json(mid)
    if data is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return Response(content=data, media_type="application/json")


# 手机直播模式:曲库清单 + PCM 流式解密下载(Range 续传),见 phone_sync.py。必须在 StaticFiles 挂载前注册。
# 清单附带 PC 歌单勾选次序(setlist_pos),手机只读、用于「导出歌单」复制到剪贴板。
phone_sync.register(app, get_setlist=lambda: STATE.get("setlist", []))

# 测试网页(static/index.html)挂在根路径。ws / library 路由已先注册,不受影响。
if os.path.isdir(STATIC_DIR):
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")


# ══════════════════════════════════════════════════════════
#  启动 + 托盘
# ══════════════════════════════════════════════════════════
_LAN_NETWORKS = tuple(map(IPv4Network, ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")))


def get_lan_ip():
    """每次读取活动网卡的当前 IPv4，优先沿用家庭局域网地址。"""
    try:
        stats = psutil.net_if_stats()
        interfaces = psutil.net_if_addrs()
    except (OSError, psutil.Error):
        return None
    candidates = []
    for name, addresses in interfaces.items():
        if name not in stats or not stats[name].isup:
            continue
        for entry in addresses:
            if entry.family != socket.AF_INET:
                continue
            ip = IPv4Address(entry.address)
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                candidates.append(ip)
    if not candidates:
        return None

    # 同类地址优先选择系统路由使用的网卡。UDP connect 只选择源地址，不发送数据。
    route = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            route = IPv4Address(probe.getsockname()[0])
    except OSError:
        pass

    def priority(ip):
        subnet_rank = next((index for index, network in enumerate(_LAN_NETWORKS) if ip in network),
                           len(_LAN_NETWORKS))
        return subnet_rank, ip != route

    return str(min(candidates, key=priority))


def run_server():
    import uvicorn
    LOG.info("[WS] 正在启动遥控服务 端口=%d", config.PORT)
    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning",
                log_config=None, access_log=False)
    if not _quitting.is_set():
        LOG.warning("[WS] 遥控服务线程意外结束")


# 绿幕样式控制:STATE 键 → 播放器 IPC 命令名(字体大小命令名是 *_font,其余同名)
_GP_CMD = {
    "gift_scale": "gift_scale", "gift_outline": "gift_outline", "gift_gap": "gift_gap",
    "gift_color": "gift_color",
    "setlist_pt": "setlist_font", "setlist_outline": "setlist_outline",
    "setlist_color": "setlist_color", "setlist_margin": "setlist_margin",
    "lyric_pt": "lyric_font", "lyric_outline": "lyric_outline",
    "lyric_color": "lyric_color", "lyric_margin": "lyric_margin",
    "vote_scale": "vote_scale", **{key: key for key in VOTE_TEXT_LIMITS},
    **{key: key for key in (*FLY_RANGES, *FLY_COLORS)},
}
# STATE 键 → (kind, lo, hi)，f 浮点、i 整数、c 颜色、s 单行文字
_GP_RANGE = {
    "gift_scale": ("f", 0.4, 2.0), "gift_outline": ("f", 0.0, 3.0), "gift_gap": ("i", 0, 24),
    "gift_color": ("c", 0, 0),
    "setlist_pt": ("i", 8, 40), "setlist_outline": ("f", 0.0, 8.0),
    "setlist_color": ("c", 0, 0), "setlist_margin": ("i", 0, 320),
    "lyric_pt": ("i", 16, 56), "lyric_outline": ("f", 0.0, 10.0),
    "lyric_color": ("c", 0, 0), "lyric_margin": ("i", 0, 320),
    "vote_scale": ("f", 0.4, 1.5),
    **{key: ("f", *limits) for key, limits in FLY_RANGES.items()},
    **{key: ("c", 0, 0) for key in FLY_COLORS},
    **{key: ("s", 0, limit) for key, limit in VOTE_TEXT_LIMITS.items()},
}


def _style_value(key, value):
    kind, lo, hi = _GP_RANGE[key]
    if kind == "s":
        return clean_vote_text(key, value)
    if kind == "c":
        color = value.strip().lower() if isinstance(value, str) else ""
        if len(color) not in (4, 7) or not color.startswith("#"):
            return None
        if any(digit not in "0123456789abcdef" for digit in color[1:]):
            return None
        return "#" + "".join(digit * 2 for digit in color[1:]) if len(color) == 4 else color
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(number):
        return None
    number = max(lo, min(hi, number))
    return int(round(number)) if kind == "i" else number


def _style_command(key, value):
    if key in VOTE_TEXT_LIMITS:
        return f"{_GP_CMD[key]} {json.dumps(value, ensure_ascii=False)}"
    arg = f"{value:.3f}" if _GP_RANGE[key][0] == "f" else str(value)
    return f"{_GP_CMD[key]} {arg}"


def set_style(key, value, save=True):
    """拖动时预览样式，松手、选色或确认文字后保存。"""
    if key not in _GP_RANGE:
        return
    value = _style_value(key, value)
    if value is None:
        return
    STATE[key] = value
    _player_send(_style_command(key, value))
    if save:
        _save_persist()
        _threadsafe_broadcast()


def restore_default_style():
    """同时恢复五页样式和画布内位置，不改变显示开关、礼物内容和当前投票。"""
    global _song_vote_pos, _layout_revision, _fly_pos
    with _layout_lock:
        STATE.update(DEFAULT_GREEN_SCREEN_STYLE)
        STATE.update(_layout_defaults)
        _song_vote_pos = list(DEFAULT_GREEN_SCREEN_LAYOUT["song_vote_pos"])
        _fly_pos = DEFAULT_GREEN_SCREEN_LAYOUT["fly_pos"]
        _layout_revision += 1
        _player_send(f"style_reset {_layout_revision}")
    _save_persist()
    _threadsafe_broadcast()


# ── K歌播放器子进程 + 托盘刷新 ────────────────────────
def _player_reader(proc):
    """读播放器 stdout:VIS:0/1(可见性)、STATE {json}(进度/播放/调/原唱)。
    更新服务状态并推给客户端，同时处理唱完自动切歌。"""
    global _player_audio_error, _song_vote_pos, _fly_pos
    prev_playing = False
    last_ended_mid = None
    try:
        for line in proc.stdout:
            if proc is not _player_proc:
                break
            line = line.strip()
            if line.startswith("VIS:"):
                _set_player_flags(player_visible=line[4:] == "1")
            elif line.startswith("AUDIO_ERROR "):
                _player_audio_error = True
                _set_player_flags(k_playing=False)
                _report_audio_error(line[12:])
            elif line.startswith("STATE "):
                try:
                    st = json.loads(line[6:])
                except Exception:
                    continue
                if st.get("mid") and st["mid"] == _now_mid and not st.get("audio_error"):
                    # 快速切歌时上一首的失败可能晚于下一首的 load，成功帧才是当前曲的最终结果。
                    _player_audio_error = False
                vol_before = STATE.get("k_vol")
                pitch_before = STATE.get("pitch_visible")
                font_before = STATE.get("k_font")
                slv_before = STATE.get("setlist_visible")
                # 启动回填或恢复默认尚在管道中时，旧帧仍可更新播放进度，但不能写回旧坐标。
                layout_changed = False
                with _layout_lock:
                    if proc is _player_proc and st.get("layout_revision", 0) == _layout_revision:
                        for key in _layout_defaults:
                            if _valid_coordinate(st.get(key)) and st[key] != STATE[key]:
                                STATE[key] = st[key]
                                layout_changed = True
                        position = _vote_position(st.get("song_vote_pos"))
                        if position is not None and position != _song_vote_pos:
                            _song_vote_pos = position
                            layout_changed = True
                        fly_pos = _vote_position(st.get("fly_pos"))
                        if fly_pos is not None and fly_pos != _fly_pos:
                            _fly_pos = fly_pos
                            layout_changed = True
                gv_before = STATE.get("gifts_visible")
                px_before = STATE.get("player_x")
                py_before = STATE.get("player_y")
                playing = st["playing"] is True and not st.get("audio_error")
                # 样式只能由服务端修改，忽略 IPC 处理前送出的旧样式回报。
                STATE.update({
                    "k_pos": st["pos"], "k_dur": st["dur"], "k_playing": playing,
                    "k_key": st["key"], "k_vocal": st["vocal"], "k_mid": st["mid"],
                    "k_vol": st.get("vol", STATE.get("k_vol", 100)),
                    # 回读音准线、字体、歌单显隐，让播放器 P/Q/O 也同步缓存。
                    "pitch_visible": st.get("pitch", STATE.get("pitch_visible", True)),
                    "k_font": st.get("font", STATE.get("k_font", 0)),
                    "setlist_visible": st.get("setlist_show", STATE.get("setlist_visible", True)),
                    # 回读礼物菜单显隐(G 键)
                    "gifts_visible": st.get("gifts_show", STATE.get("gifts_visible", True)),
                    # 播放器窗口桌面位置(拖动记忆,跨重启缓存;仅缓存,不推手机——纯 PC 侧信息)
                    "player_x": st.get("win_x", STATE.get("player_x")),
                    "player_y": st.get("win_y", STATE.get("player_y")),
                    "k_title": st["title"], "k_artist": st["artist"],
                })
                if (STATE.get("k_vol") != vol_before                # 有变才写盘(上报每 500ms 一次)
                        or STATE.get("pitch_visible") != pitch_before
                        or STATE.get("k_font") != font_before
                        or STATE.get("setlist_visible") != slv_before
                        or layout_changed
                        or STATE.get("gifts_visible") != gv_before
                        or STATE.get("player_x") != px_before
                        or STATE.get("player_y") != py_before):
                    _save_persist()
                # 以音频队列自然耗尽为准，避免尾奏中手动暂停被误判为结束并卸载。
                # 只有不报告 ended 的旧播放器才使用位置阈值。
                # 只在"结束的正是当前曲"时才自动切,避免与手动切歌(事件循环线程)撞车导致跳一首。
                finished = (st["ended"] is True if "ended" in st else
                            prev_playing and st["dur"] > 0 and st["pos"] >= st["dur"] - 800)
                ended_mid = st.get("mid") if finished and not playing and not st.get("audio_error") else None
                prev_playing = playing
                if ended_mid and ended_mid != last_ended_mid:
                    with _queue_lock:
                        if ended_mid == _now_mid:
                            k_advance_paused()
                last_ended_mid = ended_mid
                _threadsafe_broadcast()
    except Exception:
        LOG.exception("[PLAYER] 读取播放器管道失败")
    finally:
        if proc is _player_proc:
            # 进程异常退出可能没有最后一帧暂停状态，场控也要结束演唱保护。
            _set_player_flags(player_visible=False, k_playing=False)


def _report_audio_error(message):
    global _last_import_mid
    LOG.error("[PLAYER] %s", message)
    if _tray_icon is not None:
        _last_import_mid = None
        try:
            _tray_icon.notify(message[:180], "伴奏无法播放 · 点击打开设置")
        except Exception:
            pass


def start_player(*, show_on_start=False):
    """拉起暂停的播放器。显隐指令触发重启时，先恢复样式再打开窗口。"""
    global _player_proc, _layout_revision
    send = _player_write if show_on_start else _player_send
    try:
        output = current_settings().player
        device_args = ["--auto-output"] if output is None else [f"--output-name={output}"]
        _player_proc = _start_child(
            "PLAYER", [config.PLAYER_PYTHON, config.PLAYER_PATH,
             *device_args, "--library-dir", config.KARAOKE_LIBRARY_DIR,
             "--res-dir", config.WESING_RES_DIR,
             "--hidden", "--paused", "--no-smtc"],
            # CREATE_NO_WINDOW | ABOVE_NORMAL_PRIORITY_CLASS:播放器整进程高于 pc-service,
            # 开工具窗(前台加成 + 建控件 CPU 尖峰)不再挤到它的 Python 音频回调/GIL 持有线程
            # (优先级反转是"开窗瞬间伴奏咯噔"的根因,见 DEV_LOG 二十四)
            creationflags=0x08000000 | 0x00008000,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=1,
        )
        with _layout_lock:
            _layout_revision += 1
            revision = _layout_revision
        _set_player_flags(player_visible=False, k_playing=False)
        threading.Thread(target=_player_reader, args=(_player_proc,), daemon=True, name="player-reader").start()
        # 把持久缓存里的演唱音量、音准线显隐、歌词字体、顶端歌单下发过去(重启继承播放器默认值)
        send("vol " + str(int(STATE.get("k_vol", 100))))
        send("pitch " + ("1" if STATE.get("pitch_visible", True) else "0"))
        send("font " + str(int(STATE.get("k_font", 0))))
        send("setlist_show " + ("1" if STATE.get("setlist_visible", True) else "0"))
        send(f"setlist_y {STATE['setlist_y']}")
        # 礼物菜单:显隐 + 位置 + 内容(拉起必推,绕过去重缓存)
        send("gifts_show " + ("1" if STATE.get("gifts_visible", True) else "0"))
        send(f"gift_pos {STATE['gift_x']} {STATE['gift_y']}")
        for key, default in DEFAULT_GREEN_SCREEN_STYLE.items():
            value = STATE[key]
            if value != default:
                send(_style_command(key, value))
        if STATE.get("player_x") is not None and STATE.get("player_y") is not None:
            send("pos %d %d" % (int(STATE["player_x"]), int(STATE["player_y"])))
        send("performer " + str(STATE.get("performer", "八门官上")))
        _push_setlist(force=True, send=send)
        send("song_vote_pos auto" if _song_vote_pos is None else "song_vote_pos %d %d" % tuple(_song_vote_pos))
        if _fly_pos is not None:
            send("fly_pos %d %d" % tuple(_fly_pos))
        send(f"layout_revision {revision}")
        _push_vote(_song_vote.board, send=send)
        if show_on_start:
            send("show")
        # 礼物图标缺缓存会下载，让它独立补齐，以免拖慢服务就绪或冷启打开歌词。
        _gift_delivery_exec.submit(_push_gifts, STATE["gifts"])
        print("[PLAYER] 已拉起 K歌播放器" + ("(显示歌词)" if show_on_start else "(隐藏)"))
    except Exception:
        LOG.exception("[PLAYER] 启动失败")


def _set_player_flags(**updates):
    if any(STATE[key] != value for key, value in updates.items()):
        STATE.update(updates)
        _threadsafe_broadcast()


def toggle_player():
    """显隐也走同一管道队列，勾选和客户端状态以播放器实际 VIS 为准。"""
    _player_send("toggle")


def refresh_tray():
    """合并等待中的刷新，始终由托盘消息线程重建 Win32 菜单。"""
    global _tray_refresh_pending
    hwnd = _tray_hwnd
    if hwnd is None:
        return
    with _tray_refresh_lock:
        if _tray_refresh_pending:
            return
        try:
            PostMessage(hwnd, WM_TRAY_REFRESH, 0, 0)
        except Exception:
            return
        _tray_refresh_pending = True


def _threadsafe_broadcast():
    """从任意线程把 STATE 推给手机(WS)。"""
    loop = _loop
    if loop is not None:
        try:
            loop.call_soon_threadsafe(_broadcast)
        except RuntimeError:
            if not loop.is_closed():
                raise


def _toggle_studio_visible():
    """串行执行跨进程显隐，成功后才更新托盘和 App，再保存状态。"""
    want = not STATE.get("studio_visible", True)
    try:
        changed = (studio_win.show if want else studio_win.hide)()
    except Exception:
        LOG.exception("[STUDIO] 切换窗口失败")
        return STATE["studio_visible"]
    if changed:
        STATE["studio_visible"] = want
        _threadsafe_broadcast()
        _save_persist()
    return STATE["studio_visible"]


def _request_studio_toggle():
    _studio_window_exec.submit(_toggle_studio_visible)


def _safe_destroy(w):
    """在 UI 线程上安全销毁一个窗口(已销毁/无效则忽略)。"""
    try:
        w.destroy()
    except Exception:
        pass


_DESKTOP_LIVE_COMMANDS = {
    "lyrics": {"cmd": "player_toggle"},
    "studio": {"cmd": "studio_toggle"},
    "gifts": {"cmd": "gifts_toggle"},
    **{f"scene:{sid}": {"cmd": "scene", "id": sid} for sid in config.SCENES},
}

_PANEL_FIELDS = ("scene", "studio_mode", "studio_connected", "studio_pending", "studio_error",
                 "player_visible", "studio_visible", "gifts_visible", "lib_count")
_panel_last_values = None
_panel_refresh_pending = False


def _refresh_panel_on_change():
    """只在直播控制状态变化时通知 Tk，播放器时钟和音量消息不触发布局更新。"""
    global _panel_last_values, _panel_refresh_pending
    if _desktop_panel is None or not _desktop_panel_visible:
        return
    values = tuple(STATE.get(k) for k in _PANEL_FIELDS)
    if values == _panel_last_values:
        return
    _panel_last_values = values
    if _panel_refresh_pending:
        return
    _panel_refresh_pending = True

    def render():
        global _panel_refresh_pending
        _panel_refresh_pending = False
        if _desktop_panel is not None:
            _desktop_panel.refresh()

    _ui_post(render)


def _update_desktop_remote_url(ip):
    if ip:
        _desktop_remote["remote_url"] = f"http://{ip}:{config.PORT}"
    _desktop_remote.update(remote_url_refreshing=False, remote_url_error=ip is None)
    if _desktop_panel is not None:
        _desktop_panel.refresh()


def _refresh_desktop_remote_url():
    if _desktop_remote["remote_url_refreshing"]:
        return
    _desktop_remote.update(remote_url_refreshing=True, remote_url_error=False)
    if _desktop_panel is not None:
        _desktop_panel.refresh()

    def refresh():
        try:
            ip = get_lan_ip()
        except Exception:
            LOG.exception("[UI] 刷新局域网遥控地址失败")
            ip = None
        _ui_post(lambda: _update_desktop_remote_url(ip))

    threading.Thread(target=refresh, daemon=True, name="desktop-lan-refresh").start()


def _invoke_desktop_action(action):
    """从 Tk 线程调用。直播操作复用 WebSocket 指令，编辑窗留在 Tk 线程。"""
    command = _DESKTOP_LIVE_COMMANDS.get(action)
    if command is not None:
        loop = _loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(_handle_cmd, command)
        return
    if action == "web":
        import webbrowser
        threading.Thread(target=webbrowser.open, args=(_desktop_remote["remote_url"],), daemon=True).start()
        return
    if action == "refresh_ip":
        _refresh_desktop_remote_url()
        return
    if action in ("settings", "midi"):
        _open_settings(tab=1 if action == "midi" else None)
        return
    tools = {
        "library": (_lib_root, _open_library_browser),
        "scan": (_scan_root, _open_scan_window),
        "gift_config": (_gift_root, _open_gift_window),
        "style": (_style_root, _open_style_window),
        "performer": (_performer_root, _open_performer_dialog),
    }
    if action in tools:
        window, open_window = tools[action]
        if window is None:
            open_window()
        else:
            window.deiconify()
            window.lift()
            window.focus_force()


def _desktop_snapshot():
    loop = _loop
    snapshot = {key: STATE[key] for key in _PANEL_FIELDS}
    snapshot["service_ready"] = loop is not None and loop.is_running()
    snapshot.update(_desktop_remote)
    return snapshot


def _save_desktop_preferences(preferences):
    global _desktop_preferences
    if preferences != _desktop_preferences:
        _desktop_preferences = dict(preferences)
        _save_persist()


def _set_desktop_visibility(visible):
    global _desktop_panel_visible
    if visible != _desktop_panel_visible:
        _desktop_panel_visible = visible
        refresh_tray()


def _request_desktop_panel(*, toggle=False, activate=True, open_stage=False):
    def open_panel():
        global _desktop_panel
        if _desktop_panel is None:
            from desktop_window import DesktopPanelWindow
            _desktop_panel = DesktopPanelWindow(
                _ui_root, url=_desktop_remote["remote_url"],
                invoke=_invoke_desktop_action,
                is_playing=lambda: STATE["k_playing"],
                votes=_song_vote,
                fly=_gift_fly,
                pending=_pending_songs,
                read_state=_desktop_snapshot, preferences=_desktop_preferences,
                save_preferences=_save_desktop_preferences, on_visibility=_set_desktop_visibility,
            )
        if open_stage:
            _desktop_panel.show_stage()
        elif toggle:
            _desktop_panel.toggle()
        else:
            _desktop_panel.show(activate=activate)

    _ui_post(open_panel)


def _on_lib_change():
    """曲库变化:推手机和滚动歌单(歌名可能被迁移修正,或新歌入库)。"""
    _threadsafe_broadcast()
    _push_setlist()


def _on_lib_import(mid, meta, count):
    """单曲入库成功 → 系统通知(托盘气泡):什么歌导入成功、现在库存几首。**每首都记 _last_import_mid**
    (=当前气泡对应的歌),点气泡即弹它的改名框——不管歌名准不准都能点改。needs_name(如成都存成
    数字ID)额外提示"点此改名"。pystray 的 notify 底层是 Shell_NotifyIcon(NIF_INFO),无 update_menu
    的线程亲和限制,可从 library 监听线程直接调;托盘没起(--headless)就跳过。"""
    global _last_import_mid
    if _tray_icon is None:
        return
    _last_import_mid = mid       # 每次入库都更新:点气泡永远编辑"这条通知的歌",不再串到上一首
    title = (meta.get("title") or "").strip() or mid
    artist = (meta.get("artist") or "").strip()
    name = f"{title} - {artist}" if artist else title
    if meta.get("needs_name"):
        msg = f"《{name}》已入库(歌名可能不准)。点此通知修改歌名/歌手。曲库 {count} 首"
    else:
        msg = f"《{name}》已入库,曲库现有 {count} 首。点此可改名"
    try:
        _tray_icon.notify(msg, "K歌曲库 · 导入成功")
    except Exception:
        LOG.exception("[LIB] 入库通知失败")


def _text_dialog(container, title, subtitle, icon, fields, save):
    """歌名与演唱者共用的轻量表单，首项必填。"""
    import tkinter as tk
    import desktop_theme as ui
    ui.install(container)
    p = lambda n: ui.px(container, n)
    ui.header(container, title, subtitle, icon=icon).pack(fill="x")
    body = tk.Frame(container, bg=ui.CARD, padx=p(14), pady=p(8))
    body.pack(fill="x", padx=p(18))
    body.columnconfigure(1, weight=1)
    inputs = []
    for index, (caption, value) in enumerate(fields):
        tk.Label(body, text=caption, bg=ui.CARD, fg=ui.MUTED).grid(row=index, column=0, padx=(0, p(12)))
        entry = tk.Entry(body, width=30, font=ui.font(body, 14))
        entry.grid(row=index, column=1, sticky="ew", pady=p(6))
        entry.insert(0, value)
        inputs.append(entry)
    bar = tk.Frame(container)
    bar.pack(fill="x", padx=p(18), pady=p(14))
    status = tk.Label(bar, text="", fg=ui.WARN, font=ui.font(bar, 12))
    status.pack(side="left")

    def _ok(*_):
        values = [entry.get().strip() for entry in inputs]
        if not values[0]:
            status.configure(text=f"请输入{fields[0][0]}")
            inputs[0].focus_set()
            return
        save(*values)
        container.destroy()

    ui.button(bar, "保存", _ok, kind="primary", icon="check").pack(side="right")
    ui.button(bar, "取消", container.destroy).pack(side="right", padx=p(8))
    container.bind("<Return>", _ok)
    container.bind("<Escape>", lambda _: container.destroy())
    inputs[0].selection_range(0, "end")
    _schedule_dialog_focus(container, inputs[0])


def _build_edit_form(container, mid, on_saved):
    meta = library.song_meta(mid) or {}

    def save(title, artist):
        library.rename(mid, title, artist)
        if on_saved:
            on_saved()

    _text_dialog(container, "编辑歌曲", "同步更新曲库和直播歌单", "music",
                 [("歌名", meta.get("title") or ""), ("歌手", meta.get("artist") or "")], save)


_last_vote_pushed = None


def _push_vote(board, *, send=None):
    """只把前三的歌名和票数送给本机绿幕。播放器重启时强制补发当前画面。"""
    global _last_vote_pushed
    overlay = {"visible": False}
    if board["visible"]:
        overlay.update(visible=True, locked=board["locked"], paused=board["paused"],
                       top=board["top"][:3])
    if send is None and overlay == _last_vote_pushed:
        return
    _last_vote_pushed = overlay
    (send or _player_send)("song_vote " + json.dumps(overlay, ensure_ascii=False))


def _publish_vote(remote, board):
    _push_vote(board)
    with _setlist_lock:
        # 曲库线程可能刚刚更新歌单，不能用 Tk 的旧快照覆盖最新的可用性。
        current = dict(remote, available=bool(_song_vote.catalog))
        if STATE["song_vote"] == current:
            return
        STATE["song_vote"] = current
    _threadsafe_broadcast()


def _schedule_winner(mid, title):
    # 只接受本轮锁定的曲目，不能让遥控端传入任意歌曲或把已改名的版本排进队列。
    current = library.song_meta(mid)
    if not current or viewer_title(current.get("title")) != title:
        return False
    k_enqueue(mid, first=True)
    return True


_song_vote = SongVote(_publish_vote, _schedule_winner)
STATE["song_vote"] = _song_vote.remote


def _publish_fly(remote, save):
    STATE["gift_fly"] = remote
    if save:
        _save_persist()
    if _desktop_panel is not None:
        _desktop_panel.sync_gift_fly()
    _threadsafe_broadcast()


_gift_fly = GiftFly(lambda cmd: _player_send(cmd), _publish_fly)
STATE["gift_fly"] = _gift_fly.remote


def _publish_pending(version):
    STATE["pending_version"] = version
    _threadsafe_broadcast()


_pending_songs = PendingSongs(_publish_pending)
STATE["pending_version"] = _pending_songs.version
_last_setlist_pushed = None
_setlist_lock = threading.Lock()


def _push_setlist(force=False, *, send=None):
    """把歌单(mid→歌名)推给播放器顶端滚动字幕。曲库勾选变化 / 播放器拉起时调。
    ★ 内容没变则跳过(force=True 强推,仅播放器拉起时用):否则每次"点歌入队"触发曲库回调
    (bump_play→_on_lib_change)都会重推同样内容,播放器白白重建滚动 pixmap(GUI 线程字体渲染)、
    与音频回调抢 GIL → 正在播的歌卡顿一下。播放器侧也有同样守卫,双保险。"""
    global _last_setlist_pushed
    # 曲库回调和 Tk 勾选可能交错。歌单字幕和下一轮选项共用一份快照，同名换版本也得更新。
    with _setlist_lock:
        songs = []
        for mid in STATE.get("setlist", []):
            title = (library.song_meta(mid) or {}).get("title", "").strip()
            if title:
                songs.append((mid, title))
        if not force and songs == _last_setlist_pushed:
            return
        _last_setlist_pushed = songs
        _song_vote.catalog = ballot((mid, viewer_title(title)) for mid, title in songs)
        # 首次打开网页前还没有场控轮询，手机也应能区分歌单为空和场控未连接。
        available = bool(_song_vote.catalog)
        changed = STATE["song_vote"]["available"] != available
        if changed:
            STATE["song_vote"] = dict(STATE["song_vote"], available=available)
        titles = [title for _, title in songs]
        (send or _player_send)("setlist " + json.dumps(titles, ensure_ascii=False))
    if changed:
        _threadsafe_broadcast()


_gift_delivery_exec = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="player-gifts")
_gift_delivery_lock = threading.Lock()


def _push_gifts(items):
    """在后台解析图标，下载完成后只发布仍是当前的礼物配置。"""
    if items is not STATE["gifts"]:
        return
    try:
        resolved = gifts.resolve(items)
    except Exception:
        LOG.exception("[GIFTS] 解析失败")
        return
    payload = "gifts " + json.dumps(resolved, ensure_ascii=False)
    with _gift_delivery_lock:
        if items is STATE["gifts"]:
            _player_send(payload)


def set_gift_config(items):
    """礼物菜单配置窗「保存」:items=[{id,text}] 按显示顺序。更新 STATE + 存盘 + 推播放器 + 推手机。"""
    clean = []
    for g in items or []:
        try:
            clean.append({"id": int(g["id"]), "text": str(g.get("text", "")).strip()})
        except Exception:
            continue
    with _gift_delivery_lock:
        STATE["gifts"] = clean
    _save_persist()
    _gift_delivery_exec.submit(_push_gifts, clean)
    _threadsafe_broadcast()


def set_gift_scale(v, save=True):
    """礼物菜单尺寸(0.6~2.0)。配置窗滑块调:拖动时 save=False 只 live 推播放器(preview),
    松手 save=True 存盘 + 广播。夹在上下限内。"""
    try:
        s = max(0.4, min(2.0, float(v)))
    except Exception:
        return
    STATE["gift_scale"] = s
    _player_send("gift_scale %.3f" % s)
    if save:
        _save_persist()
        _threadsafe_broadcast()


def set_gift_outline(v, save=True):
    """礼物描边宽(0~3px)。滑块拖动 save=False live 推、松手 save=True 存盘。"""
    try:
        w = max(0.0, min(3.0, float(v)))
    except Exception:
        return
    STATE["gift_outline"] = w
    _player_send("gift_outline %.2f" % w)
    if save:
        _save_persist(); _threadsafe_broadcast()


def set_gift_gap(v, save=True):
    """礼物卡片竖直间距(0~24px)。"""
    try:
        g = max(0, min(24, int(float(v))))
    except Exception:
        return
    STATE["gift_gap"] = g
    _player_send("gift_gap " + str(g))
    if save:
        _save_persist(); _threadsafe_broadcast()


def set_gift_color(hexcol, save=True):
    """礼物描边颜色(#rrggbb,不透明)。取色器选定即调。"""
    set_style("gift_color", hexcol, save=save)


def set_setlist_member(mid, on):
    """曲库管理页勾选/取消一首歌进歌单:更新 STATE + 存盘 + 推播放器。"""
    sl = list(STATE.get("setlist", []))
    if on and mid not in sl:
        sl.append(mid)
    elif not on and mid in sl:
        sl.remove(mid)
    STATE["setlist"] = sl
    _save_persist()
    _push_setlist()
    _threadsafe_broadcast()


def _schedule_dialog_focus(window, entry=None):
    jobs = [window.after(120, window.focus_force)]
    if entry is not None:
        jobs.append(window.after(150, entry.focus_set))

    def _cancel_focus(event):
        if event.widget is window:
            for job in jobs:
                window.after_cancel(job)

    window.bind("<Destroy>", _cancel_focus, add="+")


def _open_rename_dialog(mid):
    """点系统通知后，在 Tk 线程打开歌名编辑窗口。"""
    if not mid:
        return

    def _dlg():
        try:
            import tkinter as tk
            root = tk.Toplevel(_ui_root)
            root.title("修改歌名 · K歌曲库")
            root.attributes("-topmost", True)
            root.resizable(False, False)
            _build_edit_form(root, mid, on_saved=None)
            _tk_win_close_guard(root, on_closed=lambda: None)
        except Exception:
            LOG.exception("[LIB] 改名对话框失败")

    _ui_post(_dlg)


def _open_performer_dialog():
    """主窗口的演唱者入口。与其他编辑窗一样，在常驻 Tk 线程复用单实例。"""
    def _dlg():
        global _performer_root
        if _performer_root is not None:
            return
        root = None
        try:
            import tkinter as tk
            root = tk.Toplevel(_ui_root)
            _performer_root = root

            def _on_closed():
                global _performer_root
                _performer_root = None

            _tk_win_close_guard(root, _on_closed)
            root.title("演唱者 · 直播")
            root.attributes("-topmost", True)
            root.resizable(False, False)

            def save(name):
                STATE["performer"] = name
                _save_persist()
                _player_send("performer " + name)
                _threadsafe_broadcast()

            _text_dialog(root, "演唱者", "名称将显示在歌曲开头的绿幕标题卡上", "mic",
                         [("主播名", STATE.get("performer", "八门官上"))], save)
        except Exception:
            LOG.exception("[PERF] 演唱者对话框失败")
            if root is not None:
                _safe_destroy(root)

    _ui_post(_dlg)


def _open_pair_dialog(parent, on_connected):
    """配对进度与固定引导分开，避免扫码路径被后台消息替换。"""
    import tkinter as tk
    import desktop_theme as ui
    try:
        import qrcode
        from PIL import ImageTk
    except ImportError as e:
        from tkinter import messagebox
        messagebox.showerror("缺少依赖", f"无线配对需要安装 qrcode。\n{e}", parent=parent)
        return

    name, code, data = mobile_import.make_pair_payload()
    dlg = tk.Toplevel(parent)
    ui.install(dlg)
    dlg.title("无线 ADB 配对")
    dlg.transient(parent)
    dlg.attributes("-topmost", True)
    dlg.resizable(False, False)
    dlg.grab_set()
    px = lambda value: ui.px(dlg, value)
    ui.header(dlg, "连接手机", "确保手机与电脑在同一局域网", icon="phone").pack(fill="x")
    tk.Label(dlg, text="在手机「开发者选项」中打开「无线调试」\n选择「使用二维码配对设备」后扫码",
             fg=ui.MUTED, justify="center").pack(padx=px(22))
    # 每个方格按整数像素绘制，保留二维码白色静区。
    qr = qrcode.QRCode(border=4)
    qr.add_data(data)
    qr.make(fit=True)
    qr.box_size = max(1, round(px(216) / (qr.modules_count + 8)))
    photo = ImageTk.PhotoImage(qr.make_image().get_image(), master=dlg)
    image = tk.Label(dlg, image=photo, padx=0, pady=0)
    image.image = photo
    image.pack(pady=(px(14), px(10)))
    tk.Label(dlg, text=f"配对码   {code}", font=ui.font(dlg, 15, True)).pack()
    status = tk.Label(dlg, fg=ui.ACCENT, text="等待手机扫码…", wraplength=px(302), justify="center")
    status.pack(pady=px(9))
    ui.button(dlg, "取消", dlg.destroy, width=10).pack(pady=(0, px(16)))
    dlg.bind("<Escape>", lambda _: dlg.destroy())
    stop, messages = threading.Event(), queue.SimpleQueue()
    poll_job = None

    def _on_destroy(event):
        if event.widget is dlg:
            stop.set()
            if poll_job is not None:
                dlg.after_cancel(poll_job)

    dlg.bind("<Destroy>", _on_destroy, add="+")
    dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
    pending = _window_background(lambda: mobile_import.wait_and_pair(
        name, code, progress_cb=messages.put, stop=stop.is_set))

    def _poll():
        nonlocal poll_job
        poll_job = None
        if stop.is_set():
            return
        while not messages.empty():
            status.config(text=messages.get())
        if not pending.done():
            poll_job = dlg.after(200, _poll)
            return
        try:
            serial = pending.result()
        except Exception as exc:
            status.config(text=f"连接失败，{exc}", fg=ui.DANGER)
            return
        if not serial:
            status.config(text="配对未完成，请关闭后重试", fg=ui.WARN)
            return
        status.config(text=f"已连接 {serial}", fg=ui.OK)
        on_connected(serial)
        if not stop.is_set():
            poll_job = dlg.after(650, dlg.destroy)

    _poll()
    if not stop.is_set():
        _schedule_dialog_focus(dlg)


_preview_proc = None
_preview_cancel = threading.Event()


def _preview(cand):
    """扫描窗口「试听」:子进程拉起 preview_play.py 播该曲伴奏(独立的试听设备和音量)
    + 带进度条的歌词窗(空格暂停、←→ 步进、Esc 退出)。再次试听先关闭上一首。
    cand['src_root']/'mid' 指向已转换好的四件套(手机=暂存目录,PC=WeSing 缓存)。"""
    global _preview_proc, _preview_cancel
    if _preview_proc is not None and _preview_proc.poll() is None:
        try:
            _preview_cancel.set()  # 主动切换试听时的非零退出码不算崩溃。
            _preview_proc.terminate()
        except Exception:
            LOG.exception("[SCAN] 结束上一次试听失败")
    try:
        settings = current_settings()
        _preview_cancel = threading.Event()
        _preview_proc = _start_child(
            "PREVIEW", [config.PLAYER_PYTHON, config.PREVIEW_PLAY_PATH, cand["src_root"], cand["mid"],
             "--volume", str(settings.preview_volume / 100), f"--output-name={settings.preview}"],
            cancelled=_preview_cancel, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            creationflags=0x08000000)       # CREATE_NO_WINDOW(抑制控制台;Tk 预览窗照常显示)
    except Exception:
        LOG.exception("[SCAN] 试听启动失败")
        raise


def _window_background(work):
    """后台只处理普通数据；Tk 回调检查结果就绪后再更新控件。"""
    pending = concurrent.futures.Future()

    def _run():
        try:
            pending.set_result(work())
        except Exception as exc:
            service_log.private_exception("[UI] 窗口后台任务失败")
            pending.set_exception(exc)

    threading.Thread(target=_run, daemon=True).start()
    return pending


_import_io_lock = threading.Lock()


def _exclusive_transfer(work):
    """试听与入库会写同一份暂存音频。锁随工作线程释放，窗口销毁也不能重入。"""
    def run(post, stopped):
        if not _import_io_lock.acquire(blocking=False):
            raise RuntimeError("正在准备试听或入库，请稍后重试")
        try:
            return work(post, stopped)
        finally:
            _import_io_lock.release()
    return run


def _open_scan_window():
    """两种来源共用候选表与后台进度。只有选择手机或在线页签时才加载相应功能。"""
    def _win():
        global _scan_root
        import tkinter as tk
        from tkinter import ttk
        import desktop_theme as ui
        from import_results import ImportPage

        if _scan_root is not None:
            _scan_root.deiconify()
            _scan_root.lift()
            _scan_root.focus_force()
            return

        root = tk.Toplevel(_ui_root)
        ui.install(root)
        root.title("扫描导入歌曲")
        set_editor_geometry(root, 800, 590, minimum=(684, 456))
        root.attributes("-topmost", True)
        _scan_root = root

        def _on_closed():
            global _scan_root
            _scan_root = None

        _tk_win_close_guard(root, _on_closed)
        px = lambda value: ui.px(root, value)
        head = ui.header(root, "扫描导入", "勾选新歌后入库，单击歌名或歌手即可编辑", icon="import")
        head.pack(fill="x")
        # 保留 Notebook 原生切页；页签使用与控制台一致的分段按钮，避免高 DPI 下选中项跳动。
        style = ttk.Style(root)
        style.layout("Import.TNotebook.Tab", [])
        style.layout("Import.TNotebook", [("Notebook.padding", {"sticky": "nswe"})])
        nb = ttk.Notebook(root, style="Import.TNotebook", takefocus=False)
        nb.pack(fill="both", expand=True, padx=px(18), pady=(0, px(16)))
        tk.Frame(root, height=1, bg=ui.LINE).pack(before=nb, fill="x", padx=px(18))
        tabs = tk.Frame(head)
        tabs.pack(side="right")
        tab_buttons, mode_buttons = {}, {}

        def mark(buttons, selected):
            for value, button in buttons.items():
                active = selected == value
                color = ui.ACTIVE if active else ui.CARD
                button.config(bg=color, highlightbackground=color,
                              fg=ui.ACCENT if active else ui.MUTED)

        for i, name in enumerate(("全民 K 歌 · 带音准", "QQ 音乐 · 无音准")):
            tab = ui.button(tabs, name, lambda index=i: nb.select(index), font=ui.font(root, 13, True))
            tab.pack(side="left", padx=(1, 0))
            tab_buttons[i] = tab
        mark(tab_buttons, 0)
        root.bind("<Control-Tab>", lambda _: nb.select(1 - nb.index("current")))
        qq = None
        qq_module = None
        filter_job = None
        search_entries = []
        importing = None

        def _close(_event=None):
            if importing is not None:
                nb.select(0 if importing is kge else 1)
                importing.status("正在入库，请等当前任务完成后再关闭窗口", ui.WARN)
            else:
                root.destroy()
            return "break"

        root.protocol("WM_DELETE_WINDOW", _close)
        root.bind("<Escape>", _close)

        def _preview_song(page, song):
            if page.busy:
                return
            online = page is qq
            module = qq_module

            @_exclusive_transfer
            def work(post, stopped):
                if stopped():
                    return
                if online:
                    module.prepare(song, preview=True, progress_cb=post,
                                   pct_cb=lambda label, pct: post(f"试听 · {label} {pct}%", pct=pct))
                elif song.get("needs_convert"):
                    mobile_import.convert_phone_song(song, progress_cb=post)
                    song["needs_convert"] = False
                if not stopped():
                    _preview(song)

            def finished(pending):
                if pending.exception():
                    page.status(f"试听失败，{pending.exception()}", ui.DANGER)
                else:
                    page.status(f"正在试听  {song.get('title') or song['mid']}", ui.OK)

            page.run("正在准备试听…", work, finished)

        def _import(page, songs):
            nonlocal importing
            if page.busy or importing:
                page.status("已有入库任务，请等它完成后再试", ui.WARN)
                return
            importing = page
            online = page is qq
            module = qq_module

            @_exclusive_transfer
            def work(post, stopped):
                completed, failures = set(), []
                for i, (song, title, artist) in enumerate(songs, 1):
                    if stopped():
                        break
                    label = f"入库 {i}/{len(songs)}  "
                    post(label + (title or song["mid"]))
                    try:
                        if online:
                            module.prepare(
                                song, progress_cb=lambda text: post(label + text),
                                pct_cb=lambda text, pct: post(f"{label}{text} {pct}%", pct=pct))
                        elif song.get("needs_convert"):
                            mobile_import.convert_phone_song(song, progress_cb=lambda text: post(label + text))
                            song["needs_convert"] = False
                        if stopped():
                            break
                        library.import_candidate(song, title, artist)
                        completed.add(song["mid"])
                    except Exception as exc:
                        service_log.private_exception("[SCAN] 入库失败")
                        failures.append(str(exc))
                if completed:
                    _on_lib_change()
                return completed, failures

            def finished(pending):
                nonlocal importing
                importing = None
                if pending.exception():
                    page.status(f"更新曲库失败，{pending.exception()}", ui.DANGER)
                    return
                completed, failures = pending.result()
                for target in (kge, qq):
                    if target is not None:
                        target.results.imported(completed)
                if failures:
                    page.status(f"已入库 {len(completed)} 首，{len(failures)} 首失败，可重试。{failures[0]}", ui.DANGER)
                else:
                    page.status(f"已入库 {len(completed)} 首，可在曲库管理中查看", ui.OK)

            page.run(f"正在入库 {len(songs)} 首…", work, finished)

        # 本地与手机缓存。打开窗口不触发扫描或设备枚举。
        kge = ImportPage(nb, online=False, preview=lambda song: _preview_song(kge, song),
                         confirm=lambda songs: _import(kge, songs), background=_window_background, close=_close)
        nb.add(kge, text="全民 K 歌 · 带音准")
        qq_frame = tk.Frame(nb)
        nb.add(qq_frame, text="QQ 音乐 · 无音准")
        source = tk.StringVar(root, "pc")
        devices = {}
        device = tk.StringVar(root)
        query = tk.StringVar(root)

        def _sync_source():
            serial = devices.get(device.get()) if source.get() == "phone" else None
            kge.results.switch_source((source.get(), serial))
            scan_btn.config(text=" 重新扫描" if kge.results.counts()[0] else " 开始扫描")

        def _mode(value="pc"):
            if kge.busy:
                return
            source.set(value)
            mark(mode_buttons, value)
            _sync_source()
            phone = source.get() == "phone"
            if phone:
                if not dev_cb.winfo_manager():
                    tk_device.pack(side="left")
                    dev_cb.pack(side="left", padx=px(8))
                    refresh.pack(side="left")
                    pair.pack(side="left", padx=px(8))
                if not devices:
                    _reload()
                    return
            else:
                for control in (tk_device, dev_cb, refresh, pair):
                    control.pack_forget()
            scan_btn.config(state="normal" if not phone or devices else "disabled")
            kge.status("选择手机后扫描全民 K 歌缓存" if phone else "扫描电脑上的全民 K 歌缓存，按最近缓存时间排序")

        def _reload(serial=None):
            if kge.busy:
                return

            def work(post, stopped):
                return {mobile_import.device_label(s): s for s in mobile_import.list_devices()}

            def ready(pending):
                previous = serial or devices.get(device.get())
                devices.clear()
                if not pending.exception():
                    devices.update(pending.result())
                dev_cb.config(values=list(devices))
                device.set(next((name for name, s in devices.items() if s == previous),
                                next(iter(devices), "未检测到手机")))
                _sync_source()
                scan_btn.config(state="normal" if devices else "disabled")
                if pending.exception():
                    kge.status(f"无法检测手机，请检查 ADB 设置。{pending.exception()}", ui.DANGER)
                elif serial and serial in devices.values() and not kge.results.counts()[0]:
                    _scan()
                elif devices:
                    kge.status("已连接手机，可扫描全民 K 歌缓存")
                else:
                    kge.status("未检测到手机。请插入数据线后刷新，或选择扫码连接", ui.WARN)

            kge.run("正在检测手机…", work, ready)

        def _scan():
            phone = source.get() == "phone"
            serial = devices.get(device.get())
            if kge.busy or (phone and not serial):
                return
            kge.results.clear()
            kge.results.message("正在读取缓存…")
            scan_btn.config(text=" 重新扫描")

            def work(post, stopped):
                _lower_thread_priority()
                if phone:
                    mobile_import.scan_phone(serial, progress_cb=post,
                                             on_candidate=lambda song: post(song=song))
                else:
                    for song in library.scan_pc():
                        if stopped():
                            break
                        post(song=song)

            def done(pending):
                kge.results.apply_filter(query.get(), sort=True)
                _summary(kge, pending, "扫描")

            kge.run("正在扫描手机缓存…" if phone else "正在扫描电脑缓存…", work, done, scanning=True)

        def _summary(page, pending, action):
            total, available = page.results.counts()
            if pending.exception():
                page.status(f"{action}失败，{pending.exception()}", ui.DANGER)
                if not total:
                    page.results.message(f"{action}未完成，请稍后重试")
            elif not total:
                page.status(f"{action}完成")
                page.results.message("未找到歌曲，请更换关键词" if page is qq else "未找到缓存歌曲，请检查来源")
            else:
                page.status(f"共 {total} 首    ·    可导入 {available} 首    ·    已入库 {total - available} 首")

        for value, label, icon in (("pc", "电脑缓存", "folder"), ("phone", "手机缓存", "phone")):
            button = ui.button(kge.top, label, lambda key=value: _mode(key), icon=icon)
            button.pack(side="left", padx=(0, 1))
            mode_buttons[value] = button
            kge.controls.append(button)
        scan_btn = ui.button(kge.top, "开始扫描", _scan, icon="scan", kind="primary")
        scan_btn.pack(side="right")
        search = tk.Entry(kge.top, textvariable=query, width=18)
        search.pack(side="right", padx=px(10))
        search_entries.append(search)
        tk.Label(kge.top, text="筛选  Ctrl + F", fg=ui.MUTED).pack(side="right")
        tk_device = tk.Label(kge.secondary, text="手机设备", fg=ui.MUTED)
        dev_cb = ttk.Combobox(kge.secondary, textvariable=device, state="readonly", width=27)
        def _device_changed(_event):
            if not kge.busy:
                _sync_source()
                if not kge.results.counts()[0]:
                    _scan()

        dev_cb.bind("<<ComboboxSelected>>", _device_changed)
        refresh = ui.button(kge.secondary, "刷新", _reload, icon="refresh")
        pair = ui.button(kge.secondary, "扫码连接", lambda: _open_pair_dialog(root, _reload), icon="link")
        kge.controls.extend([dev_cb, refresh, pair, scan_btn])
        kge.results.message("选择电脑或手机缓存，点击「开始扫描」")
        _mode()

        def filter_rows(*_):
            nonlocal filter_job
            if filter_job:
                root.after_cancel(filter_job)
            filter_job = root.after(150, lambda: kge.results.apply_filter(query.get()))

        filter_trace = query.trace_add("write", filter_rows)
        root.bind("<F5>", lambda _: _scan() if nb.index("current") == 0 else None)

        # QQ 首次切入时才构建。登录、搜索、试听及入库共用一个忙碌状态。
        def _build_online(_event):
            nonlocal qq
            mark(tab_buttons, nb.index("current"))
            if nb.index("current") != 1 or qq is not None:
                return
            qq = ImportPage(qq_frame, online=True, preview=lambda song: _preview_song(qq, song),
                            confirm=lambda songs: _import(qq, songs), background=_window_background, close=_close)
            qq.pack(fill="both", expand=True)
            qq.results.message("正在加载 QQ 音乐导入功能…")
            qq.run("正在加载 QQ 音乐导入功能…", _load_qq_import, _online_loaded)

        def _online_loaded(pending):
            nonlocal qq_module
            try:
                qq_module = pending.result()
            except Exception as exc:
                qq.status(f"请检查 qqmusic-api-python 的安装。{exc}", ui.DANGER)
                qq.results.message("QQ 音乐模块未就绪")
                return

            login_lbl = tk.Label(qq.top)
            login_lbl.pack(side="left")
            login_type = ttk.Combobox(qq.top, values=["QQ", "微信", "QQ 音乐 App"], state="readonly", width=11)
            login_type.current(0)
            login_type.pack(side="left", padx=px(8))
            login_btn = ui.button(qq.top, "登录", lambda: _login())
            login_btn.pack(side="left")
            logout_btn = ui.button(qq.top, "退出登录", lambda: _logout(), kind="quiet")
            logout_btn.pack(side="left", padx=px(4))
            find_btn = ui.button(qq.top, "搜索", lambda: _search(), icon="search", kind="primary")
            find_btn.pack(side="right")
            keyword = tk.Entry(qq.top, width=18)
            keyword.pack(side="right", fill="x", expand=True, padx=px(8))
            keyword.bind("<Return>", lambda _: _search())
            search_entries.append(keyword)
            qq.controls.extend([login_type, logout_btn, find_btn, keyword])
            qr = tk.Label(qq.results, bg=ui.BG)

            def _refresh_login():
                logged_in = qq_module.logged_in()
                login_lbl.config(text="已登录" if logged_in else "未登录", fg=ui.OK if logged_in else ui.MUTED)
                login_btn.config(text="重新登录" if logged_in else "扫码登录", state="normal")
                logout_btn.config(state="normal" if logged_in else "disabled")
                return logged_in

            def _logout():
                if not qq.busy:
                    qq_module.logout()
                    _refresh_login()
                    qq.results.clear()
                    qq.results.message("扫码登录后，可搜索歌曲或歌手")
                    qq.status("已退出 QQ 音乐登录")

            def _login():
                if qq.busy:
                    if qr.winfo_manager():
                        qq.cancel()
                        login_btn.config(state="disabled")
                        qq.status("正在取消登录…")
                    return
                app = login_type.get()
                method = {"微信": "WX", "QQ 音乐 App": "MOBILE"}.get(app, "QQ")
                login_btn.config(text="取消登录")
                qr.place(relwidth=1, relheight=1)

                def show_qr(png):
                    from io import BytesIO
                    from PIL import Image, ImageTk
                    try:
                        with Image.open(BytesIO(png)) as image:
                            size = min(px(220), max(px(120), qr.winfo_height() - px(10)))
                            photo = ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.NEAREST),
                                                       master=qr)
                        qr.config(image=photo)
                        qr.image = photo
                    except Exception:
                        qq.cancel()
                        qq.status("二维码无法显示，请重新登录", ui.DANGER)

                def work(post, stopped):
                    messages = {"CONF": "已扫码，请在手机上确认", "DONE": "登录成功"}
                    return qq_module.login_qr(
                        method, on_qr=lambda data: post(qr=data), should_stop=stopped,
                        progress=lambda state: post(messages.get(state, f"请使用{app}扫码登录")), timeout=180)

                def done(pending):
                    qr.place_forget()
                    qr.config(image="")
                    qr.image = None
                    _refresh_login()
                    if pending.exception():
                        qq.status(f"登录失败，{pending.exception()}", ui.DANGER)
                    elif pending.result():
                        qq.status("登录成功，可搜索歌曲或歌手", ui.OK)
                        if not qq.results.counts()[0]:
                            qq.results.message("输入歌曲名或歌手，按回车搜索")
                        keyword.focus_set()
                    else:
                        qq.status("登录未完成，可以重试", ui.WARN)

                qq.run("正在生成登录二维码…", work, done, on_qr=show_qr)
                login_btn.config(state="normal")

            def _search():
                if qq.busy:
                    return
                if not _refresh_login():
                    qq.status("请先扫码登录 QQ 音乐", ui.WARN)
                    return
                text = keyword.get().strip()
                if not text:
                    keyword.focus_set()
                    qq.status("请输入歌曲名或歌手", ui.WARN)
                    return
                qq.results.clear()
                qq.results.message("正在搜索…")

                def work(post, stopped):
                    for song in qq_module.search(text, num=20):
                        post(song=song)

                qq.run("正在搜索 QQ 音乐…", work, lambda result: _summary(qq, result, "搜索"))

            qq.controls.append(login_btn)
            if _refresh_login():
                qq.results.message("输入歌曲名或歌手，按回车搜索")
                if nb.index("current") == 1:
                    keyword.focus_set()
            else:
                qq.results.message("扫码登录后，可搜索歌曲或歌手")
            qq.status("试听使用单独的输出设置，确认入库后才下载完整音频")

        def focus_search(_event):
            index = nb.index("current")
            if index < len(search_entries):
                entry = search_entries[index]
                entry.focus_set()
                entry.select_range(0, "end")
            return "break"

        nb.bind("<<NotebookTabChanged>>", _build_online)
        root.bind("<Control-f>", focus_search)
        _schedule_dialog_focus(root)

        def _cancel_jobs(event):
            if event.widget is root:
                query.trace_remove("write", filter_trace)
                if filter_job:
                    root.after_cancel(filter_job)

        root.bind("<Destroy>", _cancel_jobs, add="+")

    _ui_post(_win)


def _open_library_browser(selftest=False):
    """曲库管理工具。Canvas 仅绘制视口附近的歌曲，滚动全表也不积累原生子控件。"""

    def _win():
        global _lib_root
        try:
            import tkinter as tk
            from tkinter import messagebox
            import desktop_theme as ui
            from library_canvas import LibraryView

            root = app_icon.create_tk_root() if selftest else tk.Toplevel(_ui_root)
            root.title("K歌曲库管理")
            ui.install(root)
            set_editor_geometry(root, 830, 585, minimum=(680, 368))
            _lib_root = root
            if not selftest:
                def _on_closed():
                    global _lib_root
                    _lib_root = None
                _tk_win_close_guard(root, _on_closed)
            root.attributes("-topmost", True)

            def _edit(mid):
                dlg = tk.Toplevel(root)
                dlg.title("修改歌名")
                ui.install(dlg)
                dlg.attributes("-topmost", True)
                dlg.resizable(False, False)
                dlg.grab_set()
                _build_edit_form(dlg, mid, on_saved=view.refresh)

            def _delete(mid):
                meta = library.song_meta(mid) or {}
                name = (meta.get("title") or "").strip() or mid
                if not messagebox.askyesno(
                        "删除歌曲", f"确定从曲库删除《{name}》？\n伴奏、原唱和歌词等文件将一起删除，无法恢复。",
                        icon="warning", default="no", parent=root):
                    return
                try:
                    _lib_delete(mid)
                except Exception as exc:
                    messagebox.showerror("删除失败", str(exc), parent=root)
                    return
                view.refresh()

            def _bump_key(mid, delta):
                current = library.get_key(mid)
                value = max(-12, min(12, current + delta))
                if value != current:
                    library.set_key(mid, value)
                    if mid == _now_mid:
                        _player_send("key " + str(value))
                return value

            view = LibraryView(
                root, songs=library.manifest, setlist=lambda: STATE.get("setlist", []),
                on_import=lambda: _invoke_desktop_action("scan"), on_setlist=set_setlist_member,
                on_key=_bump_key, on_edit=_edit, on_play=k_play_mid, on_delete=_delete,
            )
            view.pack(fill="both", expand=True)

            def _on_return(event):
                # 扫描窗入库后回到曲库才重新读取列表，无需常驻轮询。
                if (event.widget is root and view.library_count is not None
                        and STATE.get("lib_count", view.library_count) != view.library_count):
                    view.refresh()

            root.bind("<FocusIn>", _on_return, add="+")

            if selftest:
                canvas = view.canvas

                def _auto():
                    canvas.yview_moveto(1)
                    root.after(80, _report)

                def _report():
                    print(f"[LIBWIN-TEST] songs={len(canvas._rows)} slots={len(canvas._pool)} "
                          f"bottom={canvas.yview()[1]:.3f}", flush=True)
                    root.after(300, root.destroy)

                root.after(600, _auto)
                root.mainloop()
        except Exception:
            LOG.exception("[LIB] 曲库管理窗失败")
            if not selftest:
                try:
                    root.destroy()
                except Exception:
                    _lib_root = None

    if selftest:
        threading.Thread(target=_tk_window_thread(_win), daemon=True).start()
    else:
        _ui_post(_win)


# ── K歌:发指令给播放器 + 点歌队列 ──────────────────────
def _player_write(cmd):
    """只有管道工作线程写 stdin，播放器退出时一次点按即可拉起并显示。"""
    proc = _player_proc
    if proc is None or proc.poll() is not None:
        if cmd in ("toggle", "show"):
            start_player(show_on_start=True)
        return
    try:
        proc.stdin.write(cmd + "\n")
        proc.stdin.flush()
    except (OSError, ValueError):
        if not _quitting.is_set():
            LOG.exception("[PLAYER] 写入播放器管道失败")


def _write_fly_batch(cmd, expires, token):
    try:
        # 排队时若关闭再打开、断线或切房，不让旧批次在 clear 前短暂露出。
        if time.monotonic() < expires and token == STATE["gift_fly"]["token"]:
            _player_write(cmd)
    finally:
        _fly_writes.release()


def _player_send(cmd):
    """异步、有序地把指令投递给播放器:提交到单线程 IO 执行器,立即返回,不阻塞调用方。
    这样事件循环(_handle_cmd)和读取线程(k_play_next 自动下一首)都不会被管道背压卡住。
    单线程 FIFO 天然保证 load→show→play 等指令顺序不乱。"""
    if cmd.startswith("gift_fly ["):
        # 只限制实时动效。关开关、模拟预览、伴奏和样式控制始终优先保证投递。
        if not _fly_writes.acquire(blocking=False):
            return False
        try:
            _player_io_exec.submit(_write_fly_batch, cmd, time.monotonic() + 2, STATE["gift_fly"]["token"])
        except RuntimeError:
            _fly_writes.release()
            return False
        return True
    try:
        _player_io_exec.submit(_player_write, cmd)
    except Exception:
        pass
    return True


def _sync_queue_state():
    """把 _now_mid/_queue 同步进 STATE(带歌名/歌手,供手机显示)。"""
    STATE["now"] = ({"mid": _now_mid, **(library.song_meta(_now_mid) or {})}
                    if _now_mid else None)
    STATE["queue"] = [{"mid": m, **(library.song_meta(m) or {})} for m in _queue]


def _player_load(mid):
    """载入某曲并应用它保存的**默认调式**:player 的 `load` 会归位清调到 0(原调),
    随后按曲库存的默认 key 补下发 `key <n>`(非 0 才发),这样手机点到这首就是调好的调,
    不必每次手动升降。player 端 stdin 单线程 FIFO,load→key 顺序不乱。"""
    global _player_audio_error
    _player_audio_error = False
    _player_send("load " + json.dumps({"mid": mid, "output_name": current_settings().player},
                                      ensure_ascii=False))
    k = library.get_key(mid)
    if k:
        _player_send("key " + str(k))


def _queue_action(fn):
    """串行处理手机队列操作、场控确认榜首和播放器自然结束，防止尾奏时跳歌。"""
    @wraps(fn)
    def run(*args, **kwargs):
        with _queue_lock:
            return fn(*args, **kwargs)
    return run


def k_advance_paused():
    """自然唱完时调用:把下一首装载到**开头并保持暂停**(等主播手动开唱),队空则清空当前曲。
    这样歌曲间歇 BGM 能顶上——手机端"演唱↔BGM 联动"看到演唱停止,**缓冲 2 秒后**自动恢复它
    暂停过的 QQ音乐(发有方向的 `bgm play`);主播按播放开唱下一首时,联动又发 `bgm pause`
    把 BGM 渐弱暂停(缓冲期内开唱则直接取消恢复)。联动可在手机 BGM 悬浮面板一键关闭。"""
    global _now_mid
    if _queue:
        _now_mid = _queue.pop(0)
        _player_load(_now_mid)             # load + 应用曲库存的默认调式
    else:
        _now_mid = None
        _player_send("unload")
    _sync_queue_state()


@_queue_action
def k_play_next():
    """播放队列下一首(队空则空闲暂停)。静默切歌:不发 show,
    窗口显隐维持原状，由用户经主窗口或遥控手动控制。"""
    global _now_mid
    if _queue:
        _now_mid = _queue.pop(0)
        _player_load(_now_mid)
        _player_send("play")
    else:
        _now_mid = None
        _player_send("unload")
    _sync_queue_state()


@_queue_action
def k_play_mid(mid):
    """从曲库直接播放某首:立即 `load+play`——**有歌在播则=切歌**(静默,不发 show)。
    不入队,`_queue` 保持不变(本首自然唱完后仍按队列续)。供曲库管理窗"播放"按钮用。"""
    global _now_mid
    if not mid:
        return
    _now_mid = mid
    _player_load(mid)
    _player_send("play")
    _sync_queue_state()


@_queue_action
def k_enqueue(mid, *, first=False):
    """点歌:入队;若当前空闲则把这首装到**开头并暂停**(不自动开唱),等主播手动开唱。
    与"唱完切下一首暂停"(k_advance_paused)一致:队列空时新点的第一首也不自动播,
    保持 BGM 顶着,由主播按播放键开唱。"""
    global _now_mid
    if not mid:
        return
    if first and mid in _queue:
        # 已在等待队列时仅置顶一条，不重复加歌、计次或删掉其他手动点歌。
        _queue.remove(mid)
    else:
        library.bump_play(mid)
    _queue.insert(0 if first else len(_queue), mid)
    if _now_mid is None:
        _now_mid = _queue.pop(0)
        _player_load(_now_mid)             # load + 应用曲库存的默认调式
    _sync_queue_state()


def _resume_paused(mid, position):
    """仅用于显式的服务重启恢复。复用载歌管道，避免重新点歌或自动开唱。"""
    global _now_mid
    if library.song_meta(mid) is None:
        print(f"[PLAYER] 无法恢复暂停位置，曲库中没有 {mid}")
        return
    _now_mid = mid
    _player_load(mid)
    _player_send(f"seek {max(0, position)}")
    _sync_queue_state()


@_queue_action
def k_remove(idx):
    if 0 <= idx < len(_queue):
        _queue.pop(idx)
    _sync_queue_state()


@_queue_action
def k_clear():
    _queue.clear()
    _sync_queue_state()


@_queue_action
def k_move(frm, to):
    """队列重排:把第 frm 首移到第 to 位(手机长按拖动 / 置顶)。"""
    if 0 <= frm < len(_queue) and 0 <= to < len(_queue) and frm != to:
        _queue.insert(to, _queue.pop(frm))
    _sync_queue_state()


def _lib_delete(mid):
    """曲库管理窗「删除」:先把该 mid 从歌单/队列摘掉,再删库文件+清单+刷新推送。
    正在唱的歌(_now_mid)已把音频载进播放器内存,删文件不影响当前这遍(只是不再在库/队列)。"""
    if mid in STATE.get("setlist", []):
        set_setlist_member(mid, False)          # 出歌单 + 存盘 + 推播放器/手机
    with _queue_lock:
        if mid in _queue:
            _queue[:] = [m for m in _queue if m != mid]
            _sync_queue_state()                     # 推队列(手机点歌抽屉)
    library.delete(mid)                         # 删文件 + 清单 + _on_lib_change(刷托盘 + 推库列表)


def _open_gift_window(selftest=False):
    """礼物目录复用 Treeview 行，搜索只切换可见项。右侧保存文字、排序和缩略图控件。"""

    def _win():
        global _gift_root
        try:
            import tkinter as tk
            from tkinter import messagebox, ttk
            from types import SimpleNamespace
            from PIL import Image, ImageTk
            import desktop_theme as ui

            root = app_icon.create_tk_root() if selftest else tk.Toplevel(_ui_root)
            root.title("礼物菜单配置")
            ui.install(root)
            set_editor_geometry(root, 808, 562, minimum=(700, 384))
            _gift_root = root
            if not selftest:
                def _on_closed():
                    global _gift_root
                    _gift_root = None
                _tk_win_close_guard(root, _on_closed)
            root.attributes("-topmost", True)

            def px(n):
                return ui.px(root, n)

            pad, gap, thumb_size = px(16), px(10), px(36)
            catalog = {}                  # id → 目录项
            sel = []                      # 绿幕显示顺序，暂不改动 STATE
            rows = {}                     # id → 已选行，换序时保留光标和文字
            thumbs = {}
            icon_queue = {}               # 顺序下载，仅取选中的礼物
            jobs = {}
            catalog_job = icon_job = None

            def _refresh_catalog(refresh=True):
                nonlocal catalog_job
                if catalog_job is None:
                    count.configure(text="加载中…")
                    refresh_btn.configure(state="disabled")
                    catalog_job = _window_background(lambda: gifts.fetch_catalog(refresh=refresh))
                    _queue_poll()

            header = ui.header(root, "礼物菜单", "选择礼物，编辑绿幕上的文字和显示顺序", icon="gift")
            header.pack(fill="x")
            refresh_btn = ui.button(header, "刷新目录", _refresh_catalog, icon="refresh")
            refresh_btn.pack(side="right")

            bar = tk.Frame(root)
            bar.pack(side="bottom", fill="x", padx=pad, pady=(gap, px(12)))
            body = tk.Frame(root)
            body.pack(fill="both", expand=True, padx=pad)
            body.grid_columnconfigure(0, weight=44, uniform="columns")
            body.grid_columnconfigure(1, weight=56, uniform="columns")
            body.grid_rowconfigure(0, weight=1)

            def _section(column, title):
                section = tk.Frame(body, bg=ui.CARD)
                section.grid(row=0, column=column, sticky="nsew", padx=(gap if column else 0, 0))
                section.pack_propagate(False)
                head = tk.Frame(section, bg=ui.CARD)
                head.pack(fill="x", padx=gap, pady=(gap, px(8)))
                tk.Label(head, text=title, bg=ui.CARD, fg=ui.TEXT,
                         font=ui.font(root, 14, True)).pack(side="left")
                badge = tk.Label(head, bg=ui.CARD, fg=ui.MUTED, font=ui.font(root, 12))
                badge.pack(side="right")
                return section, badge

            left, count = _section(0, "礼物目录")
            right, selected_count = _section(1, "绿幕顺序")

            # Ctrl+F 搜索，回车添加首项。目录单击「加入」或双击任意列均可添加。
            query = tk.StringVar(master=root)
            field = tk.Frame(left, bg=ui.FIELD, highlightthickness=1, highlightbackground=ui.LINE)
            field.pack(fill="x", padx=gap, pady=(0, px(6)))
            tk.Label(field, image=ui.icon(root, "search"), bg=ui.FIELD).pack(side="left", padx=px(6))
            search = tk.Entry(field, width=1, textvariable=query, bg=ui.FIELD, bd=0,
                              highlightthickness=0, fg=ui.TEXT, insertbackground=ui.ACCENT)
            search.pack(side="left", fill="x", expand=True, pady=px(6))
            search.bind("<FocusIn>", lambda e: field.configure(highlightbackground=ui.ACCENT))
            search.bind("<FocusOut>", lambda e: field.configure(highlightbackground=ui.LINE))
            hint = tk.Label(field, text="搜索礼物名称", bg=ui.FIELD, fg=ui.MUTED, cursor="xterm")
            hint.bind("<Button-1>", lambda e: search.focus_set())
            clear = ui.button(field, "", lambda: query.set(""), icon="close", kind="quiet",
                              width=px(25), height=px(25))

            tree_area = tk.Frame(left, bg=ui.CARD)
            tree_area.pack(fill="both", expand=True, padx=(px(5), 0), pady=(0, px(5)))
            style = ttk.Style(root)
            style.configure("Gift.Treeview", rowheight=px(34), background=ui.CARD,
                            fieldbackground=ui.CARD, foreground=ui.TEXT, borderwidth=0)
            style.map("Gift.Treeview", background=[("selected", ui.ACTIVE)],
                      foreground=[("selected", ui.ACCENT)])
            tree = ttk.Treeview(tree_area, columns=("name", "price", "action"), show="headings",
                                selectmode="browse", style="Gift.Treeview")
            for key, label, width, anchor in (("name", "礼物", 106, "w"), ("price", "抖币", 70, "e"),
                                              ("action", "操作", 68, "center")):
                tree.column(key, width=px(width), minwidth=px(width), stretch=key == "name", anchor=anchor)
                tree.heading(key, text=label, anchor=anchor)
            tree.tag_configure("added", foreground=ui.ACCENT)
            tree.tag_configure("hover", background=ui.BUTTON)
            left_scroll = ttk.Scrollbar(tree_area, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=left_scroll.set)
            left_scroll.pack(side="right", fill="y")
            tree.pack(fill="both", expand=True)
            no_results = tk.Label(tree_area, text="正在读取礼物目录…", fg=ui.MUTED, bg=ui.CARD)
            no_results.place(relx=.5, rely=.5, anchor="center")

            tk.Label(right, text="自上而下显示，可用 Alt + ↑ / ↓ 调整顺序",
                     fg=ui.MUTED, bg=ui.CARD, font=ui.font(root, 12)).pack(anchor="w", padx=gap)
            pane = tk.Frame(right, bg=ui.CARD)
            pane.pack(fill="both", expand=True, pady=(px(6), 0))
            canvas = tk.Canvas(pane, highlightthickness=0, bg=ui.CARD, yscrollincrement=1)
            scroll = ttk.Scrollbar(pane, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            canvas.pack(side="left", expand=True, fill="both")
            inner = tk.Frame(canvas, bg=ui.CARD)
            inner.grid_columnconfigure(0, weight=1)
            inner_id = canvas.create_window(0, 0, window=inner, anchor="nw")
            inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox(inner_id)))
            canvas.bind("<Configure>", lambda e: canvas.itemconfigure(inner_id, width=e.width))
            empty = tk.Label(canvas, text="从左侧加入礼物\n在这里填写点歌、插队等说明", justify="center",
                             image=ui.icon(root, "gift", 34, ui.MUTED), compound="top",
                             bg=ui.CARD, fg=ui.MUTED, font=ui.font(root, 13))

            def _wheel(event):
                # 只接收本窗已选区的滚轮。不要覆盖其他工具窗的绑定。
                if str(event.widget).startswith(str(canvas)):
                    canvas.yview_scroll(round(-event.delta * px(54) / 120), "units")
                    return "break"

            root.bind("<MouseWheel>", _wheel, add="+")

            def _load_thumb(gid, url):
                p = gifts.icon_path(gid, url)
                if p:
                    with Image.open(p) as source:
                        image = source.convert("RGBA")
                    image.thumbnail((thumb_size, thumb_size), Image.Resampling.LANCZOS)
                    return image

            def _queue_thumb(gid):
                if catalog_job is None and gid not in thumbs and (not icon_job or icon_job[0] != gid):
                    icon_queue[gid] = catalog.get(gid, {}).get("icon_url", "")
                    _queue_poll()

            def _reveal(gid):
                jobs.pop("reveal", None)
                if gid not in rows:
                    return
                row = rows[gid].frame
                top = canvas.canvasy(0)
                first = row.winfo_y() - px(3)
                last = first + row.winfo_height() + px(6)
                if first < top or last > top + canvas.winfo_height():
                    target = first if first < top else last - canvas.winfo_height()
                    canvas.yview_moveto(target / max(1, inner.winfo_height()))

            def _reveal_soon(gid):
                if "reveal" in jobs:
                    root.after_cancel(jobs["reveal"])
                jobs["reveal"] = root.after_idle(_reveal, gid)

            def _arrange():
                selected_count.configure(text=f"已选 {len(sel)} 项", fg=ui.ACCENT if sel else ui.MUTED)
                if sel:
                    empty.place_forget()
                else:
                    canvas.yview_moveto(0)
                    canvas.configure(scrollregion=(0, 0, 1, 1))
                    empty.place(relx=.5, rely=.46, anchor="center")
                for i, gid in enumerate(sel):
                    row = rows[gid]
                    row.frame.grid(row=i, column=0, sticky="ew", padx=(gap, px(4)), pady=px(3))
                    row.up.configure(state="normal" if i else "disabled")
                    row.down.configure(state="normal" if i < len(sel) - 1 else "disabled")

            def _move(gid, step):
                i = sel.index(gid)
                j = i + step
                if 0 <= j < len(sel):
                    sel[i], sel[j] = sel[j], sel[i]
                    _arrange()
                    _reveal_soon(gid)
                return "break"

            def _mark(gid):
                if gid in catalog:
                    tree.set(gid, "action", "已加入" if gid in rows else "＋ 加入")
                    tree.item(gid, tags=("added",) if gid in rows else ())

            def _remove(gid):
                sel.remove(gid)
                rows.pop(gid).frame.destroy()
                icon_queue.pop(gid, None)
                _mark(gid)
                _arrange()

            def _name(gid):
                return catalog.get(gid, {}).get("name") or f"礼物 {gid}"

            def _add(gid, text="", *, initial=False):
                if gid not in rows:
                    sel.append(gid)
                    frame = tk.Frame(inner, bg=ui.BG)
                    frame.grid_columnconfigure(1, weight=1)
                    thumb = tk.Label(frame, bg=ui.BG, width=thumb_size, height=thumb_size,
                                     image=thumbs.get(gid) or ui.icon(root, "gift", 24))
                    thumb.grid(row=0, column=0, rowspan=2, padx=px(8))
                    name = tk.Label(frame, text=_name(gid), width=1, anchor="w",
                                    font=ui.font(root, 13, True), fg=ui.TEXT, bg=ui.BG)
                    name.grid(row=0, column=1, sticky="ew", pady=(px(5), px(3)))
                    entry = tk.Entry(frame, width=1)
                    entry.insert(0, text)
                    entry.grid(row=1, column=1, sticky="ew", ipady=px(3), pady=(0, px(8)))
                    entry.bind("<Alt-Up>", lambda e: _move(gid, -1))
                    entry.bind("<Alt-Down>", lambda e: _move(gid, 1))
                    entry.bind("<FocusIn>", lambda e: _reveal_soon(gid))
                    controls = tk.Frame(frame, bg=ui.BG)
                    controls.grid(row=0, column=2, rowspan=2, padx=px(8))

                    def _button(icon, action, kind="normal"):
                        button = ui.button(controls, "", action, icon=icon, kind=kind,
                                           width=px(27), height=px(27))
                        button.pack(side="left", padx=px(2))
                        return button

                    rows[gid] = SimpleNamespace(frame=frame, thumb=thumb, name=name, entry=entry,
                                                up=_button("up", lambda: _move(gid, -1)),
                                                down=_button("down", lambda: _move(gid, 1)))
                    _button("trash", lambda: _remove(gid), "danger")
                    _mark(gid)
                    _queue_thumb(gid)
                if not initial:
                    _arrange()
                    rows[gid].entry.focus_set()
                    _reveal_soon(gid)
                return "break"

            hovered = None

            def _hover(event=None):
                nonlocal hovered
                iid = tree.identify_row(event.y) if event else ""
                if hovered != iid:
                    if hovered:
                        _mark(int(hovered))
                    hovered = iid
                    if iid:
                        tree.item(iid, tags=("added", "hover") if int(iid) in rows else ("hover",))
                cursor = "hand2" if iid and tree.identify_column(event.x) == "#3" else "arrow"
                if str(tree.cget("cursor")) != cursor:
                    tree.configure(cursor=cursor)

            def _activate(event):
                if event.keysym == "Return" or event.keysym == "space":
                    iid = tree.focus()
                else:
                    iid = tree.identify_row(event.y)
                    if tree.identify_region(event.x, event.y) != "cell":
                        return
                    if tree.identify_column(event.x) != "#3" and event.type == tk.EventType.ButtonRelease:
                        return
                if iid:
                    return _add(int(iid))

            tree.bind("<Motion>", _hover)
            tree.bind("<Leave>", lambda e: _hover())
            for binding in ("<ButtonRelease-1>", "<Double-Button-1>", "<Return>", "<space>"):
                tree.bind(binding, _activate)

            def _filter():
                if "search" in jobs:
                    root.after_cancel(jobs.pop("search"))
                kw = query.get().strip().casefold()
                visible = [str(gid) for gid, it in catalog.items() if not kw or kw in it["search"]]
                # Treeview 只绘制视口。隐藏行保持原有对象，不销毁/重建按钮和输入框。
                tree.set_children("", *visible)
                tree.yview_moveto(0)
                tree.focus(visible[0] if visible else "")
                tree.selection_set(visible[:1])
                if catalog_job is None:
                    count.configure(text=f"{len(visible):,} 项")
                if visible:
                    no_results.place_forget()
                else:
                    info = "正在读取礼物目录…" if catalog_job else "暂无礼物，请刷新目录"
                    no_results.configure(text="没有匹配的礼物" if catalog else info)
                    no_results.place(relx=.5, rely=.5, anchor="center")

            def _reload_cat(items):
                nonlocal hovered
                hovered = None
                if catalog:
                    tree.delete(*catalog)
                catalog.clear()
                for item in items:
                    try:
                        gid = int(item["id"])
                        name = str(item.get("name") or f"礼物 {gid}")
                        price = int(item.get("diamond") or 0)
                    except (ValueError, TypeError, KeyError, OverflowError):
                        continue
                    if gid in catalog:
                        continue
                    catalog[gid] = dict(item, search=name.casefold())
                    tree.insert("", "end", iid=str(gid), values=(name, f"{price:,}", "＋ 加入"))
                for gid, row in rows.items():
                    row.name.configure(text=_name(gid))
                    _mark(gid)
                    if thumbs.get(gid) is None:
                        thumbs.pop(gid, None)
                        _queue_thumb(gid)
                _filter()

            def _poll_loads():
                nonlocal catalog_job, icon_job
                jobs.pop("poll", None)
                if catalog_job is not None and catalog_job.done():
                    pending, catalog_job = catalog_job, None
                    refresh_btn.configure(state="normal")
                    try:
                        _reload_cat(pending.result())
                    except Exception:
                        _filter()
                        count.configure(text="未能载入目录")
                        LOG.exception("[GIFT] 载入目录失败")
                if icon_job is not None and icon_job[1].done():
                    gid, pending = icon_job
                    icon_job = None
                    try:
                        image = pending.result()
                        photo = ImageTk.PhotoImage(image, master=root) if image is not None else None
                    except Exception:
                        photo = None
                    thumbs[gid] = photo
                    if photo is not None and gid in rows:
                        rows[gid].thumb.configure(image=photo)
                if icon_job is None and icon_queue:
                    gid = next(iter(icon_queue))
                    url = icon_queue.pop(gid)
                    if gid in rows and gid not in thumbs:
                        icon_job = (gid, _window_background(lambda: _load_thumb(gid, url)))
                if catalog_job or icon_job or icon_queue:
                    _queue_poll()

            def _queue_poll():
                if "poll" not in jobs:
                    jobs["poll"] = root.after(36, _poll_loads)

            def _query_changed(*_):
                if query.get():
                    hint.place_forget()
                    clear.pack(side="right")
                else:
                    clear.pack_forget()
                    hint.place(in_=search, relx=0, rely=.5, anchor="w")
                if "search" in jobs:
                    root.after_cancel(jobs["search"])
                jobs["search"] = root.after(70, _filter)

            def _first(event):
                _filter()
                if tree.focus():
                    return _add(int(tree.focus()))

            def _find(event):
                search.focus_set()
                search.select_range(0, "end")
                return "break"

            filter_trace = query.trace_add("write", _query_changed)
            search.bind("<Return>", _first)
            root.bind("<Control-f>", _find)
            hint.place(in_=search, relx=0, rely=.5, anchor="w")

            def _values():
                return [{"id": gid, "text": rows[gid].entry.get()} for gid in sel]

            def _save(event=None):
                set_gift_config(_values())
                if not selftest:
                    root.destroy()
                return "break"

            def _close(event=None):
                if event is not None and query.get() and root.focus_get() == search:
                    query.set("")
                    return "break"
                if _values() != original:
                    save = messagebox.askyesnocancel("礼物菜单", "要保存对礼物菜单的修改吗？",
                                                      parent=root, default=messagebox.CANCEL)
                    if save is None:
                        return "break"
                    if save:
                        return _save()
                root.destroy()
                return "break"

            tk.Label(bar, text="保存后同步到绿幕    Ctrl + S", fg=ui.MUTED,
                     font=ui.font(root, 12)).pack(side="left")
            ui.button(bar, "保存", _save, icon="check", kind="primary").pack(side="right")
            ui.button(bar, "关闭", _close).pack(side="right", padx=gap)
            root.bind("<Control-s>", _save)
            root.bind("<Escape>", _close)
            root.protocol("WM_DELETE_WINDOW", _close)
            _refresh_catalog(refresh=False)
            for gift in STATE.get("gifts", ()):
                _add(int(gift["id"]), str(gift.get("text", "")), initial=True)
            original = _values()
            _arrange()
            _schedule_dialog_focus(root, search)

            def _cancel_jobs(event):
                if event.widget is root:
                    query.trace_remove("write", filter_trace)
                    for job in jobs.values():
                        root.after_cancel(job)

            root.bind("<Destroy>", _cancel_jobs, add="+")
            if selftest:
                def _auto():
                    print("[GIFTWIN-TEST] catalog=%d sel=%d" % (len(catalog), len(sel)), flush=True)
                    if catalog:
                        _add(next(iter(catalog)))
                        print("[GIFTWIN-TEST] after add sel=%d" % len(sel), flush=True)
                    root.after(300, root.destroy)
                root.after(600, _auto)
                root.mainloop()
        except Exception:
            LOG.exception("[GIFT] 礼物配置窗失败")
            if not selftest:
                try:
                    root.destroy()
                except Exception:
                    _gift_root = None

    if selftest:
        threading.Thread(target=_tk_window_thread(_win), daemon=True).start()
    else:
        _ui_post(_win)


def _open_style_window(selftest=False):
    """分页面编辑绿幕样式。滑杆合并预览，只在提交时向观众展示新标题。"""

    def _win():
        global _style_root
        try:
            import tkinter as tk
            from tkinter import colorchooser, messagebox, ttk
            import desktop_theme as ui
            from desktop_slider import Slider

            root = app_icon.create_tk_root() if selftest else tk.Toplevel(_ui_root)
            root.title("绿幕样式控制")
            ui.install(root)
            set_editor_geometry(root, 552, 452, minimum=(506, 430))
            _style_root = root
            if not selftest:
                def _on_closed():
                    global _style_root
                    _style_root = None
                _tk_win_close_guard(root, _on_closed)
            root.attributes("-topmost", True)

            def px(n):
                return ui.px(root, n)

            root.grid_columnconfigure(0, weight=1)
            header = ui.header(root, "绿幕样式", "拖动实时预览，文字按回车或移开焦点保存", icon="style")
            header.grid(row=0, column=0, sticky="ew")
            status = tk.Label(header, text="自动保存", fg=ui.MUTED, font=ui.font(root, 12))
            status.pack(side="right")
            sync_controls = {}
            previews = {}
            pending_values = {}
            root.grid_rowconfigure(2, weight=1)
            tabs = tk.Frame(root)
            tabs.grid(row=1, column=0, sticky="ew", padx=px(16), pady=(0, px(8)))
            style = ttk.Style(root)
            style.layout("Green.TNotebook.Tab", [])
            style.layout("Green.TNotebook", [("Notebook.padding", {"sticky": "nswe"})])
            pages = ttk.Notebook(root, style="Green.TNotebook", takefocus=False)
            pages.grid(row=2, column=0, sticky="nsew", padx=px(16))
            tab_buttons = []

            def _commit(key, value):
                if key in previews:
                    root.after_cancel(previews.pop(key))
                pending_values.pop(key, None)
                set_style(key, value)
                status.configure(text="已保存", fg=ui.OK)

            def slider_row(parent, row, label, key, step, percent=False):
                _, lo, hi = _GP_RANGE[key]
                factor = 100 if percent else 1
                var = tk.DoubleVar(master=root)
                caption = tk.Label(parent, text=label, anchor="w", bg=ui.CARD, fg=ui.MUTED)
                caption.grid(row=row, column=0, sticky="w")
                readout = tk.Label(parent, width=5, anchor="e", bg=ui.CARD, fg=ui.ACCENT,
                                   font=ui.font(root, 13, True))
                readout.grid(row=row, column=2, sticky="e")

                def _label(v):
                    return f"{v:.0f}%" if percent else (f"{v:.1f}" if step < 1 else f"{v:.0f}")

                def _sync(value):
                    var.set(value * factor)
                    readout.configure(text=_label(var.get()))

                def _preview():
                    previews.pop(key, None)
                    set_style(key, pending_values[key], save=False)

                def _change(v):
                    pending_values[key] = v / factor
                    readout.configure(text=_label(v))
                    if key not in previews:
                        status.configure(text="预览中", fg=ui.ACCENT)
                        previews[key] = root.after(24, _preview)

                sync_controls[key] = _sync
                _sync(STATE[key])
                slider = Slider(parent, from_=lo * factor, to=hi * factor, resolution=step,
                                variable=var, command=_change, on_commit=lambda v: _commit(key, v / factor))
                slider.grid(row=row, column=1, sticky="ew", padx=px(8))
                parent.grid_rowconfigure(row, weight=1)

            def _select(index):
                # Tk 隐藏页面后仍可能把按键交给原来的输入框。
                tab_buttons[index][0].focus_set()
                pages.select(index)

            def section(title, hint, icon, key=None):
                index = len(tab_buttons)
                tabs.grid_columnconfigure(index, weight=1, uniform="tabs")
                tab = ui.button(tabs, title, lambda: _select(index), icon=icon,
                                font=ui.font(root, 13, True), padx=px(4))
                tab.grid(row=0, column=index, sticky="ew", padx=(px(4) if index else 0, 0))
                tab_buttons.append((tab, icon))
                card = tk.Frame(pages, bg=ui.CARD, padx=px(14), pady=px(12))
                pages.add(card, text=title)
                card.grid_columnconfigure(1, weight=1)
                head = tk.Frame(card, bg=ui.CARD)
                head.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, px(8)))
                tk.Label(head, text=hint, fg=ui.TEXT, bg=ui.CARD,
                         font=ui.font(root, 13, True)).pack(side="left")
                if key is None:
                    return card

                color_button(head, key, "描边色", title + "描边颜色")
                return card

            def color_button(head, key, label, title):
                swatch = tk.PhotoImage(master=root, width=px(14), height=px(14))

                def _sync(value):
                    swatch.put(value, to=(0, 0, swatch.width(), swatch.height()))
                    button.configure(text=f"  {value.upper()}")

                def _pick():
                    result = colorchooser.askcolor(color=STATE[key], parent=root, title=title)
                    if result and result[1] and root.winfo_exists():
                        _sync(result[1])
                        _commit(key, result[1])

                button = ui.button(head, "", _pick, image=swatch, compound="left", padx=px(8), pady=px(3),
                                   font=ui.font(root, 12))
                button.pack(side="right")
                tk.Label(head, text=label, fg=ui.MUTED, bg=ui.CARD,
                         font=ui.font(root, 12)).pack(side="right", padx=px(6))
                sync_controls[key] = _sync
                _sync(STATE[key])

            def text_row(parent, row, label, key):
                limit = VOTE_TEXT_LIMITS[key]
                var = tk.StringVar(root, value=STATE[key])
                tk.Label(parent, text=label, bg=ui.CARD, fg=ui.MUTED).grid(row=row, column=0, sticky="w")
                entry = tk.Entry(parent, textvariable=var, width=1)
                entry.grid(row=row, column=1, sticky="ew", padx=px(8))
                counter = tk.Label(parent, bg=ui.CARD, fg=ui.MUTED, font=ui.font(root, 11))
                counter.grid(row=row, column=2, sticky="e")
                parent.grid_rowconfigure(row, weight=1)

                def _edit(*_):
                    value = var.get()
                    single_line = value.replace("\r", "").replace("\n", "")[:limit]
                    if value != single_line:
                        var.set(single_line)
                    counter.configure(text=f"{len(single_line)}/{limit}")
                    if single_line != STATE[key]:
                        pending_values[key] = single_line
                        status.configure(text="编辑中", fg=ui.ACCENT)
                    else:
                        pending_values.pop(key, None)
                        if not pending_values:
                            status.configure(text="已保存", fg=ui.OK)

                trace = var.trace_add("write", _edit)
                entry.bind("<Destroy>", lambda _: var.trace_remove("write", trace))
                sync_controls[key] = var.set
                counter.configure(text=f"{len(var.get())}/{limit}")
                entry.bind("<Return>", lambda _: _commit_text(key))
                entry.bind("<FocusOut>", lambda _: _commit_text(key))

            def _commit_text(key):
                if key in pending_values:
                    value = clean_vote_text(key, pending_values[key])
                    _commit(key, value)
                    sync_controls[key](value)

            gift = section("礼物菜单", "在绿幕上拖动定位", "gift", "gift_color")
            slider_row(gift, 1, "整体尺寸", "gift_scale", 5, percent=True)
            slider_row(gift, 2, "描边粗细", "gift_outline", .1)
            slider_row(gift, 3, "卡片间距", "gift_gap", 1)
            playlist = section("滚动歌单", "在绿幕上竖直拖动", "list", "setlist_color")
            slider_row(playlist, 1, "字体大小", "setlist_pt", 1)
            slider_row(playlist, 2, "描边粗细", "setlist_outline", .5)
            slider_row(playlist, 3, "左右边距", "setlist_margin", 4)
            lyrics = section("歌词", "固定在绿幕底部", "lyrics", "lyric_color")
            slider_row(lyrics, 1, "字体大小", "lyric_pt", 1)
            slider_row(lyrics, 2, "描边粗细", "lyric_outline", .5)
            slider_row(lyrics, 3, "左右边距", "lyric_margin", 4)
            vote = section("点歌榜", "绿幕显示前三名，歌名最多显示 5 个字", "wave")
            slider_row(vote, 1, "整体大小", "vote_scale", 1, percent=True)
            text_row(vote, 2, "主标题", "vote_title")
            text_row(vote, 3, "副标题", "vote_subtitle")
            tk.Label(vote, text="留空恢复该行默认文字。投票暂停或截止时，副标题显示投票状态。",
                     font=ui.font(root, 11), bg=ui.CARD, fg=ui.MUTED).grid(
                         row=4, column=0, columnspan=3, sticky="w", pady=(px(6), 0))

            fly = section("送礼飘屏", "在绿幕上拖动飘屏定位", "music", "fly_color")
            slider_row(fly, 1, "整体大小", "fly_scale", 1, percent=True)
            slider_row(fly, 2, "时长（秒）", "fly_duration", .1)
            slider_row(fly, 3, "动画强度", "fly_intensity", 5, percent=True)
            slider_row(fly, 4, "描边粗细", "fly_outline", .1)
            colors = tk.Frame(fly, bg=ui.CARD)
            colors.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(px(4), px(9)))
            color_button(colors, "fly_gift_color", "礼物", "飘屏礼物与数量颜色")
            color_button(colors, "fly_name_color", "昵称", "飘屏昵称颜色")
            tk.Label(colors, text="文字颜色", bg=ui.CARD, fg=ui.MUTED).pack(side="left")

            def _demo(mode):
                if mode != "stop":
                    # 预览独立于网页与收礼开关，主动打开绿幕，不改变伴奏或开关状态。
                    if not STATE.get("player_visible"):
                        _player_send("show")
                _player_send("gift_fly demo " + mode)

            tk.Frame(fly, height=1, bg=ui.LINE).grid(row=6, column=0, columnspan=3, sticky="ew")
            demos = tk.Frame(fly, bg=ui.CARD)
            demos.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(px(9), px(4)))
            tk.Label(demos, text="模拟送礼", font=ui.font(root, 13, True),
                     fg=ui.TEXT, bg=ui.CARD).pack(side="left", padx=(0, px(8)))
            for label, mode in (("普通", "normal"), ("连击", "combo"), ("百币", "shine"),
                                ("千币", "grand"), ("双条", "pair"), ("停止预览", "stop")):
                ui.button(demos, label, lambda m=mode: _demo(m), kind="quiet" if mode == "stop" else "normal",
                          padx=px(6), pady=px(4), font=ui.font(root, 12)).pack(
                              side="left", fill="x", expand=True, padx=(px(5), 0))
            tk.Label(fly, text="无需开播，不计入收礼。预览会显示在绿幕上，推流时观众也能看到。",
                     font=ui.font(root, 11), bg=ui.CARD, fg=ui.WARN).grid(
                         row=8, column=0, columnspan=3, sticky="w", pady=(px(3), 0))

            def _switched(_):
                selected = pages.index("current")
                if selected != pages.index(vote):
                    for key in VOTE_TEXT_LIMITS:
                        _commit_text(key)
                for i, (tab, icon) in enumerate(tab_buttons):
                    bg, fg = (ui.ACTIVE, ui.ACCENT) if i == selected else (ui.CARD, ui.MUTED)
                    tab.configure(bg=bg, fg=fg, highlightbackground=bg, activeforeground=fg,
                                  image=ui.icon(root, icon, 15, fg))

            pages.bind("<<NotebookTabChanged>>", _switched)
            if STATE["song_vote"]["visible"]:
                pages.select(vote)

            def _next_page(_):
                _select((pages.index("current") + 1) % len(tab_buttons))
                return "break"

            root.bind("<Control-Tab>", _next_page)

            def _cancel_previews():
                for job in previews.values():
                    root.after_cancel(job)
                previews.clear()

            def _finish_edits(event):
                if event.widget is root:
                    # 拖动过程中按 Esc 或关闭窗口，滑杆可能收不到 Release 和 FocusOut。
                    _cancel_previews()
                    for key, value in pending_values.items():
                        set_style(key, value)

            def _confirm_reset():
                confirmed = messagebox.askyesno(
                    "恢复默认样式",
                    "将五页样式、榜单两行标题和绿幕内的拖动位置全部恢复默认吗？\n"
                    "礼物内容、显示开关、窗口位置和当前投票保持不变。",
                    parent=root, icon=messagebox.WARNING, default=messagebox.NO,
                )
                if confirmed and root.winfo_exists():
                    _cancel_previews()
                    pending_values.clear()
                    restore_default_style()
                    for key, value in DEFAULT_GREEN_SCREEN_STYLE.items():
                        sync_controls[key](value)
                    status.configure(text="已恢复默认", fg=ui.OK)

            actions = tk.Frame(root)
            actions.grid(row=3, column=0, sticky="ew", padx=px(16), pady=px(10))
            ui.button(actions, "恢复全部默认", _confirm_reset, icon="reset").pack(side="left")
            ui.button(actions, "完成", root.destroy, kind="primary", icon="check").pack(side="right")
            root.bind("<Escape>", lambda e: root.destroy())
            root.bind("<Destroy>", _finish_edits, add="+")
            _schedule_dialog_focus(root)
            if selftest:
                def _auto():
                    set_style("lyric_pt", 40); set_style("setlist_margin", 100)
                    print("[STYLEWIN-TEST] lyric_pt=%s setlist_margin=%s" %
                          (STATE.get("lyric_pt"), STATE.get("setlist_margin")), flush=True)
                    root.after(300, root.destroy)
                root.after(600, _auto); root.mainloop()
        except Exception:
            LOG.exception("[STYLE] 样式窗失败")
            if not selftest:
                try:
                    root.destroy()
                except Exception:
                    _style_root = None

    if selftest:
        threading.Thread(target=_tk_window_thread(_win), daemon=True).start()
    else:
        _ui_post(_win)


_settings_window = None


def _apply_settings(settings):
    """写盘、驱动重连均在后台进行。曲库和导入工具在下次启动时一起切换。"""
    previous = current_settings()
    audio_settings.save_settings(settings)
    messages = []
    if settings.paths != config.STARTUP_PATHS:
        messages.append("路径修改将在重启服务后生效。")
    if settings.player != previous.player:
        messages.append("下次载歌使用新输出。")
    if settings.qq != previous.qq or settings == previous:
        _pycaw_exec.submit(_apply_qq_route)
    switched = settings.studio_mode != previous.studio_mode
    if switched:
        _switch_bridge_mode(settings)
    if settings.studio_mode == "midi" and (
            switched or not STATE["studio_connected"] or settings == previous or
            (settings.midi_in and not _midi.feedback_connected) or
            any(getattr(settings, k) != getattr(previous, k)
                for k in ("midi_out", "midi_in", "midi_channel", "tracks"))):
        if switched:
            # VST3 角色与 Mackie 轨道不一定相同，不能把插件状态套用到 MIDI。
            _midi.reset(require_confirmation=True)
            if settings.midi_out:
                messages.append("已切回 MIDI。请在非直播状态下解除四条人声轨静音，再点「静音记录归位」。")
        messages.extend(reconnect_midi())
    return messages


def _open_settings(tab=None):
    global _settings_window
    if _settings_window is not None:
        if tab is not None:
            _settings_window.select_tab(tab)
        _settings_window.deiconify()
        _settings_window.lift()
        _settings_window.focus_force()
        return
    from settings_window import SettingsWindow

    def closed():
        global _settings_window
        _settings_window = None

    _settings_window = SettingsWindow(
        _ui_root, background=_window_background, apply=_apply_settings,
        reset_midi=reset_mute_state, connected=lambda: STATE["studio_connected"],
        feedback_connected=lambda: _midi.feedback_connected,
        midi_needs_reset=lambda: _midi.needs_reset,
        bridge_status=lambda: _bridge_snapshot)
    if tab is not None:
        _settings_window.select_tab(tab)
    _tk_win_close_guard(_settings_window, closed)
    _schedule_dialog_focus(_settings_window)


def _finish_audio_before_exit():
    """让正在切歌或恢复播放的工作线程完成 finally，避免退出后 QQ 会话仍被静音。"""
    _quitting.set()
    with _bridge_send_lock:
        _bridge.close()
    if _fading:
        try:
            _pycaw_exec.submit(lambda: None).result(timeout=config.FADE_SECONDS + 5)
        except (TimeoutError, RuntimeError):
            LOG.exception("[VOL] 等待渐变结束失败")


def _windows_close_request(wparam, flags):
    LOG.info("[系统] Windows 请求结束会话 WM_QUERYENDSESSION flags=0x%08X", flags & 0xffffffff)
    return 1  # 与 Windows 默认窗口过程一致。收到请求不代表最终会退出。


def _windows_close_result(confirmed, flags):
    if not confirmed:
        LOG.info("[系统] Windows 已取消结束会话")
    elif _session:
        reason = "注销" if flags & 0x80000000 else "关闭应用" if flags & 1 else "结束会话"
        _session.finish(f"Windows 确认{reason} WM_ENDSESSION flags=0x{flags & 0xffffffff:08X}")
    return 0


def _finish_stage_before_exit():
    """先在 Tk 线程停止接收、处理已经排队的互动，再等待复盘写入。"""
    from mate_review import close_review_logs

    if _desktop_panel is not None and _ui_thread and _ui_thread.is_alive():
        done = threading.Event()

        def finish():
            try:
                _desktop_panel.close_stage()
            finally:
                done.set()

        _ui_post(finish)
        if not done.wait(5):
            LOG.warning("[TRAY] 场控收尾超时，末尾互动可能未记录")
    close_review_logs()


def run_tray(url, *, open_stage=False, open_panel=False):
    global _tray_icon
    _desktop_remote["remote_url"] = url
    import pystray
    image = app_icon.tray_image()

    def _really_quit(icon):
        LOG.info("[TRAY] 用户确认退出，正在收尾")
        _finish_audio_before_exit()
        _finish_stage_before_exit()
        # icon.stop() 可让主线程先于此处返回，先完成子进程清理并记下退出原因。
        for p in (_smtc_proc, _player_proc, _preview_proc):
            try:
                if p is not None:
                    p.terminate()
            except Exception:
                LOG.exception("[TRAY] 结束子进程失败")
        if _session:
            _session.finish("用户确认托盘退出")
        icon.stop()
        os._exit(0)

    quit_confirm_lock = threading.Lock()

    def do_quit(icon, item):
        # 退出前弹窗确认,防误点(托盘一停,服务、子进程全收尾,不可逆)。
        # 关键:弹窗必须在独立线程弹——直接在托盘菜单回调里 MessageBox 会占住
        # pystray 的 Win32 消息泵,导致弹窗按钮点了没反应、整个托盘卡死。
        if not quit_confirm_lock.acquire(blocking=False):
            return

        def _confirm():
            try:
                answer = ctypes.windll.user32.MessageBoxW(
                    0,
                    "确定退出直播遥控吗？\n退出后将断开遥控连接，并停止 K 歌播放器和试听。",
                    "直播遥控 · 退出确认",
                    win32con.MB_YESNO | win32con.MB_ICONQUESTION |
                    win32con.MB_DEFBUTTON2 | win32con.MB_TOPMOST,
                )
                if answer == win32con.IDYES:
                    # 确认期间可能又开始入库，退出前须与文件写入互斥。
                    if not _import_io_lock.acquire(blocking=False):
                        ctypes.windll.user32.MessageBoxW(
                            0, "正在准备试听或写入曲库。请等任务完成后再退出。",
                            "直播遥控", win32con.MB_OK | win32con.MB_ICONINFORMATION | win32con.MB_TOPMOST)
                        return
                    try:
                        _really_quit(icon)
                    finally:
                        _import_io_lock.release()
            except Exception:
                LOG.exception("[TRAY] 退出确认失败")
            finally:
                quit_confirm_lock.release()

        threading.Thread(target=_confirm, daemon=True).start()

    def on_toggle_panel(icon, item):
        _request_desktop_panel(toggle=True)

    def on_settings(icon, item):
        _ui_post(_open_settings)

    def show_tray_menu():
        from desktop_window import show_menu
        items = (
            ("隐藏控制台" if _desktop_panel_visible else "显示控制台", "window",
             lambda: _request_desktop_panel(toggle=True)),
            ("设置", "settings", _open_settings),
            ("退出", "exit", lambda: do_quit(_tray_icon, None)),
        )
        show_menu(_ui_root, items)

    menu = pystray.Menu(
        pystray.MenuItem(
            lambda _item: "隐藏控制台" if _desktop_panel_visible else "显示控制台",
            on_toggle_panel, default=True,
        ),
        pystray.MenuItem("设置", on_settings),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出", do_quit),
    )
    _tray_icon = pystray.Icon("live_remote", image, "直播遥控 · 后台服务", menu)

    # 注册自定义窗口消息处理(经 _dispatcher 在托盘线程分发,update_menu 在此线程调安全):
    # ① WM_TRAY_REFRESH:主窗口显隐变化后由托盘线程更新菜单文案;
    # ② 包裹托盘回调 WM_NOTIFY(=WM_USER+11):点气泡通知(NIN_BALLOONUSERCLICK)→ 弹改名框,
    #    其它 lParam(左键/右键点图标)照旧交回原处理。
    _orig_on_notify = _tray_icon._on_notify
    menu_open = False
    deferred_refresh = False

    def _on_tray_refresh(wparam, lparam):
        global _tray_refresh_pending
        nonlocal deferred_refresh
        if menu_open:
            deferred_refresh = True
            return 0
        with _tray_refresh_lock:
            _tray_refresh_pending = False
        _tray_icon.update_menu()
        return 0

    def _on_tray_notify(wparam, lparam):
        nonlocal menu_open, deferred_refresh
        if lparam == NIN_BALLOONUSERCLICK:
            if _last_import_mid is None:
                _ui_post(_open_settings)
            else:
                _open_rename_dialog(_last_import_mid)
            return 0
        if lparam == win32con.WM_LBUTTONUP:
            _request_desktop_panel()
            return 0
        if lparam == win32con.WM_RBUTTONUP:
            # Tk 菜单复用常驻窗口和图标。GUI 未就绪时仍可用原生菜单退出或打开设置。
            if _ui_root is not None and _ui_thread is not None and _ui_thread.is_alive():
                _ui_post(show_tray_menu)
                return 0
            if menu_open:
                return 0
            menu_open = True
            try:
                return _orig_on_notify(wparam, lparam)
            finally:
                menu_open = False
                if deferred_refresh:
                    deferred_refresh = False
                    _on_tray_refresh(0, 0)
        return _orig_on_notify(wparam, lparam)

    _tray_icon._message_handlers[WM_TRAY_REFRESH] = _on_tray_refresh
    _tray_icon._message_handlers[0x400 + 11] = _on_tray_notify   # WM_NOTIFY(pystray 托盘回调)
    _tray_icon._message_handlers[win32con.WM_QUERYENDSESSION] = _windows_close_request
    _tray_icon._message_handlers[win32con.WM_ENDSESSION] = _windows_close_result

    def _tray_setup(icon):
        global _tray_hwnd
        _tray_hwnd = getattr(icon, "_hwnd", None)  # loop 已起,_hwnd 已建
        _start_ui_thread()                     # 上次隐藏了面板时，也预热托盘的右键菜单
        icon.visible = True                       # 自定义 setup 须自己置可见
        if open_stage:
            _request_desktop_panel(open_stage=True)
        elif open_panel:
            _request_desktop_panel(activate=True)
        elif _desktop_preferences.get("visible", True) is not False:
            _request_desktop_panel(activate=False)

    _tray_icon.run(setup=_tray_setup)


def _port_in_use(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((config.HOST, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


_server_mutex = None


def _reserve_server(port):
    """从设备初始化前到进程退出保持唯一。端口探测结束到 uvicorn 真正监听之间仍有空档。"""
    import win32api
    import win32event
    import winerror

    global _server_mutex
    # 只看同一 Windows 会话中对象是否存在，无需加锁等待。进程退出时系统自动关闭句柄。
    handle = win32event.CreateMutex(None, False, f"Local\\LiveRemote.Server.{port}")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        handle.Close()  # 提示框停留期间不能阻止原服务退出后再次启动。
        return False
    _server_mutex = handle
    return True


def main():
    parser = argparse.ArgumentParser(description="直播遥控电脑服务")
    parser.add_argument("--headless", action="store_true", help="不显示托盘")
    parser.add_argument("--open-panel", action="store_true", help="本次启动直接展开直播遥控主窗口")
    parser.add_argument("--open-stage", action="store_true", help="本次启动展开控制台的场控页")
    parser.add_argument("--resume-paused", nargs=2, metavar=("MID", "MS"),
                        help="恢复指定歌曲及毫秒位置，不自动播放")
    options = parser.parse_args()
    if options.resume_paused:
        try:
            position = int(options.resume_paused[1])
        except ValueError:
            parser.error("暂停位置必须是整数毫秒")
    if not options.headless:
        app_icon.set_taskbar_identity()
    if _port_in_use(config.PORT) or not _reserve_server(config.PORT):
        LOG.warning("服务已启动或无法绑定端口 %d，跳过启动", config.PORT)
        try:
            ctypes.windll.user32.MessageBoxW(
                0,
                f"『直播遥控』正在启动或已运行，也可能是端口 {config.PORT} 被占用。\n\n"
                "单击右下角托盘图标可打开主窗口。如需重启，请先右键托盘图标选择「退出」。",
                "直播遥控", 0x40)
        except Exception:
            LOG.exception("无法显示端口占用提示")
        return f"已有服务或端口 {config.PORT} 不可用"

    if _session:
        _session.track(psutil.Process().create_time())
    LOG.info("运行模式=%s 展开场控=%s 恢复暂停=%s", "无托盘" if options.headless else "托盘",
             options.open_stage, bool(options.resume_paused))

    _restore_persist()   # 先恢复上次的场景/静音记录/演唱音量,再起各子系统
    _start_studio()
    # 注意:不要在主线程调 get_qq_volume()——pycaw 的 COM 会和主线程托盘冲突导致崩溃。
    # bgm_vol 改由 _start_bgm_vol_poller() 后台线程周期回读(走 pycaw 专线程,不碰主线程 COM),
    # 首次连接也会异步读一次(见 ws_endpoint)。

    start_smtc_reader()   # winrt 子进程(歌名/进度 + 有方向传输控制),与主进程 COM 隔离
    library.start(STATE, _on_lib_change, _on_lib_import)  # 曲库监听(WeSing缓存→永久曲库,入库弹通知)
    start_player()        # 拉起 K歌播放器子进程(隐藏+暂停)
    if options.resume_paused:
        _resume_paused(options.resume_paused[0], position)
    _start_bgm_vol_poller()   # 周期回读 QQ音乐 音量 → 反向同步到手机(PC 上手动改音量也能同步)
    try:
        _pycaw_exec.submit(_qq_vols_cached)   # 后台预热会话缓存:让首次播放/暂停渐变不必现场枚举
    except Exception:
        pass

    ip = get_lan_ip() or "127.0.0.1"
    url = f"http://{ip}:{config.PORT}"
    print("=" * 50)
    print("  直播遥控 · 电脑后台服务已启动")
    print(f"  手机 App / 网页填:   {ip}:{config.PORT}")
    print(f"  Studio One {STATE['studio_mode'].upper()}:     "
          f"{'已连接' if STATE['studio_connected'] else '未连接或已禁用，请检查托盘设置'}")
    print("  单击右下角托盘图标打开主窗口，右键可设置音频、显隐控制台或退出。")
    print("=" * 50)

    # --headless:无托盘,uvicorn 跑主线程阻塞。供无界面/自动化测试(pystray 需交互桌面,
    # 分离进程里 icon.run() 会立即返回致主线程结束、服务随之退出;headless 绕开)。
    if options.headless:
        # 服务器仍跑后台线程(与正常路径一致,避免主线程 uvicorn 与 COM/pycaw 冲突段错误),
        # 主线程仅阻塞等待(替代托盘)。供无界面/自动化测试。
        print("[headless] 无托盘模式,服务后台线程运行(Ctrl+C 退出)", flush=True)
        threading.Thread(target=run_server, daemon=True, name="uvicorn").start()
        threading.Event().wait()
        return "无托盘模式结束"

    # 桌面快捷方式用 pythonw 直接写日志。手动从终端运行时，托盘接管前释放控制台。
    try:
        if _session:
            _session.detach_console()
        ctypes.windll.kernel32.FreeConsole()
    except Exception:
        LOG.exception("脱离控制台失败")

    # 服务跑在后台线程,托盘跑主线程。winrt 已移到子进程,pystray+pycaw 同为 STA,安全。
    threading.Thread(target=run_server, daemon=True, name="uvicorn").start()
    run_tray(url, open_stage=options.open_stage, open_panel=options.open_panel)
    return "托盘消息循环意外结束"


if __name__ == "__main__":
    try:
        _session.finish(main())
    except KeyboardInterrupt:
        _session.finish("键盘中断 Ctrl+C")
    except SystemExit as exc:
        _session.finish(f"命令行参数或程序请求退出 SystemExit={exc.code}")
        raise
