"""“成都灯效对比原型”独立 FastAPI 后端，默认监听 8770。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from led_controller import LedController
from lighting_engine import (
    ALL_SCHEMES, SCHEME_META, LightingEngine, schemes_for, validate_scheme,
)
from player_core import PlayerCore, SONGS

PORT = int(os.getenv("KARAOKE_LED_PORT", "8770"))
STATIC_DIR = Path(__file__).with_name("static")

player = PlayerCore()
led = LedController()
lighting = LightingEngine()
clients: set[WebSocket] = set()
scheme: str | None = None
brightness = 0.75
preview_rgbcw = (0, 0, 0, 0, 0)
preview_signal = "尚未加载歌曲"
background_tasks: list[asyncio.Task[None]] = []
smoothing_epoch = 0


def needs_smoothing_reset(
    previous_key: tuple[str | None, str | None] | None,
    current_key: tuple[str | None, str | None],
    last_position_ms: float | None,
    current_position_ms: float,
    epoch_changed: bool = False,
) -> bool:
    """歌曲/方案切换或播放头明显跳变时，不沿用上一帧灯色。"""
    if epoch_changed or previous_key != current_key or last_position_ms is None:
        return True
    return current_position_ms < last_position_ms - 500 or current_position_ms > last_position_ms + 1500


def song_options() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for mid, item in SONGS.items():
        has_notes = item["version"] == "normal"
        result[mid] = {
            **item,
            "name": "普通版（有音高）" if has_notes else "Live版（无音高）",
            "schemes": [
                {"id": scheme_id, **SCHEME_META[scheme_id]}
                for scheme_id in schemes_for(has_notes)
            ],
        }
    return result


def current_state() -> dict[str, Any]:
    frame = player.frame_at()
    return {
        "type": "state",
        "player": player.state(),
        "songs": song_options(),
        "schemes": [{"id": item, **SCHEME_META[item]} for item in ALL_SCHEMES],
        "scheme": scheme,
        "brightness": brightness,
        "preview": {
            "rgbcw": list(preview_rgbcw),
            "signal": preview_signal,
            "features": frame.to_dict() if frame else None,
        },
        "ble": led.state(),
    }


async def broadcast_state() -> None:
    if not clients:
        return
    message = json.dumps(current_state(), ensure_ascii=False)
    stale: list[WebSocket] = []
    for websocket in tuple(clients):
        try:
            await websocket.send_text(message)
        except Exception:
            stale.append(websocket)
    for websocket in stale:
        clients.discard(websocket)


async def render_loop() -> None:
    global preview_rgbcw, preview_signal
    previous = None
    previous_key = None
    last_position = None
    seen_epoch = smoothing_epoch
    while True:
        frame = player.frame_at()
        position = player.position_ms
        key = (player.mid, scheme)
        if needs_smoothing_reset(
            previous_key, key, last_position, position, seen_epoch != smoothing_epoch
        ):
            previous = None
        seen_epoch = smoothing_epoch
        previous_key, last_position = key, position
        if player.song is None:
            preview_rgbcw, preview_signal = (0, 0, 0, 0, 0), "尚未加载歌曲"
            previous = None
        elif player.stopped:
            preview_rgbcw = led.original_rgbcw or (0, 0, 0, 0, 0)
            preview_signal = "已停止；灯具恢复首次连接时原色"
            previous = None
        elif frame is not None and scheme is not None:
            result = lighting.compute(
                frame,
                scheme,
                has_notes=bool(player.song.notes),
                brightness=brightness,
                previous=previous,
            )
            preview_rgbcw, preview_signal = result.rgbcw, result.signal
            previous = result.rgbcw
            # 灯具断开/禁用不影响 preview 计算和广播。
            led.submit(result.rgbcw)
        await broadcast_state()
        await asyncio.sleep(0.25)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await led.start()
    background_tasks.append(asyncio.create_task(render_loop(), name="lighting-render"))
    try:
        yield
    finally:
        for task in background_tasks:
            task.cancel()
        for task in background_tasks:
            with suppress(asyncio.CancelledError):
                await task
        player.close()
        await led.shutdown()


app = FastAPI(title="成都灯效对比原型", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR), check_dir=False), name="static")


@app.get("/")
async def index():
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    return JSONResponse({"name": app.title, "ws": "/ws", "status": "前端静态文件尚未放入"})


def _command(message: dict[str, Any]) -> tuple[str, Any]:
    command = message.get("type", message.get("cmd"))
    if not isinstance(command, str):
        raise ValueError("消息缺少字符串 type/cmd")
    value = message.get("value")
    return command, value


async def handle_command(message: dict[str, Any]) -> None:
    global scheme, brightness, smoothing_epoch
    command, value = _command(message)
    if command == "load":
        mid = str(value if value is not None else message.get("mid", ""))
        scheme = None
        # 解密/FFT 放工作线程；ROUTIST 的 WASAPI 流必须回到服务主线程创建，
        # 否则 PortAudio 会报 WdmSyncIoctl -9999。
        player.unload()
        prepared = await asyncio.to_thread(player.prepare, mid)
        player.apply_prepared(prepared)
        scheme = str(SONGS[mid]["default_scheme"])
        smoothing_epoch += 1
    elif command == "play":
        player.play()
    elif command == "pause":
        player.pause()
    elif command == "stop":
        player.stop()
        smoothing_epoch += 1
        await led.set_enabled(False)
    elif command == "seek":
        position = value if value is not None else message.get("position_ms")
        player.seek(int(position))
        smoothing_epoch += 1
    elif command == "scheme":
        if player.song is None:
            raise RuntimeError("请先加载歌曲再选择方案")
        candidate = str(value if value is not None else message.get("scheme", ""))
        validate_scheme(candidate, bool(player.song.notes))
        scheme = candidate
        smoothing_epoch += 1
    elif command == "led_enabled":
        enabled = bool(value if value is not None else message.get("enabled", False))
        await led.set_enabled(enabled)
    elif command == "brightness":
        raw = float(value if value is not None else message.get("brightness"))
        if raw > 1.0:
            raw /= 100.0
        brightness = max(0.0, min(1.0, raw))
    elif command == "ble_scan":
        # 扫描结果由调用者单独接收，避免给其他客户端塞一次性响应。
        return
    elif command == "ble_connect":
        address = value if value is not None else message.get("address")
        await led.connect(str(address) if address else None)
    elif command == "ble_disconnect":
        await led.disconnect(restore=True)
    elif command == "restore":
        await led.set_enabled(False)
    else:
        raise ValueError(f"未知命令：{command}")


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    clients.add(websocket)
    await websocket.send_json(current_state())
    try:
        while True:
            message = await websocket.receive_json()
            try:
                command, _ = _command(message)
                if command == "ble_scan":
                    timeout = float(message.get("timeout", 5.0))
                    devices = await led.scan(max(1.0, min(15.0, timeout)))
                    await websocket.send_json({"type": "ble_scan_result", "devices": devices})
                else:
                    await handle_command(message)
                await websocket.send_json({"type": "ok", "command": command})
                await broadcast_state()
            except Exception as exc:
                await websocket.send_json({
                    "type": "error",
                    "command": message.get("type", message.get("cmd")),
                    "error": str(exc),
                })
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(websocket)


if __name__ == "__main__":
    uvicorn.run("server:app", host="127.0.0.1", port=PORT, reload=False)
