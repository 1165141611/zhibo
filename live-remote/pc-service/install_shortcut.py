"""在当前用户桌面创建或更新直播遥控快捷方式，不启动服务。"""

import hashlib
import io
import sys
from pathlib import Path

from pywintypes import com_error
from win32com.client import Dispatch
from win32com.shell import shell, shellcon

BASE_DIR = Path(__file__).resolve().parent
SERVER = BASE_DIR / "server.py"


def write_icon(directory, image):
    """用托盘的同一张图生成多尺寸 ICO。换图时也换文件名，避开资源管理器的旧图缓存。"""
    if min(image.size) < 64:
        image = image.resize((64, 64))
    sizes = [(n, n) for n in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)]
    output = io.BytesIO()
    image.save(output, format="ICO", sizes=sizes)
    data = output.getvalue()
    path = directory / f"tray-{hashlib.sha256(data).hexdigest()[:12]}.ico"
    directory.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_bytes() != data:
        path.write_bytes(data)
    return path.resolve(strict=True)


def windowed_python():
    """沿用项目虚拟环境的优先级，否则找安装脚本所用解释器旁的 pythonw。"""
    local = SERVER.parent / ".venv" / "Scripts" / "python.exe"
    python = local if local.is_file() else Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    if not pythonw.is_file():
        raise FileNotFoundError(f"找不到无终端启动程序 {pythonw}，请检查电脑服务的 Python 环境。")
    return pythonw


def install(wsh, desktop, image):
    if not SERVER.is_file():
        raise FileNotFoundError(SERVER)
    pythonw = windowed_python()
    legacy = SERVER.with_name("run_server.bat")
    script = f'"{SERVER}"'
    links = []
    for path in desktop.glob("*.lnk"):
        try:
            link = wsh.CreateShortcut(str(path))
            target = Path(link.TargetPath)
            args = link.Arguments.strip()
            if target == legacy:
                # 旧入口用批处理启动并等待服务退出，关闭终端可能连带结束服务。
                links.append((path, link, args))
            elif (target.name.lower() == "pythonw.exe" and
                  (args + " ").casefold().startswith(script.casefold() + " ")):
                # 只认本项目的绝对脚本路径，重装时保留用户追加的参数。
                links.append((path, link, args[len(script):].lstrip()))
        except com_error:
            continue  # 个别无效的快捷方式不影响安装

    if not links:
        path = desktop / "直播遥控.lnk"
        if path.exists():
            raise FileExistsError(f"桌面已存在同名的其他快捷方式，未覆盖 {path}")
        link = wsh.CreateShortcut(str(path))
        links.append((path, link, ""))

    # 打包应用可能把 LOCALAPPDATA 的写入重定向到私有缓存，桌面看不到同名文件。
    # 图标跟随启动脚本，保证资源管理器与安装程序使用同一份真实文件。
    icon = write_icon(SERVER.parent / ".shortcut-icons", image)
    flags = shellcon.SHCNF_PATHW | shellcon.SHCNF_FLUSH
    for path, link, args in links:
        # 直接启动 GUI 解释器，不创建 cmd 或 Windows Terminal 窗口。
        link.TargetPath = str(pythonw)
        link.Arguments = f'{script} {args or "--open-panel"}'
        link.WorkingDirectory = str(SERVER.parent)
        link.IconLocation = f"{icon},0"
        link.Save()
        shell.SHChangeNotify(shellcon.SHCNE_UPDATEITEM, flags, str(path), None)
    shell.SHChangeNotify(shellcon.SHCNE_UPDATEDIR, flags, str(desktop), None)
    return [path for path, _, _ in links]


if __name__ == "__main__":
    sys.path.insert(0, str(BASE_DIR.parents[1] / "karaoke-player"))
    import app_icon

    wsh = Dispatch("WScript.Shell")
    desktop = Path(wsh.SpecialFolders("Desktop"))
    for path in install(wsh, desktop, app_icon.tray_image()):
        print(f"已设置无终端启动快捷方式  {path}")
