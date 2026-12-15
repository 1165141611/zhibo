"""在当前用户桌面创建或更新直播遥控快捷方式，不启动服务。"""

import hashlib
import io
import sys
from pathlib import Path

from pywintypes import com_error
from win32com.client import Dispatch
from win32com.shell import shell, shellcon

BASE_DIR = Path(__file__).resolve().parent
LAUNCHER = BASE_DIR / "run_server.bat"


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


def install(wsh, desktop, image):
    if not LAUNCHER.is_file():
        raise FileNotFoundError(LAUNCHER)
    links = []
    for path in desktop.glob("*.lnk"):
        try:
            link = wsh.CreateShortcut(str(path))
            if Path(link.TargetPath) == LAUNCHER:
                links.append((path, link))
        except com_error:
            continue  # 个别无效的快捷方式不影响安装

    if not links:
        path = desktop / "直播遥控.lnk"
        if path.exists():
            raise FileExistsError(f"桌面已存在同名的其他快捷方式，未覆盖 {path}")
        link = wsh.CreateShortcut(str(path))
        link.TargetPath = str(LAUNCHER)
        link.WorkingDirectory = str(LAUNCHER.parent)
        links.append((path, link))

    # 打包应用可能把 LOCALAPPDATA 的写入重定向到私有缓存，桌面看不到同名文件。
    # 图标跟随启动脚本，保证资源管理器与安装程序使用同一份真实文件。
    icon = write_icon(LAUNCHER.parent / ".shortcut-icons", image)
    flags = shellcon.SHCNF_PATHW | shellcon.SHCNF_FLUSH
    for path, link in links:
        # 已有快捷方式只换图标，保留原名、启动参数、窗口样式和热键。
        link.IconLocation = f"{icon},0"
        link.Save()
        shell.SHChangeNotify(shellcon.SHCNE_UPDATEITEM, flags, str(path), None)
    shell.SHChangeNotify(shellcon.SHCNE_UPDATEDIR, flags, str(desktop), None)
    return [path for path, _ in links]


if __name__ == "__main__":
    sys.path.insert(0, str(BASE_DIR.parents[1] / "karaoke-player"))
    import app_icon

    wsh = Dispatch("WScript.Shell")
    desktop = Path(wsh.SpecialFolders("Desktop"))
    for path in install(wsh, desktop, app_icon.tray_image()):
        print(f"已设置快捷方式图标  {path}")
