"""The system clipboard from a terminal program: copying text, reading an image.

Textual copies with the OSC 52 escape sequence, which only works where the
terminal honours it. So the text is also handed to the system's own clipboard
tool when there is one: clip.exe under WSL and on Windows, pbcopy on macOS,
wl-copy, xclip or xsel on Linux desktops.

A terminal cannot paste an image at all, so an image is read off the
clipboard with the system's tools (ADR 0053): PowerShell under WSL and on
Windows, osascript on macOS, wl-paste or xclip on Linux desktops.
"""

from __future__ import annotations

import base64
import binascii
import os
import shutil
import subprocess
import sys
import tempfile

WSL_CLIP = "/mnt/c/Windows/System32/clip.exe"
WSL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
IMAGE_TIMEOUT = 15  # seconds; a cold PowerShell takes a few


def in_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        with open("/proc/version", encoding="utf-8") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def clipboard_command() -> tuple[list[str], str] | None:
    """The tool that sets the system clipboard here, with the text encoding
    it expects on stdin, or None when there is none."""
    if sys.platform == "win32" or in_wsl():
        clip = shutil.which("clip.exe") or (WSL_CLIP if os.path.exists(WSL_CLIP) else None)
        return ([clip], "utf-16-le") if clip else None  # clip.exe mangles UTF-8; it reads UTF-16
    if sys.platform == "darwin":
        return (["pbcopy"], "utf-8") if shutil.which("pbcopy") else None
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"], "utf-8"
    if os.environ.get("DISPLAY"):
        if shutil.which("xclip"):
            return ["xclip", "-selection", "clipboard"], "utf-8"
        if shutil.which("xsel"):
            return ["xsel", "--clipboard", "--input"], "utf-8"
    return None


def native_copy(text: str) -> bool:
    """Put text on the system clipboard with the system's own tool. Returns
    whether a tool took it; False means only OSC 52 is left to rely on."""
    found = clipboard_command()
    if found is None:
        return False
    command, encoding = found
    try:
        done = subprocess.run(command, input=text.encode(encoding), timeout=5,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


# -- reading an image ------------------------------------------------------------

# The clipboard's PNG as base64 on stdout: as "PNG" when the copying program
# put one there (it keeps transparency), else the bitmap saved as PNG. Through
# stdout rather than a file, so no Windows path of a WSL file is needed. One
# line with no double quotes, given to -Command: it passes unchanged through
# WSL's and Windows' command-line quoting. Not -EncodedCommand, which security
# policies commonly block.
POWERSHELL_IMAGE = "; ".join([
    "Add-Type -AssemblyName System.Windows.Forms, System.Drawing",
    "$bytes = $null",
    "$png = [Windows.Forms.Clipboard]::GetData('PNG')",
    "if ($png -is [IO.Stream]) { $ms = New-Object IO.MemoryStream; $png.CopyTo($ms); $bytes = $ms.ToArray() }"
    " else { $img = [Windows.Forms.Clipboard]::GetImage(); if ($img) { $ms = New-Object IO.MemoryStream;"
    " $img.Save($ms, [Drawing.Imaging.ImageFormat]::Png); $bytes = $ms.ToArray() } }",
    "if ($bytes) { [Console]::Out.Write([Convert]::ToBase64String($bytes)) }",
])


def _osascript_image(dest: str) -> list[str]:
    """osascript's arguments for writing the clipboard's PNG to `dest`, one
    `-e` per line; the script fails when the clipboard holds no image."""
    path = dest.replace("\\", "\\\\").replace('"', '\\"')
    lines = [
        "set png to the clipboard as «class PNGf»",
        f'set fh to open for access POSIX file "{path}" with write permission',
        "set eof fh to 0",
        "write png to fh",
        "close access fh",
    ]
    return [arg for line in lines for arg in ("-e", line)]


def _powershell() -> str | None:
    if sys.platform == "win32":
        return shutil.which("powershell") or shutil.which("pwsh")
    return shutil.which("powershell.exe") or (WSL_POWERSHELL if os.path.exists(WSL_POWERSHELL) else None)


def image_command(dest: str) -> tuple[list[str], str] | None:
    """The command that reads an image off the clipboard here, and where its
    PNG comes out: "base64" or "raw" on stdout, or "file" written to `dest`.
    None when this system has no tool for it."""
    if sys.platform == "win32" or in_wsl():
        ps = _powershell()
        if ps:
            # -STA: the clipboard API wants a single-threaded apartment (pwsh defaults to MTA).
            return [ps, "-NoProfile", "-NonInteractive", "-STA", "-Command", POWERSHELL_IMAGE], "base64"
        if sys.platform == "win32":
            return None
        # WSL without Windows interop: perhaps WSLg's own Linux clipboard below.
    if sys.platform == "darwin":
        return (["osascript", *_osascript_image(dest)], "file") if shutil.which("osascript") else None
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
        return ["wl-paste", "--no-newline", "--type", "image/png"], "raw"
    if os.environ.get("DISPLAY") and shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], "raw"
    return None


def can_read_image() -> bool:
    """Whether this system has a tool to read an image off the clipboard."""
    return image_command(os.devnull) is not None


def read_clipboard_image(timeout: float = IMAGE_TIMEOUT) -> bytes | None:
    """The image on the system clipboard, as the bytes the tool gave (PNG as a
    rule), or None: no image there, no tool, or the tool failed. Blocking;
    the app runs it in a thread."""
    with tempfile.TemporaryDirectory(prefix="mrouteagent-clip-") as tmp:
        dest = os.path.join(tmp, "clipboard.png")
        found = image_command(dest)
        if found is None:
            return None
        command, output = found
        try:
            done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode != 0:
            return None
        if output == "file":
            try:
                with open(dest, "rb") as f:
                    data = f.read()
            except OSError:
                return None
        elif output == "base64":
            try:
                data = base64.b64decode(b"".join(done.stdout.split()), validate=True)
            except (binascii.Error, ValueError):
                return None
        else:
            data = done.stdout
        return data or None
