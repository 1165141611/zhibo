"""电脑服务的本机诊断。仅 server.py 作为程序启动时接管日志和异常钩子。"""
import faulthandler
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback


LOG = logging.getLogger("server")
HEARTBEAT_SECONDS = 60
_MAX_LINE = 8192
_LINK = re.compile(r"(?:https?|wss?)://\S+", re.IGNORECASE)
# 中文紧邻英文时没有正则的单词边界，如“请求Cookie：…”或“访问https://…”。
_SECRET = re.compile(r"(?<![a-z0-9_])(cookie|authorization|access_token|refresh_token)['\"]?\s*[:=：][^\r\n]*",
                     re.IGNORECASE)


class _Formatter(logging.Formatter):
    def format(self, record):
        # 异常信息也可能带请求地址或认证头。先格式化堆栈，再统一去除。
        text = super().format(record)
        if "://" in text:
            text = _LINK.sub("[链接已隐藏]", text)
        return _SECRET.sub(r"\1=[已隐藏]", text)


class _LogStream(io.TextIOBase):
    """兼容原有 print 和第三方 stderr。各线程分开拼行，换行或 flush 立即写盘。"""
    encoding = "utf-8"

    def __init__(self, level):
        self._level = level
        self._local = threading.local()

    def write(self, text):
        size = len(text)
        partial = getattr(self._local, "partial", "")
        if partial is None:  # 超长行的后半段可能没有 URL 或 Cookie 前缀，不单独记录。
            _, newline, text = text.partition("\n")
            if not newline:
                return size
            partial = ""
        lines = (partial + text).split("\n")
        self._local.partial = lines.pop()
        for line in lines:
            if line:
                LOG.log(self._level, line.rstrip("\r") if len(line) <= _MAX_LINE else "[超长行已忽略]")
        if len(self._local.partial) > _MAX_LINE:
            self._local.partial = None
            LOG.log(self._level, "[超长行已忽略]")
        return size

    def flush(self):
        text = getattr(self._local, "partial", "")
        if text:
            self._local.partial = ""
            LOG.log(self._level, text)


def private_exception(message):
    """处理外部输入失败时只留调用位置和异常类型，不把报文或异常参数写进日志。"""
    kind, _, tb = sys.exc_info()
    LOG.error("%s (%s)\n%s", message, kind.__name__, "".join(traceback.format_tb(tb)).rstrip())


def tk_exception(kind, value, tb):
    LOG.error("Tk 界面回调异常", exc_info=(kind, value, tb))


def async_exception(loop, context):
    LOG.error("异步任务异常：%s", context.get("message", "未知任务"),
              exc_info=context.get("exception"))


