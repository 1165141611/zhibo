"""SS LED 灯具的最小 BLE 应用层协议。

协议帧写入 FFE1：FA + payload + sum(payload) + 8A。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Iterable

FRAME_START = 0xFA
FRAME_END = 0x8A
SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHARACTERISTIC_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"


class Command(IntEnum):
    HANDSHAKE = 0x01
    QUERY_RGB = 0x04
    SET_RGB = 0x08


@dataclass(frozen=True)
class DecodedFrame:
    raw: bytes
    payload: bytes
    command: int
    data: bytes
    checksum: int | None
    checksum_valid: bool | None


def _byte(value: int, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} 必须是整数")
    if not 0 <= value <= 255:
        raise ValueError(f"{name} 必须在 0..255")
    return value


def checksum(payload: bytes | bytearray | Iterable[int]) -> int:
    return sum(payload) & 0xFF


def build_frame(payload: bytes | bytearray | Iterable[int]) -> bytes:
    body = bytes(payload)
    if not body:
        raise ValueError("payload 不能为空")
    return bytes((FRAME_START,)) + body + bytes((checksum(body), FRAME_END))


def decode_frame(raw: bytes | bytearray) -> DecodedFrame:
    packet = bytes(raw)
    if len(packet) < 4:
        raise ValueError("协议帧至少需要 4 字节")
    if packet[0] != FRAME_START or packet[-1] != FRAME_END:
        raise ValueError("协议帧首尾标记无效")
    payload = packet[1:-2]
    if not payload:
        raise ValueError("协议帧 payload 不能为空")
    actual = packet[-2]
    return DecodedFrame(
        raw=packet,
        payload=payload,
        command=payload[0],
        data=payload[1:],
        checksum=actual,
        checksum_valid=actual == checksum(payload),
    )


def query(command: Command | int) -> bytes:
    command_value = _byte(int(command), "command")
    if command_value not in (Command.HANDSHAKE, Command.QUERY_RGB):
        raise ValueError("原型只支持 HANDSHAKE 和 QUERY_RGB 查询")
    return build_frame((command_value,))


def set_rgb(
    red: int,
    green: int,
    blue: int,
    cool_white: int = 0,
    warm_white: int = 0,
    *,
    adjust_type: int = 0,
    channel: int = 0,
    group: int = 0,
) -> bytes:
    values = (
        Command.SET_RGB, adjust_type, channel, group,
        red, green, blue, cool_white, warm_white,
    )
    names = (
        "command", "adjust_type", "channel", "group",
        "red", "green", "blue", "cool_white", "warm_white",
    )
    return build_frame(_byte(int(value), name) for value, name in zip(values, names))


def parse_rgb(frame: DecodedFrame) -> tuple[int, int, int, int, int]:
    if frame.command != Command.QUERY_RGB or len(frame.data) < 5:
        raise ValueError("不是有效的 QUERY_RGB 响应")
    return tuple(frame.data[:5])  # type: ignore[return-value]


def parse_handshake_route(frame: DecodedFrame) -> tuple[int, int, int]:
    """解析 APK 使用的写入路由：adjust_type 固定 0，channel/group 来自握手。"""
    if frame.command != Command.HANDSHAKE or len(frame.data) < 3:
        raise ValueError("握手响应缺少 channel/group")
    return 0, frame.data[1], frame.data[2]
