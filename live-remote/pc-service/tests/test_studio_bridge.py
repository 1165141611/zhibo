"""只使用当前进程的临时 Windows 对象，不连接 Studio One。"""

import ctypes
import mmap
import os
import struct
import threading
import time
import unittest
from ctypes import wintypes
from dataclasses import FrozenInstanceError
from unittest.mock import patch
from uuid import uuid4

import studio_bridge


_win = ctypes.WinDLL("kernel32", use_last_error=True)
_win.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
_win.CreateMutexW.restype = wintypes.HANDLE
_win.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_win.WaitForSingleObject.restype = wintypes.DWORD
_win.ReleaseMutex.argtypes = _win.CloseHandle.argtypes = (wintypes.HANDLE,)


class StudioBridgeTest(unittest.TestCase):
    def setUp(self):
        self.name = rf"Local\Test.{os.getpid()}.{uuid4().hex}"
        self.client = studio_bridge.BridgeClient(self.name)
        self.addCleanup(self.client.close)
        self.now = 100_000
        self.ticks = self.enterContext(patch.object(studio_bridge, "_ticks", return_value=self.now))
        self.names = ("聊天 🎤", "Wet Vocal", "干唱", "喇叭")

    def create_host(self):
        self.mutex = _win.CreateMutexW(None, False, self.name + ".Lock")
        self.assertTrue(self.mutex)
        self.addCleanup(_win.CloseHandle, self.mutex)
        self.mem = self.enterContext(mmap.mmap(-1, 576, tagname=self.name))
        struct.pack_into("<IIIIQIIIIIIQII", self.mem, 0, 0x3142524C, os.getpid(), 21, 0,
                         self.now, 15, 13, 51, 2, 21, 51, self.now - 100, 0, 99)
        for i, name in enumerate(self.names):
            struct.pack_into("128s", self.mem, 64 + 128 * i, name.encode("utf-16-le"))

    def test_absent_host_then_loaded_and_unloaded(self):
        self.assertFalse(self.client.poll().connected)
        self.assertFalse(self.client.send(1))
        self.create_host()
        for mask in range(16):
            struct.pack_into("<I", self.mem, 28, mask)
            snapshot = self.client.poll()
            self.assertTrue(snapshot.connected)
            self.assertEqual(snapshot.names, self.names)
            muted = tuple(bool(mask & (1 << i)) for i in range(4))
            self.assertEqual(snapshot.muted, muted)
            active = [i + 1 for i in range(4) if not muted[i]]
            self.assertEqual(snapshot.scene, (active[0] if len(active) == 1 else None) if active else 5)
        with self.assertRaises(FrozenInstanceError):
            snapshot.scene = 99
        self.mem.close()
        self.assertFalse(self.client.poll().connected)
        self.assertFalse(self.client.send(2))
        self.client.close()

    def test_invalid_or_expired_host_cannot_receive_commands(self):
        self.create_host()
        initial = self.mem[:]
        for offset, value in [(0, 0), (24, 7), (16, self.now + 1), (16, self.now - 1000),
                              *((12, status) for status in range(1, 10))]:
            with self.subTest(offset=offset, value=value):
                self.mem[:] = initial
                struct.pack_into("<I", self.mem, offset, value)
                before = self.mem[:]
                snapshot = self.client.poll()
                self.assertFalse(snapshot.connected)
                self.assertTrue(snapshot.error)
                self.assertIsNone(snapshot.scene)
                self.assertEqual(snapshot.muted, ())
                self.assertFalse(self.client.send(1))
                self.assertEqual(self.mem[:], before)
        self.mem[:] = initial
        self.ticks.return_value += 999
        self.assertTrue(self.client.poll().connected)

    def test_send_only_writes_request_and_waits_for_real_mutes(self):
        self.create_host()
        before = self.mem[:]
        for bad in (0, 6, True, "3", 2.0):
            self.assertFalse(self.client.send(bad))
        self.assertEqual(self.mem[:], before)
        self.assertTrue(self.client.send(3))
        expected = bytearray(before)
        struct.pack_into("<III", expected, 32, 52, 3, 21)
        struct.pack_into("<Q", expected, 48, self.now + 700)
        self.assertEqual(self.mem[:], bytes(expected))
        pending = self.client.poll()
        self.assertTrue(pending.pending)
        self.assertEqual(pending.scene, 2)
        struct.pack_into("<I", self.mem, 44, 52)
        struct.pack_into("<I", self.mem, 28, 11)
        confirmed = self.client.poll()
        self.assertFalse(confirmed.pending)
        self.assertEqual(confirmed.scene, 3)
        self.assertFalse(confirmed.error)

    def test_stale_click_does_not_cross_a_project_or_host_change(self):
        self.create_host()
        for offset, value in ((8, 22), (4, os.getpid() + 1)):
            self.assertTrue(self.client.poll().connected)
            struct.pack_into("<I", self.mem, offset, value)
            before = self.mem[:]
            self.assertFalse(self.client.send(1))
            self.assertEqual(self.mem[:], before)
            self.assertTrue(self.client.poll().connected)
            self.assertTrue(self.client.send(5))
            self.mem[44:48] = self.mem[32:36]

    def test_abandoned_mutex_invalidates_half_written_command(self):
        self.create_host()
        self.assertTrue(self.client.send(2))

        def abandon():
            if _win.WaitForSingleObject(self.mutex, 500) == 0:
                struct.pack_into("<I", self.mem, 36, 1)
                # 模拟上一位写入者中途退出，故意不释放互斥体。

        thread = threading.Thread(target=abandon)
        thread.start()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(struct.unpack_from("<I", self.mem, 36)[0], 1)
        self.assertFalse(self.client.poll().connected)
        self.assertEqual(struct.unpack_from("<Q", self.mem, 48)[0], 0)
        self.assertNotEqual(struct.unpack_from("<I", self.mem, 32)[0], 52)
        self.assertTrue(self.client.poll().connected)

    def test_newest_request_can_override_pending_including_mic_off(self):
        self.create_host()
        struct.pack_into("<I", self.mem, 32, 0xFFFFFFFF)
        struct.pack_into("<I", self.mem, 44, 0xFFFFFFFF)
        self.assertTrue(self.client.send(1))
        self.assertEqual(struct.unpack_from("<II", self.mem, 32), (1, 1))
        self.assertTrue(self.client.send(5))
        self.assertEqual(struct.unpack_from("<II", self.mem, 32), (2, 5))
        struct.pack_into("<I", self.mem, 44, 1)  # 上一个场景晚到的回执
        self.assertTrue(self.client.poll().pending)
        struct.pack_into("<I", self.mem, 44, 2)
        struct.pack_into("<I", self.mem, 28, 15)
        self.assertEqual(self.client.poll().scene, 5)

    def test_expired_request_is_not_replayed_and_failure_does_not_block_retry(self):
        self.create_host()
        self.assertTrue(self.client.send(4))
        self.ticks.return_value += 701
        posted = self.mem[:]
        self.assertTrue(self.client.poll().pending)
        self.assertIn("超时", self.client.poll().error)
        self.assertEqual(self.mem[:], posted)
        struct.pack_into("<I", self.mem, 44, 52)
        struct.pack_into("<I", self.mem, 56, 4)
        failed = self.client.poll()
        self.assertFalse(failed.pending)
        self.assertEqual(failed.scene, 2)
        self.assertIn("回读", failed.error)
        other = studio_bridge.BridgeClient(self.name)
        self.addCleanup(other.close)
        self.assertFalse(other.poll().error)
        self.assertTrue(self.client.send(3))
        self.assertFalse(self.client.poll().error)
        self.assertEqual(struct.unpack_from("<II", self.mem, 32), (53, 3))

    def test_close_only_cancels_own_unconfirmed_request(self):
        self.create_host()
        self.assertTrue(self.client.send(1))
        self.client.close()
        self.assertEqual(struct.unpack_from("<Q", self.mem, 48)[0], 0)
        self.assertNotEqual(struct.unpack_from("<I", self.mem, 32)[0], 52)
        self.assertEqual(struct.unpack_from("<I", self.mem, 44)[0], 51)
        self.assertTrue(self.client.send(2))
        other = studio_bridge.BridgeClient(self.name)
        self.addCleanup(other.close)
        self.assertTrue(other.send(5))
        previous = self.mem[:]
        self.client.close()
        self.assertEqual(self.mem[:], previous)
        self.mem[44:48] = self.mem[32:36]
        confirmed = self.mem[:]
        other.close()
        self.assertEqual(self.mem[:], confirmed)

    def test_contended_mutex_does_not_block_or_extend_heartbeat(self):
        self.create_host()
        cached = self.client.poll()
        held = threading.Event()
        release = threading.Event()

        def hold():
            if _win.WaitForSingleObject(self.mutex, 100) == 0:
                try:
                    held.set()
                    release.wait(2)
                finally:
                    _win.ReleaseMutex(self.mutex)

        thread = threading.Thread(target=hold)
        thread.start()
        try:
            self.assertTrue(held.wait(1))
            start = time.monotonic()
            self.assertEqual(self.client.poll(), cached)
            self.assertFalse(self.client.send(1))
            self.ticks.return_value += 1000
            self.assertFalse(self.client.poll().connected)
            self.assertLess(time.monotonic() - start, 0.5)
        finally:
            release.set()
            thread.join()
        struct.pack_into("<Q", self.mem, 16, self.now + 1000)
        self.assertTrue(self.client.poll().connected)
