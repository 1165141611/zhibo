"""编译独立看播窗口。仅在缺少本地安装包时从 NuGet 下载。"""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


SOURCE = Path(__file__).resolve().with_name("RoomWindow.cs")
QUIET = SOURCE.with_name("quiet.js")
OUTPUT = SOURCE.parent.parent / ".mate-webview"
VERSION = "1.0.4370.26"
URL = (f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/"
       f"microsoft.web.webview2.{VERSION}.nupkg")
SHA256 = "1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4"
LIBRARIES = (
    "lib/net462/Microsoft.Web.WebView2.Core.dll",
    "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
    "runtimes/win-x64/native/WebView2Loader.dll",
)


def build() -> Path:
    """返回编译好的 exe 绝对路径。已运行且版本一致的文件不会被改写。"""
    OUTPUT.mkdir(exist_ok=True)
    package = OUTPUT / "webview.nupkg"
    exe = OUTPUT / "RoomWindow.exe"
    cached = package.is_file()
    if cached:
        data = package.read_bytes()
    else:
        with urlopen(URL, timeout=45) as response:
            data = response.read()
    if sha256(data).hexdigest() != SHA256:
        raise ValueError(f"WebView2 {VERSION} 安装包 SHA256 校验失败，已停止构建。")

    # 验证完整包后只读取固定的三项，用包内原始字节校验本地副本。
    with ZipFile(BytesIO(data)) as archive:
        libs = {OUTPUT / Path(item).name: archive.read(item) for item in LIBRARIES}
    changed = [dll for dll, raw in libs.items() if not dll.is_file() or dll.read_bytes() != raw]
    if (cached and not changed and exe.is_file() and exe.stat().st_size
            and exe.stat().st_mtime_ns >= max(p.stat().st_mtime_ns for p in (SOURCE, QUIET, package))):
        return exe

    csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not csc.is_file():
        raise FileNotFoundError(f"未找到 64 位 .NET Framework 编译器 {csc}")

    # 编译成功后再替换，失败不破坏原有窗口程序，也不操作浏览器用户目录。
    with TemporaryDirectory(dir=OUTPUT) as temp:
        staging = Path(temp)
        if not cached:
            (staging / package.name).write_bytes(data)
            (staging / package.name).replace(package)
        for dll in changed:
            (staging / dll.name).write_bytes(libs[dll])
        refs = [staging / dll.name if dll in changed else dll
                for dll in libs if dll.name != "WebView2Loader.dll"]
        target = staging / exe.name
        subprocess.run([str(csc), "/nologo", "/codepage:65001", "/target:exe", "/platform:x64",
                        f"/out:{target}", f"/resource:{QUIET},quiet.js",
                        *(f"/reference:{dll}" for dll in refs), str(SOURCE)],
                       check=True, cwd=staging, creationflags=subprocess.CREATE_NO_WINDOW)
        for dll in changed:
            (staging / dll.name).replace(dll)
        target.replace(exe)
    return exe


if __name__ == "__main__":
    print(build())
