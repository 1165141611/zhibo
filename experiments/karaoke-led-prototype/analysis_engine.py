"""伴奏、音高与歌词的 4Hz 离线特征分析。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from collections import Counter, defaultdict
import math
import re
from typing import Iterable

import numpy as np

ANALYSIS_HZ = 4
SAMPLE_RATE = 44100


@dataclass(frozen=True)
class AnalysisFrame:
    time_ms: int
    rms: float
    bass_ratio: float
    centroid: float
    onset: float
    note_active: float
    note_pitch: float
    smooth_pitch: float
    melody_trend: float
    note_density: float
    lyric_active: float
    line_phase: float
    prev_vocal_gap_s: float
    next_vocal_gap_s: float
    song_progress: float
    repeat_strength: float
    repeat_count: int
    interlude: float
    outro: float

    def to_dict(self) -> dict[str, float | int]:
        return asdict(self)


def _finite_unit(value: float) -> float:
    return float(np.clip(np.nan_to_num(value, nan=0.0, posinf=1.0, neginf=0.0), 0.0, 1.0))


def _usable_lines(lines: Iterable[object]) -> list[object]:
    """滤除孤立制作署名等异常行，不绑定具体歌名、时间点或文案。

    极短且独占长空白的行本身就是异常强信号，即使文案无法识别；较长行则结合制作署名词根。
    """
    source = sorted(lines, key=lambda line: line.start)
    result: list[object] = []
    credit_tokens = ("制作", "录音", "混音", "母带", "logo", "producer", "studio", "：", ":")
    for index, line in enumerate(source):
        before = line.start - (source[index - 1].end if index else 0)
        after = (source[index + 1].start - line.end) if index + 1 < len(source) else math.inf
        text = str(getattr(line, "text", "")).strip().lower()
        isolated = max(before, after) >= 6000 and min(before, after) >= 1000
        likely_credit = any(token in text for token in credit_tokens)
        anomalously_short = line.dur <= 750 and max(before, after) >= 6000 and min(before, after) >= 1500
        if anomalously_short or (line.dur <= 1500 and isolated and likely_credit):
            continue
        result.append(line)
    return result


def _lyric_signature(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower(), flags=re.UNICODE)


def _peak_onsets(flux: np.ndarray, rate_hz: int) -> np.ndarray:
    """局部峰值 + 自适应阈值 + 500ms 冷却，输出稀疏 onset 强度。"""
    result = np.zeros(len(flux), dtype=np.float64)
    if len(flux) < 3 or not np.any(flux > 0):
        return result
    floor = float(np.percentile(flux, 65))
    radius = max(2, rate_hz)
    cooldown = max(1, math.ceil(0.5 * rate_hz))
    last_peak = -cooldown
    scale = max(float(np.percentile(flux, 97)), 1e-9)
    for index in range(1, len(flux) - 1):
        local = flux[max(0, index - radius):min(len(flux), index + radius + 1)]
        threshold = max(floor, float(np.median(local)) * 1.45)
        is_peak = flux[index] >= flux[index - 1] and flux[index] > flux[index + 1]
        if is_peak and flux[index] >= threshold and index - last_peak >= cooldown:
            result[index] = min(1.0, flux[index] / scale)
            last_peak = index
    return result


def analyze_song(song: object, rate_hz: int = ANALYSIS_HZ) -> list[AnalysisFrame]:
    """分析已加载 Song；只保留约每秒 4 个小特征帧，不写磁盘产物。"""
    audio = np.asarray(song.accompany(), dtype=np.float32)
    if audio.ndim == 2:
        mono = audio.mean(axis=1)
    else:
        mono = audio
    hop = max(1, SAMPLE_RATE // rate_hz)
    fft_size = 4096
    window = np.hanning(fft_size).astype(np.float32)
    freqs = np.fft.rfftfreq(fft_size, 1.0 / SAMPLE_RATE)
    bass_mask = (freqs >= 40) & (freqs <= 180)
    lines = _usable_lines(getattr(song, "lines", []))
    notes = list(getattr(song, "notes", []))
    raw: list[tuple[float, float, float, float]] = []
    previous_spectrum: np.ndarray | None = None

    for start in range(0, len(mono), hop):
        chunk = mono[start:min(start + hop, len(mono))]
        rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))) if len(chunk) else 0.0
        center = start + len(chunk) // 2
        left = max(0, center - fft_size // 2)
        sample = mono[left:left + fft_size]
        if len(sample) < fft_size:
            sample = np.pad(sample, (0, fft_size - len(sample)))
        spectrum = np.abs(np.fft.rfft(sample * window)).astype(np.float32)
        energy = float(spectrum.sum()) + 1e-9
        bass = float(spectrum[bass_mask].sum() / energy)
        centroid_hz = float(np.dot(spectrum, freqs) / energy)
        onset = 0.0 if previous_spectrum is None else float(np.maximum(spectrum - previous_spectrum, 0).sum())
        previous_spectrum = spectrum
        raw.append((rms, bass, centroid_hz, onset))

    if not raw:
        return []
    values = np.asarray(raw, dtype=np.float64)

    def normalize(column: np.ndarray, percentile: float = 95.0) -> np.ndarray:
        ceiling = float(np.percentile(column, percentile))
        return np.clip(column / max(ceiling, 1e-9), 0.0, 1.0)

    rms_n = normalize(values[:, 0])
    bass_n = np.clip(values[:, 1] / 0.35, 0.0, 1.0)
    centroid_n = np.clip((values[:, 2] - 300.0) / 4200.0, 0.0, 1.0)
    onset_n = _peak_onsets(values[:, 3], rate_hz)
    frames: list[AnalysisFrame] = []
    note_index = line_index = 0
    duration_ms = max(1, int(len(mono) / SAMPLE_RATE * 1000))

    # 音高使用本曲真实分布的稳健 5%~95% 范围，离群 note 不会压扁主旋律。
    midi_values = np.asarray([note.midi for note in notes], dtype=np.float64)
    if len(midi_values):
        pitch_low, pitch_high = np.percentile(midi_values, (5, 95))
        if pitch_high - pitch_low < 1:
            pitch_low -= 0.5
            pitch_high += 0.5
    else:
        pitch_low, pitch_high = 0.0, 1.0

    # 5 秒滑窗音符密度按本曲 90 分位归一化。
    frame_times = np.arange(len(raw), dtype=np.float64) * 1000.0 / rate_hz
    note_starts = np.asarray([note.start for note in notes], dtype=np.float64)
    densities = np.zeros(len(raw), dtype=np.float64)
    left = right = 0
    for index, time_ms in enumerate(frame_times):
        while left < len(note_starts) and note_starts[left] < time_ms - 2500:
            left += 1
        while right < len(note_starts) and note_starts[right] <= time_ms + 2500:
            right += 1
        densities[index] = right - left
    density_ceiling = max(float(np.percentile(densities, 90)), 1.0)
    density_n = np.clip(densities / density_ceiling, 0.0, 1.0)

    # 每帧取附近音符 MIDI 中位数，再做约 1.25 秒平滑及趋势。
    local_midi = np.full(len(raw), np.nan, dtype=np.float64)
    for index, time_ms in enumerate(frame_times):
        nearby = [note.midi for note in notes if note.start < time_ms + 1250 and note.end > time_ms - 1250]
        if nearby:
            local_midi[index] = float(np.median(nearby))
    if np.any(np.isfinite(local_midi)):
        valid = np.flatnonzero(np.isfinite(local_midi))
        local_midi = np.interp(np.arange(len(local_midi)), valid, local_midi[valid])
    else:
        local_midi.fill(pitch_low)
    kernel = np.ones(max(1, rate_hz + 1), dtype=np.float64)
    radius = len(kernel) // 2
    padded_midi = np.pad(local_midi, (radius, len(kernel) - radius - 1), mode="edge")
    smooth_midi = np.convolve(padded_midi, kernel / kernel.sum(), mode="valid")
    smooth_pitch_n = np.clip((smooth_midi - pitch_low) / (pitch_high - pitch_low), 0.0, 1.0)
    trend_delta = np.gradient(smooth_midi) if len(smooth_midi) > 1 else np.zeros_like(smooth_midi)
    trend_scale = max(float(np.percentile(np.abs(trend_delta), 90)), 1e-9)
    melody_trend_n = np.clip(0.5 + 0.5 * trend_delta / trend_scale, 0.0, 1.0)

    # 演唱区间、前后 gap、重复歌词次数及尾奏依据过滤后的歌词/音符统一生成。
    activity = sorted(
        [(line.start, line.end) for line in lines] + [(note.start, note.end) for note in notes]
    )
    signatures = [_lyric_signature(getattr(line, "text", "")) for line in lines]
    totals = Counter(signature for signature in signatures if signature)
    seen: defaultdict[str, int] = defaultdict(int)
    line_occurrence: dict[int, tuple[int, int]] = {}
    for line, signature in zip(lines, signatures):
        seen[signature] += 1
        line_occurrence[id(line)] = (seen[signature], totals[signature])
    max_repeats = max(totals.values(), default=1)
    last_activity_end = max((end for _, end in activity), default=0)

    for index in range(len(raw)):
        time_ms = int(index * 1000 / rate_hz)
        while note_index < len(notes) and notes[note_index].end <= time_ms:
            note_index += 1
        note = notes[note_index] if note_index < len(notes) and notes[note_index].start <= time_ms < notes[note_index].end else None
        while line_index < len(lines) and lines[line_index].end <= time_ms:
            line_index += 1
        line = lines[line_index] if line_index < len(lines) and lines[line_index].start <= time_ms < lines[line_index].end else None
        previous_ends = [end for start, end in activity if end <= time_ms]
        next_starts = [start for start, end in activity if start > time_ms]
        active_now = any(start <= time_ms < end for start, end in activity)
        previous_gap = 0.0 if active_now else (time_ms - max(previous_ends, default=0)) / 1000.0
        next_gap = 0.0 if active_now else (min(next_starts, default=duration_ms) - time_ms) / 1000.0
        occurrence, repeat_total = line_occurrence.get(id(line), (0, 1))
        repeat_strength = (
            (repeat_total - 1) / max(1, max_repeats - 1) if line and repeat_total > 1 else 0.0
        )
        interlude = float(not active_now and previous_gap >= 2.0 and next_gap >= 2.0)
        outro = float(time_ms >= last_activity_end and duration_ms - last_activity_end >= 1500)
        frames.append(AnalysisFrame(
            time_ms=time_ms,
            rms=_finite_unit(rms_n[index]),
            bass_ratio=_finite_unit(bass_n[index]),
            centroid=_finite_unit(centroid_n[index]),
            onset=_finite_unit(onset_n[index]),
            note_active=1.0 if note else 0.0,
            note_pitch=_finite_unit((note.midi - pitch_low) / (pitch_high - pitch_low)) if note else _finite_unit(smooth_pitch_n[index]),
            smooth_pitch=_finite_unit(smooth_pitch_n[index]),
            melody_trend=_finite_unit(melody_trend_n[index]),
            note_density=_finite_unit(density_n[index]),
            lyric_active=1.0 if line else 0.0,
            line_phase=_finite_unit((time_ms - line.start) / max(1, line.dur)) if line else 0.0,
            prev_vocal_gap_s=max(0.0, float(previous_gap)),
            next_vocal_gap_s=max(0.0, float(next_gap)),
            song_progress=_finite_unit(time_ms / duration_ms),
            repeat_strength=_finite_unit(repeat_strength),
            repeat_count=occurrence,
            interlude=interlude,
            outro=outro,
        ))
    return frames
