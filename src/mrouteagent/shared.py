"""Shared files: per-session directory, no-token sandboxed /shared/ app, uploads
(ADR 0143; spec §4).

`/shared` is a self-contained ASGI app mounted outside /api. It carries every
security response header itself and is the only place that opens files for
unauthenticated preview/download.
"""

from __future__ import annotations

import html
import json
import mimetypes
import os
import re
import secrets
import shutil
import stat
from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

SHARED_HEADERS = {
    "Content-Security-Policy": "sandbox allow-scripts allow-forms allow-popups allow-downloads",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
    "Cache-Control": "no-store",
    "Access-Control-Allow-Origin": "*",
}
BAD_SEGMENT = re.compile(r"[\x00\\:]")
TEXT_WRAP_MAX = 2 * 1024 * 1024
MD_WRAP_MAX = 5 * 1024 * 1024
TEXT_WRAP_TYPES = ("text/plain", "text/x-", "application/json", "application/xml",
                   "application/javascript", "text/css", "text/csv")
HTML_SAFE_CHARS = re.compile(r"[^\w\u4e00-\u9fff .()\-]")


class TooLarge(Exception):
    """Upload exceeded the configured limit; caller maps it to HTTP 413."""


def _data_dir(db) -> Path:
    return Path(db.path).parent if db.path != ":memory:" else Path.cwd()


def shared_dir(db, session_id: str) -> Path:
    return _data_dir(db) / "shared" / session_id


def ensure_share_id(db, session_id: str) -> str:
    """A random per-session 32-hex share id, generated once and stored."""
    session = db.get_session(session_id)
    if session is None:
        return ""
    share_id = session.get("share_id") or ""
    if not share_id:
        share_id = secrets.token_hex(16)
        db.execute("UPDATE sessions SET share_id = ? WHERE id = ?", (share_id, session_id))
    return share_id


