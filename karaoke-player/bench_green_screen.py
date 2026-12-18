"""离屏复测绿幕。模拟音频时钟、合成曲目，不读曲库或启动播放器服务。"""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
from statistics import median
import time
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6 import QtCore, QtGui, QtWidgets

import gift_fly_layer
import player
from assets import Line, Note, Word


class _Track(player._IdleSong):
    mid = "sample"
    title = "离屏测试"
    artist = "合成歌手"

    def __init__(self):
        self.notes = [Note(i * 125, 110, 54 + i % 17) for i in range(2400)]
        self.lines = []
        for i in range(112):
            start = 6000 + i * 2500
            text = f"明亮的星光照着海岸第{i}行"
            words = [Word(start + j * 170, 170, c) for j, c in enumerate(text)]
            self.lines.append(Line(start, len(words) * 170, words))

    def duration_ms(self):
        return 300000


class _Screen(player.KaraokeWindow):
    """以 QImage 代替桌面窗口，保留已绘内容，按 Qt 更新范围合成新帧。"""
    pending = None

    def update(self, region=None):
        area = region if region is not None else QtGui.QRegion(self.rect())
        self.pending = area if self.pending is None else self.pending | area

    def frame(self, full=False):
        if full:
            self.update()
        else:
            self._request_frame()
        region, self.pending = self.pending, None
        if region is None:
            return False
        self.render(self.image, region.boundingRect().topLeft(), region)
        return True

    def devicePixelRatioF(self):
        return self.dpr


def application():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["bench", "-platform", "offscreen"])
    for face in ("msyh.ttc", "msyhbd.ttc", "segoeuiz.ttf"):
        path = Path(os.getenv("WINDIR", "")) / "Fonts" / face
        if path.is_file():
            QtGui.QFontDatabase.addApplicationFont(str(path))
    return app


@contextmanager
def screen(mode, dpr):
    clock = SimpleNamespace(playing=mode in ("singing", "fly"), pos=0, seconds=0.)
    clock.current_ms = lambda: clock.pos
    clock.monotonic = lambda: clock.seconds
    with (patch.object(player, "AudioEngine", return_value=clock),
          patch.object(player, "time", clock),
          patch.object(gift_fly_layer, "monotonic", clock.monotonic),
          patch.object(_Screen, "dpr", dpr, create=True)):
        win = _Screen(_Track(), publish_smtc=False, service_mode=True)
        win.smtc_timer.stop()
        try:
            win.pending = None
            win.image = QtGui.QImage(round(win.width() * dpr), round(win.height() * dpr),
                                     QtGui.QImage.Format_ARGB32_Premultiplied)
            win.image.setDevicePixelRatio(dpr)
            win.show_setlist = mode != "idle"
            win.set_setlist([f"模拟歌曲第{i}首" for i in range(48)])
            win.set_song_vote(dict(visible=True, top=[dict(title=t, count=4-i)
                                                      for i, t in enumerate(("晨光", "夜空", "月亮与星星"))]))
            win.set_gifts([dict(text=f"点歌 {i}") for i in range(6)])
            win.gift_y = 160
            if mode == "fly":
                win._fly.command("demo pair")
            yield win
        finally:
            win.deleteLater()
            QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def sample(mode, dpr, frames, full):
    with screen(mode, dpr) as win:
        win.engine.pos = 186000 if win.engine.playing else 0
        win.engine.seconds = .55
        win.frame(full)
        paints = 0
        elapsed = []
        cpu = time.process_time()
        for _ in range(frames):
            win.engine.seconds += .016
            if win.engine.playing:
                win.engine.pos += 16
            start = time.perf_counter()
            paints += win.frame(full)
            elapsed.append((time.perf_counter() - start) * 1000)
        cpu_ms = (time.process_time() - cpu) * 1000
        return paints, cpu_ms, median(elapsed), sorted(elapsed)[int(.95 * frames)]


def cache_mib(dpr, full=False):
    """每隔 2.5 秒取一帧，返回模拟一分钟后的歌词双层位图和歌名位图字节数。"""
    with screen("singing", dpr) as win:
        for i in range(24):
            win.engine.pos = 186125 + i * 2500
            win.engine.seconds = i * 2.5
            win.frame(full)
        pixmaps = list(win._setlist_pix[-1].values())
        for line in win._word_cache.values():
            pixmaps.extend([line["base"], line["hi"]])
        return sum(p.width() * p.height() * p.depth() // 8 for p in pixmaps if p is not None) / 2**20


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--dpr", type=float, default=1.5)
    args = parser.parse_args()
    if not (1 <= args.frames <= 6000 and 1 <= args.rounds <= 10 and 1 <= args.dpr <= 3):
        parser.error("帧数 1～6000，轮数 1～10，DPR 1～3")
    app = application()
    print("scene mode paints cpu_ms p50_ms p95_ms")
    for mode in ("idle", "scroll", "singing", "fly"):
        runs = {True: [], False: []}
        for i in range(args.rounds):
            for full in ((False, True) if i % 2 else (True, False)):
                runs[full].append(sample(mode, args.dpr, args.frames, full))
        for full, results in runs.items():
            print(mode, "full" if full else "partial",
                  *(round(median(series), 3) for series in zip(*results)), flush=True)
    print("lyrics_and_setlist_mib", round(cache_mib(args.dpr), 2))
