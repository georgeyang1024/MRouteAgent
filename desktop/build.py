"""Compile mrouteagent-desktop into a self-contained executable with PyInstaller.

The result needs no Python on the machine it runs on, and it carries the
service: a machine with only this program is a complete mrouteagent desktop
(ADR 0065, revised 2026-12-13). It builds from the Python environment that has
PyInstaller AND the service installed (the window imports the service lazily,
PyInstaller still needs to see it to pack it):

    pip install .. ./desktop[build]     # service and window into one venv
    python build.py                     # a directory under dist/, starts fast
    python build.py --onefile           # one big file, unpacks itself on start
    python build.py --no-service        # window only, as the builds used to be
    python build.py --install           # after building, install for the current
                                        # user: the binary into ~/.local/bin, the
                                        # icon into the icon theme, the menu entry
                                        # into ~/.local/share/applications. On
                                        # Windows it only reports where the result is.

Re-running is safe: PyInstaller overwrites, --install overwrites.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

NAME = "mrouteagent-desktop"
HERE = Path(__file__).resolve().parent
ENTRY = HERE / "app.py"
ICON_ICO = HERE / "assets" / "mrouteagent.ico"
ICON_ICNS = HERE / "assets" / "mrouteagent.icns"
ICON = ICON_ICNS if (sys.platform == "darwin" and ICON_ICNS.exists()) else ICON_ICO
ICON_PNG = HERE / "assets" / "mrouteagent.png"
DIST = HERE / "dist"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the mrouteagent desktop window into a self-contained executable.")
    parser.add_argument("--onefile", action="store_true",
                        help="pack everything into one file instead of a directory; "
                             "starts slower because it unpacks itself every time")
    parser.add_argument("--no-service", action="store_true",
                        help="build the window only, without the bundled service: "
                             "the window then cannot start a service on its own")
    parser.add_argument("--install", action="store_true",
                        help="after building, install the binary, the icon and the "
                             "menu entry for the current user")
    return parser.parse_args(argv)


def pyinstaller_args(onefile: bool, with_service: bool = True) -> list[str]:
    args = [
        "--name", NAME,
        "--noconsole",  # no console window on Windows
        "--noconfirm",  # overwrite an earlier build without asking
        "--collect-all", "webview",  # pywebview picks its backend dynamically
        # pywebview imports its web server lazily, PyInstaller does not see that
        "--hidden-import", "bottle",
        "--hidden-import", "waitress",
        "--hidden-import", "proxy_tools",
        # 自带服务（ADR 0065 修订）：窗口进程里要跑服务本体，整个带进构建。
        # uvicorn 用 importlib 动态挑事件循环和协议实现，PyInstaller 看不见；
        # websockets（网页终端）与 sherpa-onnx（语音识别，原生库，ADR 0060）同理。
        *([] if not with_service else [
            "--collect-all", "mrouteagent",
            "--collect-all", "uvicorn",
            "--collect-all", "websockets",
            "--collect-all", "sherpa_onnx",
        ]),
        "--distpath", str(DIST),
        "--workpath", str(HERE / "build"),
        "--specpath", str(HERE / "build" / "spec"),  # the spec is a byproduct of the arguments
    ]
    if ICON.exists():
        args += ["--icon", str(ICON)]
    if ICON_PNG.exists():
        args += ["--add-data", f"{ICON_PNG}{os.pathsep}assets"]
    if onefile:
        args.append("--onefile")
    args.append(str(ENTRY))
    return args


def product(onefile: bool) -> Path:
    """Where the built binary ends up."""
    exe = ".exe" if os.name == "nt" else ""
    if onefile:
        return DIST / f"{NAME}{exe}"
    return DIST / NAME / f"{NAME}{exe}"


def build(onefile: bool, with_service: bool = True) -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("PyInstaller is not installed: pip install pyinstaller", file=sys.stderr)
        return 1
    if with_service:
        from importlib.util import find_spec
        if find_spec("mrouteagent") is None:
            print("The service is not importable from this environment: install it first "
                  "(pip install ..), or pass --no-service for a window-only build.", file=sys.stderr)
            return 1
    done = subprocess.run([sys.executable, "-m", "PyInstaller"] + pyinstaller_args(onefile, with_service))
    return done.returncode


def desktop_entry(exec_path: Path) -> str:
    """The menu entry pointing at the installed binary (Linux)."""
    return f"""[Desktop Entry]
Type=Application
Name=MRouteAgent Desktop
Name[zh_CN]=MRouteAgent 桌面版
GenericName=Agent 面板
Comment=Open the mrouteagent panel in a desktop window
Comment[zh_CN]=在桌面窗口中打开 mrouteagent 面板
Exec={exec_path}
Icon=mrouteagent
Terminal=false
Categories=Network;
StartupWMClass={NAME}
"""


def install(onefile: bool) -> int:
    """Install for the current user. Linux: the build into
    ~/.local/bin/mrouteagent-desktop (the whole directory: the onedir binary loads
    its _internal/ next to itself), the icon into the icon theme, the menu
    entry into ~/.local/share/applications. Windows: only report where the
    exe is."""
    source = product(onefile)
    if not source.exists():
        print(f"not built yet: {source}", file=sys.stderr)
        return 1
    if os.name == "nt":
        print(f"built: {source}\nPut it anywhere and make a shortcut to it (see README.md).")
        return 0
    if sys.platform == "darwin":
        bundle = DIST / f"{NAME}.app"
        if bundle.exists():
            apps_dir = Path.home() / "Applications"
            apps_dir.mkdir(parents=True, exist_ok=True)
            dst = apps_dir / "MRouteAgent Desktop.app"
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(bundle, dst)
            print(f"installed: {dst}")
            return 0
    home = Path.home()
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if onefile:
        binary = bin_dir / NAME
        shutil.copy2(source, binary)
    else:
        # the onedir binary loads its _internal/ next to itself, so it is
        # installed with everything around it: the whole directory
        app_dir = bin_dir / NAME
        if app_dir.exists():
            shutil.rmtree(app_dir)
        shutil.copytree(source.parent, app_dir)
        binary = app_dir / NAME
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    icon_dir = home / ".local/share/icons/hicolor/256x256/apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ICON_PNG, icon_dir / "mrouteagent.png")

    apps_dir = home / ".local/share/applications"
    apps_dir.mkdir(parents=True, exist_ok=True)
    entry = apps_dir / "mrouteagent-desktop.desktop"
    entry.write_text(desktop_entry(binary), encoding="utf-8")
    subprocess.run(["update-desktop-database", str(apps_dir)], capture_output=True)
    subprocess.run(["gtk-update-icon-cache", "-f", "-t", str(home / ".local/share/icons/hicolor")],
                   capture_output=True)
    print(f"installed: {binary}\nmenu entry: {entry}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    code = build(args.onefile, with_service=not args.no_service)
    if code != 0:
        return code
    if args.install:
        return install(args.onefile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
