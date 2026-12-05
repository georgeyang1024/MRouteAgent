"""Images in a session (ADR 0053).

An attachment is one image file in `<data dir>/attachments`, named
`<width>x<height>_<first 16 hex digits of its sha256>.<format>`, e.g.
`1200x617_63763dc760be4022.png`; that file name is its id. Images stored
before the size went into the name keep their old id (`<hash16>.<format>`). The panel and the TUI shrink an image before they upload it, the service
only checks and stores it; images that downstream MCP tools return are stored
as they come. A message carries its images as the private field `_images`
(a list of ids) and `llm.wire_messages` expands them per model when the turn
is sent: the image itself for a vision model, a placeholder line otherwise.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
import os
import re
import struct
import tempfile
from pathlib import Path
from typing import Any

MAX_BYTES = 10 * 1024 * 1024  # one image, uploaded or returned by a tool
MAX_PER_MESSAGE = 5  # images one message may carry
MAX_PER_TOOL_CALL = 5  # images kept from one tool result
GRACE_S = 24 * 3600  # an image no task refers to is kept this long after it was last touched

# An image id: <width>x<height>_<hash16>.<format>; the older <hash16>.<format> still resolves.
ID_RE = re.compile(r"^(?:\d{1,6}x\d{1,6}_)?[0-9a-f]{16}\.(png|jpg|webp)$")
EXT_MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
# 改写前的语音输入（ADR 0060）留下的录音：<秒数>s_<hash16>.wav，旁边可能还有
# <id>.asr.txt。不再读写，只让清扫能把它们删掉。
LEGACY_AUDIO_ID_RE = re.compile(r"^\d{1,3}s_[0-9a-f]{16}\.wav$")


class ImageError(Exception):
    """An image that cannot be taken; `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# -- format and size, from the file header ------------------------------------
def sniff(data: bytes) -> tuple[str, int, int]:
    """(extension, width, height) of a PNG, JPEG or WebP, read from its header.
    The declared type of an upload or a tool result is never trusted."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return "png", w, h
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", *_jpeg_size(data)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", *_webp_size(data)
    raise ImageError("only PNG, JPEG and WebP images are accepted", 415)


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7 or marker == 0xFF:
            i += 2 if marker != 0xFF else 1
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + length
    raise ImageError("a JPEG without a readable size")


def _webp_size(data: bytes) -> tuple[int, int]:
    chunk = data[12:16]
    if chunk == b"VP8 " and len(data) >= 30:
        w, h = struct.unpack("<HH", data[26:30])
        return w & 0x3FFF, h & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X" and len(data) >= 30:
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    raise ImageError("a WebP without a readable size")


def image_tokens(width: int, height: int) -> int:
    """What one image costs, the OpenAI way (ADR 0053): fit into 2048×2048,
    shrink until the short side is at most 768, then 85 + 170 per 512-pixel tile."""
    if width <= 0 or height <= 0:
        return 85
    w, h = float(width), float(height)
    s = min(1.0, 2048 / max(w, h))
    w, h = w * s, h * s
    s = min(1.0, 768 / min(w, h))
    w, h = w * s, h * s
    return 85 + 170 * math.ceil(w / 512) * math.ceil(h / 512)


# -- what the model reads in place of an image --------------------------------
# These lines depend on the id alone - never on whether the file is still
# there, nor on anything read from the database - so a history is sent as the
# same text every time and keeps its prompt cache. An image whose file has
# gone is noticed only when the model asks for it (view_image says so).
def placeholder(image_id: str, hint: str = "") -> str:
    """The line an image is replaced by. `hint` says what the model can do about it."""
    return f"[image #{image_id}{(' — ' + hint) if hint else ''}]"


def label(image_id: str) -> str:
    """The caption right before an image a vision model sees, naming it, so the
    model knows its id. Worded unlike a placeholder (`[image #<id> ...]`): the
    image follows it, there is nothing to look up."""
    return f"Image #{image_id}:"


LABEL_TOKENS = 15  # what that line costs, roughly

HINT_TEXT_MODEL = "you cannot see images; call view_image to read the text in it"
HINT_SHOWN_NEXT = "shown in the next message"


# -- the files -------------------------------------------------------------------
def attachments_dir(db_path: str) -> Path:
    """`<data dir>/attachments`, next to the database. An in-memory database
    (tests) gets a directory under the system temp directory."""
    if db_path and db_path != ":memory:":
        return Path(os.path.dirname(os.path.abspath(db_path))) / "attachments"
    return Path(tempfile.gettempdir()) / "mrouteagent-attachments"


class Store:
    """The attachment files and their rows."""

    def __init__(self, db: Any):
        self.db = db
        self.dir = attachments_dir(db.path)

    def path(self, image_id: str) -> Path:
        return self.dir / image_id

    def ocr_path(self, image_id: str) -> Path:
        return self.dir / f"{image_id}.ocr.txt"

    def save(self, data: bytes) -> dict:
        """Check and keep one image; the same content is stored once. Returns its row."""
        if len(data) > MAX_BYTES:
            raise ImageError(f"an image may be at most {MAX_BYTES // (1024 * 1024)} MB", 413)
        ext, w, h = sniff(data)
        if w <= 0 or h <= 0:
            raise ImageError("an image without a size")
        image_id = f"{w}x{h}_{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.path(image_id)
        if not target.exists():
            tmp = target.with_name(target.name + f".{os.getpid()}.part")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return self.db.upsert_attachment(image_id, EXT_MIME[ext], w, h, len(data))

    def get(self, image_id: str) -> dict | None:
        """The row of an image whose file is still there, else None."""
        if not isinstance(image_id, str) or not ID_RE.match(image_id):
            return None
        row = self.db.get_attachment(image_id)
        if row is None or not self.path(image_id).is_file():
            return None
        return row

    def data_url(self, image_id: str) -> str | None:
        row = self.get(image_id)
        if row is None:
            return None
        try:
            raw = self.path(image_id).read_bytes()
        except OSError:
            return None
        return f"data:{row['mime']};base64,{base64.b64encode(raw).decode('ascii')}"

    def remove_files(self, image_ids: list[str]) -> None:
        for image_id in image_ids:
            if LEGACY_AUDIO_ID_RE.match(image_id):
                files = (self.path(image_id), self.dir / f"{image_id}.asr.txt")
            elif ID_RE.match(image_id):
                files = (self.path(image_id), self.ocr_path(image_id))
            else:
                continue
            for p in files:
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    pass

    def sweep(self) -> int:
        """The six-hourly pass (ADR 0038): drop the images no task refers to
        that nobody touched for a day. Returns how many went."""
        gone = self.db.sweep_attachments(GRACE_S)
        self.remove_files(gone)
        return len(gone)


# -- images in one turn -----------------------------------------------------------
class TurnImages:
    """What a turn knows about images: whether its image switch is on, the
    model it is using right now (view_image and the wire format follow it),
    and the store. A turn with the switch off still has one, so the images a
    session already holds become placeholders instead of vanishing."""

    def __init__(self, store: Store, on: bool, task_id: str | None = None):
        self.store = store
        self.on = bool(on)
        self.task_id = task_id
        self.model: dict | None = None
        # The ids whose images the model in use has in view right now: shown
        # in the history it is sent. view_image does not send them again.
        self.visible: set[str] = set()
        self._info: dict[str, dict | None] = {}

    def info(self, image_id: str) -> dict | None:
        if image_id not in self._info:
            self._info[image_id] = self.store.get(image_id)
        return self._info[image_id]

    def sees(self, model: dict | None) -> bool:
        """Whether `model` gets the images themselves in this turn."""
        return self.on and bool(model and model.get("vision"))

    def data_url(self, image_id: str) -> str | None:
        return self.store.data_url(image_id)

    def label(self, image_id: str) -> str:
        return label(image_id)

    def tokens(self, image_id: str, vision: bool) -> int:
        info = self.info(image_id)
        if vision and self.on and info is not None:
            return image_tokens(info["width"], info["height"]) + LABEL_TOKENS
        return 25  # the placeholder line

    def placeholder(self, image_id: str, vision: bool) -> str:
        if not self.on:
            return placeholder(image_id)
        return placeholder(image_id, HINT_SHOWN_NEXT if vision else HINT_TEXT_MODEL)

    def link(self, image_ids: list[str]) -> None:
        if self.task_id and image_ids:
            self.store.db.link_attachments(image_ids, self.task_id)

    def take_tool_images(self, raw: list[tuple[bytes, str]]) -> tuple[list[str], str]:
        """Images a tool returned: kept when the switch is on, at most five,
        each up to 10 MB and PNG, JPEG or WebP. Returns the ids kept and a
        note on what was not, for the tool result."""
        if not raw:
            return [], ""
        if not self.on:
            return [], (f"[The tool returned {len(raw)} image(s); images are off in this session, "
                        f"so they were not kept.]")
        kept: list[str] = []
        notes: list[str] = []
        for data, _mime in raw[:MAX_PER_TOOL_CALL]:
            try:
                row = self.store.save(data)
            except ImageError as e:
                notes.append(f"[An image the tool returned was not kept: {e}.]")
                continue
            if row["id"] not in kept:
                kept.append(row["id"])
        if len(raw) > MAX_PER_TOOL_CALL:
            notes.append(f"[{len(raw) - MAX_PER_TOOL_CALL} more image(s) were not kept.]")
        self.link(kept)
        return kept, "\n".join(notes)


def mcp_images(blocks: list[Any] | None) -> list[tuple[bytes, str]]:
    """The images among an MCP tool result's content blocks, decoded."""
    out = []
    for block in blocks or []:
        if getattr(block, "type", None) != "image":
            continue
        try:
            out.append((base64.b64decode(getattr(block, "data", "") or "", validate=False),
                        str(getattr(block, "mimeType", "") or "")))
        except (binascii.Error, ValueError):
            continue
    return out
