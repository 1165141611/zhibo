"""Windows 离线联合压测。独立看板进程与离屏演唱、模拟音频回调并行，无真实 IPC、网络或声卡。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
from pathlib import Path
import subprocess
import sys
import time

import psutil
from bench_green_screen import application, screen
from audio_engine import AudioEngine, SR
import numpy as np


def consume(engine, start, seconds):
    """按声卡块长调度普通 Python 线程。调度延迟和缺样仅供比较，不能等同于设备欠载。"""
    out = np.empty((1024, 2), np.float32)
    partial = 0
    max_lag = 0.
    count = ceil(seconds * SR / len(out))
    for i in range(count):
        deadline = start + i * len(out) / SR
        time.sleep(max(0., deadline - time.perf_counter()))
        max_lag = max(max_lag, time.perf_counter() - deadline)
        before = engine._out
        engine._cb(out, len(out), None, None)
        if engine._out - before != len(out):
            partial += 1
    return dict(callbacks=count, partial=partial, max_lag_ms=round(max_lag * 1000, 2))


def run(seconds, dpr, board_python):
    service = Path(__file__).resolve().parents[1] / "live-remote" / "pc-service"
    command = [str(board_python), "-X", "utf8", "bench_board.py", "--rate", "1500",
               "--seconds", str(seconds), "--gifts", "8", "--fly"]
    app = application()
    with screen("fly", dpr) as win, ThreadPoolExecutor(max_workers=1) as worker:
        win.engine.pos, win.engine.seconds = 186000, .5
        win.frame(full=True)
        wave = (np.sin(np.arange(SR * 2) * np.pi * 440 / SR) * 32767).astype(np.int16)
        pcm = np.tile(wave, seconds + 3).reshape(-1, 2)
        engine = AudioEngine(pcm, start_stream=False)
        try:
            engine.set_volume(88)
            engine.set_semitones(3)
            engine.set_playing(True)
            with subprocess.Popen(command, cwd=service, creationflags=subprocess.CREATE_NO_WINDOW,
                                  stdout=subprocess.PIPE) as child:
                time.sleep(.5)  # 让看板初始化，合成音频预填队列
                start = time.perf_counter()
                cpu = time.process_time()
                reader = worker.submit(consume, engine, start, seconds)
                frames = []
                for i in range(ceil(seconds / .016)):
                    time.sleep(max(0., start + i * .016 - time.perf_counter()))
                    win.engine.seconds = .5 + i * .016
                    win.engine.pos = 186000 + i * 16
                    if i and not i % 120:
                        win._fly.command("demo pair")
                    tick = time.perf_counter()
                    win.frame()
                    frames.append((time.perf_counter() - tick) * 1000)
                audio = reader.result()
                cpu = time.process_time() - cpu
                try:
                    raw, _ = child.communicate(timeout=30)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.communicate()
                    raise
                if child.returncode:
                    raise subprocess.CalledProcessError(child.returncode, command)
                board = json.loads(raw.decode("utf8").splitlines()[-1])
        finally:
            engine.close()
            engine._producer.join(timeout=2)
    return dict(seconds=seconds, dpr=dpr, audio=audio, frames=len(frames),
                frame_p95_ms=round(sorted(frames)[int(.95 * len(frames))], 2),
                player_cpu_s=round(cpu, 3), combined_cpu_s=round(cpu + board["cpu_s"], 3), board=board)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=8)
    parser.add_argument("--dpr", type=float, default=1.5)
    parser.add_argument("--board-python", default=sys.executable, help="安装看板依赖的 Python")
    args = parser.parse_args()
    if sys.platform != "win32" or not 1 <= args.seconds <= 60 or not 1 <= args.dpr <= 3:
        parser.error("仅限 Windows，时长 1 至 60 秒，DPR 1 至 3")
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    result = run(args.seconds, args.dpr, Path(args.board_python).resolve())
    print(json.dumps(result, ensure_ascii=False))
    if result["audio"]["partial"]:
        raise SystemExit("模拟回调出现缺样")
