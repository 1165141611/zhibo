# -*- coding: utf-8 -*-
"""loopMIDI 端口自愈脚本(2026-09-15)

背景:本机重启后 loopMIDI(开机自启,由 explorer 拉起)必然出现"进程在跑但端口列表为空",
手动退出重开(双击,仍是 explorer 拉起)也无法恢复——凡是 explorer/计划任务上下文启动的
loopMIDI,启动时自动恢复注册表里保存端口这步都会静默失败;但同一个"坏"实例里手动点 +
添加端口完全正常(命令行上下文启动则一切正常,机制不明,疑似 explorer 启动路径的兼容性
处理干扰了 Delphi 程序的启动恢复逻辑)。

因此本脚本不重启 loopMIDI,而是:
1. 若 loopMIDI 没在运行则启动它;
2. 用 winmm 枚举 MIDI 设备,找出缺失的端口(loopMIDI Port / MackieFB);
3. 对 loopMIDI 窗口程序化操作:TEdit 填端口名 + 点 TButton "+",逐个补建;
4. 再次枚举验证。

任何启动上下文(双击/开机自启/命令行)运行本脚本都有效。
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

# 控制台可能是 GBK(双击 bat 时),避免打印崩溃
sys.stdout.reconfigure(errors='replace')

LOOPMIDI_EXE = r'C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe'
WANTED_PORTS = ['loopMIDI Port', 'MackieFB']

u = ctypes.WinDLL('user32')
winmm = ctypes.WinDLL('winmm')
u.FindWindowW.restype = wintypes.HWND
u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [('wMid', wintypes.WORD), ('wPid', wintypes.WORD),
                ('vDriverVersion', wintypes.UINT), ('szPname', ctypes.c_wchar * 32),
                ('wTechnology', wintypes.WORD), ('wVoices', wintypes.WORD),
                ('wNotes', wintypes.WORD), ('wChannelMask', wintypes.WORD),
                ('dwSupport', wintypes.DWORD)]


def midi_ports():
    names = []
    for i in range(winmm.midiOutGetNumDevs()):
        caps = MIDIOUTCAPSW()
        if winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            names.append(caps.szPname)
    return names


def find_controls():
    """返回 (TEdit句柄, +按钮句柄),找不到返回 (None, None)。"""
    hwnd = u.FindWindowW(None, 'loopMIDI')
    if not hwnd:
        return None, None
    found = {'edit': None, 'plus': None}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, lp):
        cls = ctypes.create_unicode_buffer(64)
        txt = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, cls, 64)
        u.GetWindowTextW(h, txt, 128)
        if cls.value == 'TEdit':
            found['edit'] = h
        elif cls.value == 'TButton' and txt.value == '+':
            found['plus'] = h
        return True

    u.EnumChildWindows(hwnd, cb, 0)
    return found['edit'], found['plus']


def main():
    # 1. 确保 loopMIDI 在运行
    edit, plus = find_controls()
    if edit is None:
        print('loopMIDI 未运行,启动中...')
        subprocess.Popen([LOOPMIDI_EXE])
        for _ in range(30):
            time.sleep(0.5)
            edit, plus = find_controls()
            if edit is not None:
                break
        else:
            print('错误:loopMIDI 窗口 15 秒内未出现')
            return 1
        time.sleep(2)  # 给它的启动恢复逻辑一点时间(命令行拉起时能自己恢复)

    # 2. 补建缺失端口
    for name in WANTED_PORTS:
        if name in midi_ports():
            print(f'端口已在: {name}')
            continue
        print(f'补建端口: {name}')
        for attempt in range(3):
            u.SendMessageW(edit, 0x000C, 0, name)   # WM_SETTEXT
            time.sleep(0.3)
            u.SendMessageW(plus, 0x00F5, 0, 0)      # BM_CLICK
            time.sleep(1.0)
            if name in midi_ports():
                print(f'  -> 成功')
                break
            print(f'  -> 第 {attempt + 1} 次未成功,重试...')
        else:
            print(f'  -> 失败!请手动在 loopMIDI 窗口输入 "{name}" 并点 +')

    ok = all(n in midi_ports() for n in WANTED_PORTS)
    print('结果:', '两个端口齐全 OK' if ok else '仍有端口缺失!')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
