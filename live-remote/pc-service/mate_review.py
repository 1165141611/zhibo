"""场控复盘日志。每场独立写入本机，服务诊断日志只报错误类型。"""

import atexit
from datetime import datetime
import json
import logging
import os
from pathlib import Path
from queue import SimpleQueue
from secrets import token_hex
import threading


_MAX_BYTES = 8 * 1024 * 1024
_active = set()
_active_lock = threading.Lock()


def _directory():
    return Path(os.getenv("LOCALAPPDATA") or Path.home()) / "LiveRemote" / "StageReview"


def open_review_folder():
    directory = _directory()
    directory.mkdir(parents=True, exist_ok=True)
    os.startfile(directory)


@atexit.register
def close_review_logs():
    """正常退出时排空队列。托盘通过 os._exit 退出，需在退出前显式调用。"""
    with _active_lock:
        logs = tuple(_active)
    for log in logs:
        log.close()


def _warn(exc):
    # 异常参数可能带有正文或本机路径，禁止记录参数、堆栈和原始记录。
    logging.getLogger("server").warning("[复盘] 本场复盘日志写入失败，已停止记录（%s）", type(exc).__name__)


class ReviewLog:
    """一场一份。调用方选取复盘字段，后台线程按接收顺序编码、分片写入。"""

    def __init__(self, directory=None):
        self._directory = Path(directory) if directory is not None else _directory()
        self._queue = SimpleQueue()
        self._lock = threading.Lock()
        self._thread = None
        self._closed = False

    def write(self, record: dict[str, str | int | bool]):
        with self._lock:
            if self._closed:
                return
            now = datetime.now()
            if self._thread is None:
                worker = threading.Thread(target=self._run, args=(now,), name="stage-review", daemon=True)
                with _active_lock:
                    try:
                        worker.start()
                    except (RuntimeError, OSError) as exc:
                        self._closed = True
                        _warn(exc)
                        return
                    self._thread = worker
                    _active.add(self)
            self._queue.put((now, record.copy()))

    def close(self, *, timeout=5):
        with self._lock:
            if not self._closed:
                self._closed = True
                if self._thread:
                    self._queue.put(None)
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                # 切房不无限阻塞 Tk，原线程仍可写完。进程强制结束前可能来不及落盘。
                logging.getLogger("server").warning("[复盘] 等待写入超时，末尾记录可能未保存")

    def _run(self, start):
        try:
            self._write_parts(start)
        except Exception as exc:
            with self._lock:
                self._closed = True
                self._queue = SimpleQueue()  # 写入失败时释放尚未落盘的评论。
            _warn(exc)
        finally:
            with _active_lock:
                _active.discard(self)

    def _write_parts(self, start):
        self._directory.mkdir(parents=True, exist_ok=True)
        prefix = f"{start:%Y-%m-%d_%H%M%S}_{token_hex(4)}"
        encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
        file = None
        part = size = 0
        try:
            for now, record in iter(self._queue.get, None):
                record.pop("时间", None)
                row = {"时间": now.isoformat(" ", timespec="milliseconds"), **record}
                line = encode(row)
                # 让文本编辑器和 splitlines 也始终把一条评论视为一行。
                line = line.replace("\x85", r"\u0085").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")
                data = line.encode("utf-8", errors="backslashreplace") + b"\n"
                # 整行进入同一分片；独占创建，任何情况下都不覆盖旧场次。
                if file is None or size + len(data) > _MAX_BYTES:
                    if file is not None:
                        file.close()
                    part += 1
                    file = (self._directory / f"{prefix}_{part:04d}.log").open("xb")
                    size = 0
                file.write(data)
                size += len(data)
                if self._queue.empty():
                    file.flush()
        finally:
            if file is not None:
                file.close()
