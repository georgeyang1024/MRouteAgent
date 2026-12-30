"""Token capabilities and the API entry boundary (ADR 0144/0145/0146).

This module is the one place that decides what `api` and `panel` mean. The
panel's write middleware, the integration/webhook gates, A2A and the read
endpoints that disclose `share_id` all go through these functions so the
semantics cannot drift between entrances.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from .auth import extract_token, has_api, has_panel

__all__ = ["has_api", "has_panel", "api_enabled", "panel_token", "is_api_entry_path",
           "API_ENTRY_PATHS", "RETIRED_SETTINGS", "validate_public_url", "PublicUrlError",
           "admin_token"]

# Exact (method, path) pairs exempt from the panel write check. No prefix
# wildcards: a newly added panel write route must be classified explicitly.
API_ENTRY_PATHS = frozenset({
    ("POST", "/api/integrations/messages"),
    ("POST", "/api/integrations/new"),
    ("POST", "/api/integrations/stop"),
    ("POST", "/api/integrations/compact"),
    ("GET", "/api/integrations/status"),
    ("GET", "/api/integrations/events"),
    ("POST", "/api/assistants/webhook"),
    ("POST", "/api/assistants/events"),
    ("GET", "/api/assistants/webhook/tasks/{id}"),
})

RETIRED_SETTINGS = {
    "api_enabled": "给令牌勾「API 接入」",
    "a2a_cwd": "已取消，按令牌分目录",
    "integration_enabled": "给令牌勾「API 接入」",
    "a2a_enabled": "给令牌勾「API 接入」",
    "shared_public_url": "改用 public_url",
    "a2a_public_url": "改用 public_url",
}

_HOST_RE = re.compile(r"^[a-zA-Z0-9.-]+$")
_BAD_CHARS = set("\"'\\<>(){}|^` \t\r\n")


class PublicUrlError(ValueError):
    """A public_url that cannot be safely spliced into cards or links."""


def api_enabled(db) -> bool:
    """Whether any token currently has API access; computed on every call."""
    return db.one("SELECT 1 AS x FROM tokens WHERE api LIMIT 1") is not None


def panel_token(db, headers):
    """The token row when it is valid and may use the panel, else None."""
    row = db.find_token(extract_token(headers))
    return row if has_panel(row) else None


def admin_token(db, headers):
    """The token row when it is valid and is an administrator, else None."""
    row = db.find_token(extract_token(headers))
    return row if row and row.get("admin") else None


def is_api_entry_path(method: str, path: str) -> bool:
    """Whether the request belongs to an API entrance rather than the panel."""
    if (method, path) in API_ENTRY_PATHS:
        return True
    if method == "GET" and re.fullmatch(r"/api/assistants/webhook/tasks/[^/]+", path):
        return True
    return False


def validate_public_url(value: str) -> str:
    """Validate and normalize `public_url` (spec §1.3); '' is valid.

    Only http/https with a host, optional port and optional path prefix are
    accepted: no credentials, query, fragment, quotes, whitespace, control or
    invisible characters, and no `..` path segments.
    """
    value = "" if value is None else str(value)
    if not value:
        return ""
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f or unicode_invisible(ch) or ch in _BAD_CHARS for ch in value):
        raise PublicUrlError("public_url contains forbidden characters")
    if "?" in value or "#" in value or "@" in value:
        raise PublicUrlError("public_url must not contain credentials, query or fragment")
    # urlsplit lowercases and strips brackets from IPv6 hosts; keep the raw
    # netloc for the exact-check below.
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise PublicUrlError("public_url must start with http:// or https://")
    raw_netloc = value.split("://", 1)[1].split("/", 1)[0]
    host = parts.hostname
    if not host:
        raise PublicUrlError("public_url needs a host")
    try:
        port = parts.port
    except ValueError:
        raise PublicUrlError("public_url has an invalid port") from None
    if port is not None and not 1 <= port <= 65535:
        raise PublicUrlError("public_url has an invalid port")
    # Bracketed IPv6 or a plain hostname; the raw netloc must match exactly.
    netloc = raw_netloc.lower()
    if netloc.startswith("[") and "]" in netloc:
        inside = netloc[1:netloc.index("]")]
        try:
            ipaddress.IPv6Address(inside)
        except ValueError:
            raise PublicUrlError("public_url has an invalid IPv6 host") from None
        expected = f"[{inside}]" + (f":{port}" if port is not None else "")
    else:
        if not _HOST_RE.match(host) or host.startswith(".") or host.endswith(".") or ".." in host:
            raise PublicUrlError("public_url has an invalid host")
        expected = host + (f":{port}" if port is not None else "")
    if netloc != expected:
        raise PublicUrlError("public_url has an invalid host or port")
    path = parts.path
    if path and (not path.startswith("/") or ".." in path.split("/") or "//" in path):
        raise PublicUrlError("public_url has an invalid path")
    return (value[:-1] if value.endswith("/") and len(value) > len(parts.scheme) + 3 else value).rstrip("/")


def unicode_invisible(ch: str) -> bool:
    """Zero-width, bidi and format characters that look harmless in a URL."""
    code = ord(ch)
    return (0x200b <= code <= 0x200f or 0x202a <= code <= 0x202e
            or 0x2060 <= code <= 0x206f or 0xfeff == code)
