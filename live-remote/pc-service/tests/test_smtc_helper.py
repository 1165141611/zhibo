"""假时钟、假命令队列和媒体会话，不访问 WinRT 或真实播放器。"""
import asyncio
import queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import smtc_helper as helper


class MediaWaitTests(unittest.TestCase):
    def test_idle_waits_for_snapshots_and_commands_wake_immediately(self):
        now = 10.0
        emitted, controls, samples, waits = [], [], [], []

        def wait(timeout):
            nonlocal now
            waits.append(round(timeout, 4))
            if len(waits) == 2:
                now += .02
                return "next"
            now += timeout
            if len(waits) > 8:
                self.fail("未按时发送空闲心跳")
            raise queue.Empty

        async def control(mgr, cmd):
            controls.append((round(now, 2), cmd))

        async def snapshot(mgr):
            samples.append(round(now, 2))
            return {"bgm_title": "离线", "bgm_playing": True}

        def emit(line):
            if not line.startswith("#"):
                emitted.append(round(now, 2))
            return len(emitted) < 3

        commands = Mock(get=wait, get_nowait=Mock(side_effect=["play", queue.Empty()]))
        clock = SimpleNamespace(monotonic=lambda: now)
        with asyncio.Runner() as loop, patch.multiple(helper, _cmd_q=commands, time=clock, _emit=emit), \
                patch.multiple(helper.smtc, snapshot=snapshot, control=control,
                               list_aumids=Mock(return_value=[]), get_manager=Mock(return_value=asyncio.sleep(0, result=1))):
            helper._monitor(loop.get_loop())
        self.assertEqual(controls, [(10.02, "next"), (10.02, "play")])
        self.assertEqual(emitted, [10, 10.02, 11.07])
        self.assertEqual(samples, [10, 10.02, 10.37, 10.72, 11.07])
        self.assertEqual(waits, [0, .35, .35, .35, .35])
