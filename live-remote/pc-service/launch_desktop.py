"""由当前桌面的资源管理器启动正式电脑端，并核对实际监听进程。"""
import argparse
import os
from pathlib import Path
import subprocess
import time

import psutil
import pythoncom
import win32process
from win32com.client import Dispatch, VARIANT
from win32com.shell import shellcon

from config import PORT
from install_shortcut import SERVER, windowed_python


def _desktop():
    # 单独创建 Shell.Application 后直接 ShellExecute，仍可能从调用方进程启动。
    # 通过桌面窗口取得现有 Explorer 的自动化对象，并记下窗口所属的进程。
    windows = Dispatch("Shell.Application").Windows()
    hwnd = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    desktop = windows.FindWindowSW(
        VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, 0),
        VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, 0),
        shellcon.SWC_DESKTOP, hwnd, shellcon.SWFO_NEEDDISPATCH)
    if not desktop or not hwnd.value:
        raise RuntimeError("未找到 Windows 桌面，未启动服务")
    _, pid = win32process.GetWindowThreadProcessId(hwnd.value)
    if Path(psutil.Process(pid).exe()) != Path(os.environ["SystemRoot"]) / "explorer.exe":
        raise RuntimeError("桌面窗口不属于 Windows 资源管理器，未启动服务")
    return desktop.Document.Application, pid


def _listener():
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status == psutil.CONN_LISTEN and conn.laddr.port == PORT:
            if not conn.pid:
                raise RuntimeError(f"端口 {PORT} 已占用，无法确定进程号")
            return conn.pid
    return None


def _verify(pid, explorer_pid, pythonw):
    proc = psutil.Process(pid)
    args = proc.cmdline()
    if proc.name().lower() != "pythonw.exe" or len(args) < 2 or Path(args[1]) != SERVER:
        raise RuntimeError(f"端口 {PORT} 的监听进程 PID={pid} 与本项目桌面入口不符")
    parent = proc.parent()
    # Windows 虚拟环境的 pythonw.exe 有时会转交给基础解释器执行。
    venv = SERVER.parent / ".venv" / "Scripts" / "pythonw.exe"
    if parent and pythonw == venv and parent.pid != explorer_pid and Path(parent.exe()) == venv:
        parent = parent.parent()
    elif Path(proc.exe()) != pythonw:
        raise RuntimeError(f"服务 PID={pid} 使用了非预期的解释器")
    if not parent or parent.pid != explorer_pid:
        raise RuntimeError(f"服务 PID={pid} 的进程归属不符，预期来自 explorer.exe PID={explorer_pid}")


def launch(open_stage=False, resume_paused=None):
    existing = _listener()
    if existing is not None:
        raise RuntimeError(f"端口 {PORT} 已由 PID={existing} 监听，未重复启动")
    pythonw = windowed_python()
    args = [str(SERVER), "--open-stage" if open_stage else "--open-panel"]
    if resume_paused:
        mid, ms = resume_paused
        args.extend(["--resume-paused", mid, str(int(ms))])
    app, explorer_pid = _desktop()
    app.ShellExecute(str(pythonw), subprocess.list2cmdline(args), str(SERVER.parent), "open", 1)

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        pid = _listener()
        if pid is not None:
            _verify(pid, explorer_pid, pythonw)
            print(f"已核对 explorer.exe PID={explorer_pid} → pythonw.exe server.py PID={pid}，端口 {PORT}")
            return pid
        time.sleep(0.5)
    raise RuntimeError(f"已请求启动，30 秒内未发现端口 {PORT} 监听，请先检查 server.log")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open-stage", action="store_true", help="展开场控页，默认展开主窗口")
    parser.add_argument("--resume-paused", nargs=2, metavar=("MID", "MS"), help="恢复曲目和毫秒位置，保持暂停")
    options = parser.parse_args()
    try:
        launch(options.open_stage, options.resume_paused)
    except (RuntimeError, OSError, ValueError, psutil.Error, pythoncom.com_error) as exc:
        parser.exit(1, f"无法确认独立启动：{exc}\n")
