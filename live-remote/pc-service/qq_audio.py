"""仅在服务的音量工作线程中访问 Core Audio。录音设备和系统总音量都不参与。"""
import time

from comtypes import CLSCTX_ALL, COMError, GUID, POINTER, cast
from pycaw.api.mmdeviceapi import PROPERTYKEY
from pycaw.constants import DEVICE_STATE, EDataFlow, STGM
from pycaw.pycaw import AudioUtilities, IAudioSessionControl2, IAudioSessionManager2, ISimpleAudioVolume


_FRIENDLY_NAME = PROPERTYKEY(GUID("{a45c254e-df1c-4efd-8020-67d146a850e0}"), 14)


def _render_devices():
    devices = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(
        EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value)
    for i in range(devices.GetCount()):
        try:
            yield devices.Item(i)
        except (COMError, OSError):
            continue  # 枚举期间热拔插


def _name(device):
    # GetAllDevices 会读取每个设备的全部属性。按名筛选只需要其中一个属性。
    store = device.OpenPropertyStore(STGM.STGM_READ.value)
    prop = store.GetValue(_FRIENDLY_NAME)
    try:
        return prop.GetValue() or ""
    finally:
        prop.clear()


def selected_devices(name):
    if not name:
        return list(_render_devices())
    matches = []
    for device in _render_devices():
        try:
            if _name(device).casefold() == name.casefold():
                matches.append(device)
        except (COMError, OSError):
            continue
    return matches if len(matches) == 1 else []


def session_volumes(name, is_owner):
    """自动模式优先正在播放的 QQ 会话。暂停期间保留可控的非活动会话。"""
    active, inactive = [], []
    for device in selected_devices(name):
        try:
            manager = cast(device.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None),
                           POINTER(IAudioSessionManager2))
            sessions = manager.GetSessionEnumerator()
            count = sessions.GetCount()
        except (COMError, OSError):
            continue
        for index in range(count):
            try:
                control = sessions.GetSession(index)
                pid = control.QueryInterface(IAudioSessionControl2).GetProcessId()
                if pid and is_owner(pid):
                    state = control.GetState()
                    if state in (0, 1):  # Inactive / Active，排除 Expired
                        (active if state else inactive).append(control.QueryInterface(ISimpleAudioVolume))
            except (COMError, OSError):
                continue
    return active or inactive


def mute_sessions(volumes):
    """只保护 QQ 的会话，保留用户原有的静音选择。"""
    changed = []
    for volume in volumes:
        try:
            if not volume.GetMute():
                volume.SetMute(True, None)
                changed.append(volume)
        except Exception:
            continue
    return changed


def restore_sessions(changed):
    for volume in changed:
        try:
            volume.SetMute(False, None)
        except Exception:
            continue


def pause_levels(volumes):
    """仅保留渐弱前有音量的会话，避免覆盖用户原有的零音量。"""
    levels = []
    for volume in volumes:
        try:
            level = volume.GetMasterVolume()
            if level > 0:
                levels.append((volume, level, volume.QueryInterface(IAudioSessionControl2)))
        except (COMError, OSError):
            continue
    return levels


def restore_paused_levels(levels):
    """等原会话停止输出后撤销渐弱，避免在暂停期间重启服务后把临时的 0 当成目标。"""
    for attempt in range(6):
        if not levels:
            break
        if attempt:
            time.sleep(0.08)
        waiting = []
        for volume, level, control in levels:
            try:
                state = control.GetState()
                if state == 1:
                    waiting.append((volume, level, control))
                elif state == 0 and volume.GetMasterVolume() == 0:
                    volume.SetMasterVolume(level, None)
            except (COMError, OSError):
                continue
        levels = waiting
