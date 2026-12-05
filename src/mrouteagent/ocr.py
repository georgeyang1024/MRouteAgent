"""Text recognition for models that cannot see images (ADR 0053).

`view_image` on a text-only model returns the text found in the image, read
on this machine by RapidOCR (`rapidocr` 3.x with onnxruntime), an optional
dependency: `pip install 'mrouteagent[ocr]'`. Nothing here calls a model. The
first look at an image runs the recognition; the result is kept next to the
image as `<id>.ocr.txt` and every later look, from any session, reads that.
One recognition runs at a time across the service, each at most 60 seconds.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import threading
from pathlib import Path
from statistics import median
from typing import Any

log = logging.getLogger("mrouteagent.ocr")

INSTALL_HINT = "pip install 'mrouteagent[ocr]'"
TIMEOUT_S = 60.0
MIN_SCORE = 0.5  # lines recognised with less confidence are dropped
MAX_CHARS = 10_000
# RapidOCR shrinks an image until its long side is at most 2000 pixels before
# it looks for text, which blurs the text of a tall screenshot to nothing; a
# tall image is read in bands of this height instead, overlapping by OVERLAP.
BAND = 1600
OVERLAP = 200
NO_TEXT = "No text was recognised in this image."

_locks: dict[int, asyncio.Lock] = {}  # one per event loop: the service has one, tests make many
_engine: Any = None
_engine_lock = threading.Lock()


class OcrError(Exception):
    """Recognition could not run; the message goes back to the model."""


def available() -> bool:
    """Whether the optional OCR dependency is installed."""
    try:
        return (importlib.util.find_spec("rapidocr") is not None
                and importlib.util.find_spec("onnxruntime") is not None)
    except (ImportError, ValueError):
        return False


def _get_engine() -> Any:
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr import RapidOCR
            _engine = RapidOCR(params={"Global.log_level": "error"})
        return _engine


def _boxes(engine: Any, image: Any, dy: int = 0) -> list[tuple[float, float, float, float, str]]:
    """(left, top, right, bottom, text) of the confident text boxes in `image`, `dy` added to y."""
    result = engine(image)
    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None) or ()
    scores = getattr(result, "scores", None) or ()
    if boxes is None:
        return []
    out = []
    for box, text, score in zip(boxes, txts, scores):
        if not text or not str(text).strip() or float(score) < MIN_SCORE:
            continue
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) + dy for p in box]
        out.append((min(xs), min(ys), max(xs), max(ys), str(text).strip()))
    return out


def recognise(path: Path) -> list[tuple[float, float, float, float, str]]:
    """The text boxes of an image file, tall images read band by band."""
    import cv2
    import numpy as np

    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise OcrError("the image could not be decoded")
    engine = _get_engine()
    height, width = image.shape[:2]
    if height <= 2000 or height <= width * 1.5:
        return _boxes(engine, image)
    # A box belongs to the band its top lies in, split at the middle of each
    # overlap, so a line cut at one band's edge is read whole in the next.
    out = []
    start = 0
    while start < height:
        end = min(height, start + BAND)
        lo = 0 if start == 0 else start + OVERLAP / 2
        hi = height if end >= height else end - OVERLAP / 2
        for box in _boxes(engine, image[start:end], dy=start):
            if lo <= box[1] < hi:
                out.append(box)
        if end >= height:
            break
        start = end - OVERLAP
    return out


def layout(boxes: list[tuple[float, float, float, float, str]]) -> str:
    """The boxes as text in reading order: boxes that overlap vertically form a
    line (left to right), and a gap taller than most lines starts a paragraph."""
    if not boxes:
        return ""
    lines: list[list] = []  # [top, bottom, [(left, text)]]
    for left, top, right, bottom, text in sorted(boxes, key=lambda b: (b[1], b[0])):
        h = bottom - top
        for line in lines[-3:]:
            overlap = min(bottom, line[1]) - max(top, line[0])
            if overlap > 0.5 * min(h, line[1] - line[0]):
                line[0], line[1] = min(top, line[0]), max(bottom, line[1])
                line[2].append((left, text))
                break
        else:
            lines.append([top, bottom, [(left, text)]])
    lines.sort(key=lambda ln: ln[0])
    typical = median(ln[1] - ln[0] for ln in lines) or 1.0
    paragraphs: list[list[str]] = [[]]
    previous_bottom = None
    for top, bottom, parts in lines:
        if previous_bottom is not None and top - previous_bottom > 0.8 * typical and paragraphs[-1]:
            paragraphs.append([])
        paragraphs[-1].append(" ".join(t for _, t in sorted(parts)))
        previous_bottom = bottom
    return "\n\n".join("\n".join(p) for p in paragraphs if p)


async def read_text(store: Any, image_id: str, info: dict) -> str:
    """The OCR text of a stored image, for view_image: from the cache when there
    is one, else recognised now. Raises OcrError when it cannot be done."""
    head = f"OCR text of image #{image_id}:\n"  # what OCR misses, the prompt already says
    cache = store.ocr_path(image_id)
    try:
        body = cache.read_text(encoding="utf-8")
    except OSError:
        body = None
    if body is None:
        if not available():
            raise OcrError(f"This model cannot see images, and text recognition (OCR) is not installed. "
                           f"Install it with: {INSTALL_HINT}")
        loop = asyncio.get_running_loop()
        _lock = _locks.setdefault(id(loop), asyncio.Lock())
        await _lock.acquire()
        work = asyncio.ensure_future(asyncio.to_thread(recognise, store.path(image_id)))
        try:
            boxes = await asyncio.wait_for(asyncio.shield(work), TIMEOUT_S)
        except asyncio.TimeoutError:
            # The thread cannot be stopped: the lock stays taken until it ends.
            work.add_done_callback(lambda _: _lock.release())
            raise OcrError(f"Text recognition took longer than {TIMEOUT_S:g} seconds and was given up.") from None
        except asyncio.CancelledError:
            work.add_done_callback(lambda _: _lock.release())  # the turn was stopped; the thread runs out
            raise
        except Exception as e:
            _lock.release()
            if isinstance(e, OcrError):
                raise
            log.exception("OCR failed for %s", image_id)
            raise OcrError(f"Text recognition failed: {type(e).__name__}: {e}") from e
        else:
            _lock.release()
        body = layout(boxes) or NO_TEXT
        try:
            cache.write_text(body, encoding="utf-8")
        except OSError:
            pass
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS] + f"\n[... {len(body) - MAX_CHARS} more characters not shown]"
    return head + body
