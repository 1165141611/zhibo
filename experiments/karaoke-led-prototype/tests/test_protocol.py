"""SS LED 协议纯单元测试，不访问蓝牙。"""
from vendor.ssled_protocol import (
    Command,
    build_frame,
    checksum,
    decode_frame,
    parse_handshake_route,
    query,
    set_rgb,
)
from led_controller import FixtureSession


def test_query_frame_and_checksum():
    packet = query(Command.HANDSHAKE)
    assert packet == bytes((0xFA, 0x01, 0x01, 0x8A))
    decoded = decode_frame(packet)
    assert decoded.command == Command.HANDSHAKE
    assert decoded.checksum_valid is True


def test_rgb_frame_layout():
    packet = set_rgb(1, 2, 3, 4, 5, channel=6, group=7)
    decoded = decode_frame(packet)
    assert decoded.command == Command.SET_RGB
    assert decoded.data == bytes((0, 6, 7, 1, 2, 3, 4, 5))
    assert packet[-2] == checksum(packet[1:-2])


def test_bad_checksum_is_reported():
    packet = bytearray(build_frame((Command.QUERY_RGB,)))
    packet[-2] ^= 0xFF
    assert decode_frame(packet).checksum_valid is False


def test_handshake_route_is_used_for_rgb():
    # data[0] 是能力位，data[1:3] 才是 channel/group。
    handshake = build_frame((Command.HANDSHAKE, 0xA0, 6, 7, 0, 8, 1))
    assert parse_handshake_route(decode_frame(handshake)) == (0, 6, 7)
    session = object.__new__(FixtureSession)
    session.route = (0, 6, 7)
    decoded = decode_frame(session.rgb_packet((1, 2, 3, 4, 5)))
    assert decoded.data[:3] == bytes((0, 6, 7))
