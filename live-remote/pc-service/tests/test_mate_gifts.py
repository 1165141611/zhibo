import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from mate_gifts import GiftTail


def record(**changes):
    data = dict(giftId="42", userId="test-user", groupId="group-a", totalCount="2",
                repeatCount="1", repeatEnd=1)
    data.update(changes)
    return ("[INFO] [centerConsoleGiftDebug][test] 连击 repeatEnd "
            + json.dumps(data) + "\r\n").encode()


class GiftTailTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "a.log"
        self.catalog = self.root / "catalog.json"
        self.catalog.write_text('[{"id":42,"name":"测试花束"}]', encoding="utf-8")

    def tail(self):
        return GiftTail(self.root, self.catalog)

    def append(self, data):
        with self.path.open("ab") as stream:
            stream.write(data)

    def test_anonymous_and_deduplicated(self):
        tail = self.tail()
        event = tail.parse(record())
        viewer = event["viewer"]
        self.assertEqual(event, dict(kind="gift", source="log", name="观众 " + viewer[:4],
                                     viewer=viewer, text="测试花束", count=2, song="", snapshot=False))
        self.assertNotIn("test-user", str(event))
        self.assertIsNone(tail.parse(record().decode()))
        self.assertEqual(tail.parse(record(groupId="group-b"))["viewer"], viewer)
        self.assertEqual(tail.parse(record(giftId=43))["text"], "礼物 #43")
        self.assertNotEqual(tail.parse(record(userId="test-other"))["viewer"], viewer)
        self.assertNotEqual(self.tail().parse(record())["viewer"], viewer)

    def test_filter_and_catalog_fallback(self):
        self.catalog.write_text("{", encoding="utf-8")
        tail = self.tail()
        for bad in [record().replace(b"centerConsoleGiftDebug", b"other"),
                    record(repeatEnd=0), record(groupId=""), record(userId=None),
                    record(totalCount=0, repeatCount=0), record()[:-15]]:
            self.assertIsNone(tail.parse(bad))
        self.assertEqual(tail.parse(record(repeatEnd="1"))["text"], "礼物 #42")

    def test_skip_old_and_partial_lines(self):
        self.append(record(groupId="old") + b"old half ")
        tail = self.tail()
        self.append(record(groupId="old-half") + record()[:-1])
        self.assertEqual(tail.poll(), [])
        self.assertEqual(tail.poll(), [])
        self.append(b"\n" + record() + record(groupId="new")[:30])
        self.assertEqual(len(tail.poll()), 1)
        self.append(record(groupId="new")[30:])
        self.assertEqual(len(tail.poll()), 1)
        self.assertEqual(tail.poll(), [])

    @unittest.skipUnless(sys.platform == "win32", "需要 Windows 目录变更通知")
    def test_notify_and_stop(self):
        self.append(record(groupId="before"))
        tail = self.tail()
        stop = threading.Event()
        events = []
        received = threading.Event()

        def listen():
            for event in tail.watch(stop):
                events.append(event)
                received.set()

        watcher = threading.Thread(target=listen, daemon=True)
        watcher.start()
        try:
            self.append(record() + record())
            self.assertTrue(received.wait(4))
        finally:
            stop.set()
            watcher.join(2)
        self.assertFalse(watcher.is_alive())
        self.assertEqual([e["count"] for e in events], [2])

    def test_rotation(self):
        self.append(record(groupId="old"))
        tail = self.tail()
        self.append(record(groupId="before-rotate"))
        self.path.rename(self.root / "rotated.log")
        self.append(record() + record(groupId="before-rotate"))
        self.assertEqual(len(tail.poll()), 2)
        self.assertEqual(tail.poll(), [])

    def test_locked_at_startup(self):
        self.append(record(groupId="old"))
        with patch.object(Path, "open", side_effect=PermissionError):
            tail = self.tail()
        self.append(record(groupId="new"))
        self.assertEqual(len(tail.poll()), 1)

    def test_truncate_and_rewrite(self):
        self.append(record(groupId="old"))
        tail = self.tail()
        self.path.write_bytes(record(groupId="fresh-after-truncate"))
        self.assertEqual(len(tail.poll()), 1)
        self.path.write_bytes(record(groupId="b"))
        self.assertEqual(len(tail.poll()), 1)
        self.assertEqual(tail.poll(), [])
