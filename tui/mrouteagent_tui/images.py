"""Images in the editor (ADR 0053): what counts as a pasted image path, how an
image is shrunk before upload, and the `[图片 #n]` tokens that stand for the
images of the message being written.

No terminal and no server here. Pillow is imported only when an image is
actually shrunk, so the rest of the TUI runs without it.
"""

from __future__ import annotations

import io
import os
import re
import shlex
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

MAX_SIDE = 1200  # the longest side after shrinking, as in the panel
PNG_LIMIT = 1024 * 1024  # a shrunk PNG above this goes out as JPEG
JPEG_QUALITY = 85
MAX_PER_MESSAGE = 5  # the service refuses more
MAX_SOURCE_BYTES = 50 * 1024 * 1024  # an image file is read whole; beyond this it is refused

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")
UNSUPPORTED_EXTS = (".heic", ".heif", ".svg", ".svgz")  # recognised only to say so
# What Pillow may decode: MPO is how it reads some cameras' JPEGs, DIB a headerless BMP.
DECODABLE = ("PNG", "JPEG", "MPO", "WEBP", "GIF", "BMP", "DIB")


class ImageRefused(Exception):
    """An image the TUI does not attach; the message says why, for the user."""


@dataclass
class Prepared:
    """An image ready to upload."""
    data: bytes
    mime: str
    width: int
    height: int

    @property
    def filename(self) -> str:
        return "image.png" if self.mime == "image/png" else "image.jpg"


# -- shrinking ------------------------------------------------------------------

def fit_size(width: int, height: int, limit: int = MAX_SIDE) -> tuple[int, int]:
    """The size an image goes out at: the longest side at most `limit`, the
    aspect ratio kept, never enlarged."""
    longest = max(width, height)
    if longest <= limit:
        return width, height
    scale = limit / longest
    return max(1, round(width * scale)), max(1, round(height * scale))


def _has_alpha(img) -> bool:
    return img.mode in ("RGBA", "LA", "PA") or (img.mode == "P" and "transparency" in img.info)


