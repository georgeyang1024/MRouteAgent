"""The build program: the PyInstaller arguments and what --install writes."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # build.py is not a package

import build  # noqa: E402


def test_entry_comes_last():
    args = build.pyinstaller_args(onefile=False)
    assert args[-1] == str(build.ENTRY)
    assert "--onefile" not in args


def test_collects_webview():
    args = build.pyinstaller_args(onefile=False)
    assert args[args.index("--collect-all") + 1] == "webview"


def test_bundles_the_service_by_default():
    """自带服务（ADR 0065 修订）：构建整个带上服务本体和它动态挑选的包。"""
    args = build.pyinstaller_args(onefile=False)
    pairs = [args[i + 1] for i, a in enumerate(args) if a == "--collect-all"]
    assert pairs == ["webview", "mrouteagent", "uvicorn", "websockets", "sherpa_onnx"]


def test_no_service_builds_the_window_only():
    args = build.pyinstaller_args(onefile=False, with_service=False)
    pairs = [args[i + 1] for i, a in enumerate(args) if a == "--collect-all"]
    assert pairs == ["webview"] and "sherpa_onnx" not in args


def test_onefile_flag():
    assert "--onefile" in build.pyinstaller_args(onefile=True)


def test_icon_passed_when_present():
    assert build.ICON.exists()
    args = build.pyinstaller_args(onefile=False)
    assert args[args.index("--icon") + 1] == str(build.ICON)


def test_product_paths():
    assert build.product(onefile=True).parent == build.DIST
    assert build.product(onefile=False).parent.name == "mrouteagent-desktop"


def test_desktop_entry_content():
    text = build.desktop_entry("/home/x/.local/bin/mrouteagent-desktop")  # a str: on Windows Path would use backslashes
    assert "Exec=/home/x/.local/bin/mrouteagent-desktop" in text
    assert "StartupWMClass=mrouteagent-desktop" in text
    assert "Icon=mrouteagent" in text
    assert "Name[zh_CN]=MRouteAgent 桌面版" in text
