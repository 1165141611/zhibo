"""Studio One 混音通道桥接客户端。只打开宿主已创建的会话内对象。"""

import ctypes
import struct
import threading
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from typing import NamedTuple


DEFAULT_NAME = r"Local\LiveRemote.S1Bridge.v1"
_MAGIC = 0x3142524C
_HEADER = struct.Struct("<IIIIQIIIIIIQII")
_NAME_BYTES = 64 * 2  # 每个通道 64 个 WCHAR
_SIZE = _HEADER.size + 4 * _NAME_BYTES
_HEARTBEAT_MS = 1000
_COMMAND_MS = 700
_WRITE_WAIT_MS = 3

_STATUS = {
    1: "请给四个人声通道分别加载桥接插件",
    2: "桥接角色重复，请检查四个人声通道",
    3: "宿主不支持通道静音控制",
    4: "无法识别当前工程或混音通道",
    5: "请只打开一个带桥接插件的工程并切换到该工程",
    6: "同一混音通道使用了多个桥接角色",
    7: "无法读取混音通道的静音状态",
    8: "桥接插件的宿主线程不匹配",
}
_RESULT = {
    1: "场景切换请求已超时，请重试",
    2: "混音通道已变更或尚未就绪",
    3: "宿主未能设置通道静音",
    4: "静音回读与目标场景不一致",
    5: "场景编号无效",
}


@dataclass(frozen=True, slots=True)
class BridgeSnapshot:
    connected: bool = False
    scene: int | None = None
    muted: tuple[bool, ...] = ()
    names: tuple[str, ...] = ()
    error: str = ""
    pending: bool = False


class _Header(NamedTuple):
    magic: int
    pid: int
    epoch: int
    status: int
    tick: int
    present: int
    mute_mask: int
    request_id: int
    scene: int
    request_epoch: int
    ack_id: int
    deadline: int
    result: int
    reserved: int

    def ready(self, now):
        return self.status == 0 and self.present == 15 and 0 <= now - self.tick < _HEARTBEAT_MS

    @property
    def token(self):
        return self.pid, self.request_epoch, self.request_id, self.deadline


def _next_id(current):
    return (current + 1) & 0xFFFFFFFF or 1


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.OpenMutexW.argtypes = _kernel.OpenFileMappingW.argtypes = (
    wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_kernel.OpenMutexW.restype = _kernel.OpenFileMappingW.restype = wintypes.HANDLE
_kernel.MapViewOfFile.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t)
_kernel.MapViewOfFile.restype = ctypes.c_void_p
_kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_kernel.WaitForSingleObject.restype = wintypes.DWORD
_kernel.UnmapViewOfFile.argtypes = (ctypes.c_void_p,)
_kernel.ReleaseMutex.argtypes = _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel.GetTickCount64.argtypes = ()
_kernel.GetTickCount64.restype = ctypes.c_uint64
_ticks = _kernel.GetTickCount64

_SYNCHRONIZE = 0x00100000
_MUTEX_MODIFY_STATE = 1
_MAP_RW = 0x04 | 0x02
_WAIT_TIMEOUT = 258
_WAIT_ABANDONED = 0x80


def _cancel_pending(view, header):
    # 截止时间阻止尚未执行的请求，换编号拦截已静音、正准备开麦的旧请求。
    if header.magic == _MAGIC and header.request_id != header.ack_id:
        struct.pack_into("<Q", view, 48, 0)
        struct.pack_into("<I", view, 32, _next_id(header.request_id))


@contextmanager
def _locked_view(name, wait_ms=0):
    """每次访问后立即释放，避免客户端在宿主卸载后一直保活旧映射。"""
    mutex = _kernel.OpenMutexW(_SYNCHRONIZE | _MUTEX_MODIFY_STATE, False, name + ".Lock")
    if not mutex:
        raise ctypes.WinError(ctypes.get_last_error())
    mapping = view = None
    acquired = False
    try:
        mapping = _kernel.OpenFileMappingW(_MAP_RW, False, name)
        if not mapping:
            raise ctypes.WinError(ctypes.get_last_error())
        view = _kernel.MapViewOfFile(mapping, _MAP_RW, 0, 0, _SIZE)
        if not view:
            raise ctypes.WinError(ctypes.get_last_error())
        result = _kernel.WaitForSingleObject(mutex, wait_ms)
        if result == _WAIT_TIMEOUT:
            raise BlockingIOError
        # WAIT_ABANDONED 也会获得所有权，但不能信任上一个线程未写完的数据。
        acquired = result in (0, _WAIT_ABANDONED)
        if result == _WAIT_ABANDONED:
            # 只有首个接管者能检测到遗弃。释放锁前使半写入的指令失效。
            raw = (ctypes.c_ubyte * _SIZE).from_address(view)
            _cancel_pending(raw, _Header(*_HEADER.unpack_from(raw)))
        if result:
            raise OSError("桥接互斥体异常")
        yield (ctypes.c_ubyte * _SIZE).from_address(view)
    finally:
        if acquired:
            _kernel.ReleaseMutex(mutex)
        if view:
            _kernel.UnmapViewOfFile(view)
        if mapping:
            _kernel.CloseHandle(mapping)
        _kernel.CloseHandle(mutex)