def prepare_image(data: bytes) -> Prepared:
    """Shrink an image the way the panel does: longest side at most 1200, no
    crop, no padding, no enlarging; kept as PNG when that is at most 1 MB,
    otherwise JPEG at quality 85 with any transparency flattened on white.
    GIF (its first frame), BMP and WebP come out as PNG or JPEG the same way.
    Raises ImageRefused for anything else (HEIC, SVG, unreadable data)."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ImageRefused("发图需要 Pillow：pip install Pillow") from None
    head = data[:512].lstrip()
    if head.startswith(b"<") and b"<svg" in head.lower():
        raise ImageRefused("不支持 SVG 图片：先转成 PNG 或 JPEG")
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
        raise ImageRefused("不支持 HEIC 图片：先转成 PNG 或 JPEG")
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in DECODABLE:
            raise ImageRefused(f"不支持 {img.format or '这种'} 格式的图片：只收 PNG、JPEG、WebP、GIF、BMP")
        img.seek(0)  # an animation: its first frame
        img.load()
    except ImageRefused:
        raise
    except Image.DecompressionBombError:
        raise ImageRefused("图片像素太多，无法处理") from None
    except Exception:  # Pillow raises a wide range of errors on bad data
        raise ImageRefused("无法识别的图片：只收 PNG、JPEG、WebP、GIF、BMP") from None
    try:
        img = ImageOps.exif_transpose(img)  # a phone photo the right way up, as a browser shows it
    except Exception:
        pass  # a broken orientation tag: the image as stored

    img = img.convert("RGBA") if _has_alpha(img) else img.convert("L" if img.mode in ("1", "L") else "RGB")
    size = fit_size(*img.size)
    if size != img.size:
        img = img.resize(size, Image.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="PNG")
    if out.tell() <= PNG_LIMIT:
        return Prepared(out.getvalue(), "image/png", *size)
    if img.mode == "RGBA":
        flat = Image.new("RGB", img.size, (255, 255, 255))
        flat.paste(img, mask=img.getchannel("A"))
        img = flat
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=JPEG_QUALITY)
    return Prepared(out.getvalue(), "image/jpeg", *size)


def read_image_file(path: str) -> bytes:
    """The bytes of an image file, refused when it is not one we take."""
    ext = os.path.splitext(path)[1].lower()
    if ext in UNSUPPORTED_EXTS:
        raise ImageRefused(f"不支持 {ext[1:].upper()} 图片：先转成 PNG 或 JPEG")
    try:
        if os.path.getsize(path) > MAX_SOURCE_BYTES:
            raise ImageRefused(f"图片文件太大（超过 {MAX_SOURCE_BYTES // 1024 // 1024} MB）：{path}")
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise ImageRefused(f"读不了图片文件 {path}：{e.strerror or e}") from None


# -- pasted paths -----------------------------------------------------------------

_WIN_DRIVE = re.compile(r"^([A-Za-z]):[\\/]")
_WSL_UNC = re.compile(r"^\\\\wsl(?:\.localhost|\$)\\[^\\]+(\\.*)?$", re.IGNORECASE)


def _unquote(token: str) -> str:
    token = token.strip()
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "'\"":
        return token[1:-1]
    return token


def local_path(token: str, wsl: bool = False) -> str:
    """One pasted path as a path of this machine: quotes stripped, a file://
    URL decoded, `~` expanded and, under WSL, a Windows path (C:\\…, or
    \\\\wsl.localhost\\<distro>\\…) mapped to its Linux form."""
    path = _unquote(token)
    if path.lower().startswith("file://"):
        url = urlparse(path)
        path = unquote(url.path)
        if re.match(r"^/[A-Za-z]:/", path):  # file:///C:/x.png
            path = path[1:]
    if wsl:
        drive = _WIN_DRIVE.match(path)
        unc = _WSL_UNC.match(path)
        if drive:
            path = f"/mnt/{drive.group(1).lower()}/" + path[3:].replace("\\", "/")
        elif unc:
            path = (unc.group(1) or "\\").replace("\\", "/")
    return os.path.expanduser(path)


def _is_image_name(path: str) -> bool:
    return path.lower().endswith(IMAGE_EXTS + UNSUPPORTED_EXTS)


def pasted_image_paths(text: str, wsl: bool = False, exists=os.path.isfile) -> list[str]:
    """The image files a paste names, or [] when it is ordinary text.

    A terminal pastes a dragged file as its path: quoted, with spaces escaped
    by a backslash, as a file:// URL, or several separated by spaces. The paste
    counts only when every part is an existing file with an image extension
    (HEIC and SVG included, so they can be refused with a reason)."""
    text = text.strip()
    if not text or "\n" in text or len(text) > 4096:
        return []
    whole = local_path(text, wsl)
    if _is_image_name(whole) and exists(whole):
        return [whole]
    windows_style = bool(_WIN_DRIVE.match(_unquote(text)) or text.startswith("\\\\"))
    try:
        # A Windows path keeps its backslashes; a POSIX one may escape spaces with them.
        parts = shlex.split(text, posix=not windows_style)
    except ValueError:
        return []
    paths = [local_path(p, wsl) for p in parts]
    if paths and all(_is_image_name(p) and exists(p) for p in paths):
        return paths
    return []


def pasted_file_paths(text: str, wsl: bool = False, exists=os.path.exists) -> list[str]:
    """The local paths a paste names as a whole, or [] when it is not one.

    A terminal drops a dragged file — image or not, folder included — as its
    path; here every part only has to exist on this machine, whatever its
    name, so the TUI can say the paths were taken in as file references
    (spec 0103) while inserting them as plain text. The parsing mirrors
    pasted_image_paths: same quoting, escaping, file:// and WSL handling,
    without the image-extension rule."""
    text = text.strip()
    if not text or "\n" in text or len(text) > 4096:
        return []
    whole = local_path(text, wsl)
    if exists(whole):
        return [whole]
    windows_style = bool(_WIN_DRIVE.match(_unquote(text)) or text.startswith("\\\\"))
    try:
        # A Windows path keeps its backslashes; a POSIX one may escape spaces with them.
        parts = shlex.split(text, posix=not windows_style)
    except ValueError:
        return []
    paths = [local_path(p, wsl) for p in parts]
    if paths and all(exists(p) for p in paths):
        return paths
    return []


# -- the [图片 #n] tokens of the draft ---------------------------------------------

TOKEN_RE = re.compile(r"\[图片 #(\d+)\]")


def placeholder(n: int) -> str:
    return f"[图片 #{n}]"


def present_numbers(text: str, known) -> list[int]:
    """The numbers of the draft's images whose token is still in the text, in
    the order they appear (a token written twice counts once)."""
    seen: list[int] = []
    for m in TOKEN_RE.finditer(text):
        n = int(m.group(1))
        if n in known and n not in seen:
            seen.append(n)
    return seen


def next_number(text: str, known) -> int:
    """The number a new image of this draft gets: one past the highest still in it."""
    return max(present_numbers(text, known), default=0) + 1


def draft_message(text: str, images: dict[int, dict]) -> tuple[str, list[dict]]:
    """What a draft sends: its text with the image tokens taken out (each with
    one following space), and the images whose token is still there, in
    the order of their tokens. A token of no known image stays as text."""
    order = present_numbers(text, images)

    def drop(m: re.Match) -> str:
        return "" if int(m.group(1)) in images else m.group(0)

    clean = re.sub(r"\[图片 #(\d+)\][ \t]?", drop, text)
    return clean.strip(), [images[n] for n in order]


def token_before(line: str, column: int) -> int | None:
    """Where the token that ends right at `column` starts, if one does; for
    Backspace, which removes a token whole."""
    m = re.search(r"\[图片 #\d+\]$", line[:column])
    return m.start() if m else None


def token_after(line: str, column: int) -> int | None:
    """Where the token that starts right at `column` ends, if one does; for Delete."""
    m = TOKEN_RE.match(line, column)
    return m.end() if m else None
