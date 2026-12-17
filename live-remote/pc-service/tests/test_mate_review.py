"""复盘日志只用临时目录和合成数据，不访问真实日志或启动资源管理器。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

import mate_review
from mate_review import ReviewLog, close_review_logs, open_review_folder


class ReviewLogTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict("os.environ", LOCALAPPDATA=str(self.base)))
        self.folder = self.base / "LiveRemote" / "StageReview"
        self.addCleanup(close_review_logs)

    def test_lazy_folder_separate_sessions_and_open(self):
        empty = ReviewLog()
        empty.close()
        self.assertFalse(self.folder.exists())
        with patch("mate_review.os.startfile", create=True) as launch:
            open_review_folder()
            self.assertTrue(self.folder.is_dir())
            launch.assert_called_once_with(self.folder)
        for i in range(2):
            log = ReviewLog()
            log.write({"场次": i})
            log.close()
            log.close()
            log.write({"场次": 99})
        files = list(self.folder.glob("*.log"))
        self.assertEqual(len(files), 2)
        self.assertEqual({json.loads(p.read_text(encoding="utf-8"))["场次"] for p in files}, {0, 1})
        for path in files:
            self.assertRegex(path.name, r"^\d{4}-\d\d-\d\d_\d{6}_[a-f0-9]{8}_0001\.log$")

    def test_write_queues_immutable_snapshot_and_preserves_special_text(self):
        waiting, resume = threading.Event(), threading.Event()
        original = ReviewLog._write_parts

        def slow(log, start):
            waiting.set()
            resume.wait(3)
            original(log, start)

        text = '想听《成都》🎵\r\n"评论"\t\\\x00\x85\u2028\u2029'
        row = {"评论": text, "轮次": 3, "计票": True, "时间": "覆盖时间"}
        log = ReviewLog(self.base)
        with patch.object(ReviewLog, "_write_parts", slow):
            try:
                log.write(row)
                self.assertTrue(waiting.wait(2))
                row["评论"] = "后续修改"
                log.write({"评论": "尾行"})
                self.assertFalse(list(self.base.glob("*.log")))
            finally:
                resume.set()
                log.close()
        path, = self.base.glob("*.log")
        data = path.read_bytes().decode("utf-8")
        self.assertIn("《成都》🎵", data)
        self.assertEqual(data.count("\n"), 2)
        first, last = map(json.loads, data.splitlines())
        self.assertRegex(first.pop("时间"), r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}$")
        self.assertEqual(first, {"评论": text, "轮次": 3, "计票": True})
        self.assertEqual(last["评论"], "尾行")

    def test_parts_use_bytes_preserve_order_and_old_logs(self):
        self.base.joinpath("上次.log").write_bytes(b"old")
        log = ReviewLog(self.base)
        with patch.object(mate_review, "_MAX_BYTES", 200):
            for i in range(100):
                log.write({"第几条": i, "评论": "测试🎵"})
            log.close()
        files = sorted(self.base.glob("*_*.log"))
        self.assertGreater(len(files), 2)
        self.assertTrue(all(0 < p.stat().st_size <= 200 for p in files))
        rows = [json.loads(line)["第几条"] for p in files for line in p.read_bytes().splitlines()]
        self.assertEqual(rows, list(range(100)))
        self.assertEqual(self.base.joinpath("上次.log").read_bytes(), b"old")

    def test_slow_disk_does_not_hold_up_room_change_or_abandon_the_writer(self):
        release = threading.Event()
        write = ReviewLog._write_parts

        def delayed(log, start):
            release.wait(3)
            write(log, start)

        log = ReviewLog(self.base)
        try:
            with patch.object(ReviewLog, "_write_parts", delayed):
                log.write({"顺序": 1})
                with self.assertLogs("server", "WARNING"):
                    log.close(timeout=0)
                self.assertTrue(log._thread.is_alive())
        finally:
            release.set()
            log.close()
        path, = self.base.glob("*.log")
        self.assertEqual(json.loads(path.read_bytes())["顺序"], 1)

    def test_exit_drains_two_busy_logs_without_losing_tail(self):
        logs = [ReviewLog(self.base / str(i)) for i in range(2)]
        for i in range(10000):
            for log in logs:
                log.write({"顺序": i})
        close_review_logs()
        for index, log in enumerate(logs):
            self.assertFalse(log._thread.is_alive())
            path, = (self.base / str(index)).glob("*.log")
            rows = [json.loads(line)["顺序"] for line in path.read_bytes().splitlines()]
            self.assertEqual(rows, list(range(10000)))

    def test_failures_never_copy_text_or_error_details_into_diagnostics(self):
        for target, exc in (("threading.Thread.start", RuntimeError("私密参数")),
                            ("pathlib.Path.open", OSError("私密参数"))):
            with patch(target, side_effect=exc), self.assertLogs("server", level="WARNING") as messages:
                log = ReviewLog()
                log.write({"评论": "私密正文"})
                log.close()
                log.write({"评论": "私密正文"})
            self.assertEqual(len(messages.records), 1)
            self.assertIn(type(exc).__name__, messages.output[0])
            self.assertNotIn("私密", messages.output[0])
            self.assertIsNone(messages.records[0].exc_info)
        with patch("mate_review.os.startfile", create=True, side_effect=OSError):
            with self.assertRaises(OSError):
                open_review_folder()
