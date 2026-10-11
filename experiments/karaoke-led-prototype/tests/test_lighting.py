"""分析、歌曲元数据与六套方案测试；不打开真实声卡或 BLE。"""
from __future__ import annotations

import math
import os
import gc

import numpy as np
import pytest

import player_core as player_core_module
from analysis_engine import AnalysisFrame, _usable_lines, analyze_song
from lighting_engine import ALL_SCHEMES, LIVE_SCHEMES, LightingEngine, NORMAL_SCHEMES
from player_core import PlayerCore, SONGS, Song, resolve_player_device
from server import needs_smoothing_reset


class Item:
    def __init__(self, start, dur, text="", midi=60):
        self.start, self.dur, self.text, self.midi = start, dur, text, midi

    @property
    def end(self):
        return self.start + self.dur


class SyntheticSong:
    def __init__(self):
        t = np.arange(44100 * 2, dtype=np.float32) / 44100
        wave = (0.2 * np.sin(2 * np.pi * 80 * t) + 0.08 * np.sin(2 * np.pi * 1200 * t))
        self._audio = np.column_stack((wave, wave))
        self.notes = [
            Item(250, 300, midi=55),
            Item(750, 300, midi=64),
            Item(1250, 300, midi=76),
        ]
        self.lines = [
            Item(2670, 288, "完全无法识别的短文本"),
            Item(21879, 3000, "让我掉下眼泪的"),
        ]

    def accompany(self):
        return self._audio


def test_analysis_is_4hz_and_finite():
    frames = analyze_song(SyntheticSong())
    assert len(frames) == 8
    assert [frame.time_ms for frame in frames[:3]] == [0, 250, 500]
    for frame in frames:
        for value in frame.to_dict().values():
            assert math.isfinite(float(value))
        assert 0 <= frame.note_density <= 1
        assert 0 <= frame.smooth_pitch <= 1
        assert 0 <= frame.melody_trend <= 1
        assert 0 <= frame.song_progress <= 1
        assert frame.prev_vocal_gap_s >= 0
        assert frame.next_vocal_gap_s >= 0
    # 不依赖署名 token，也不按 2670ms 写死。
    assert len(_usable_lines(SyntheticSong().lines)) == 1
    onset_indices = [i for i, frame in enumerate(frames) if frame.onset > 0]
    assert all(right - left >= 2 for left, right in zip(onset_indices, onset_indices[1:]))


def make_frame(**changes):
    values = dict(
        time_ms=1000, rms=0.8, bass_ratio=0.7, centroid=0.6, onset=0.9,
        note_active=1.0, note_pitch=0.5, smooth_pitch=0.5, melody_trend=0.6,
        note_density=0.8, lyric_active=1.0, line_phase=0.4,
        prev_vocal_gap_s=0.0, next_vocal_gap_s=0.0, song_progress=0.4,
        repeat_strength=0.7, repeat_count=2, interlude=0.0, outro=0.0,
    )
    values.update(changes)
    return AnalysisFrame(**values)


@pytest.mark.parametrize("scheme", ALL_SCHEMES)
def test_all_schemes_are_bounded(scheme):
    frame = make_frame()
    has_notes = scheme in NORMAL_SCHEMES
    result = LightingEngine().compute(
        frame, scheme, has_notes=has_notes, brightness=0.7, previous=(5, 5, 5, 5, 5)
    )
    assert len(result.rgbcw) == 5
    assert all(0 <= channel <= 255 for channel in result.rgbcw)
    assert sum(result.rgbcw) <= round(510 * 0.7) + 2
    assert result.signal


def test_mismatched_scheme_is_rejected():
    frame = make_frame()
    with pytest.raises(ValueError, match="不适用于"):
        LightingEngine().compute(frame, LIVE_SCHEMES[0], has_notes=True)
    with pytest.raises(ValueError, match="不适用于"):
        LightingEngine().compute(frame, NORMAL_SCHEMES[0], has_notes=False)


def test_two_song_metadata_when_library_exists():
    library = os.getenv("KARAOKE_LIBRARY", r"D:\KaraokeLibrary")
    if not all(os.path.isdir(os.path.join(library, mid)) for mid in SONGS):
        pytest.skip("本机没有完整成都曲库")
    normal = Song(library, "000Xx4FN2qI3ql")
    live = Song(library, "002C9S4Q2Eqres")
    assert normal.title == "成都"
    assert normal.notes
    assert live.title == "成都[live][-1]"
    assert not live.notes


@pytest.mark.parametrize("mid,has_notes", [
    ("000Xx4FN2qI3ql", True),
    ("002C9S4Q2Eqres", False),
])
def test_full_real_song_analysis_when_library_exists(mid, has_notes):
    library = os.getenv("KARAOKE_LIBRARY", r"D:\KaraokeLibrary")
    audio_path = os.path.join(library, mid, mid + "_accompany.pcm")
    if not os.path.isfile(audio_path):
        pytest.skip("本机没有完整成都音频")
    song = Song(library, mid)
    frames = analyze_song(song)
    assert len(frames) > 500
    assert bool(song.notes) is has_notes
    assert frames[-1].song_progress > 0.99
    assert all(math.isfinite(float(value)) for frame in frames[::100] for value in frame.to_dict().values())
    if mid == "002C9S4Q2Eqres":
        # 2.67 秒的孤立异常行不应让该时刻进入歌词活动。
        assert frames[round(2.75 * 4)].lyric_active == 0
    song._accompany = None
    del song, frames
    gc.collect()


def test_player_core_test_mode_never_starts_stream():
    core = PlayerCore(library="Z:\\not-used", start_stream=False)
    assert core.device is None
    assert core.engine is None
    state = core.state()
    assert state["audio_device_name"] is None
    assert state["xruns"] == 0
    core.close()


def test_player_core_test_mode_load_and_releases_previous(monkeypatch, tmp_path):
    class TinySong:
        instances = []

        def __init__(self, library, mid):
            self.mid, self.title, self.artist = mid, "测试成都", "测试歌手"
            self.notes, self.lines = [], []
            self._accompany = np.zeros((4410, 2), dtype=np.float32)
            self.instances.append(self)

        def accompany(self):
            return self._accompany

    for mid in SONGS:
        (tmp_path / mid).mkdir()
    monkeypatch.setattr(player_core_module, "Song", TinySong)
    core = PlayerCore(library=str(tmp_path), start_stream=False)
    core.load("000Xx4FN2qI3ql")
    first = TinySong.instances[0]
    core.load("002C9S4Q2Eqres")
    assert first._accompany is None
    assert core.engine is not None and core.engine.stream is None
    assert core.state()["audio_device_name"] is None
    core.close()


def test_device_resolution_is_strict():
    class FakeSoundDevice:
        @staticmethod
        def query_devices():
            return [
                {"name": "ROUTIST PLAYBACK 3/4", "max_output_channels": 2, "hostapi": 0},
                {"name": "ROUTIST PLAYBACK 1/2", "max_output_channels": 2, "hostapi": 1},
            ]

        @staticmethod
        def query_hostapis(index):
            return {"name": "MME" if index == 0 else "Windows WASAPI"}

    assert resolve_player_device(FakeSoundDevice()) == 1


def test_smoothing_reset_helper():
    key = ("song", "scheme")
    assert needs_smoothing_reset(None, key, None, 0)
    assert not needs_smoothing_reset(key, key, 1000, 1250)
    assert needs_smoothing_reset(key, ("song", "other"), 1000, 1250)
    assert needs_smoothing_reset(key, key, 1000, 5000)
    assert needs_smoothing_reset(key, key, 5000, 1000)
