"""SS LED 长连接控制器；Bleak 缺失时以可诊断状态降级。"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import os
import re
import sys
from typing import Any

from vendor.ssled_protocol import (
    CHARACTERISTIC_UUID,
    Command,
    decode_frame,
    parse_handshake_route,
    parse_rgb,
    query,
    set_rgb,
)

try:
    from bleak import BleakClient, BleakScanner
    if sys.platform == "win32":
        # 本原型没有 Windows GUI 消息泵；若某个已导入模块把主线程隐式设成 STA，
        # Bleak 会报“Windows GUI callbacks are not working”。按 Bleak 官方建议
        # 尽早撤销 STA，让首次 WinRT 调用在当前 asyncio 线程初始化为 MTA。
        from bleak.backends.winrt.util import uninitialize_sta
        uninitialize_sta()
    else:
        uninitialize_sta = None
except ImportError:  # BLE 是可选能力，预览和音频仍可工作。
    BleakClient = BleakScanner = None  # type: ignore[assignment]
    uninitialize_sta = None


class FixtureSession:
    """从 ssled 工具整理出的最小会话：通知、查询、带 ACK 写入。"""

    def __init__(self, address: str, disconnected_callback=None) -> None:
        if BleakClient is None:
            raise RuntimeError("未安装 bleak，BLE 功能不可用")
        self.address = address
        self.notifications: asyncio.Queue[bytes] = asyncio.Queue()
        self.client = BleakClient(
            address, timeout=20, disconnected_callback=disconnected_callback
        )
        self.write_with_response = True
        self.route = (0, 0, 0)

    async def connect(self) -> None:
        await self.client.connect()
        characteristic = self.client.services.get_characteristic(CHARACTERISTIC_UUID)
        if characteristic is None:
            raise RuntimeError(f"灯具未提供特征 {CHARACTERISTIC_UUID}")
        properties = set(characteristic.properties)
        if not ({"write", "write-without-response"} & properties):
            raise RuntimeError("FFE1 不可写")
        self.write_with_response = "write" in properties
        if {"notify", "indicate"} & properties:
            await self.client.start_notify(CHARACTERISTIC_UUID, self._on_notify)

    def _on_notify(self, _: object, data: bytearray) -> None:
        self.notifications.put_nowait(bytes(data))

    async def disconnect(self) -> None:
        if self.client.is_connected:
            with suppress(Exception):
                await self.client.stop_notify(CHARACTERISTIC_UUID)
            await self.client.disconnect()

    async def _write(self, packet: bytes) -> None:
        await self.client.write_gatt_char(
            CHARACTERISTIC_UUID, packet, response=self.write_with_response
        )
        # 原 ssled APK/探针使用 200ms 发送间隔，避免灯具 GATT 队列过载。
        await asyncio.sleep(0.20)

    def apply_handshake(self, packet: bytes) -> None:
        self.route = parse_handshake_route(decode_frame(packet))

    def rgb_packet(self, rgbcw: tuple[int, int, int, int, int]) -> bytes:
        adjust_type, channel, group = self.route
        return set_rgb(
            *rgbcw, adjust_type=adjust_type, channel=channel, group=group
        )

    async def wait_for(self, command: Command, timeout: float = 1.2) -> bytes | None:
        deadline = asyncio.get_running_loop().time() + timeout
        while deadline > asyncio.get_running_loop().time():
            try:
                packet = await asyncio.wait_for(
                    self.notifications.get(), deadline - asyncio.get_running_loop().time()
                )
                frame = decode_frame(packet)
            except (asyncio.TimeoutError, ValueError):
                return None
            if frame.command == command and frame.checksum_valid is not False:
                return packet
        return None

    async def request(
        self, command: Command, retries: int = 3, timeout: float = 2.0
    ) -> bytes | None:
        """查询也做有限重试；T20 偶尔会吞掉连接后的第一条通知。"""
        for attempt in range(retries):
            self._drain_notifications()
            await self._write(query(command))
            response = await self.wait_for(command, timeout)
            if response is not None:
                return response
            if attempt + 1 < retries:
                await asyncio.sleep(0.5)
        return None

    async def write_confirmed(self, packet: bytes, retries: int = 3) -> None:
        for attempt in range(retries):
            self._drain_notifications()
            await self._write(packet)
            ack = await self.wait_for(Command.SET_RGB)
            if ack is not None:
                frame = decode_frame(ack)
                if not frame.data or frame.data[0] == 1:
                    return
                raise RuntimeError("灯具拒绝 SET_RGB")
            if attempt + 1 < retries:
                await asyncio.sleep(0.25)
        raise TimeoutError("SET_RGB 连续 3 次未收到 ACK")

    def _drain_notifications(self) -> None:
        while not self.notifications.empty():
            with suppress(asyncio.QueueEmpty):
                self.notifications.get_nowait()


class LedController:
    def __init__(self, address: str | None = None, send_hz: float = 3.0) -> None:
        self.address = address or os.getenv("SSLED_BLE_ADDRESS")
        self.send_hz = max(2.0, min(4.0, send_hz))
        self.enabled = False
        self.status = "unavailable" if BleakClient is None else "disconnected"
        self.error: str | None = "未安装 bleak" if BleakClient is None else None
        self.original_rgbcw: tuple[int, int, int, int, int] | None = None
        self.last_rgbcw: tuple[int, int, int, int, int] | None = None
        self._session: FixtureSession | None = None
        self._pending_session: FixtureSession | None = None
        self._target: asyncio.Queue[tuple[int, int, int, int, int]] = asyncio.Queue(maxsize=1)
        self._worker: asyncio.Task[None] | None = None
        self._reconnect: asyncio.Task[None] | None = None
        self._closing = False
        self._manual_disconnect = False
        self._io_lock = asyncio.Lock()

    async def start(self) -> None:
        # player_core/sounddevice 等后续导入仍可能重新初始化 COM；lifespan 已在
        # uvicorn 的最终事件循环线程。部分依赖会嵌套初始化 STA，多次
        # CoInitialize 需要对应次数的 CoUninitialize，故有限循环清理计数。
        if uninitialize_sta is not None:
            for _ in range(8):
                uninitialize_sta()
        if self._worker is None:
            self._worker = asyncio.create_task(self._send_loop(), name="ssled-send")

    async def scan(self, timeout: float = 5.0) -> list[dict[str, Any]]:
        if BleakScanner is None:
            raise RuntimeError("未安装 bleak，无法扫描 BLE")
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
        result: list[dict[str, Any]] = []
        for device, advertisement in found.values():
            name = device.name or advertisement.local_name or ""
            if re.search(r"(RGB|ST|SS.?LED)", name, re.IGNORECASE):
                result.append({
                    "address": device.address,
                    "name": name,
                    "rssi": advertisement.rssi,
                })
        return result

    async def connect(self, address: str | None = None) -> None:
        if BleakClient is None:
            raise RuntimeError("未安装 bleak，BLE 功能不可用")
        if address and address != self.address:
            self._manual_disconnect = True
            await self._drop_session()
            self._manual_disconnect = False
            self.address = address
            self.original_rgbcw = None
            self.last_rgbcw = None
        elif address:
            self.address = address
        if not self.address:
            raise ValueError("未配置 BLE 地址，请先扫描或设置 SSLED_BLE_ADDRESS")
        self._manual_disconnect = False
        async with self._io_lock:
            if self._session and self._session.client.is_connected:
                return
            self.status, self.error = "connecting", None
            session = FixtureSession(self.address, self._on_disconnected)
            self._pending_session = session
            try:
                await session.connect()
                # 刚建立 GATT 后先留出短暂稳定期；完整 3 秒写入预热仍在原色查询之后。
                await asyncio.sleep(0.8)
                handshake = await session.request(Command.HANDSHAKE)
                if handshake is None:
                    raise TimeoutError("灯具握手超时")
                session.apply_handshake(handshake)
                rgb_packet = await session.request(Command.QUERY_RGB)
                if rgb_packet is None:
                    raise TimeoutError("查询灯具原 RGB 超时")
                original = parse_rgb(decode_frame(rgb_packet))
                self._session = session
                # 同一地址自动重连时查询值可能已是灯效色，绝不能覆盖首次人工连接原色。
                if self.original_rgbcw is None:
                    self.original_rgbcw = original
                self.status = "warming"
                # 先让 Windows BLE 链路稳定约 3 秒，再做一次带 ACK 的确认写。
                await asyncio.sleep(3.0)
                await session.write_confirmed(session.rgb_packet(self.original_rgbcw))
                self.status = "connected"
            except Exception as exc:
                await session.disconnect()
                self.status, self.error = "error", str(exc)
                raise
            finally:
                self._pending_session = None

    def _on_disconnected(self, client: object) -> None:
        expected = self._session or self._pending_session
        if expected is not None and expected.client is not client:
            return
        self.status = "disconnected"
        if self._session is not None and self._session.client is client:
            self._session = None
        if self.enabled and not self._closing and not self._manual_disconnect:
            self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        if self._reconnect is None or self._reconnect.done():
            self._reconnect = asyncio.create_task(self._reconnect_loop(), name="ssled-reconnect")

    async def _reconnect_loop(self) -> None:
        delay = 1.0
        while self.enabled and not self._closing and not self._manual_disconnect:
            self.status = "reconnecting"
            await asyncio.sleep(delay)
            try:
                await self.connect()
                return
            except Exception as exc:
                self.error = str(exc)
                delay = min(30.0, delay * 2.0)

    async def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if self.enabled and not self._session and self.address:
            try:
                await self.connect()
            except Exception:
                self._schedule_reconnect()
                raise
        if not self.enabled:
            await self.restore()

    def submit(self, rgbcw: tuple[int, int, int, int, int]) -> None:
        """队列只保留最新目标，2~4Hz 发送者自然丢弃旧帧。"""
        if not self.enabled:
            return
        if self._target.full():
            with suppress(asyncio.QueueEmpty):
                self._target.get_nowait()
        self._target.put_nowait(rgbcw)

    async def _send_loop(self) -> None:
        interval = 1.0 / self.send_hz
        while not self._closing:
            target = await self._target.get()
            while not self._target.empty():
                target = self._target.get_nowait()
            if self.enabled and self._session:
                try:
                    async with self._io_lock:
                        await self._session.write_confirmed(self._session.rgb_packet(target))
                    self.last_rgbcw = target
                    self.status, self.error = "connected", None
                except Exception as exc:
                    self.status, self.error = "error", str(exc)
                    await self._drop_session()
                    self._schedule_reconnect()
            await asyncio.sleep(interval)

    async def restore(self) -> None:
        if self._session and self.original_rgbcw is not None:
            try:
                async with self._io_lock:
                    await self._session.write_confirmed(
                        self._session.rgb_packet(self.original_rgbcw)
                    )
                self.last_rgbcw = self.original_rgbcw
            except Exception as exc:
                self.status, self.error = "error", f"恢复原色失败：{exc}"

    async def disconnect(self, restore: bool = True) -> None:
        self._manual_disconnect = True
        self.enabled = False
        if restore:
            await self.restore()
        await self._drop_session()
        self.status = "disconnected" if BleakClient is not None else "unavailable"

    async def _drop_session(self) -> None:
        session, self._session = self._session, None
        if session:
            await session.disconnect()

    def state(self) -> dict[str, Any]:
        return {
            "available": BleakClient is not None,
            "address": self.address,
            "enabled": self.enabled,
            "status": self.status,
            "error": self.error,
            "original_rgbcw": list(self.original_rgbcw) if self.original_rgbcw else None,
            "last_rgbcw": list(self.last_rgbcw) if self.last_rgbcw else None,
        }

    async def shutdown(self) -> None:
        self._closing = True
        self.enabled = False
        if self._reconnect:
            self._reconnect.cancel()
        await self.restore()
        await self._drop_session()
        if self._worker:
            self._worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker
