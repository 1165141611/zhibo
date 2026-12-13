"""在 Windows x64 构建，所有下载和产物均局限于本目录。"""
from pathlib import Path
import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parent
DEPS = ROOT / ".deps"
OUT = ROOT / "build"
BUNDLE = OUT / "LiveRemote.vst3"
BINARY = BUNDLE / "Contents/x86_64-win/LiveRemote.vst3"
LLVM = "llvm-mingw-20261202-ucrt-x86_64"
SHA = "89853ceeae5863c9e69b13576d0da910b586aff5b250a3a4c2951cd71b497158"


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def checkout(name, repo, revision):
    dest = DEPS / name
    if not (dest / ".git").is_dir():
        run("git", "init", "--quiet", dest)
    if subprocess.run(["git", "-C", dest, "rev-parse", "--verify", "--quiet", "HEAD"],
                      stdout=subprocess.DEVNULL).returncode:
        run("git", "-C", dest, "fetch", "--depth=1", f"https://github.com/{repo}.git", revision)
        run("git", "-C", dest, "checkout", "--detach", "FETCH_HEAD")
    head = subprocess.check_output(["git", "-C", dest, "rev-parse", "HEAD"], text=True).strip()
    if head != revision:
        raise RuntimeError(f"{name} 版本不符，预期 {revision}，实际 {head}")


def prepare():
    DEPS.mkdir(exist_ok=True)
    checkout("pluginterfaces", "steinbergmedia/vst3_pluginterfaces",
             "4f547e8e102b47de4a8b8aaf343c73b700786372")
    checkout("presonus", "fenderdigital/presonus-plugin-extensions",
             "9eb786058ed0ab29ee3771023e9b91ed9fbcc06d")
    cxx = DEPS / LLVM / "bin/clang++.exe"
    if not cxx.exists():
        archive = DEPS / (LLVM + ".zip")
        url = "https://github.com/mstorsjo/llvm-mingw/releases/download/20261202/" + archive.name
        run("curl.exe", "-fL", "--retry", "2", "-o", archive, url)
        with archive.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != SHA:
                raise RuntimeError("编译器压缩包的 SHA-256 校验未通过")
        run("tar.exe", "-xf", archive, "-C", DEPS)
    # Windows 宿主使用 MSVC ABI，相同类内的重载虚函数按声明的逆序排列。
    # MinGW 按正序。只对构建副本交换这两个声明，使整数写入落在槽 6 而非浮点槽 7。
    lines = (DEPS / "presonus/ipslcontextinfo.h").read_text(encoding="utf-8").splitlines()
    a, b = [n for n, line in enumerate(lines) if "PLUGIN_API setContextInfoValue (" in line]
    if "double value" not in lines[a] or "int32 value" not in lines[b]:
        raise RuntimeError("宿主接口布局已改变，请重新核对 ABI")
    lines[a-1:a+1], lines[b-1:b+1] = lines[b-1:b+1], lines[a-1:a+1]
    includes = OUT / "includes"
    includes.mkdir(parents=True, exist_ok=True)
    (includes / "context.hpp").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return cxx


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true", help="只准备工具链和接口头文件")
    parser.add_argument("--test", action="store_true", help="构建和运行隔离宿主验证")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("仅支持 Windows x64")
    cxx = prepare()
    if not args.prepare:
        flags = [cxx, "-std=c++17", "-static", "-O2", "-Wall", "-Wextra", "-Wno-pragma-pack",
                 "-DNOMINMAX", "-DWIN32_LEAN_AND_MEAN", "-I.deps", "-Ibuild/includes"]
        BINARY.parent.mkdir(parents=True, exist_ok=True)
        run(*flags, "-shared", "-Wl,--no-insert-timestamp", "src/plugin.cpp", "src/controller.cpp",
            "-o", BINARY, "-luser32")
        resources = BUNDLE / "Contents/Resources"
        resources.mkdir(exist_ok=True)
        shutil.copyfile(DEPS / "pluginterfaces/LICENSE.txt", resources / "VST3-LICENSE.txt")
        print(BINARY)
        if args.test:
            run(*flags, "tests/host.cpp", "-o", OUT / "test-host.exe", "-luser32")
            run(sys.executable, "-X", "utf8", "tests/verify.py")
        # 按清单打包，排除调试产物、其他 SDK 和宿主测试文件。
        package = OUT / "LiveRemote-VST3-win-x64.zip"
        with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
            for path in (BINARY, resources / "VST3-LICENSE.txt"):
                archive.write(path, path.relative_to(OUT))
            archive.write(ROOT / "README.md", "README.md")
        print(package)
