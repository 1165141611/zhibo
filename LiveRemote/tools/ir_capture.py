# -*- coding: utf-8 -*-
"""红外遥控码采集 + NEC 解码(VS1838B 接收头 OUT → 电脑音频输入,48 kHz 录波形)。

用法(PC 的 Python):
  python tools/ir_capture.py --list                      # 列出音频输入设备
  python tools/ir_capture.py --device 3 --keys 伴奏- 伴奏+ 话筒+ 话筒- 混响- 混响+ 静音 原音 唱歌 大厅
      依次提示按键,每键按一下(短按),自动切帧、解码、存 LiveRemote/app/src/main/assets/ir_codes.json
  python tools/ir_capture.py --device 3 --raw            # 只打印原始时序(协议不是 NEC 时用)

原理:VS1838B 空闲输出高、收到 38 kHz 载波输出低;经音频口耦合后得到交流方波。我们只用**边沿时刻**,
削顶/反相都无所谓:先按幅度阈值二值化,再求各段时长,凑成 ConsumerIrManager.transmit 需要的
[mark, space, mark, space, ...](µs,从"有载波"段开始)。NEC:引导 9000/4500,位 560+560(0)/560+1690(1),
地址 LSB 先行,地址/命令各带反码;长按只发重复码 9000/2250/560。
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import sounddevice as sd

SR = 48000   # MME 下 96k 可能开不了;48k 时 560 µs 脉冲 = 27 个采样,足够
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_JSON = os.path.normpath(os.path.join(HERE, "..", "app", "src", "main", "assets", "ir_codes.json"))


def list_devices():
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(f"{i:3d}  {d['name']}  (in={d['max_input_channels']}, api={sd.query_hostapis(d['hostapi'])['name']})")


def record(device, seconds):
    x = sd.rec(int(seconds * SR), samplerate=SR, channels=1, dtype="float32", device=device)
    sd.wait()
    return x[:, 0]


def to_segments(x, thresh_ratio=0.3, min_gap_us=20000):
    """波形 → 若干帧,每帧 = [(level, dur_us), ...]。耦合后方波会漂,用高通 + 施密特二值化。"""
    # 去直流 + 轻微高通(耦合电容已做了,这里再保险)
    x = x - np.median(x)
    peak = np.max(np.abs(x))
    if peak < 0.02:
        return [], peak
    hi = peak * thresh_ratio
    # 二值化:用绝对值包络判断"有脉冲活动"不可靠(方波会被耦合成尖峰),改用符号 + 保持:
    # 接收头输出低(有载波)→ 耦合后为负向台阶。用 Schmitt:低于 -hi 进入 1(载波),高于 +hi 退出。
    lvl = np.zeros(len(x), np.int8)
    state = 0
    for i in range(len(x)):
        v = x[i]
        if state == 0 and v < -hi:
            state = 1
        elif state == 1 and v > hi:
            state = 0
        lvl[i] = state
    # 耦合会让长平台衰减回 0,导致中途误判:用"边沿"而不是电平——找所有 0→1(下降沿=载波开始)和 1→0(上升沿=载波结束)
    edges = np.flatnonzero(np.diff(lvl)) + 1
    if len(edges) < 4:
        return [], peak
    # 分帧:相邻边沿间隔 > min_gap 视为帧间隙
    t_us = edges * 1e6 / SR
    frames = []
    cur = [edges[0]]
    for a, b in zip(edges[:-1], edges[1:]):
        if (b - a) * 1e6 / SR > min_gap_us:
            frames.append(cur); cur = [b]
        else:
            cur.append(b)
    frames.append(cur)
    out = []
    for fr in frames:
        if len(fr) < 4:
            continue
        durs = [(int(lvl[fr[k]]), (fr[k + 1] - fr[k]) * 1e6 / SR) for k in range(len(fr) - 1)]
        # 以"载波开始"对齐:第一个段应为 1(mark)
        if durs and durs[0][0] == 0:
            durs = durs[1:]
        out.append([round(d) for _, d in durs])
    return out, peak


def nec_decode(pattern):
    """[mark,space,...] µs → (addr16, cmd, cmd_inv_ok) 或 None;支持扩展地址。重复码返回 'REPEAT'。"""
    if len(pattern) >= 3 and 8000 <= pattern[0] <= 10000 and 1800 <= pattern[1] <= 2700:
        return "REPEAT"
    if len(pattern) < 2 + 64 or not (8000 <= pattern[0] <= 10000 and 3800 <= pattern[1] <= 5200):
        return None
    bits = []
    for i in range(32):
        mark, space = pattern[2 + 2 * i], pattern[3 + 2 * i]
        if not (300 <= mark <= 900):
            return None
        bits.append(1 if space > 1100 else 0)
    def byte(b):  # LSB first
        return sum(bit << k for k, bit in enumerate(b))
    a0, a1, c0, c1 = byte(bits[0:8]), byte(bits[8:16]), byte(bits[16:24]), byte(bits[24:32])
    ext = (a1 != (a0 ^ 0xFF))
    return {"addr": a0 if not ext else (a0 | (a1 << 8)), "ext": ext, "cmd": c0, "cmd_ok": c1 == (c0 ^ 0xFF)}


def nec_pattern(addr, cmd, ext=False):
    """由地址/命令重建标准 NEC 时序(µs),末尾补 40 ms 静默。"""
    def bits(v):
        return [(v >> k) & 1 for k in range(8)]
    a0 = addr & 0xFF
    a1 = (addr >> 8) & 0xFF if ext else (a0 ^ 0xFF)
    seq = bits(a0) + bits(a1) + bits(cmd & 0xFF) + bits((cmd ^ 0xFF) & 0xFF)
    p = [9000, 4500]
    for b in seq:
        p += [560, 1690 if b else 560]
    p += [560, 40000]
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--device", type=int)
    ap.add_argument("--keys", nargs="*", default=[])
    ap.add_argument("--raw", action="store_true")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--out", default=OUT_JSON)
    a = ap.parse_args()
    if a.list or a.device is None:
        list_devices(); return
    codes = {}
    if os.path.isfile(a.out):
        codes = json.load(open(a.out, encoding="utf-8"))
    keys = a.keys or ["test"]
    for key in keys:
        while True:
            input(f"\n>>> 准备按【{key}】,回车后 {a.seconds:.0f} 秒内短按一下遥控器… ")
            x = record(a.device, a.seconds)
            frames, peak = to_segments(x)
            print(f"    峰值 {peak:.3f},切出 {len(frames)} 帧")
            if not frames:
                print("    没收到脉冲:检查接线/输入设备/录音电平"); continue
            best = max(frames, key=len)
            if a.raw:
                print("    raw:", best); break
            dec = nec_decode(best)
            print("    NEC:", dec, " 段数", len(best))
            if isinstance(dec, dict) and dec["cmd_ok"]:
                codes[key] = {"freq": 38000, "addr": dec["addr"], "ext": dec["ext"], "cmd": dec["cmd"],
                              "pattern": nec_pattern(dec["addr"], dec["cmd"], dec["ext"]), "raw": best}
                print(f"    ✓ {key}: addr=0x{dec['addr']:X} cmd=0x{dec['cmd']:02X}")
                break
            print("    不是完整 NEC 帧,再按一次(短按、对准接收头);或加 --raw 看原始时序")
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(codes, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"\n已保存 {len(codes)} 个键 → {a.out}")


if __name__ == "__main__":
    main()