def _thread_exception(args):
    LOG.error("后台线程意外结束", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _unraisable(args):
    LOG.error("析构或回调中无法向上抛出的异常", exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def watch_child(proc, name, stopping):
    """单独排空子进程 stderr，避免与播放器/SMTC 的 stdout 协议争读或堵管道。"""
    LOG.info("[%s] 启动 子进程 PID=%d", name, proc.pid)

    def read():
        try:
            with proc.stderr as stream:
                while line := stream.readline(_MAX_LINE):
                    if len(line) == _MAX_LINE and not line.endswith("\n"):
                        while line and not line.endswith("\n"):
                            line = stream.readline(_MAX_LINE)
                        line = "[超长行已忽略]"
                    LOG.warning("[%s PID=%d] %s", name, proc.pid, line.rstrip())
            code = proc.wait()
            level = logging.INFO if not code or stopping() else logging.ERROR
            LOG.log(level, "[%s PID=%d] 子进程退出 退出码=%d (0x%08X)",
                    name, proc.pid, code, code & 0xffffffff)
        except Exception:
            LOG.exception("[%s PID=%d] 读取子进程错误输出失败", name, proc.pid)

    thread = threading.Thread(target=read, daemon=True, name=f"{name}-stderr")
    thread.start()
    return thread


class ServiceLog:
    def __init__(self, directory):
        self.directory = Path(directory)
        self._begin = time.monotonic()
        self._finished = threading.Event()
        self._lock = threading.Lock()
        self._marker = None
        self._console = None
        self._fault = None

    def install(self):
        # 在导入第三方库之前安装，以便记录依赖/配置加载失败。磁盘不可写时仍可启动。
        root = logging.getLogger()
        LOG.setLevel(logging.INFO)
        logging.raiseExceptions = False  # 写盘失败时不能递归输出到已重定向的 stderr
        if sys.stdout or sys.stderr:
            self._console = logging.StreamHandler(sys.stdout or sys.stderr)
            root.addHandler(self._console)
        try:
            handler = RotatingFileHandler(self.directory / "server.log", maxBytes=5 * 1024**2,
                                          backupCount=3, encoding="utf-8", errors="backslashreplace")
        except OSError:
            # 没有其他处理器时 logging.lastResort 会写回重定向的 stderr，造成递归。
            root.addHandler(logging.NullHandler())
            LOG.exception("无法打开 server.log")
        else:
            handler.setFormatter(_Formatter(
                "%(asctime)s.%(msecs)03d [PID=%(process)d %(threadName)s] %(levelname)s %(name)s %(message)s",
                "%Y-%m-%d %H:%M:%S"))
            root.addHandler(handler)
        sys.stdout, sys.stderr = _LogStream(logging.INFO), _LogStream(logging.ERROR)
        sys.excepthook = self._uncaught
        threading.excepthook = _thread_exception
        sys.unraisablehook = _unraisable
        LOG.info("服务启动 父进程 PID=%d Python=%s", os.getppid(), sys.version.split()[0])
        # faulthandler 始终写同一个文件描述符，不能复用会在轮换时关闭的 server.log。
        try:
            path = self.directory / "server-fault.log"
            if path.exists() and path.stat().st_size >= 1024**2:
                path.replace(self.directory / "server-fault.previous.log")
            self._fault = path.open("a", encoding="utf-8")
            print(time.strftime("%Y-%m-%d %H:%M:%S"), f"PID={os.getpid()}", file=self._fault, flush=True)
            faulthandler.enable(self._fault, all_threads=True)
        except (OSError, RuntimeError):
            LOG.exception("无法启用原生故障堆栈")

    def detach_console(self):
        if self._console:
            logging.getLogger().removeHandler(self._console)
            self._console = None

    def _uncaught(self, kind, value, tb):
        LOG.critical("主线程未处理异常", exc_info=(kind, value, tb))
        self.finish(f"未处理异常 {kind.__name__}")

    def track(self, started):
        """通过端口检查后再认领运行标记。重复启动的实例不能覆盖正在运行的一份。"""
        marker = self.directory / "server.running.json"
        previous = None
        try:
            last = marker.stat().st_mtime
            data = json.loads(marker.read_text(encoding="utf-8"))
            pid, start = int(data["pid"]), float(data["started"])
            LOG.warning("上次服务未记录退出原因 PID=%d 最后存活=%s，可能被强制结束或发生原生故障",
                        pid, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last)))
            previous = pid, start
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            LOG.exception("无法读取上次服务运行标记")
        try:
            tmp = marker.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pid": os.getpid(), "started": started}), encoding="utf-8")
            tmp.replace(marker)
            self._marker = marker
        except OSError:
            LOG.exception("无法写入服务运行标记")
        threading.Thread(target=self._heartbeat, args=(previous,), name="service-log", daemon=True).start()

    def _heartbeat(self, previous):
        if previous:
            try:
                from exit_events import find_exit_event
                event = find_exit_event(*previous)
                LOG.warning("上次服务 PID=%d %s", previous[0], event or "未查到匹配的 Windows 异常事件")
            except Exception:
                LOG.exception("查询上次服务 Windows 异常事件失败")
        while not self._finished.wait(HEARTBEAT_SECONDS):
            with self._lock:
                if self._finished.is_set():
                    break
                LOG.info("心跳 已运行 %.0f 秒", time.monotonic() - self._begin)
                if self._marker:
                    try:
                        os.utime(self._marker)
                    except OSError:
                        LOG.exception("无法更新服务运行标记")

    def finish(self, reason):
        # 托盘线程可能与主循环同时结束。os._exit 不执行 atexit，必须提前写入。
        with self._lock:
            if self._finished.is_set():
                return
            self._finished.set()
            sys.stdout.flush()
            sys.stderr.flush()
            LOG.info("服务退出 原因=%s 运行时长=%.1f 秒", reason, time.monotonic() - self._begin)
            if self._marker:
                try:
                    self._marker.unlink(missing_ok=True)
                except OSError:
                    LOG.exception("无法移除服务运行标记")
