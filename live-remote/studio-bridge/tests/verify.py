"""动态载入发行版 VST3，使用模拟通道和独立会话测试。无需安装插件或启动 Studio One。"""
import argparse
import asyncio
import json
import mmap
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent / "pc-service"))
from studio_bridge import BridgeClient  # noqa: E402


def require(condition, message):
    if not condition:
        raise AssertionError(message)


async def check_service(client, command):
    """通过真实服务 WebSocket 路由和广播链路验证双向同步，不绑定网络端口。"""
    import audio_settings
    import server

    incoming, outgoing = asyncio.Queue(), asyncio.Queue()
    scope = {"type": "websocket", "path": "/ws", "headers": [], "query_string": b""}

    async def expect(scene):
        while True:
            message = await outgoing.get()
            require(message["type"] == "websocket.send", message)
            state = json.loads(message["text"])
            require(state["studio_mode"] == "vst3" and state["studio_connected"], state)
            if not state["studio_pending"] and state["scene"] == scene:
                require(state["studio_muted"] == list(client.poll().muted), "WebSocket 静音状态与宿主不一致")
                require(not state["studio_error"], state)
                return

    with patch.object(audio_settings, "_current", audio_settings.Settings(studio_mode="vst3")), \
            patch.object(server, "_bridge", client), patch.dict(server.STATE, bgm_vol=30), \
            patch.object(server, "_midi") as midi, patch.object(server, "_save_persist") as persist:
        await server._capture_loop()
        connection = asyncio.create_task(server.app(scope, incoming.get, outgoing.put))
        try:
            await incoming.put({"type": "websocket.connect"})
            require((await outgoing.get())["type"] == "websocket.accept", "WebSocket 握手失败")
            await expect(4)
            for scene in (5, 1, 2, 3, 4, 5):
                await incoming.put({"type": "websocket.receive",
                                    "text": json.dumps({"cmd": "scene", "id": scene})})
                await expect(scene)
                require(command()[0] == (14, 13, 11, 7, 15)[scene - 1], "服务与宿主状态不符")
            command("mute 0 0")
            await expect(1)
            command("mute 2 0")
            await expect(None)
            command("mute 0 1")
            await expect(3)
            command("mute 2 1")
            await expect(5)
            midi.send.assert_not_called()
            persist.assert_not_called()
        finally:
            await incoming.put({"type": "websocket.disconnect", "code": 1000})
            await server._release_bridge()
            await asyncio.wait_for(connection, 2)


