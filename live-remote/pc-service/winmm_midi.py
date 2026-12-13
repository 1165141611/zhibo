# -*- coding: utf-8 -*-
"""
纯 ctypes 的 Windows MIDI 输出(走系统 winmm.dll)
不需要 python-rtmidi / mido,不需要 C++ 编译器。
loopMIDI 创建的虚拟端口会作为一个普通 MIDI 输出设备出现在这里。
"""

import ctypes
from ctypes import wintypes

_winmm = ctypes.WinDLL("winmm")
MAXPNAMELEN = 32


class MIDIOUTCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAXPNAMELEN),
        ("wTechnology", wintypes.WORD),
        ("wVoices", wintypes.WORD),
        ("wNotes", wintypes.WORD),
        ("wChannelMask", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


_winmm.midiOutGetNumDevs.restype = wintypes.UINT
_winmm.midiOutGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(MIDIOUTCAPS), wintypes.UINT]
_winmm.midiOutGetDevCapsW.restype = wintypes.UINT
_winmm.midiOutOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT,
                               ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
_winmm.midiOutOpen.restype = wintypes.UINT
_winmm.midiOutShortMsg.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_winmm.midiOutShortMsg.restype = wintypes.UINT
_winmm.midiOutClose.argtypes = [wintypes.HANDLE]
_winmm.midiOutClose.restype = wintypes.UINT


def _device_name(device, get_caps, caps_type):
    # WinMM 允许用设备编号或已打开的句柄查询，后者可检查枚举后发生的热插拔。
    caps = caps_type()
    if get_caps(device, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
        return caps.szPname
    return None


def _devices(count, get_caps, caps_type):
    """保留原始编号，跳过枚举失败的设备时不能让后面的端口错位。"""
    for i in range(count):
        name = _device_name(i, get_caps, caps_type)
        if name:
            yield i, name


def _unique_device(devices, name):
    # WinMM 只给 31 个字符，长设备名称截断后可能重名，不能随便挑第一个。
    matches = [(i, label) for i, label in devices if name and label.casefold() == name.casefold()]
    return matches[0] if len(matches) == 1 else (None, None)


def _outputs():
    return _devices(_winmm.midiOutGetNumDevs(), _winmm.midiOutGetDevCapsW, MIDIOUTCAPS)


def list_output_names():
    return [name for _, name in _outputs()]


class MidiOut:
    """打开一个 MIDI 输出端口并发送短消息。"""

    def __init__(self):
        self.handle = wintypes.HANDLE()
        self.device_id = None

    def open_by_name(self, name):
        """只连接完整名称一致且唯一的端口，不区分大小写。"""
        i, label = _unique_device(_outputs(), name)
        if i is not None and _winmm.midiOutOpen(ctypes.byref(self.handle), i, 0, 0, 0) == 0:
            if _device_name(self.handle.value, _winmm.midiOutGetDevCapsW, MIDIOUTCAPS) == label:
                self.device_id = i
                return label
            self.close()
        return None

    def _short(self, status, data1, data2):
        if not self.handle:
            return False
        msg = (status & 0xFF) | ((data1 & 0xFF) << 8) | ((data2 & 0xFF) << 16)
        return _winmm.midiOutShortMsg(self.handle, msg) == 0

    def note_on(self, note, velocity=100, channel=0):
        return self._short(0x90 | (channel & 0x0F), note, velocity)

    def note_off(self, note, channel=0):
        return self._short(0x80 | (channel & 0x0F), note, 0)

    def cc(self, controller, value, channel=0):
        """控制变更(Control Change)。value 0-127 绝对值。"""
        return self._short(0xB0 | (channel & 0x0F), controller, value)

    def close(self):
        if self.handle:
            _winmm.midiOutClose(self.handle)
            self.handle = wintypes.HANDLE()
            self.device_id = None


# ── MIDI 输入(读 Studio One 回传的 Mackie 状态)─────────────
MAXPNAMELEN_IN = 32
CALLBACK_FUNCTION = 0x00030000
MIM_DATA = 0x3C3


class MIDIINCAPS(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAXPNAMELEN_IN),
        ("dwSupport", wintypes.DWORD),
    ]


_winmm.midiInGetNumDevs.restype = wintypes.UINT
_winmm.midiInGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.POINTER(MIDIINCAPS), wintypes.UINT]
_winmm.midiInGetDevCapsW.restype = wintypes.UINT
_MIDIIN_CB = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, wintypes.UINT,
                                ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)
_winmm.midiInOpen.argtypes = [ctypes.POINTER(wintypes.HANDLE), wintypes.UINT,
                              _MIDIIN_CB, ctypes.c_void_p, wintypes.DWORD]
_winmm.midiInOpen.restype = wintypes.UINT
for _fn in (_winmm.midiInStart, _winmm.midiInStop, _winmm.midiInClose):
    _fn.argtypes = [wintypes.HANDLE]
    _fn.restype = wintypes.UINT


def _inputs():
    return _devices(_winmm.midiInGetNumDevs(), _winmm.midiInGetDevCapsW, MIDIINCAPS)


def list_input_names():
    return [name for _, name in _inputs()]


class MidiIn:
    """打开一个 MIDI 输入端口,收到短消息时回调 on_message(status, data1, data2)。"""

    def __init__(self):
        self.handle = wintypes.HANDLE()
        self._cb = None  # 必须保留引用,否则回调被 GC

    def open_by_name(self, name, on_message):
        i, label = _unique_device(_inputs(), name)
        if i is None:
            return None

        def _proc(h, msg, inst, p1, p2):
            if msg == MIM_DATA:
                on_message(p1 & 0xFF, (p1 >> 8) & 0xFF, (p1 >> 16) & 0xFF)

        self._cb = _MIDIIN_CB(_proc)
        if _winmm.midiInOpen(ctypes.byref(self.handle), i, self._cb, None, CALLBACK_FUNCTION) == 0:
            if (_device_name(self.handle.value, _winmm.midiInGetDevCapsW, MIDIINCAPS) == label
                    and _winmm.midiInStart(self.handle) == 0):
                return label
            self.close()
        self._cb = None
        return None

    def close(self):
        if self.handle:
            _winmm.midiInStop(self.handle)
            _winmm.midiInClose(self.handle)
            self.handle = wintypes.HANDLE()
            self._cb = None