def _snapshot(header, raw, now, own):
    names = tuple(
        raw[i:i + _NAME_BYTES].decode("utf-16-le", errors="replace").split("\0", 1)[0]
        for i in range(_HEADER.size, _SIZE, _NAME_BYTES)
    )
    pending = header.request_id != header.ack_id
    if not header.ready(now):
        error = (_STATUS.get(header.status, "桥接插件尚未就绪")
                 if 0 <= now - header.tick < _HEARTBEAT_MS else "桥接插件心跳超时")
        return BridgeSnapshot(names=names, error=error, pending=pending)

    muted = tuple(bool(header.mute_mask & (1 << i)) for i in range(4))
    # 点击场景只会更新请求字段，界面始终反映宿主实际回读的四条通道。
    scene = {14: 1, 13: 2, 11: 3, 7: 4, 15: 5}.get(header.mute_mask)
    error = ""
    if own == header.token:
        if pending and now >= header.deadline:
            error = _RESULT[1]
        elif not pending and header.result and now < header.deadline + 3000:
            error = _RESULT.get(header.result, "场景切换失败")
    return BridgeSnapshot(True, scene, muted, names, error, pending)


class BridgeClient:
    """poll() 返回实际状态，send() 仅表示投递成功。服务与命令行可以同时使用。"""

    def __init__(self, name=DEFAULT_NAME):
        self._name = name
        self._lock = threading.Lock()
        self._last = BridgeSnapshot()
        self._last_tick = 0
        self._own = None
        self._observed = None

    def close(self):
        with self._lock:
            if self._own is not None:
                try:
                    with _locked_view(self._name, _WRITE_WAIT_MS) as view:
                        h = _Header(*_HEADER.unpack_from(view))
                        if h.token == self._own:
                            _cancel_pending(view, h)
                except OSError:
                    pass  # 宿主已退出或仍占用锁时，原请求仍有 700 ms 有效期。
            self._last = BridgeSnapshot()
            self._last_tick = 0
            self._own = None
            self._observed = None

    def poll(self) -> BridgeSnapshot:
        with self._lock:
            try:
                with _locked_view(self._name) as view:
                    raw = bytes(view)
                    now = _ticks()
            except BlockingIOError:
                # 宿主正在发布快照时沿用上次状态，不能因此延长心跳的有效期。
                if self._last_tick and 0 <= _ticks() - self._last_tick < _HEARTBEAT_MS:
                    return self._last
                return BridgeSnapshot(error="桥接插件正忙")
            except OSError as exc:
                self._last_tick = 0
                self._own = None
                return BridgeSnapshot(error="未检测到桥接插件" if getattr(exc, "winerror", 0) == 2
                                      else "无法访问桥接插件")
            header = _Header(*_HEADER.unpack_from(raw))
            if header.magic != _MAGIC:
                self._last_tick = 0
                self._own = None
                return BridgeSnapshot(error="桥接插件版本不匹配")
            self._last_tick = header.tick
            self._last = _snapshot(header, raw, now, self._own)
            self._observed = (header.pid, header.epoch)
            return self._last

    def send(self, scene_id: int) -> bool:
        if type(scene_id) is not int or not 1 <= scene_id <= 5:
            return False
        with self._lock:
            try:
                with _locked_view(self._name, _WRITE_WAIT_MS) as view:
                    header = _Header(*_HEADER.unpack_from(view))
                    now = _ticks()
                    if header.magic != _MAGIC or not header.ready(now):
                        return False
                    # 从展示到点击之间可能已换乐曲或重新挂载，不能把旧指令套到新通道上。
                    if self._observed is not None and self._observed != (header.pid, header.epoch):
                        return False
                    request_id = _next_id(header.request_id)
                    deadline = now + _COMMAND_MS
                    # 单槽邮箱以最后一次点击为准。仅更新请求字段，ack 和回读归宿主。
                    struct.pack_into("<II", view, 36, scene_id, header.epoch)
                    struct.pack_into("<Q", view, 48, deadline)
                    struct.pack_into("<I", view, 32, request_id)
                    raw = bytes(view)
                self._own = (header.pid, header.epoch, request_id, deadline)
                self._observed = (header.pid, header.epoch)
                self._last_tick = header.tick
                self._last = _snapshot(_Header(*_HEADER.unpack_from(raw)), raw, now, self._own)
                return True
            except OSError:
                return False
