# -*- coding: utf-8 -*-
"""生成 Kotlin WSOLA/重采样移植的对照向量(用 PC 的 audiotsm 当黄金实现)。

用 PC 的 Python 跑:
  C:\\Users\\11651\\AppData\\Local\\Programs\\Python\\Python313\\python.exe tools\\gen_wsola_vectors.py
产出到 app/src/test/resources/wsola/(已 .gitignore,可再生):
  in.f32                 0.5 s 交错立体声 float32 测试信号(左:啁啾;右:双音 + 噪声)
  stretched_<semi>.f32   按 PC audio_engine 的喂法(4096 块、read_from/write_to 循环)得到的 WSOLA 拉伸流
  deltas_<semi>.i32      每跳每声道 np.argmax 选中的 delta(int32,ch0,ch1,ch0,ch1,…)
  out_<semi>.f32         再经 PC 生产者逐行相同的线性插值重采样后的最终输出
  meta_<semi>.txt        H(analysis_hop)、拉伸帧数、输出帧数
"""
import os
import sys
import numpy as np
import audiotsm
from audiotsm import wsola
from audiotsm.wsola import WSOLAConverter
from audiotsm.io.array import ArrayReader, ArrayWriter

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app", "src", "test", "resources", "wsola")
os.makedirs(OUT, exist_ok=True)
SR = 44100
N = SR // 2            # 0.5 s
FEED = 4096
SEMIS = (1, -5, 12)

# ---- 测试信号:两声道内容不同,逼出逐声道独立 delta
t = np.arange(N) / SR
rng = np.random.default_rng(7)
left = 0.5 * np.sin(2 * np.pi * (200 * t + (2000 - 200) / (2 * 0.5) * t * t))        # 200→2000 Hz 啁啾
right = 0.3 * np.sin(2 * np.pi * 330 * t) + 0.2 * np.sin(2 * np.pi * 495 * t) + 0.05 * rng.standard_normal(N)
sig = np.stack([left, right], axis=1).astype(np.float32)        # (N, 2) 交错
sig.tofile(os.path.join(OUT, "in.f32"))

# ---- 记录每跳 delta
_orig_convert = WSOLAConverter.convert_frame
_deltas = []


def _convert_recording(self, analysis_frame):
    for k in range(self._channels):
        if self._first:
            d = 0
        else:
            cc = np.correlate(analysis_frame[k, :-self._synthesis_hop], self._natural_progression[k])
            d = int(np.argmax(cc))
        _deltas.append(d)
    return _orig_convert(self, analysis_frame)


WSOLAConverter.convert_frame = _convert_recording

for semi in SEMIS:
    _deltas.clear()
    factor = 2.0 ** (semi / 12.0)
    speed = 1.0 / factor
    tsm = wsola(channels=2, speed=1.0)
    tsm.clear()
    tsm.set_speed(speed)
    rbuf = np.zeros((2, 0), np.float32)
    rpos = 0.0
    outs = []
    stretched_all = []
    pos = 0
    while pos < N:                                   # 与 audio_engine._produce 相同的喂法
        end = min(pos + FEED, N)
        block = np.ascontiguousarray(sig[pos:end])
        B = end - pos
        reader = ArrayReader(np.ascontiguousarray(block.T))
        writer = ArrayWriter(channels=2)
        finished = False
        while not (finished and reader.empty):
            tsm.read_from(reader)
            _, finished = tsm.write_to(writer)
        stretched = writer.data
        if stretched.shape[1]:
            rbuf = np.concatenate([rbuf, stretched], axis=1)
            stretched_all.append(stretched.astype(np.float32))
        avail = rbuf.shape[1]
        n = 0
        if avail - 1 > rpos:
            n = min(B, int(np.ceil((avail - 1 - rpos) / factor)))
        if n:
            rp = rpos + factor * np.arange(n)
            idx = rp.astype(np.int64)
            frac = (rp - idx).astype(np.float32)
            commit = np.ascontiguousarray((rbuf[:, idx] * (1 - frac) + rbuf[:, idx + 1] * frac).T, np.float32)
            rpos += factor * n
            outs.append(commit)
        drop = int(rpos)
        if drop:
            rbuf = rbuf[:, drop:]
            rpos -= drop
        pos = end
    st = np.concatenate(stretched_all, axis=1).T.astype(np.float32) if stretched_all else np.zeros((0, 2), np.float32)
    out = np.concatenate(outs, axis=0) if outs else np.zeros((0, 2), np.float32)
    np.ascontiguousarray(st).tofile(os.path.join(OUT, f"stretched_{semi}.f32"))
    np.ascontiguousarray(out).tofile(os.path.join(OUT, f"out_{semi}.f32"))
    np.array(_deltas, np.int32).tofile(os.path.join(OUT, f"deltas_{semi}.i32"))
    H = int(512 * speed)
    with open(os.path.join(OUT, f"meta_{semi}.txt"), "w") as f:
        f.write(f"H={H}\nstretched={st.shape[0]}\nout={out.shape[0]}\nhops={len(_deltas)//2}\n")
    print(f"semi={semi:+d} H={H} hops={len(_deltas)//2} stretched={st.shape[0]} out={out.shape[0]} "
          f"mean_delta={np.mean(_deltas):.1f}")
print("audiotsm", audiotsm.__file__)
print("done →", os.path.abspath(OUT))