def exercise(host, dll):
    # 只有测试子进程接收该标志。客户端也只访问以该进程 PID 命名的独立映射。
    child = subprocess.Popen(
        [str(host.resolve(strict=True)), str(dll.resolve(strict=True))],
        env={**os.environ, "LIVEREMOTE_BRIDGE_TEST": "1"},
        creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, text=True, encoding="utf-8",
    )
    session_name = rf"Local\LiveRemote.S1Bridge.Test.{child.pid}"
    client = BridgeClient(name=session_name)
    lines = queue.Queue()

    def read():
        for line in child.stdout:
            lines.put(line.strip())
        lines.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()

    def reply():
        try:
            line = lines.get(timeout=5)
        except queue.Empty as exc:
            raise RuntimeError("测试宿主未响应") from exc
        require(line, f"测试宿主异常退出，代码 {child.poll()}")
        return line

    def command(text="status"):
        child.stdin.write(text + "\n")
        child.stdin.flush()
        status, mask, writes = reply().split()
        require(status == "OK", text)
        return int(mask), int(writes)

    def wait_for(predicate, label):
        deadline = time.monotonic() + 3
        while True:
            state = client.poll()
            if predicate(state):
                return state
            if time.monotonic() > deadline or child.poll() is not None:
                raise AssertionError(f"{label} {state}")
            time.sleep(0.01)

    def connected(scene):
        return wait_for(lambda s: s.connected and not s.pending and not s.error and s.scene == scene,
                        f"未收到场景 {scene} 的回读")

    def send(scene):
        # 互斥体按零等待打开，宿主发布快照时允许短暂重试。
        for _ in range(10):
            if client.send(scene):
                return
            time.sleep(0.01)
        raise AssertionError(f"无法投递场景 {scene}，{client.poll()}")

    def switch(scene):
        send(scene)
        state = connected(scene)
        mask = (14, 13, 11, 7, 15)[scene - 1]
        require(state.muted == tuple(bool(mask & (1 << i)) for i in range(4)), state)
        actual, writes = command()
        require(actual == mask, f"宿主状态与回读不一致，{actual} / {state}")
        return writes

    try:
        require(reply() == "READY", "DLL 加载或音频回归失败")
        initial = connected(None)
        require(initial.names == ("聊天", "湿唱", "干唱", "喇叭"), initial)
        require(command() == (0, 0), "挂载时不应修改静音")
        print("通过：工厂、4 个角色、单/双声道、32/64 位、原位与独立缓冲、静音和无输入")
        for scene in range(1, 6):
            writes = switch(scene)
            require(switch(scene) == writes, f"场景 {scene} 重复触发了静音写入")
        require(not client.send(0) and not client.send(6), "非法场景未拒绝")
        print("通过：场景 1–5 真实回读、重复设置无额外写入、非法场景")

        command("mute 2 0")
        connected(3)
        command("mute 0 0")
        state = connected(None)
        require(state.muted == (False, True, False, True), state)
        require(command() == (10, writes), "手动混音触发了意外写入")
        switch(1)
        command("reject 0 1")
        send(2)
        state = wait_for(lambda s: s.connected and not s.pending and s.error, "拒写未反馈")
        require(state.scene == 1 and command()[0] == 14, "原轨静音失败时不得打开目标轨")
        command("reject 0 0")
        switch(5)
        print("通过：手动静音、多个通道同时开启、宿主拒写时保持目标静音")

        for fault, restore, reason in (
            ("identity 1 0", "identity 1 1", "同一混音通道"),
            ("main 0 1", "main 0 0", "无法识别"),
            ("document 2 1", "document 2 0", "工程"),
            ("inactive 1 1", "inactive 1 0", "工程"),
            ("extra 3 1", "extra 3 0", "重复"),
            ("mount 3 0", "mount 3 1", "四个"),
            ("unreadable 0 1", "unreadable 0 0", "无法读取"),
        ):
            before = command(fault)
            wait_for(lambda s: not s.connected and reason in s.error, fault)
            require(not client.send(1), f"异常时允许切换：{fault}")
            command(restore)
            connected(5)
            require(command() == before, f"异常期间修改了宿主：{fault}")
        # 模拟上一个乐曲的最后一个读者仍持有映射，直至新乐曲已经加载完毕。
        before = command()
        with mmap.mmap(-1, 576, tagname=session_name) as retained:
            for i in range(4):
                command(f"mount {i} 0")
            require(not client.poll().connected, "已卸载的会话仍显示就绪")
            # 只有测试进程持有旧映射，放入未完成的开麦指令作为哨兵。
            struct.pack_into("<II", retained, 32, 12345, 1)
            struct.pack_into("<Q", retained, 48, 2**63)
            stale = retained[:]
            for i in range(4):
                command(f"mount {i} 1")
            time.sleep(0.65)
            require(retained[:] == stale and command() == before, "插件抢占了旧会话")
        connected(5)
        require(command() == before, "重新建立会话时重放了旧指令")
        print("通过：旧映射占用时拒绝接管，释放后自动重连且不执行遗留指令")
        switch(4)
        print("通过：通道身份冲突、主输出、工程不一致、角色重复或缺失、不可读、恢复重连")
        asyncio.run(asyncio.wait_for(check_service(client, command), 10))
        print("通过：WebSocket 指令、插件写入、宿主手动修改、服务回推与 MIDI 隔离")
        child.stdin.write("quit\n")
        child.stdin.flush()
        require(reply() == "PASS shutdown", "插件卸载未完成")
        require(child.wait(timeout=5) == 0, "宿主退出异常")
        require(not client.poll().connected and not client.send(1), "插件退出后仍显示连接")
        print("通过：释放宿主引用、卸载 DLL、关闭共享会话")
    finally:
        client.close()
        child.stdin.close()
        try:
            child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        reader.join(timeout=2)
        child.stdout.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "build/test-host.exe")
    parser.add_argument("--dll", "--plugin", type=Path,
                        default=ROOT / "build/LiveRemote.vst3/Contents/x86_64-win/LiveRemote.vst3")
    options = parser.parse_args()
    exercise(options.host, options.dll)
