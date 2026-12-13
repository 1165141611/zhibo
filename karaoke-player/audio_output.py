"""伴奏与试听共用的 Windows 输出选择。托盘读取常量时无需初始化 PortAudio。"""
import re


LEGACY_OUTPUT = "PLAYBACK 1/2 (ROUTIST R2)"


def is_monitor_output(name):
    """原声卡 3/4 是人声监听，Windows 重新插拔后有时会给设备名加编号。"""
    return bool(re.fullmatch(r"PLAYBACK\s+3/4\s*\((?:\d+-\s*)?ROUTIST R2\)",
                             (name or "").strip(), re.IGNORECASE))


def _outputs():
    import sounddevice as sd

    for api in sd.query_hostapis():
        if api["name"] == "Windows WASAPI":
            devices = sd.query_devices()
            outputs = {i: devices[i]["name"] for i in api["devices"]
                       if devices[i]["max_output_channels"] > 0}
            return outputs, api["default_output_device"]
    return {}, -1


def wasapi_outputs():
    outputs, default = _outputs()
    return list(outputs.values()), outputs.get(default, "")


def resolve_output(output_name):
    """None 自动优先旧声卡，空字符串用系统默认，其他值必须唯一精确匹配。"""
    outputs, default = _outputs()
    target = LEGACY_OUTPUT if output_name is None else output_name
    matches = [i for i, name in outputs.items() if name.casefold() == target.casefold()]
    if target and len(matches) > 1:
        raise ValueError(f"有多个同名输出，请在 Windows 中重命名后重选（{target}）")
    if target and matches:
        index = matches[0]
    elif output_name:
        raise ValueError(f"设备未连接，请在托盘设置中重选输出（{target}）")
    else:
        index = default
        if index not in outputs:
            raise ValueError("找不到默认播放设备，请在托盘设置中选择输出")
        if is_monitor_output(outputs[index]):
            raise ValueError("系统默认是 ROUTIST R2 监听通道 3/4，请在托盘设置中选择输出")
    return index, outputs[index]


def open_output(callback, output_name, *, device=None, **kwargs):
    """只在实际使用音频的进程里解析本次枚举的索引。保留独立 CLI 的 --device。"""
    import sounddevice as sd

    if device is None:
        device, name = resolve_output(output_name)
        # 让 Windows 共享模式转换到实际混音格式。歌词和 PCM 时钟仍统一使用 44.1 kHz。
        kwargs["extra_settings"] = sd.WasapiSettings(auto_convert=True)
    else:
        name = sd.query_devices(device, "output")["name"]
    stream = sd.OutputStream(device=device, callback=callback, channels=2, dtype="float32",
                             **kwargs)
    try:
        stream.start()
    except Exception:
        stream.close()
        raise
    return stream, name


if __name__ == "__main__":
    import json
    print(json.dumps(wasapi_outputs()))
