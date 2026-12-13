"""本机音频与路径偏好。启动时读取一次，保存成功后整体替换快照。"""
import json
import os
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path


SETTINGS_PATH = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "LiveRemote" / "settings.json"


@dataclass(frozen=True)
class Settings:
    player: str | None = None   # 自动兼容已有声卡；空字符串明确跟随系统默认
    preview: str = ""          # 试听与正式伴奏分开
    preview_volume: int = 40
    qq: str = ""               # 自动查找 QQ 音乐自己的播放会话
    midi_out: str = "loopMIDI Port"
    midi_in: str = ""
    midi_channel: int = 1
    tracks: tuple[int, ...] = (3, 4, 5, 6)  # 聊天、湿唱、干唱、喇叭
    library_dir: str = ""
    res_dir: str = ""
    adb_path: str = ""
    studio_mode: str = "midi"   # 旧版配置默认使用 MIDI，切换 VST3 时保留原有映射

    @property
    def paths(self):
        return self.library_dir, self.res_dir, self.adb_path

    def validate(self):
        if self.studio_mode not in ("midi", "vst3"):
            raise ValueError("Studio One 控制模式必须为 MIDI 或 VST3")
        for name in (self.preview, self.qq, self.midi_out, self.midi_in, *self.paths,
                     "" if self.player is None else self.player):
            if not isinstance(name, str) or any(c in name for c in "\n\r\0"):
                raise ValueError("设备名称或路径无效")
        if type(self.preview_volume) is not int or not 0 <= self.preview_volume <= 100:
            raise ValueError("试听音量应在 0 到 100 之间")
        if self.midi_out and self.midi_out.casefold() == self.midi_in.casefold():
            raise ValueError("请选择不同的 MIDI 发送端口和回传端口")
        if self.midi_in and not self.midi_out:
            raise ValueError("启用回传前，请先选择 MIDI 发送端口")
        if type(self.midi_channel) is not int or not 1 <= self.midi_channel <= 16:
            raise ValueError("MIDI 通道应在 1 到 16 之间")
        if (len(self.tracks) != 4 or any(type(t) is not int or not 1 <= t <= 8 for t in self.tracks)
                or len(set(self.tracks)) != 4):
            raise ValueError("四个人声场景需分别选择不同的轨道（1–8）")
        if any(path and not os.path.isabs(path) for path in self.paths):
            raise ValueError("请选择完整的本机路径")
        if self.adb_path and os.path.basename(self.adb_path).lower() != "adb.exe":
            raise ValueError("请选择 Android 平台工具中的 adb.exe")


def default_paths():
    """老机器沿用已有曲库；新机器无需 D 盘。"""
    music = Path.home() / "Music"
    library = Path(r"D:\KaraokeLibrary")
    res = Path(r"D:\WeSingCache\WeSingDL\Res")
    adb = Path(r"D:\scrcpy-win64-v3.3.1\adb.exe")
    return (str(library if library.is_dir() else music / "KaraokeLibrary"),
            str(res if res.is_dir() else music / "WeSingCache" / "WeSingDL" / "Res"),
            str(adb) if adb.is_file() else shutil.which("adb.exe") or "adb.exe")


def _check_directories(settings):
    library, res, _ = DEFAULT_PATHS
    library = Path(settings.library_dir or library).resolve()
    res = Path(settings.res_dir or res).resolve()
    if library == res or (library.exists() and res.exists() and library.samefile(res)):
        raise ValueError("永久曲库与全民 K 歌缓存不能使用同一目录")


def read_settings(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    if not isinstance(data, dict):
        raise ValueError("配置文件格式错误")
    if "tracks" in data:
        if not isinstance(data["tracks"], list):
            raise ValueError("轨道配置格式错误")
        data["tracks"] = tuple(data["tracks"])
    settings = Settings(**data)
    settings.validate()
    _check_directories(settings)
    return settings


DEFAULT_PATHS = default_paths()
load_error = ""
try:
    _current = read_settings(SETTINGS_PATH)
except (ValueError, TypeError, OSError) as exc:
    _current = Settings()
    load_error = f"本机配置读取失败，暂用默认设置。{exc}"


def current_settings():
    return _current


def save_settings(settings):
    """只由单实例设置窗口的保存任务调用。写盘失败不发布新设置。"""
    global _current, load_error
    settings.validate()
    _check_directories(settings)
    checks = (("曲库", os.path.isdir), ("全民 K 歌缓存", os.path.isdir), ("ADB 工具", os.path.isfile))
    for (name, exists), before, after in zip(checks, _current.paths, settings.paths):
        if after and before != after and not exists(after):
            raise ValueError(f"{name}路径不可用，请重新选择")
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=SETTINGS_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(asdict(settings), f, indent=2, ensure_ascii=False)
        os.replace(temporary, SETTINGS_PATH)
    finally:
        Path(temporary).unlink(missing_ok=True)
    _current = settings
    load_error = ""
