"""在 ASGI 事件循环内向遥控客户端分发完整状态快照。"""

import asyncio
import json

from starlette.websockets import WebSocketDisconnect


class StateBroadcaster:
    def __init__(self):
        self._pending = set()

    @staticmethod
    def _encode(state):
        # 手机只需 song_vote 和 gift_fly 的控制信息，绿幕文案、尺寸和飘屏样式留在电脑。
        # 先复制多线程共享的 STATE，再筛选，避免逐项遍历时读到另一帧的字段。
        snapshot = {"type": "state", **state}
        for key in tuple(snapshot):
            if key.startswith(("vote_", "fly_")):
                del snapshot[key]
        return json.dumps(snapshot, separators=(",", ":"))

    def publish(self, state):
        if not self._pending:
            return
        message = self._encode(state)
        for pending in self._pending:
            if pending.full():
                pending.get_nowait()
                pending.task_done()
            pending.put_nowait(message)

    async def serve(self, websocket, state, receive_commands):
        # 每个连接保留短时突发的最近四帧，慢连接丢最旧的等待帧。初始帧单独发送。
        first = self._encode(state)
        pending = asyncio.Queue(maxsize=4)
        self._pending.add(pending)
        sender = asyncio.create_task(self._send(websocket, first, pending))
        receiver = asyncio.create_task(receive_commands(websocket))
        tasks = (sender, receiver)
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                try:
                    task.result()
                except WebSocketDisconnect:
                    pass
        finally:
            self._pending.discard(pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def _send(websocket, first, pending):
        await websocket.send_text(first)
        while True:
            message = await pending.get()
            pending.task_done()
            await websocket.send_text(message)
