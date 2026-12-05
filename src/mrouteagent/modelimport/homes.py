"""文件说明：模型导入去哪些主目录找外部 agent（ADR 0072）。
各系统同一条规则：当前系统的主目录，加上与之互通的另一侧。
- Windows：用户主目录，加上每个正在运行的 WSL 发行版的 ``/home/*``（经 ``\\\\wsl.localhost\\<发行版>``
  读取）。停着的发行版不读，因为访问它的路径会把它拉起来，只在结果里点名。
- WSL 内：Linux 主目录，加上 ``/mnt/<盘>/Users`` 下的 Windows 用户目录（和初始复制读的一样）。
- macOS、Linux：只有主目录。
``MROUTEAGENT_SEED_HOME`` 指定后只找那一个目录，和初始复制一致。
时间：2026-11-24
"""

from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

# 主目录的种类
LOCAL = "local"  # 本进程所在系统自己的主目录，只有它认 CODEX_HOME 这类变量
CHOSEN = "chosen"  # MROUTEAGENT_SEED_HOME 指定的那一个目录：CODEX_HOME 这类变量不生效
WINDOWS = "windows"  # 从 WSL 里看到的 Windows 用户目录
WSL = "wsl"  # 从 Windows 看到的 WSL 发行版里的主目录


@dataclass(frozen=True)
class Home:
    """要读的一个主目录。"""
    path: Path  # 本进程能访问的路径
    kind: str = LOCAL  # 种类，见上面的常量
    distro: str = ""  # kind 为 WSL 时是发行版名，否则为 ""

    @property
    def shown(self) -> str:
        """按主目录主人的写法显示：/mnt/c 下的 Windows 目录写成 ``C:\\Users\\me``，发行版里的写成 ``/home/me``。"""
        if self.kind == WINDOWS:
            parts = self.path.parts  # ('/', 'mnt', 'c', 'Users', 'me')
            if len(parts) > 3 and parts[1] == "mnt":
                return str(PureWindowsPath(f"{parts[2].upper()}:\\", *parts[3:]))
        if self.kind == WSL:
            return "/" + "/".join(PureWindowsPath(str(self.path)).parts[1:])
        return str(self.path)


def is_windows() -> bool:
    """本进程是否跑在 Windows 上（WSL 里不算）。"""
    return platform.system() == "Windows"


def import_homes() -> tuple[list[Home], list[str]]:
    """按顺序返回要读的主目录，以及因为没在运行而没读的 WSL 发行版。"""
    override = (os.environ.get("MROUTEAGENT_SEED_HOME") or "").strip()
    if override:
        return [Home(Path(override).expanduser(), CHOSEN)], []
    homes = [Home(Path.home())]
    if is_windows():
        more, stopped = wsl_homes()
        return homes + more, stopped
    from ..tools.shell import running_in_wsl
    if running_in_wsl():
        from ..seed import windows_user_folders
        homes += [Home(p, WINDOWS) for p in windows_user_folders()]
    return homes, []


def _wsl_list(*args: str) -> list[str]:
    """``wsl.exe -l -q`` 列出的发行版名（输出是 UTF-16，设了 WSL_UTF8 时是 UTF-8）。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # 桌面版拉起的服务里不能弹黑窗
    try:
        out = subprocess.run(["wsl.exe", "-l", "-q", *args], capture_output=True, timeout=10,
                             creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    text = out.decode("utf-16-le", errors="ignore") if b"\x00" in out else out.decode("utf-8", errors="ignore")
    return [line.strip().lstrip("\ufeff") for line in text.splitlines() if line.strip().lstrip("\ufeff")]


def _is_tooling(distro: str) -> bool:
    """是不是 Docker Desktop 自带的发行版：它不是人用的环境，不扫。"""
    return distro.lower().startswith("docker-desktop")


def wsl_homes() -> tuple[list[Home], list[str]]:
    """每个正在运行的发行版的 ``/home/*``，以及停着的发行版名。"""
    every = [d for d in _wsl_list() if not _is_tooling(d)]
    running = [d for d in _wsl_list("--running") if not _is_tooling(d)]
    homes: list[Home] = []
    for distro in running:
        for root in (Path(f"\\\\wsl.localhost\\{distro}"), Path(f"\\\\wsl$\\{distro}")):
            try:
                folders = sorted((root / "home").iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            homes += [Home(p, WSL, distro) for p in folders if not p.name.startswith(".") and p.is_dir()]
            break
    return homes, [d for d in every if d not in running]
