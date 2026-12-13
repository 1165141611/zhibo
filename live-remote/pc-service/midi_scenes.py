"""Studio One 的 Mackie 静音映射。换端口、重连、归位均不发送试探音符。"""

import threading

import config
import winmm_midi


_VOICES = ("chat", "wet", "dry", "horn")
_LEGACY_ROUTE = ["loopmidi port", 1, [3, 4, 5, 6]]


def _route(settings):
    # 回传口只观察静音状态，单独切换它不改变输出目标。
    return [settings.midi_out.casefold(), settings.midi_channel, list(settings.tracks)]


def _open_port(port, name, *args):
    try:
        return port.open_by_name(name, *args)
    except OSError as exc:
        print(f"[MIDI] 打开端口「{name}」失败：{exc}")
        port.close()
        return None


class MidiScenes:
    def __init__(self, state, post_feedback):
        self.state = state
        self._post_feedback = post_feedback
        self._lock = threading.Lock()
        self._reconnect_lock = threading.Lock()
        self._out = self._in = None
        self._route = None
        self._muted = {}
        self._needs_reset = False

    def _configure(self, settings):
        self._route = _route(settings)
        self._channel = settings.midi_channel - 1
        self._notes = dict(zip(_VOICES, (15 + track for track in settings.tracks), strict=True))
        self._muted = dict.fromkeys(self._notes.values(), False)
        self.state["scene"] = None

    @property
    def feedback_connected(self):
        with self._lock:
            return self._in is not None and self.state["studio_connected"]

    def _scene(self):
        active = [name for name, note in self._notes.items() if not self._muted[note]]
        if len(active) > 1:
            return None
        voice = active[0] if active else None
        return next((i for i, scene in config.SCENES.items() if scene["active"] == voice), None)

    def restore(self, settings, data):
        """旧版本仅有一套固定输出映射。改了映射或缺失部分静音记录时整组舍弃。"""
        with self._lock:
            self._configure(settings)
            self._needs_reset = data.get("midi_needs_reset") is True
            muted = data.get("mute_state")
            if (self._route == data.get("midi_route", _LEGACY_ROUTE)
                    and isinstance(muted, dict)
                    and all(type(muted.get(str(note))) is bool for note in self._muted)):
                self._muted = {note: muted[str(note)] for note in self._muted}
                self.state["scene"] = self._scene()

    def snapshot(self):
        with self._lock:
            return {
                "midi_route": self._route,
                "midi_needs_reset": self._needs_reset,
                "scene": self.state["scene"],
                "mute_state": {str(k): v for k, v in self._muted.items()},
            }

    @property
    def needs_reset(self):
        with self._lock:
            return self._needs_reset

    def reset(self, *, require_confirmation=False):
        with self._lock:
            self._needs_reset = require_confirmation
            self._muted = dict.fromkeys(self._muted, False)
            self.state["scene"] = None

    def _detach_ports(self):
        # 先让已排队的回传失效，再关驱动。切换到插件模式时保留原 MIDI 记录。
        with self._lock:
            old_in, old_out = self._in, self._out
            self._in = self._out = None
            self.state["studio_connected"] = False
        if old_in:
            old_in.close()
        if old_out:
            old_out.close()

    def disconnect(self):
        with self._reconnect_lock:
            self._detach_ports()

    def reconnect(self, settings):
        """在工作线程重连。枚举和开关端口期间不阻塞快照或网络指令。"""
        with self._reconnect_lock:
            self._detach_ports()
            with self._lock:
                self.state["scene"] = None
                if self._route != _route(settings):
                    self._configure(settings)
            if not settings.midi_out:
                return []

            out = winmm_midi.MidiOut()
            if not _open_port(out, settings.midi_out):
                return [f"MIDI 发送端口「{settings.midi_out}」不可用或重名，请检查后重连。"]

            warnings = []
            feedback = None
            if settings.midi_in:
                feedback = winmm_midi.MidiIn()
                channel, notes = self._channel, self._notes.values()

                def receive(status, note, velocity):
                    # WinMM 回调只投递消息，不在驱动线程中加锁、读写文件或再次调用 WinMM。
                    if status == (0x90 | channel) and note in notes:
                        self._post_feedback(feedback, note, velocity > 0)

                if (settings.midi_in.casefold() == settings.midi_out.casefold()
                        or not _open_port(feedback, settings.midi_in, receive)):
                    warnings.append(f"MIDI 回传端口「{settings.midi_in}」不可用，暂用本地静音记录。")
                    feedback = None

            with self._lock:
                self._out, self._in = out, feedback
                self.state.update(studio_connected=True, scene=self._scene())
            return warnings

    def feedback(self, sender, note, muted):
        with self._lock:
            if (not self.state["studio_connected"] or sender is not self._in
                    or sender is None or self._muted.get(note) == muted):
                return False
            self._muted[note] = muted
            self.state["scene"] = self._scene()
            return True

    def send(self, settings, scene_id):
        """只发送需要翻转的轨道。失败时停止本次切换，不向其它输出重试。"""
        scene = config.SCENES.get(scene_id)
        with self._lock:
            if (self._needs_reset or not self.state["studio_connected"] or not scene
                    or self._route != _route(settings)):
                return False
            try:
                for name, note in self._notes.items():
                    muted = name != scene["active"]
                    if self._muted[note] == muted:
                        continue
                    if not self._out.note_on(note, 127, self._channel):
                        raise OSError("按下失败")
                    # Mackie 在按下时翻转，即使随后端口断开也应保留已成功的切换。
                    self._muted[note] = muted
                    if not self._out.note_on(note, 0, self._channel):
                        raise OSError("松开失败")
                self.state["scene"] = scene_id
                return True
            except Exception as exc:
                self.state.update(studio_connected=False, scene=None)
                print(f"[MIDI] 发送失败，请检查端口后重连并归位：{exc}")
                return False
