"""File tools: read, write, edit. Semantics follow the pi coding agent, except
that read prefixes every line with its line number so that evidence can be
cited as path:line.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import os
import unicodedata
from pathlib import Path

from .base import Tool, ToolContext, ToolError

MAX_LINES = 2000
MAX_BYTES = 50 * 1024
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

_file_locks: dict[str, asyncio.Lock] = {}


def resolve_path(cwd: str, path: str) -> Path:
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = Path(cwd) / p
    return p


def _lock_for(path: Path) -> asyncio.Lock:
    """Writes and edits to one file are serialized, across tasks too."""
    key = os.path.normcase(os.path.abspath(path))
    return _file_locks.setdefault(key, asyncio.Lock())


def _fmt_size(n: int) -> str:
    return f"{n / 1024:.1f}KB" if n >= 1024 else f"{n}B"


def _file_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def _check_not_stale(ctx: ToolContext, path: Path, raw: bytes) -> None:
    """Reject write/edit if a previously read file changed externally on disk (ADR 0116)."""
    prev = ctx.read_hashes.get(_file_key(path))
    if prev is not None and _sha1(raw) != prev:
        raise ToolError(
            f"{path} has been modified on disk since you last read it. "
            "Call read again to inspect the latest contents before editing."
        )


def _closest_match_hint(content: str, old: str) -> str:
    """Return the closest matching line window (similarity >= 0.6) to help fix missed edits."""
    hay_lines = content.splitlines()
    old_lines = old.splitlines()
    win = max(1, len(old_lines))
    if not any(ln.strip() for ln in old_lines) or not hay_lines or len(hay_lines) > 2000 or win > 80:
        return ""
    target = "\n".join(ln.strip() for ln in old_lines)
    best_ratio, best_idx = 0.0, 0
    for i in range(max(1, len(hay_lines) - win + 1)):
        candidate = "\n".join(ln.strip() for ln in hay_lines[i:i + win])
        sm = difflib.SequenceMatcher(None, target, candidate)
        if sm.quick_ratio() <= best_ratio:
            continue
        ratio = sm.ratio()
        if ratio > best_ratio:
            best_ratio, best_idx = ratio, i
    if best_ratio < 0.6:
        return ""
    start, end = max(0, best_idx - 1), min(len(hay_lines), best_idx + win + 1)
    snippet = "\n".join(f"{n}\t{hay_lines[n - 1]}" for n in range(start + 1, end + 1))
    return f"\n\nClosest match ({best_ratio:.0%} similar, lines {start + 1}-{end}):\n{snippet}"


# -- read ------------------------------------------------------------------
async def read(args: dict, ctx: ToolContext) -> str:
    path = resolve_path(ctx.cwd, args["path"])
    offset = args.get("offset")
    limit = args.get("limit")
    if not path.exists():
        raise ToolError(f"File not found: {path}")
    if path.is_dir():
        raise ToolError(f"{path} is a directory, not a file. List it with the shell instead.")
    if path.suffix.lower() in IMAGE_SUFFIXES:
        raise ToolError("Reading images is not supported.")
    raw = await asyncio.to_thread(path.read_bytes)
    ctx.read_hashes[_file_key(path)] = _sha1(raw)
    if b"\0" in raw[:8192]:
        raise ToolError(f"{path} looks like a binary file ({_fmt_size(len(raw))}); read cannot show it.")
    text = raw.decode("utf-8-sig", "replace")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [ln.rstrip("\r") for ln in lines]
    total = len(lines)
    if total == 0:
        return "(empty file)"

    start = max(1, int(offset or 1))
    if start > total:
        raise ToolError(f"Offset {start} is beyond end of file ({total} lines total)")
    want = total - start + 1
    if limit is not None:
        want = min(want, max(1, int(limit)))

    out: list[str] = []
    size = 0
    hit_bytes = False
    for i in range(start, start + min(want, MAX_LINES)):
        row = f"{i}\t{lines[i - 1]}"
        row_bytes = len(row.encode("utf-8")) + 1
        if size + row_bytes > MAX_BYTES:
            hit_bytes = True
            if not out:
                raise ToolError(
                    f"Line {i} is {_fmt_size(row_bytes)}, exceeds {_fmt_size(MAX_BYTES)} limit. "
                    f"Use the shell to read part of it."
                )
            break
        out.append(row)
        size += row_bytes

    end = start + len(out) - 1
    body = "\n".join(out)
    if end < total:
        nxt = end + 1
        if hit_bytes:
            body += f"\n\n[Showing lines {start}-{end} of {total} ({_fmt_size(MAX_BYTES)} limit). Use offset={nxt} to continue.]"
        elif len(out) < want:
            body += f"\n\n[Showing lines {start}-{end} of {total}. Use offset={nxt} to continue.]"
        else:
            body += f"\n\n[{total - end} more lines in file. Use offset={nxt} to continue.]"
    return body


# -- write -----------------------------------------------------------------
async def write(args: dict, ctx: ToolContext) -> str:
    path = resolve_path(ctx.cwd, args["path"])
    content = args["content"]
    async with _lock_for(path):
        def _do() -> None:
            if path.is_file():
                _check_not_stale(ctx, path, path.read_bytes())
            path.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8")
            path.write_bytes(data)
            ctx.read_hashes[_file_key(path)] = _sha1(data)
        await asyncio.to_thread(_do)
    return f"Successfully wrote {len(content.encode('utf-8'))} bytes to {path}"


# -- edit ------------------------------------------------------------------
_FUZZY_MAP = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-", "−": "-",
    " ": " ", " ": " ", " ": " ", " ": " ", " ": " ", " ": " ",
    " ": " ", " ": " ", " ": " ", " ": " ", " ": " ", " ": " ", "　": " ",
})


def _fuzzy_line(line: str) -> str:
    return unicodedata.normalize("NFKC", line).translate(_FUZZY_MAP).rstrip()


def _find_all(haystack: str, needle: str) -> list[int]:
    found, i = [], haystack.find(needle)
    while i != -1:
        found.append(i)
        i = haystack.find(needle, i + 1)
    return found


def _fuzzy_spans(content: str, old: str) -> list[tuple[int, int]]:
    """Whole-line matches of `old` in `content`, ignoring trailing whitespace and
    typographic variants of quotes, dashes and spaces. Returns character spans in
    the original content, so the rest of the file is left byte-for-byte alone."""
    lines = content.split("\n")
    want = [_fuzzy_line(ln) for ln in old.split("\n")]
    while want and want[-1] == "":
        want.pop()
    if not want:
        return []
    have = [_fuzzy_line(ln) for ln in lines]
    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln) + 1)
    spans = []
    for i in range(len(have) - len(want) + 1):
        if have[i:i + len(want)] == want:
            last = i + len(want) - 1
            spans.append((starts[i], starts[last] + len(lines[last])))
    return spans


def apply_edits(content: str, edits: list[dict], path: str) -> tuple[str, int, list[int]]:
    """Apply edits to LF-normalized content. Every oldText is matched against the
    original content, must match exactly one region, and regions must not overlap.
    Returns the new content, the number of edits, and the line each replaced
    region starts at — numbered in the original file, in the order of the edits
    array, so the caller can report where every edit landed."""
    many = len(edits) > 1
    spans: list[tuple[int, int, str, int]] = []
    for n, e in enumerate(edits):
        old = e["oldText"].replace("\r\n", "\n")
        new = e["newText"].replace("\r\n", "\n")
        label = f"edits[{n}]" if many else "the exact text"
        if old == "":
            raise ToolError(f"{'edits[%d].oldText' % n if many else 'oldText'} must not be empty in {path}.")
        hits = [(i, i + len(old)) for i in _find_all(content, old)]
        if not hits:
            hits = _fuzzy_spans(content, old)
            if hits and new.endswith("\n") and old.endswith("\n"):
                new = new[:-1]  # the fuzzy span excludes the final newline
        if not hits:
            hint = _closest_match_hint(content, old)
            raise ToolError(
                f"Could not find {label} in {path}. The oldText must match exactly including all "
                f"whitespace and newlines, and must not include the line-number prefix shown by read.{hint}"
            )
        if len(hits) > 1:
            raise ToolError(
                f"Found {len(hits)} occurrences of {'edits[%d]' % n if many else 'the text'} in {path}. "
                f"The text must be unique. Please provide more context to make it unique."
            )
        spans.append((hits[0][0], hits[0][1], new, n))

    spans.sort()
    for a, b in zip(spans, spans[1:]):
        if a[1] > b[0]:
            raise ToolError(
                f"edits[{a[3]}] and edits[{b[3]}] overlap in {path}. "
                f"Merge them into one edit or target disjoint regions."
            )
    # Where each edit landed: the line its matched region starts at in the
    # original file, indexed by the edit's position in the edits array.
    starts = [0] * len(edits)
    for start, _end, _new, n in spans:
        starts[n] = content.count("\n", 0, start) + 1
    out, pos = [], 0
    for start, end, new, _ in spans:
        out.append(content[pos:start])
        out.append(new)
        pos = end
    out.append(content[pos:])
    result = "".join(out)
    if result == content:
        raise ToolError(f"No changes made to {path}: the replacement text is identical to the original.")
    return result, len(spans), starts


def _coerce_edits(args: dict) -> list[dict]:
    """Accept the shapes models commonly get wrong: a JSON string, a single
    object, or top-level oldText/newText."""
    import json

    edits = args.get("edits")
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except ValueError as e:
            raise ToolError("edits must be an array of {oldText, newText} objects.") from e
    if isinstance(edits, dict):
        edits = [edits]
    if edits is None and "oldText" in args and "newText" in args:
        edits = [{"oldText": args["oldText"], "newText": args["newText"]}]
    if not isinstance(edits, list) or not edits:
        raise ToolError("edits must be a non-empty array of {oldText, newText} objects.")
    for e in edits:
        if not isinstance(e, dict) or not isinstance(e.get("oldText"), str) or not isinstance(e.get("newText"), str):
            raise ToolError("Every edit needs string fields oldText and newText.")
    return edits


async def edit(args: dict, ctx: ToolContext) -> str:
    path = resolve_path(ctx.cwd, args["path"])
    edits = _coerce_edits(args)
    if not path.is_file():
        raise ToolError(f"File not found: {path}")
    async with _lock_for(path):
        def _do() -> tuple[int, list[int]]:
            raw = path.read_bytes()
            _check_not_stale(ctx, path, raw)
            bom = raw.startswith(b"\xef\xbb\xbf")
            text = raw.decode("utf-8-sig")
            crlf = "\r\n" in text
            result, count, starts = apply_edits(text.replace("\r\n", "\n"), edits, str(path))
            out_text = result.replace("\n", "\r\n") if crlf else result
            payload = (b"\xef\xbb\xbf" if bom else b"") + out_text.encode("utf-8")
            path.write_bytes(payload)
            ctx.read_hashes[_file_key(path)] = _sha1(payload)
            return count, starts
        try:
            count, starts = await asyncio.to_thread(_do)
        except UnicodeDecodeError as e:
            raise ToolError(f"{path} is not valid UTF-8 text; edit cannot change it.") from e
    where = f"line {starts[0]}" if count == 1 else "lines " + ", ".join(map(str, starts))
    return f"Successfully replaced {count} block(s) in {path} ({where})."


TOOLS = [
    Tool(
        name="read",
        description=(
            "Read the contents of a text file. Each line is prefixed with its line number and a "
            "tab; the prefix is not part of the file. Output is truncated to 2000 lines or 50KB "
            "(whichever is hit first). Use offset/limit for large files. When you need the full "
            "file, continue with offset until complete. Images are not supported."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to read (relative or absolute; relative paths resolve against the working directory)"},
                "offset": {"type": "number", "description": "Line number to start reading from (1-indexed)"},
                "limit": {"type": "number", "description": "Maximum number of lines to read"},
            },
            "required": ["path"],
        },
        handler=read,
    ),
    Tool(
        name="write",
        description=(
            "Write content to a file. Creates the file if it doesn't exist, overwrites if it "
            "does. Automatically creates parent directories."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to write (relative or absolute; relative paths resolve against the working directory)"},
                "content": {"type": "string", "description": "Content to write to the file"},
            },
            "required": ["path", "content"],
        },
        handler=write,
    ),
    Tool(
        name="edit",
        description=(
            "Edit a single file using exact text replacement. Every edits[].oldText must match a "
            "unique, non-overlapping region of the original file. If two changes affect the same "
            "block or nearby lines, merge them into one edit instead of emitting overlapping "
            "edits. Do not include large unchanged regions just to connect distant changes. "
            "Do not include read's line-number prefix in oldText."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit (relative or absolute; relative paths resolve against the working directory)"},
                "edits": {
                    "type": "array",
                    "description": (
                        "One or more targeted replacements. Each edit is matched against the "
                        "original file, not incrementally. Do not include overlapping or nested edits."
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "oldText": {
                                "type": "string",
                                "description": (
                                    "Exact text for one targeted replacement. It must be unique in "
                                    "the original file and must not overlap with any other "
                                    "edits[].oldText in the same call."
                                ),
                            },
                            "newText": {"type": "string", "description": "Replacement text for this targeted edit."},
                        },
                        "required": ["oldText", "newText"],
                    },
                },
            },
            "required": ["path", "edits"],
        },
        handler=edit,
    ),
]
