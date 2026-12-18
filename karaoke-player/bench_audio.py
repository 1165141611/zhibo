"""双轨 PCM 内存与无声加速回放。仅使用合成波形，不打开声卡、不加载用户歌曲。"""
import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import psutil
from player import AudioEngine, load_pcm
import numpy as np
from audio_engine import SR


def playback(engine, key):
    engine.set_volume(88)
    engine.set_semitones(key)
    out = np.empty((1024, 2), np.float32)
    digest = hashlib.sha256()
    engine.set_playing(True)
    frames = 0
    cpu = time.process_time()
    started = time.monotonic()
    while engine.playing:
        # 以生产者允许的速度消费，预留跨块所需的余量，避免无声压测时忙等或欠载。
        if engine._q.qsize() < 2 and engine._prod_pos < len(engine.source):
            if time.monotonic() - started > 90:
                raise TimeoutError("生产者超时")
            time.sleep(0.0001)
            continue
        before = engine._out
        engine._cb(out, len(out), None, None)
        taken = engine._out - before
        digest.update(out[:taken])
        frames += taken
    return dict(frames=frames, cpu_s=round(time.process_time() - cpu, 4),
                wall_s=round(time.monotonic() - started, 4), sha256=digest.hexdigest())


def benchmark(seconds, key):
    proc = psutil.Process()
    result = dict(seconds=seconds, key=key, threads=proc.num_threads())

    def memory():
        info = proc.memory_info()
        return {field: round(getattr(info, field) / 2**20, 1)
                for field in ("rss", "peak_wset", "private") if hasattr(info, field)}

    with tempfile.TemporaryDirectory(prefix="bench-pcm-") as tmp:
        sample = Path(tmp) / "generated.pcm"
        wave = (np.sin(np.arange(SR * 2) * np.pi * 440 / SR) * 32767).astype(np.int16)
        with sample.open("wb") as f:
            for _ in range(seconds):
                wave.tofile(f)
        result["idle_mib"] = memory()
        start = time.perf_counter()
        track = load_pcm(sample, decrypt=False, compact=True)
        engine = AudioEngine(track, start_stream=False)
        try:
            vocal = load_pcm(sample, decrypt=False, compact=True)
            engine.swap_buffer(vocal)
            engine.swap_buffer(track)
            result["load_ms"] = round((time.perf_counter() - start) * 1000, 1)
            result["dual_mib"] = memory()
            result.update(playback(engine, key))
            if not key and result["frames"] != SR * seconds:
                raise AssertionError("回放长度不符")
            engine.load(np.empty((0, 2), np.float32))
            del track, vocal
            gc.collect()
            result["unloaded_mib"] = memory()
        finally:
            engine.close()
            engine._producer.join(timeout=2)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--key", type=int, default=0)
    args = parser.parse_args()
    if not 1 <= args.seconds <= 900 or not -12 <= args.key <= 12:
        parser.error("时长 1 至 900 秒，调式 -12 至 12")
    print(json.dumps(benchmark(args.seconds, args.key)))
