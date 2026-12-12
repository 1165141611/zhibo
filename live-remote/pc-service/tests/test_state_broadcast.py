import asyncio
import json
import unittest

from starlette.websockets import WebSocketDisconnect

from state_broadcast import StateBroadcaster


class FakeWebSocket:
    def __init__(self, *, blocked=False):
        self.frames = asyncio.Queue()
        self.commands = asyncio.Queue()
        self.writing = asyncio.Event()
        self.unblocked = asyncio.Event()
        self.receiver_closed = asyncio.Event()
        self.disconnected = False
        if not blocked:
            self.unblocked.set()

    async def send_text(self, message):
        self.writing.set()
        await self.unblocked.wait()
        if self.disconnected:
            raise WebSocketDisconnect(1006)
        self.frames.put_nowait(json.loads(message))

    async def next_frame(self):
        return await asyncio.wait_for(self.frames.get(), timeout=2)


class StateBroadcasterTest(unittest.IsolatedAsyncioTestCase):
    async def _connect(self, bus, socket):
        async def receive_commands(ws):
            try:
                while True:
                    command = await ws.commands.get()
                    if command is None:
                        raise WebSocketDisconnect(1000)
                    bus.publish(command)
            finally:
                ws.receiver_closed.set()

        task = asyncio.create_task(bus.serve(socket, {"k_pos": 0}, receive_commands))

        async def cleanup():
            if not task.done():
                socket.commands.put_nowait(None)
                await asyncio.wait_for(task, timeout=2)

        self.addAsyncCleanup(cleanup)
        await asyncio.wait_for(socket.writing.wait(), timeout=2)
        return task

    async def test_slow_writer_does_not_block_commands_or_fast_peer(self):
        bus = StateBroadcaster()
        slow = FakeWebSocket(blocked=True)
        fast = FakeWebSocket()
        await self._connect(bus, slow)
        await self._connect(bus, fast)
        self.assertEqual(await fast.next_frame(), {"type": "state", "k_pos": 0})

        for pos in range(1, 9):
            slow.commands.put_nowait({"k_pos": pos})
            self.assertEqual((await fast.next_frame())["k_pos"], pos)

        slow.unblocked.set()
        self.assertEqual([(await slow.next_frame())["k_pos"] for _ in range(5)],
                         [0, 5, 6, 7, 8])

    async def test_send_failure_cleans_up_receiver(self):
        bus = StateBroadcaster()
        socket = FakeWebSocket()
        task = await self._connect(bus, socket)
        await socket.next_frame()
        socket.disconnected = True
        bus.publish({"k_pos": 1})
        await asyncio.wait_for(task, timeout=2)
        self.assertTrue(socket.receiver_closed.is_set())

    async def test_receive_disconnect_cleans_up_blocked_sender(self):
        bus = StateBroadcaster()
        socket = FakeWebSocket(blocked=True)
        task = await self._connect(bus, socket)
        bus.publish({"k_pos": 1})
        socket.commands.put_nowait(None)
        await asyncio.wait_for(task, timeout=2)
        self.assertTrue(socket.frames.empty())
