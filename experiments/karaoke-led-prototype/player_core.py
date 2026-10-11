"""复用 karaoke-player 的 Song/AudioEngine，并隔离为可测试播放核心。"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
KARAOKE_PLAYER = ROOT / "karaoke-player"
if str(KARAOKE_PLAYER) not in sys.path:
    sys.path.insert(0, str(KARAOKE_PLAYER))

# 运行时从既有模块导入解密能力，不复制、记录或输出任何密钥。
from assets import Song  # noqa: E402
from audio_engine import AudioEngine  # noqa: E402

from analysis_engine import AnalysisFrame, analyze_song  # noqa: E402

SONGS = {
    "000Xx4FN2qI3ql": {"title": "成都", "version": "normal", "default_scheme": "pitch-aurora"},
    "002C9S4Q2Eqres": {"title": "成都[live][-1]", "version": "live", "default_scheme": "stage-breath"},
}


class PlayerCore:
    def __init__(
        self,
        library: str | None = None,
        *,
        start_stream: bool = True,
        device: int | None = None,
    ) -> None:
        self.library = library or os.getenv("KARAOKE_LIBRARY", r"D:\KaraokeLibrary")
        self.start_stream = start_stream
        resolved = resolve_player_device_info() if start_stream and device is None else None
        self.device = device if device is not None else (resolved[0] if resolved else None)
        self.audio_device_name = resolved[1] if resolved else (
            query_device_name(device) if start_stream and device is not None else None
        )
        self.device_error = (
            None if not start_stream or self.device is not None
            else "未找到 WASAPI 输出设备 PLAYBACK 1/2；为防回授，不会回退到 PLAYBACK 3/4 或默认设备"
        )
        self.song: Song | None = None
        self.engine: AudioEngine | None = None
        self.analysis: list[AnalysisFrame] = []
        self.mid: str | None = None
        self.stopped = False
        self._lock = threading.RLock()

    def _require_audio_device(self) -> None:
        if self.start_stream and self.device is None:
            raise RuntimeError(self.device_error)

    def unload(self) -> None:
        """先释放旧歌大缓冲；可在后台准备新歌前由事件循环线程调用。"""
        with self._lock:
            if self.engine is not None:
                self.engine.load(np.empty((0, 2), dtype=np.float32))
            if self.song is not None:
                self.song._accompany = None
            self.song = None
            self.analysis = []
            self.mid = None
            self.stopped = False

    def prepare(self, mid: str) -> tuple[str, Song, np.ndarray, list[AnalysisFrame]]:
        """解密并分析整曲；耗时但不打开声卡，可安全放进工作线程。"""
        if mid not in SONGS:
            raise ValueError(f"仅支持固定曲目：{', '.join(SONGS)}")
        self._require_audio_device()
        song_dir = os.path.join(self.library, mid)
        if not os.path.isdir(song_dir):
            raise FileNotFoundError(f"曲库中不存在 {mid}：{song_dir}")
        song = Song(self.library, mid)
        audio = song.accompany()
        analysis = analyze_song(song)
        return mid, song, audio, analysis

    def apply_prepared(
        self, prepared: tuple[str, Song, np.ndarray, list[AnalysisFrame]]
    ) -> dict[str, Any]:
        """在服务主线程应用准备结果；Windows WASAPI 流必须在这里创建。"""
        mid, song, audio, analysis = prepared
        with self._lock:
            if self.engine is None:
                self.engine = self._new_engine(audio)
            else:
                self.engine.load(audio)
            self.song = song
            self.analysis = analysis
            self.mid = mid
            self.stopped = False
        return self.state()

    def load(self, mid: str) -> dict[str, Any]:
        """同步入口供测试/脚本使用；Web 服务使用 prepare + apply_prepared。"""
        self.unload()
        return self.apply_prepared(self.prepare(mid))

    def _new_engine(self, audio: np.ndarray) -> AudioEngine:
        """先建无声卡引擎，再在调用线程打开流；失败时确保生产者线程退出。"""
        engine = AudioEngine(audio, start_stream=False)
        if not self.start_stream:
            return engine
        import sounddevice as sd
        try:
            engine.stream = sd.OutputStream(
                samplerate=44100, channels=2, dtype="float32",
                device=self.device, blocksize=1024, latency=0.16,
                callback=engine._cb,
            )
            engine.stream.start()
            engine._lat_frames = int(engine.stream.latency * 44100)
            actual = sd.query_devices(engine.stream.device)["name"]
            print("音频输出 →", actual, "| 延迟 %.0fms" % (engine.stream.latency * 1000))
            return engine
        except Exception:
            engine.close()
            raise

    def play(self) -> None:
        self._require_audio_device()
        if self.engine is None:
            raise RuntimeError("尚未加载歌曲")
        self.engine.set_playing(True)
        self.stopped = False

    def pause(self) -> None:
        if self.engine is None:
            raise RuntimeError("尚未加载歌曲")
        self.engine.set_playing(False)

    def stop(self) -> None:
        if self.engine is None:
            return
        self.engine.set_playing(False)
        self.engine.seek_to_ms(0)
        self.stopped = True

    def seek(self, position_ms: int) -> None:
        if self.engine is None:
            raise RuntimeError("尚未加载歌曲")
        self.engine.seek_to_ms(int(position_ms))
        self.stopped = False

    def frame_at(self, position_ms: float | None = None) -> AnalysisFrame | None:
        if not self.analysis:
            return None
        position = self.position_ms if position_ms is None else position_ms
        index = max(0, min(len(self.analysis) - 1, int(position * 4 / 1000)))
        return self.analysis[index]

    @property
    def position_ms(self) -> float:
        return self.engine.current_ms() if self.engine else 0.0

    def state(self) -> dict[str, Any]:
        return {
            "mid": self.mid,
            "title": self.song.title if self.song else None,
            "artist": self.song.artist if self.song else None,
            "has_notes": bool(self.song and self.song.notes),
            "playing": bool(self.engine and self.engine.is_playing()),
            "position_ms": round(self.position_ms),
            "duration_ms": round(self.engine.duration_ms()) if self.engine else 0,
            "analysis_frames": len(self.analysis),
            "audio_device": self.device,
            "audio_device_name": self.audio_device_name,
            "audio_error": self.device_error,
            "xruns": int(self.engine.xruns) if self.engine else 0,
            "stopped": self.stopped,
        }

    def close(self) -> None:
        if self.engine:
            self.engine.close()
            self.engine = None
        self.unload()


def resolve_player_device(sd_module: object | None = None) -> int | None:
    """只接受 WASAPI 下名称含 PLAYBACK 1/2 的输出端点，不设任何索引回退。"""
    info = resolve_player_device_info(sd_module)
    return info[0] if info else None


def resolve_player_device_info(sd_module: object | None = None) -> tuple[int, str] | None:
    """返回严格匹配设备的索引和实际名称。"""
    if sd_module is None:
        import sounddevice as sd_module
    try:
        for index, device in enumerate(sd_module.query_devices()):
            if device.get("max_output_channels", 0) <= 0:
                continue
            name = str(device.get("name", ""))
            host = str(sd_module.query_hostapis(device["hostapi"]).get("name", ""))
            if "WASAPI" in host.upper() and "PLAYBACK 1/2" in name.upper():
                return index, name
    except Exception:
        return None
    return None


def query_device_name(device: int | None) -> str | None:
    if device is None:
        return None
    try:
        import sounddevice as sd
        return str(sd.query_devices(device)["name"])
    except Exception:
        return None
