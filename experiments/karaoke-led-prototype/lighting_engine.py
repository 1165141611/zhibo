"""六套成都灯效方案及统一的安全后处理。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from analysis_engine import AnalysisFrame

RGBCW = tuple[int, int, int, int, int]

NORMAL_SCHEMES = ("pitch-aurora", "audio-lantern", "narrative")
LIVE_SCHEMES = ("stage-breath", "live-pulse", "lyric-duotone")
ALL_SCHEMES = NORMAL_SCHEMES + LIVE_SCHEMES
SCHEME_META = {
    "pitch-aurora": {"name": "音高极光", "version": "普通版", "description": "琥珀→青→蓝紫，密度与音符活动增强"},
    "audio-lantern": {"name": "音频灯笼", "version": "普通版", "description": "暖白、琥珀、红橙随节奏起伏"},
    "narrative": {"name": "章节叙事", "version": "普通版", "description": "按章节、重复段、间奏和尾奏慢变"},
    "stage-breath": {"name": "舞台呼吸", "version": "Live版", "description": "暖白与琥珀随歌词句呼吸"},
    "live-pulse": {"name": "现场脉冲", "version": "Live版", "description": "红橙与洋红响应稀疏节拍峰值"},
    "lyric-duotone": {"name": "歌词双色", "version": "Live版", "description": "演唱靛蓝/青，间奏暖白/琥珀"},
}


@dataclass(frozen=True)
class LightingResult:
    rgbcw: RGBCW
    signal: str

    def to_dict(self) -> dict[str, object]:
        return {"rgbcw": list(self.rgbcw), "signal": self.signal}


def schemes_for(has_notes: bool) -> tuple[str, ...]:
    return NORMAL_SCHEMES if has_notes else LIVE_SCHEMES


def validate_scheme(scheme: str, has_notes: bool) -> None:
    allowed = schemes_for(has_notes)
    if scheme not in allowed:
        version = "普通版（有音高）" if has_notes else "Live 版（无音高）"
        raise ValueError(f"方案 {scheme!r} 不适用于{version}；可选：{', '.join(allowed)}")


def _gradient(value: float, stops: tuple[tuple[float, float, float], ...]) -> tuple[float, float, float]:
    position = max(0.0, min(1.0, value)) * (len(stops) - 1)
    left = min(int(position), len(stops) - 2)
    amount = position - left
    return tuple(stops[left][i] * (1 - amount) + stops[left + 1][i] * amount for i in range(3))


class LightingEngine:
    """无内部时钟的可测试计算器；前一帧作为显式参数传入。"""

    def compute(
        self,
        frame: AnalysisFrame,
        scheme: str,
        *,
        has_notes: bool,
        brightness: float = 1.0,
        previous: RGBCW | None = None,
    ) -> LightingResult:
        validate_scheme(scheme, has_notes)
        calculators: dict[str, Callable[[AnalysisFrame], tuple[tuple[float, ...], str]]] = {
            "pitch-aurora": self._pitch_aurora,
            "audio-lantern": self._audio_lantern,
            "narrative": self._narrative,
            "stage-breath": self._stage_breath,
            "live-pulse": self._live_pulse,
            "lyric-duotone": self._lyric_duotone,
        }
        channels, signal = calculators[scheme](frame)
        limited = self._limit(channels, brightness, previous, frame.onset)
        return LightingResult(limited, signal)

    @staticmethod
    def _limit(
        channels: tuple[float, ...],
        brightness: float,
        previous: RGBCW | None,
        onset: float,
    ) -> RGBCW:
        brightness = max(0.0, min(1.0, float(brightness)))
        values = [max(0.0, min(1.0, float(value))) * 255.0 * brightness for value in channels]
        # 五通道总功率软上限，避免 RGB 与双白同时满载。
        power_limit = 510.0 * brightness
        total = sum(values)
        if total > power_limit > 0:
            values = [value * power_limit / total for value in values]
        # 平时柔和追随；强 onset 允许明确跃迁，但仍限制单帧突变。
        if previous is not None:
            max_step = 24.0 + 56.0 * max(0.0, min(1.0, onset))
            values = [
                max(old - max_step, min(old + max_step, value))
                for old, value in zip(previous, values)
            ]
        return tuple(int(round(max(0.0, min(255.0, value)))) for value in values)  # type: ignore[return-value]

    @staticmethod
    def _pitch_aurora(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        r, g, b = _gradient(
            f.smooth_pitch,
            ((1.00, 0.48, 0.05), (0.06, 0.88, 0.76), (0.34, 0.18, 0.94)),
        )
        energy = 0.18 + 0.42 * f.rms + 0.25 * f.note_density + 0.15 * f.note_active
        return (
            r * energy, g * energy, b * energy,
            0.18 * f.note_active * (0.4 + f.note_density), 0.08 * (1.0 - f.note_active),
        ), "实际音域平滑音高驱动琥珀→青→蓝紫；5秒音符密度和当前音符共同增强"

    @staticmethod
    def _audio_lantern(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        pulse = 0.22 + 0.46 * f.rms + 0.22 * f.onset + 0.10 * f.bass_ratio
        return (
            pulse, pulse * (0.12 + 0.23 * (1.0 - f.bass_ratio)), 0.01,
            0.04, 0.35 * (1.0 - f.onset) + 0.18 * f.rms,
        ), "RMS控制暖白灯笼呼吸；低频压向红橙，稀疏onset打出琥珀亮点"

    @staticmethod
    def _narrative(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        if f.outro:
            return (0.10, 0.03, 0.18, 0.03, 0.28 * (1.0 - f.song_progress)), "尾奏：蓝紫退场并缓慢熄向暖白"
        if f.interlude:
            return (0.22, 0.09, 0.03, 0.04, 0.38 + 0.12 * f.rms), "间奏：暖白与低饱和琥珀留出呼吸"
        chapter = min(3, int(f.song_progress * 4))
        chapter_colors = (
            (0.12, 0.24, 0.48),
            (0.05, 0.42, 0.38),
            (0.48, 0.20, 0.06),
            (0.40, 0.08, 0.32),
        )
        r, g, b = chapter_colors[chapter]
        lift = 0.72 + 0.20 * f.repeat_strength + 0.08 * min(f.repeat_count, 2)
        return (
            r * lift, g * lift, b * lift, 0.10 * f.note_density,
            0.12 + 0.18 * (1.0 - f.song_progress),
        ), f"章节{chapter + 1}慢变；重复段第{max(1, f.repeat_count)}次按强度提亮"

    @staticmethod
    def _stage_breath(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        phrase = f.lyric_active * (0.55 + 0.45 * (1.0 - abs(2.0 * f.line_phase - 1.0)))
        breath = 0.18 + 0.40 * phrase + 0.22 * f.rms
        return (0.62 * breath, 0.20 * breath, 0.01, 0.08, 0.55 * breath), "歌词句首尾收、中段亮的呼吸包络；全程暖白/琥珀"

    @staticmethod
    def _live_pulse(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        hit = f.onset
        bed = 0.16 + 0.24 * f.rms
        return (
            bed + 0.62 * hit, 0.035, 0.12 + 0.48 * hit + 0.12 * f.rms, 0.02, 0.08,
        ), "红橙/洋红底色响应经局部峰值与500ms冷却后的onset（每秒最多2次）"

    @staticmethod
    def _lyric_duotone(f: AnalysisFrame) -> tuple[tuple[float, ...], str]:
        if not f.lyric_active:
            return (0.34, 0.12, 0.01, 0.04, 0.42), "无唱词/间奏：暖白与琥珀"
        repeat_lift = 1.0 + (0.22 if f.repeat_count >= 2 else 0.0) * max(0.5, f.repeat_strength)
        phase = f.line_phase
        return (
            0.06, (0.28 + 0.48 * phase) * repeat_lift,
            (0.62 - 0.24 * phase) * repeat_lift, 0.12 * repeat_lift, 0.02,
        ), f"演唱靛蓝→青双色；重复段第{max(1, f.repeat_count)}次提亮"