def ensure_dir(db, session_id: str) -> Path:
    ensure_share_id(db, session_id)
    path = shared_dir(db, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _safe_filename(name: str) -> str:
    """Keep basename, Chinese, spaces and brackets; strip path/control chars."""
    name = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[\x00-\x1f\x7f:<>\"|?*]", "", name).strip()
    if not name or name in (".", "..") or name.startswith("."):
        raise ValueError("文件名不合法")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    if len(name.encode("utf-8")) > 180:
        stem = stem.encode("utf-8")[:140].decode("utf-8", "ignore")
    return f"{stem}.{ext}" if ext else stem


def save_upload(db, session_id: str, filename: str, reader, max_mb: int) -> dict:
    """Stream one upload into `<data>/shared/<session_id>/`, counting bytes as
    they arrive so an oversized file is stopped immediately (413)."""
    name = _safe_filename(filename)
    directory = ensure_dir(db, session_id)
    limit = int(max_mb) * 1024 * 1024
    stem, dot, ext = name.rpartition(".") if "." in name else (name, "", "")
    candidate = name
    n = 0
    while True:
        target = directory / candidate
        if not target.exists():
            try:
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                pass  # concurrent upload took the name: try the next sequence number
        n += 1
        candidate = f"{stem}-{n}.{ext}" if dot else f"{stem}-{n}"
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := reader(64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise TooLarge(f"file exceeds {max_mb}MiB")
                out.write(chunk)
    except BaseException:
        # 413 (or any failure) must not leave a half-written file behind.
        try:
            target.unlink()
        except OSError:
            pass
        raise
    return {"path": candidate, "size": size}


def _content_type(name: str) -> str:
    kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if kind.startswith("text/"):
        return kind + "; charset=utf-8"
    return kind


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    """Single byte range; multiple or invalid ranges return the whole file."""
    if not header or "," in header or not header.startswith("bytes="):
        return None
    spec = header[6:].strip()
    if "-" not in spec:
        return None
    start_s, _, end_s = spec.partition("-")
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            return max(0, size - suffix), size - 1
        start = int(start_s)
        end = int(end_s) if end_s else size - 1
        if start < 0 or end < start or start >= size:
            return None
        return start, min(end, size - 1)
    except ValueError:
        return None


def _wrap_text(text: str, name: str) -> bytes:
    title = html.escape(name)
    body = html.escape(text)
    return (f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{color-scheme:light dark}}
body{{margin:0;font:14px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;background:#fff;color:#1f2328}}
pre{{margin:0;padding:1rem 1.25rem;white-space:pre-wrap;word-break:break-word}}
@media(prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}}}
</style><pre>{body}</pre>""").encode("utf-8")


def _wrap_markdown(text: str, name: str) -> bytes:
    """Self-contained Markdown preview page: inline renderer, no extra requests.

    The source text travels as a JSON string (with `<`, `>`, `&` escaped so it
    can never close the script element) and is parsed once — no HTML entity
    escaping, so `<`, `>`, `&`, `"` render as written."""
    title = html.escape(name)
    payload = (json.dumps(text, ensure_ascii=False)
               .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    return (f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{color-scheme:light dark}}body{{margin:0;padding:1.25rem 1.5rem;font:15px/1.7 system-ui,sans-serif;background:#fff;color:#1f2328}}
pre,code{{font-family:ui-monospace,Menlo,monospace;background:#f6f8fa;padding:.1em .3em;border-radius:4px}}
pre{{padding:.8em;overflow:auto}}blockquote{{border-left:3px solid #888;margin:0;padding-left:1em;opacity:.85}}
table{{border-collapse:collapse}}td,th{{border:1px solid #8883;padding:.3em .6em}}
@media(prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}pre,code{{background:#161b22}}}}
</style><div id="md"></div><script id="src" type="text/plain">{payload}</script>
<script>
const esc=s=>s.replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}})[c]);
const src=JSON.parse(document.getElementById('src').textContent);
function inline(s){{
 s=esc(s);
 s=s.replace(/`([^`]+)`/g,'<code>$1</code>');
 s=s.replace(/\\[([^\\]]+)\\]\\((https?:[^)\\s]+)\\)/g,'<a href="$2" rel="noopener">$1</a>');
 s=s.replace(/\\*\\*([^*]+)\\*\\*/g,'<strong>$1</strong>');
 return s;
}}
const out=[],lines=src.split('\\n');let inCode=false,list=false;
const closeList=()=>{{if(list){{out.push('</ul>');list=false;}}}};
for(let line of lines){{
 if(line.startsWith('```')){{closeList();out.push(inCode?'</code></pre>':'<pre><code>');inCode=!inCode;continue;}}
 if(inCode){{out.push(esc(line)+'\\n');continue;}}
 if(/^\\s*$/.test(line)){{closeList();continue;}}
 let m=line.match(/^(#{{1,6}})\\s+(.*)$/);
 if(m){{closeList();out.push('<h'+m[1].length+'>'+inline(m[2])+'</h'+m[1].length+'>');continue;}}
 if(line.startsWith('> ')){{closeList();out.push('<blockquote>'+inline(line.slice(2))+'</blockquote>');continue;}}
 if(/^[-*]\\s+/.test(line)){{if(!list){{out.push('<ul>');list=true;}}out.push('<li>'+inline(line.replace(/^[-*]\\s+/,''))+'</li>');continue;}}
 closeList();out.push('<p>'+inline(line)+'</p>');
}}
closeList();if(inCode)out.push('</code></pre>');
document.getElementById('md').innerHTML=out.join('');
</script>""").encode("utf-8")


def _open_checked_posix(base: Path, parts: list[str]):
    """POSIX branch: open segment by segment with O_NOFOLLOW and close every
    intermediate fd on every outcome (no fd leak on a refused path)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(base, flags)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, flags, dir_fd=fd)
            try:
                os.close(fd)
            except OSError:
                pass
            fd = nxt
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                return None
        st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            return None
        file_fd = os.open(parts[-1], flags, dir_fd=fd)
        try:
            file_st = os.fstat(file_fd)
            if stat.S_ISDIR(file_st.st_mode):
                os.close(file_fd)
                return None
        except OSError:
            os.close(file_fd)
            raise
        os.close(fd)
        fd = -1
        return file_fd, file_st
    except OSError:
        return None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _open_checked(base: Path, rel: str):
    """Open a relative path one segment at a time with O_NOFOLLOW on POSIX,
    refusing dot segments, hidden segments, colon segments and symlinks."""
    parts = rel.split("/")
    if not parts or any(p == "" or p in (".", "..") or p.startswith(".")
                        or BAD_SEGMENT.search(p) for p in parts):
        return None
    if os.name == "posix":
        return _open_checked_posix(base, parts)
    # Windows: open then verify the resolved target stays inside base and is not a link.
    target = base.joinpath(*parts)
    try:
        if not target.resolve().is_relative_to(base.resolve()):
            return None
        if any(p.is_symlink() for p in [base.joinpath(*parts[:i + 1]) for i in range(len(parts))]):
            return None
        st = target.stat()
        if stat.S_ISDIR(st.st_mode):
            return None
        return os.open(target, os.O_RDONLY | getattr(os, "O_BINARY", 0)), st
    except OSError:
        return None


def _read_fd_all(fd: int) -> bytes:
    """Read a whole already-open fd without closing it (small wrapped files)."""
    chunks = []
    while True:
        chunk = os.read(fd, 64 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _resp(body: bytes, status: int = 200, *, content_type: str = "application/octet-stream",
          extra: dict | None = None) -> Response:
    headers = dict(SHARED_HEADERS)
    if extra:
        headers.update(extra)
    return Response(body, status_code=status, media_type=content_type, headers=headers)


def make_shared_app(state):
    """Bind `state` into the ASGI app and normalize the mounted path.

    Starlette's Router updates the scope with `root_path` from Mount.matches
    but leaves `path` as `/shared/...`, while calling the mount app directly
    gives `/-/ping`. Both must resolve to `/-/ping` inside shared_app.
    """
    async def app(scope, receive, send):
        path = scope.get("path", "")
        if path == "/shared":
            path = "/"
        elif path.startswith("/shared/"):
            path = path[len("/shared"):]
        child = {**scope, "path": path}
        await shared_app(child, receive, send, state=state)
    return app


async def shared_app(scope, receive, send, *, state=None):
    """ASGI app mounted at /shared (with /shared stripped from path)."""
    if scope["type"] != "http":
        return
    request = Request(scope, receive)
    if request.method not in ("GET", "HEAD"):
        await _resp(b"method not allowed", 405)(scope, receive, send)
        return
    raw_target = scope.get("raw_path") or scope.get("path", "").encode("utf-8", "surrogateescape")
    if b".." in raw_target or b"%2e%2e" in raw_target.lower() or b"\\" in raw_target:
        await _resp(b"not found", 404)(scope, receive, send)
        return
    state = state or scope.get("mrouteagent_state")
    db = state.db if state is not None else None
    path = scope.get("path", "")
    if path.startswith("/"):
        path = path[1:]
    if path == "-/ping":
        body = json.dumps({"mrouteagent": getattr(state, "ping_id", "")}).encode() \
            if state is not None else b"{}"
        await _resp(body, content_type="application/json")(scope, receive, send)
        return
    if db is None:
        await _resp(b"not found", 404)(scope, receive, send)
        return
    share_id, slash, rel = path.partition("/")
    # httpx/Starlette normalize `..` before the app sees the path; reject
    # literal dot segments too so traversal can never be served.
    if re.search(r"(?:^|/)\.+(?:/|$)", rel):
        await _resp(b"not found", 404)(scope, receive, send)
        return
    if not slash or not rel or not re.fullmatch(r"[0-9a-f]{32}", share_id):
        await _resp(b"not found", 404)(scope, receive, send)
        return
    row = db.one("SELECT id, deleted_at FROM sessions WHERE share_id = ?", (share_id,))
    if row is None or row["deleted_at"] is not None:
        await _resp(b"not found", 404)(scope, receive, send)
        return
    base = shared_dir(db, row["id"])
    opened = _open_checked(base, rel)
    if opened is None:
        await _resp(b"not found", 404)(scope, receive, send)
        return
    fd, st = opened
    name = rel.rsplit("/", 1)[-1]
    kind = _content_type(name)
    download = request.query_params.get("download") == "1"
    raw = request.query_params.get("raw") == "1"
    size = st.st_size
    rng = _parse_range(request.headers.get("range") or "", size) if size else None
    start, end = rng if rng else (0, size - 1)
    extra: dict[str, Any] = {}
    if download:
        extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
    status = 206 if rng else 200
    if rng:
        extra["Content-Range"] = f"bytes {start}-{end}/{size}"
    # HEAD carries the same headers as GET (content type/length/range); body empty.
    as_page = (not download and not raw and not rng
               and (request.headers.get("sec-fetch-dest") == "document"
                    or (request.url.scheme == "http"
                        and (host := request.headers.get("host", "")).split(":")[0] in ("127.0.0.1", "localhost")
                        and "text/html" in (request.headers.get("accept") or ""))))
    wrapped: bytes | None = None
    if as_page:
        suffix = Path(name).suffix.lower()
        wrap_kind = ""
        if suffix == ".md" and size <= MD_WRAP_MAX:
            wrap_kind = "md"
        elif size <= TEXT_WRAP_MAX and (kind.startswith(TEXT_WRAP_TYPES) or suffix in
                                        (".py", ".js", ".ts", ".vue", ".json", ".md", ".sh", ".toml", ".yaml")):
            wrap_kind = "text"
        if wrap_kind:
            try:
                data = _read_fd_all(fd)
                text = data.decode("utf-8")
                wrapped = _wrap_markdown(text, name) if wrap_kind == "md" else _wrap_text(text, name)
                kind, status = "text/html; charset=utf-8", 200
                try:
                    os.close(fd)
                except OSError:
                    pass
                fd = -1
            except UnicodeDecodeError:
                pass  # not UTF-8: served as its raw MIME below
            except OSError:
                try:
                    os.close(fd)
                except OSError:
                    pass
                await _resp(b"not found", 404)(scope, receive, send)
                return
    if wrapped is not None:
        extra["Content-Length"] = str(len(wrapped))
        body = b"" if request.method == "HEAD" else wrapped
        await _resp(body, status, content_type=kind, extra=extra)(scope, receive, send)
        return
    full_len = (end - start + 1) if rng and end >= start else (size if not rng else 0)
    if size == 0:
        full_len = 0
    extra["Content-Length"] = str(full_len)
    if request.method == "HEAD" or full_len <= 0:
        try:
            os.close(fd)
        except OSError:
            pass
        await _resp(b"", status, content_type=kind, extra=extra)(scope, receive, send)
        return
    async def stream():
        with os.fdopen(fd, "rb") as f:
            f.seek(start)
            remaining = full_len
            while remaining > 0:
                try:
                    chunk = f.read(min(64 * 1024, remaining))
                except OSError:
                    break
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
    headers = {**SHARED_HEADERS, **extra}
    await StreamingResponse(stream(), status_code=status, media_type=kind,
                            headers=headers)(scope, receive, send)


REF_LIKE = re.compile(r"[\w\u4e00-\u9fff.()\-]+\.[A-Za-z0-9]{1,12}")
FENCE = re.compile(r"^\s*(```|~~~)")
LINK_DEF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+")
MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
HTML_TAG = re.compile(r"<[^>]+>")


def _masked_text(text: str) -> str:
    """Blank out regions where a filename mention must not be recognized:
    fenced/indented code, HTML tags, reference link definitions, URLs."""
    lines = text.splitlines(keepends=True)
    out = []
    in_fence = None
    for line in lines:
        stripped = line.lstrip()
        if in_fence:
            if FENCE.match(stripped):
                in_fence = None
            out.append(" " * len(line))
            continue
        m = FENCE.match(stripped)
        if m:
            in_fence = m.group(1)[:3]
            out.append(" " * len(line))
            continue
        if line.startswith(("    ", "\t")) or LINK_DEF.match(line):
            out.append(" " * len(line))
            continue
        s = HTML_TAG.sub(lambda h: " " * len(h.group()), line)
        s = re.sub(r"https?://\S+", lambda h: " " * len(h.group()), s)
        if s.lstrip().startswith("{"):
            try:
                json.loads(s.strip())
            except ValueError:
                pass
            else:
                out.append(" " * len(line))
                continue
        out.append(s)
    return "".join(out)


def _list_files(shared_dir: Path) -> list[str]:
    """Up to 20000 entries, shallow first, '/'-separated relative paths."""
    if not shared_dir.is_dir():
        return []
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(shared_dir, followlinks=False):
        dirnames.sort()
        filenames.sort()
        root = Path(dirpath)
        for name in filenames:
            rel = (root / name).relative_to(shared_dir).as_posix()
            if not name.startswith(".") and "." in name:
                found.append(rel)
            if len(found) >= 20000:
                log.warning("共享目录 %s 文件数超过 20000，仅识别前 20000 项", shared_dir)
                return found
    return found


def detect_refs(shared_dir: Path | None, text: str) -> list[str]:
    """Recognize full relative paths of real shared files in final reply text.

    The order is the order of first appearance in `text`, deduplicated.
    """
    if not text or shared_dir is None or not REF_LIKE.search(text):
        return []
    masked = _masked_text(text)
    if not REF_LIKE.search(masked):
        return []
    files = _list_files(Path(shared_dir))
    if not files:
        return []
    # Longest first so `sub/report.html` wins over `report.html` when both match.
    files.sort(key=lambda p: (-len(p), p))
    found: list[str] = []
    seen: set[str] = set()
    # Scan candidate spans left-to-right; skip longer matches and non-delimiter
    # boundaries so `report.html.bak` and `中文report.html` are not recognized.
    for m in re.finditer(r"[^\s\])\s>\"'`{}]+", masked):
        span = m.group()
        for rel in files:
            if rel in seen or rel not in span:
                continue
            for pos in (i for i in range(len(span)) if span.startswith(rel, i)):
                before = span[pos - 1] if pos else ""
                after = span[pos + len(rel)] if pos + len(rel) < len(span) else ""
                if before and not re.match(r"[\s(\[`'\"（(，,。.:：;；!！?？]", before):
                    continue
                if after and after not in r"\s)]>'\"`，,。.；;!！?？":
                    continue
                found.append(rel)
                seen.add(rel)
                break
    return found


def _escape_label(name: str) -> str:
    return re.sub(r"([\\`*_{}\[\]()#+\-!|])", r"\\\1", name)


def rewrite_links(text: str, refs: list[str], share_id: str, base: str) -> str:
    """Replace recognized relative paths in place with Markdown links.

    Existing Markdown links have only their target replaced (keeping the label
    and any #fragment); link text is never re-wrapped.
    """
    if not text or not share_id or not base or not refs:
        return text
    prefixes = {rel: f"{base}/shared/{share_id}/{rel}" for rel in refs}
    longest = sorted(prefixes, key=len, reverse=True)

    def replace_target(m):
        label, target = m.group(1), m.group(2)
        dest, frag = target.split("#", 1) if "#" in target else (target, "")
        for rel in longest:
            if dest == rel or dest.endswith("/" + rel):
                if dest.startswith(("http://", "https://")):
                    return m.group()
                return f"[{label}]({prefixes[rel]}" + (f"#{frag}" if frag else "") + ")"
        return m.group()

    out = []
    in_fence = None
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if in_fence:
            if FENCE.match(stripped):
                in_fence = None
            out.append(line)
            continue
        m = FENCE.match(stripped)
        if m:
            in_fence = m.group(1)[:3]
            out.append(line)
            continue
        if line.startswith(("    ", "\t")) or LINK_DEF.match(line):
            out.append(line)
            continue
        line = MD_LINK.sub(replace_target, line)
        # Wrap plain mentions outside HTML tags, Markdown links, inline code
        # and URLs.
        chunks = re.split(r"(<[^>]+>|\[[^\]]*\]\([^)]+\)|`[^`]+`|https?://\S+)", line)
        for i, chunk in enumerate(chunks):
            if chunk.startswith("`") and chunk.endswith("`") and len(chunk) > 2:
                inner = chunk[1:-1]
                for rel in longest:
                    if inner == rel:
                        inner = f"[{_escape_label(rel)}]({prefixes[rel]})"
                        break
                chunks[i] = "`" + inner + "`"
                continue
            if i % 2 == 1:
                continue
            for rel in longest:
                pattern = re.compile(r"(?<![\w\u4e00-\u9fff./\\-`])" + re.escape(rel) +
                                     r"(?![\w\u4e00-\u9fff./\\-`])")
                chunk = pattern.sub(lambda _: f"[{_escape_label(rel)}]({prefixes[rel]})", chunk)
            chunks[i] = chunk
        out.append("".join(chunks))
    return "".join(out)


def link_base(public_url: str, request=None) -> str:
    url = (public_url or "").rstrip("/")
    if url:
        return url
    if request is None:
        return ""
    host = request.headers.get("host") or ""
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    return f"{scheme}://{host}" if host else ""


def attach_uploaded(text: str, uploads: list[dict], shared_dir: Path | None) -> str:
    """Append an <uploaded_files> section with relative path, size and full path."""
    if not uploads or shared_dir is None:
        return text
    lines = ["<uploaded_files>"]
    for u in uploads:
        rel = str(u.get("path") or "")
        if not rel:
            continue
        lines.append(f"- {rel} ({int(u.get('size') or 0)} bytes): {Path(shared_dir) / rel}")
    lines.append("</uploaded_files>")
    return text + "\n\n" + "\n".join(lines)


def cleanup_orphans(db) -> int:
    """Remove shared directories whose session no longer exists (spec §4.7)."""
    root = _data_dir(db) / "shared"
    if not root.is_dir():
        return 0
    removed = 0
    for entry in list(root.iterdir()):
        if not entry.is_dir():
            continue
        if db.one("SELECT 1 AS x FROM sessions WHERE id = ?", (entry.name,)) is None:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
    return removed


def delete_session_dir(db, session_id: str) -> None:
    shutil.rmtree(shared_dir(db, session_id), ignore_errors=True)
