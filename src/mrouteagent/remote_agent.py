"""Remote A2A custom agents (ADR 0149; spec 0149).

One module owns everything a remote agent is: the stored definition validation,
the card probe for protocol 0.3.0/1.0, and running a turn through a2a-sdk's
client. All SDK imports stay inside functions so the rest of the service needs
no a2a wiring.
"""

from __future__ import annotations

import asyncio
import copy
import ipaddress
import json
import logging
import re
import socket
import sqlite3
import ssl
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import access, agents

log = logging.getLogger(__name__)

MAX_CARD_BYTES = 256 * 1024
PROBE_TIMEOUT_S = 10.0
RPC_TIMEOUT_S = 15.0
POLL_EVERY_S = 2.0
CANCEL_TIMEOUT_S = 5.0
PROTOCOLS = ("0.3.0", "1.0")
DEFAULT_ICON = "🤖"
MAX_ICON_CHARS = 8
MAX_DISPLAY_NAME_CHARS = 60
MAX_TOKEN_CHARS = 512
MAX_DESCRIPTION_CHARS = agents.MAX_DESCRIPTION_CHARS
FILE_REF_RE = re.compile(r"\[文件 ([^\]]+)\]")
FILE_REF_ERROR = "远程 A2A Agent 会话不支持文件引用（会泄露本机路径且远端读不到），请移除后再发"

_BAD_URL_CHARS = set("\"'\\<>(){}|^` \t\r\n")
_HOST_RE = re.compile(r"^[a-zA-Z0-9._-]+$")


class RemoteAgentError(ValueError):
    """A bad remote definition or protocol response."""


def unicode_invisible(ch: str) -> bool:
    return access.unicode_invisible(ch)


def validate_remote_url(value: Any) -> str:
    """http(s) host with optional port/path prefix; no credentials/query/fragment.

    Returns the normalized URL with trailing slashes removed.
    """
    url = "" if value is None else str(value)
    if not url:
        raise RemoteAgentError("远程地址不能为空")
    if any(ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f or ch.isspace() or unicode_invisible(ch)
           or ch in _BAD_URL_CHARS for ch in url):
        raise RemoteAgentError("远程地址含有不允许的字符")
    if "?" in url:
        raise RemoteAgentError("远程地址不能含查询串")
    if "#" in url:
        raise RemoteAgentError("远程地址不能含片段")
    if "@" in url:
        raise RemoteAgentError("远程地址不能含凭据")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise RemoteAgentError("远程地址必须以 http:// 或 https:// 开头")
    url = url.rstrip("/")
    if url in ("http:", "https:"):
        raise RemoteAgentError("远程地址缺少主机")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise RemoteAgentError("远程地址主机名不合法") from None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise RemoteAgentError("远程地址必须以 http:// 或 https:// 开头并带主机")
    if parts.username is not None or parts.password is not None:
        raise RemoteAgentError("远程地址不能含凭据")
    raw_netloc = url.split("://", 1)[1].split("/", 1)[0]
    host = parts.hostname
    if not host:
        raise RemoteAgentError("远程地址缺少主机")
    try:
        port = parts.port
    except ValueError:
        raise RemoteAgentError("远程地址端口不合法") from None
    if port is not None and not 1 <= port <= 65535:
        raise RemoteAgentError("远程地址端口不合法")
    netloc = raw_netloc.lower()
    if netloc.startswith("[") and "]" in netloc:
        inside = netloc[1:netloc.index("]")]
        try:
            ipaddress.IPv6Address(inside)
        except ValueError:
            raise RemoteAgentError("远程地址 IPv6 主机不合法") from None
        expected = f"[{inside}]" + (f":{port}" if port is not None else "")
    else:
        if not _HOST_RE.match(host) or host.startswith(".") or host.endswith(".") or ".." in host:
            raise RemoteAgentError("远程地址主机名不合法")
        if host.replace(".", "").isdigit():
            try:
                ipaddress.IPv4Address(host)
            except ValueError:
                raise RemoteAgentError("远程地址 IPv4 主机不合法") from None
        expected = host + (f":{port}" if port is not None else "")
    if netloc != expected:
        raise RemoteAgentError("远程地址主机名或端口不合法")
    path = parts.path
    if path and (not path.startswith("/") or ".." in path.split("/") or "//" in path):
        raise RemoteAgentError("远程地址路径前缀不合法")
    return url.rstrip("/")


def _clean_display_name(value: Any, name: str) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise RemoteAgentError("显示名必须是字符串")
    value = value.strip()
    if len(value) > MAX_DISPLAY_NAME_CHARS:
        raise RemoteAgentError(f"显示名最多 {MAX_DISPLAY_NAME_CHARS} 个字符")
    return value or name


def _clean_icon(value: Any) -> str:
    if value is None:
        return DEFAULT_ICON
    if not isinstance(value, str):
        raise RemoteAgentError("图标必须是字符串")
    value = value.strip()
    if not value:
        return DEFAULT_ICON
    if "\n" in value or "\r" in value:
        raise RemoteAgentError("图标必须是单行文本")
    if len(value) > MAX_ICON_CHARS:
        raise RemoteAgentError(f"图标最多 {MAX_ICON_CHARS} 个字符")
    return value


def _clean_description(value: Any) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise RemoteAgentError("说明必须是字符串")
    value = value.strip()
    if len(value) > MAX_DESCRIPTION_CHARS:
        raise RemoteAgentError(f"说明最多 {MAX_DESCRIPTION_CHARS} 个字符")
    return value


def _clean_token(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RemoteAgentError("令牌必须是字符串")
    if len(value) > MAX_TOKEN_CHARS:
        raise RemoteAgentError(f"令牌最多 {MAX_TOKEN_CHARS} 个字符")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
        raise RemoteAgentError("令牌不能包含控制字符或换行")
    if value != value.strip():
        raise RemoteAgentError("令牌不能有首尾空白")
    return value


def _clean_protocol(value: Any, *, required: bool = True) -> str | None:
    if value is None or value == "":
        if required:
            raise RemoteAgentError("协议只能是 0.3.0 或 1.0")
        return None
    if value not in PROTOCOLS:
        raise RemoteAgentError("协议只能是 0.3.0 或 1.0")
    return str(value)


def _system_agent_names() -> set[str]:
    root = Path(agents.system_agents_dir())
    try:
        entries = list(root.iterdir())
    except OSError:
        return set()
    return {entry.stem.lower() for entry in entries
            if entry.suffix.lower() in (".yaml", ".yml") and entry.is_file()}


def remote_name_taken(db, name: str) -> bool:
    """Whether a remote record already uses `name` (case-insensitive)."""
    low = str(name or "").lower()
    return any(str(row["name"]).lower() == low for row in db.list_remote_agents())


def system_name_conflict(name: str) -> bool:
    """Whether a system YAML agent uses `name` (case-insensitive)."""
    return str(name or "").lower() in _system_agent_names()


def _has_token(row: dict) -> bool:
    if "token" in row:
        return bool(row.get("token"))
    return bool(row.get("has_token"))


def list_remote(db) -> list[dict]:
    return [public_remote(row) for row in db.list_remote_agents()]


def get_remote(db, name: str) -> dict | None:
    row = db.get_remote_agent(name)
    return public_remote(row) if row is not None else None


def public_remote(row: dict) -> dict:
    """A remote record as the API returns it: never the token, only has_token."""
    return {
        "name": row["name"],
        "display_name": row.get("display_name") or row["name"],
        "icon": row.get("icon") or DEFAULT_ICON,
        "description": row.get("description") or "",
        "url": row["url"],
        "protocol": row["protocol"],
        "has_token": _has_token(row),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def remote_summary(row: dict) -> dict:
    return {"url": row["url"], "protocol": row["protocol"],
            "has_token": _has_token(row)}


def brief(row: dict) -> dict:
    """The session/list brief of a remote agent (status is always ok)."""
    return {
        "name": row["name"],
        "display_name": row.get("display_name") or row["name"],
        "icon": row.get("icon") or DEFAULT_ICON,
        "description": row.get("description") or "",
        "status": "ok",
        "error": "",
        "source": "remote",
        "computer": None,
        "remote": remote_summary(row),
    }


def list_item(row: dict, *, shadowed: bool = False) -> dict:
    """One remote row as GET /api/agents lists it."""
    return {
        "name": row["name"],
        "display_name": row.get("display_name") or row["name"],
        "icon": row.get("icon") or DEFAULT_ICON,
        "description": row.get("description") or "",
        "path": "",
        "source": "remote",
        "kind": "remote",
        "system": False,
        "ok": True,
        "status": "ok",
        "errors": [],
        "notes": [],
        "model": None,
        "computer": None,
        "subagents": None,
        "a2a": False,
        "internal": False,
        "parent": "",
        "shadowed": bool(shadowed),
        "remote": remote_summary(row),
        "url": row["url"],
        "protocol": row["protocol"],
        "has_token": _has_token(row),
    }


def detail_response(row: dict) -> dict:
    """The pinned GET /api/agents/{name} object for a remote agent (spec §2)."""
    info = brief(row)
    return {
        "name": row["name"],
        "kind": "remote",
        "source": "remote",
        "display_name": info["display_name"],
        "icon": info["icon"],
        "description": info["description"],
        "brief": info,
        "remote": remote_summary(row),
        "model": None,
        "computer": None,
        "parent": "",
        "config": None,
        "keys": {},
        "note": "远程 A2A Agent 没有本地定义；在自定义 Agent 页编辑远程记录",
    }


def create_remote(db, name: str, url: str, protocol: str, token: str = "",
                  display_name: str = "", description: str = "",
                  icon: str = DEFAULT_ICON) -> dict:
    name = "" if name is None else str(name)
    problem = agents.name_problem(name)
    if problem:
        raise RemoteAgentError(f"agent <{name}> 不合规：{problem}")
    if system_name_conflict(name):
        raise RemoteAgentError(f"agent <{name}> 与系统 agent 重名（不分大小写）")
    if remote_name_taken(db, name):
        raise RemoteAgentError(f"agent <{name}> 已存在")
    url = validate_remote_url(url)
    protocol = _clean_protocol(protocol)
    token = _clean_token(token)
    display_name = _clean_display_name(display_name, name)
    icon = _clean_icon(icon)
    description = _clean_description(description)
    try:
        return public_remote(db.create_remote_agent(name, url, protocol, token, display_name, description, icon))
    except sqlite3.IntegrityError:
        raise RemoteAgentError(f"agent <{name}> 已存在") from None


def update_remote(db, name: str, fields: dict[str, Any] | None = None,
                  **kwargs: Any) -> dict | None:
    fields = {**(fields or {}), **kwargs}
    row = db.get_remote_agent(name)
    if row is None:
        return None
    if "name" in fields and fields["name"] is not None and str(fields["name"]) != name:
        raise RemoteAgentError("远程 Agent 的名称不可修改")
    clean: dict[str, Any] = {}
    if "url" in fields:
        clean["url"] = validate_remote_url(fields["url"])
    if "protocol" in fields and fields["protocol"] is not None:
        clean["protocol"] = _clean_protocol(fields["protocol"])
    if "display_name" in fields:
        clean["display_name"] = _clean_display_name(fields["display_name"], name)
    if "icon" in fields:
        clean["icon"] = _clean_icon(fields["icon"])
    if "description" in fields:
        clean["description"] = _clean_description(fields["description"])
    if "token" in fields and fields["token"] is not None:
        clean["token"] = _clean_token(fields["token"])
    row = db.update_remote_agent(name, **clean)
    return public_remote(row) if row is not None else None


def delete_remote(db, name: str) -> bool:
    return db.delete_remote_agent(name)


# -- resolution (project YAML > system YAML > remote) ---------------------------

def resolve_remote(db, cwd: str, name: str) -> dict | None:
    """The remote record for `name` unless a project/system YAML shadows it."""
    name = str(name or "")
    if not name or db is None:
        return None
    try:
        if agents.find(cwd, name) is not None:
            return None
    except Exception:
        pass
    row = db.get_remote_agent(name)
    return public_remote(row) if row is not None else None


def is_remote(db, cwd: str, name: str) -> dict | None:
    """ADR 0149 spelling: the remote row when `name` resolves to a remote agent."""
    return resolve_remote(db, cwd, name)


def session_agent_cwd(db, session: dict | None) -> str:
    session = session or {}
    if session.get("ext_source"):
        try:
            from . import integrations
            return str(integrations.root(db))
        except Exception:
            pass
    try:
        from .assistant import ASSISTANT_CALLER
        if (session.get("caller") or "") == ASSISTANT_CALLER:
            try:
                from . import assistant
                return str(assistant.root(db))
            except Exception:
                pass
    except Exception:
        pass
    return session.get("cwd") or "."


def session_remote_agent(db, session: dict | None) -> dict | None:
    """The remote record a session runs under, or None for local/main agents."""
    if not session:
        return None
    name = session.get("agent") or ""
    if not name:
        return None
    return resolve_remote(db, session_agent_cwd(db, session), name)


# -- card fetching --------------------------------------------------------------

class _CardError(Exception):
    def __init__(self, reason: str, detail: str, status: int | None = None):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.status = status


def _iter_causes(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _chain_text(exc: BaseException) -> str:
    return " ".join(str(e) for e in _iter_causes(exc)).lower()


def classify_error(exc: BaseException) -> tuple[str, str]:
    """Map a network/transport exception to a probe reason + short detail."""
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError)) \
            or any(isinstance(e, (httpx.TimeoutException, asyncio.TimeoutError)) for e in _iter_causes(exc)):
        return "timeout", "请求超时"
    chain = list(_iter_causes(exc))
    text = _chain_text(exc)
    if any(isinstance(e, ssl.SSLCertVerificationError) for e in chain) \
            or "certificate verify failed" in text or "certificate" in text:
        return "certificate", "TLS 证书校验失败"
    if any(isinstance(e, ssl.SSLError) for e in chain) or "ssl" in text or "tls" in text \
            or "wrong version number" in text:
        return "tls", "TLS 握手失败"
    if any(isinstance(e, socket.gaierror) for e in chain) or "getaddrinfo" in text \
            or "name or service not known" in text or "nodename nor servname" in text \
            or "no address associated" in text or "11001" in text:
        return "dns", "主机名解析失败"
    if isinstance(exc, httpx.ConnectError) or any(isinstance(e, httpx.ConnectError) for e in chain):
        return "connect", "无法连接主机"
    return "other", "请求失败"


async def _get_card_bytes(client: httpx.AsyncClient, card_url: str, token: str,
                          timeout: float | None = None) -> bytes:
    headers = {"Accept": "application/json, application/a2a+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    kwargs: dict[str, Any] = {}
    if timeout is not None:
        kwargs["timeout"] = timeout
    request = client.build_request("GET", card_url, headers=headers, **kwargs)
    try:
        response = await client.send(request, stream=True)
    except Exception as exc:
        if isinstance(exc, _CardError):
            raise
        reason, detail = classify_error(exc)
        raise _CardError(reason, detail) from None
    try:
        status = response.status_code
        if status in (401, 403):
            raise _CardError("unauthorized", f"令牌被拒（HTTP {status}）")
        if 300 <= status < 400:
            raise _CardError("redirect", "名片请求被重定向")
        if status != 200:
            raise _CardError("status", f"HTTP {status}", status=status)
        chunks: list[bytes] = []
        total = 0
        try:
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > MAX_CARD_BYTES:
                    raise _CardError("not_card", "名片超过 256KiB")
                chunks.append(chunk)
        except _CardError:
            raise
        except Exception as exc:
            reason, detail = classify_error(exc)
            raise _CardError(reason, detail) from None
        return b"".join(chunks)
    finally:
        await response.aclose()


def _declared_versions(raw: dict) -> tuple[list[str], bool]:
    """(declared protocol versions, has non-empty supportedInterfaces)."""
    interfaces = raw.get("supportedInterfaces")
    if interfaces is None:
        interfaces = raw.get("supported_interfaces")
    modern = isinstance(interfaces, list) and len(interfaces) > 0
    versions: list[str] = []
    if isinstance(interfaces, list):
        for iface in interfaces:
            if isinstance(iface, dict):
                value = iface.get("protocolVersion")
                if value is None:
                    value = iface.get("protocol_version")
                if isinstance(value, str) and value.strip():
                    versions.append(value.strip())
    if not versions:
        top = raw.get("protocolVersion")
        if top is None:
            top = raw.get("protocol_version")
        if isinstance(top, str) and top.strip():
            versions.append(top.strip())
    return versions, modern


def _major_minor(value: str) -> tuple[int, int] | None:
    try:
        from packaging.version import InvalidVersion, Version
        parsed = Version(str(value))
        return parsed.major, parsed.minor
    except Exception:
        return None


def _target_mm(protocol: str) -> tuple[int, int]:
    return (0, 3) if protocol == "0.3.0" else (1, 0)


def _parse_card(raw: bytes, protocol: str):
    """Validate the card's declared protocol and parse it with the SDK."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise _CardError("not_card", "返回的不是有效的 Agent 名片（不是 JSON）") from None
    if not isinstance(data, dict):
        raise _CardError("not_card", "返回的不是有效的 Agent 名片")
    versions, modern = _declared_versions(data)
    legacy_url = isinstance(data.get("url"), str) and bool(data["url"].strip())
    if not modern and not legacy_url:
        raise _CardError("not_card", "返回的不是有效的 Agent 名片")
    if versions:
        target = _target_mm(protocol)
        if not any(_major_minor(v) == target for v in versions):
            raise _CardError("protocol_mismatch",
                             f"配置 {protocol}，对方声明 {', '.join(versions)}")
    elif legacy_url and not modern and protocol != "0.3.0":
        raise _CardError("protocol_mismatch", f"配置 {protocol}，对方声明 0.3.0")
    try:
        from a2a.client.card_resolver import parse_agent_card
        card = parse_agent_card(copy.deepcopy(data))
    except Exception:
        raise _CardError("not_card", "返回的不是有效的 Agent 名片") from None
    want = "0.3.0" if protocol == "0.3.0" else "1.0"
    for iface in card.supported_interfaces:
        if not (iface.protocol_version or "").strip():
            iface.protocol_version = want
    return card


async def _load_card(url: str, protocol: str, token: str = "", *,
                     http: httpx.AsyncClient | None = None,
                     card_timeout: float | None = None):
    url = validate_remote_url(url)
    if protocol not in PROTOCOLS:
        raise _CardError("other", "协议只能是 0.3.0 或 1.0")
    card_url = f"{url}/.well-known/agent-card.json"
    if http is not None:
        raw = await _get_card_bytes(http, card_url, token, timeout=card_timeout)
    else:
        async with httpx.AsyncClient(timeout=httpx.Timeout(PROBE_TIMEOUT_S),
                                     follow_redirects=False, trust_env=True) as client:
            raw = await _get_card_bytes(client, card_url, token)
    return _parse_card(raw, protocol)


def _card_summary(card, protocol: str) -> dict:
    return {
        "name": card.name or "",
        "description": card.description or "",
        "version": card.version or "",
        "protocol": protocol,
        "skills": [{"id": s.id, "name": s.name, "description": s.description,
                    "tags": list(s.tags)} for s in card.skills],
    }


async def probe_card(url: str, protocol: str, token: str = "",
                     *, http: httpx.AsyncClient | None = None) -> dict:
    """Fetch and validate a remote agent card for protocol 0.3.0 or 1.0."""
    try:
        card = await _load_card(url, protocol, token, http=http)
    except _CardError as exc:
        out = {"ok": False, "reason": exc.reason, "detail": exc.detail}
        if exc.reason == "status" and exc.status is not None:
            out["status"] = exc.status
        return out
    except RemoteAgentError as exc:
        return {"ok": False, "reason": "url", "detail": str(exc)}
    except Exception:
        return {"ok": False, "reason": "other", "detail": "请求失败"}
    return {"ok": True, "card": _card_summary(card, protocol)}


# -- running one turn -----------------------------------------------------------

def _message_text(message) -> str:
    parts = []
    for part in getattr(message, "parts", []) or []:
        text = getattr(part, "text", "")
        if text:
            parts.append(str(text))
    return "\n".join(parts)


def _task_message_text(task) -> str:
    try:
        if task.HasField("status") and task.status.HasField("message"):
            return _message_text(task.status.message)
    except Exception:
        pass
    return ""


def _task_text(task) -> str:
    texts = []
    for artifact in getattr(task, "artifacts", []) or []:
        for part in getattr(artifact, "parts", []) or []:
            text = getattr(part, "text", "")
            if text:
                texts.append(str(text))
    if texts:
        return "\n".join(texts)
    return _task_message_text(task)


def _first_line(text: str, limit: int = 300) -> str:
    line = ""
    for candidate in (text or "").splitlines():
        if candidate.strip():
            line = candidate.strip()
            break
    return line[:limit]


def _is_cancelled(cancel: Any) -> bool:
    if cancel is None:
        return False
    if hasattr(cancel, "is_set"):
        try:
            return bool(cancel.is_set())
        except Exception:
            return False
    if callable(cancel):
        try:
            return bool(cancel())
        except Exception:
            return False
    return bool(cancel)


async def _sleep_or_cancel(seconds: float, cancel: Any) -> None:
    seconds = max(0.0, float(seconds))
    if seconds <= 0:
        return
    wait = getattr(cancel, "wait", None) if cancel is not None else None
    if wait is not None and callable(wait) and asyncio.iscoroutinefunction(wait):
        try:
            await asyncio.wait_for(wait(), seconds)
            return
        except (asyncio.TimeoutError, Exception):
            return
    if cancel is not None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if _is_cancelled(cancel):
                return
            await asyncio.sleep(min(0.05, max(0.0, end - time.monotonic())))
        return
    await asyncio.sleep(seconds)


async def _await_with_deadline(coro, deadline: float | None):
    if deadline is None:
        return await coro
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        close = getattr(coro, "close", None)
        if callable(close):
            close()
        raise asyncio.TimeoutError
    return await asyncio.wait_for(coro, remaining)


async def _cancel_remote(client, task_id: str) -> None:
    if client is None or not task_id:
        return
    try:
        from a2a.types.a2a_pb2 import CancelTaskRequest
        await asyncio.shield(asyncio.wait_for(
            client.cancel_task(CancelTaskRequest(id=task_id)), timeout=CANCEL_TIMEOUT_S))
    except (asyncio.CancelledError, Exception):
        pass


def _rpc_error_text(exc: BaseException) -> str:
    try:
        from a2a.client.errors import A2AClientTimeoutError
    except Exception:  # pragma: no cover - SDK always present when called
        A2AClientTimeoutError = ()  # type: ignore
    if A2AClientTimeoutError and isinstance(exc, A2AClientTimeoutError):
        return "远程 A2A 请求超时"
    reason, detail = classify_error(exc)
    if reason == "timeout":
        return "远程 A2A 请求超时"
    if reason != "other":
        return f"远程 A2A 请求失败：{detail}"
    return "远程 A2A 请求失败"


def _card_error_text(exc: _CardError) -> str:
    if exc.reason == "protocol_mismatch":
        return f"协议不匹配：{exc.detail}"
    if exc.reason == "url":
        return f"远程地址无效：{exc.detail}"
    return f"取名片失败：{exc.detail}"


async def run_turn(remote: dict, instruction: str, session_id: str, *,
                   time_limit_s: float = 0, cancel: Any = None) -> dict:
    """Run one chat turn against a remote A2A agent; never retries.

    Returns {status, result, error, meta: {remote_agent: {...}}}; status is one
    of succeeded/failed/cancelled/over_limit. Local cancellation (task.cancel()
    or a cancel token with is_set()/wait()) best-effort cancels the remote task
    and maps to cancelled.
    """
    row = dict(remote or {})
    name = str(row.get("name") or "")
    url = str(row.get("url") or "")
    protocol = str(row.get("protocol") or "1.0")
    token = str(row.get("token") or "")
    context_id = str(session_id or "")

    def outcome(status: str, result_text: str | None = None, error: str | None = None,
                task_id: str = "") -> dict:
        return {
            "status": status,
            "result": result_text,
            "error": error,
            "meta": {"remote_agent": {"name": name, "url": url, "protocol": protocol,
                                      "remote_task_id": task_id, "context_id": context_id}},
        }

    limit = float(time_limit_s) if time_limit_s and float(time_limit_s) > 0 else 0.0
    deadline: float | None = None

    def over_limit_error() -> str:
        return f"远程 A2A 轮次超时（{limit:g} 秒），已请求远端取消"

    task_id = ""
    client = None
    http_client = None
    if _is_cancelled(cancel):
        return outcome("cancelled", None, "本轮已取消")

    def map_task(task) -> dict | None:
        from a2a.types.a2a_pb2 import TaskState
        state = task.status.state
        if state == TaskState.TASK_STATE_COMPLETED:
            return outcome("succeeded", _task_text(task), None, task_id)
        if state in (TaskState.TASK_STATE_FAILED, TaskState.TASK_STATE_REJECTED):
            text = _task_message_text(task)
            return outcome("failed", None, _first_line(text) or "远端 A2A 任务失败", task_id)
        if state == TaskState.TASK_STATE_CANCELED:
            return outcome("cancelled", None, "远端 A2A 任务已取消", task_id)
        if state in (TaskState.TASK_STATE_INPUT_REQUIRED, TaskState.TASK_STATE_AUTH_REQUIRED):
            return outcome("failed", None, "远端 A2A Agent 要求补充输入/认证，第一期不支持", task_id)
        return None

    try:
        # 1. Shared HTTP client: explicit protocol header, no redirects, proxies honored.
        try:
            version_header = "0.3" if protocol == "0.3.0" else "1.0"
            headers = {"A2A-Version": version_header, "Accept": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            http_client = httpx.AsyncClient(timeout=httpx.Timeout(RPC_TIMEOUT_S),
                                            follow_redirects=False, trust_env=True,
                                            headers=headers)
        except Exception:
            return outcome("failed", None, "远程 A2A Agent 客户端初始化失败")

        # 2. Card: fetched every turn (10s timeout, never cached).
        try:
            card = await _load_card(url, protocol, token, http=http_client,
                                    card_timeout=PROBE_TIMEOUT_S)
        except _CardError as exc:
            return outcome("failed", None, _card_error_text(exc))
        except RemoteAgentError as exc:
            return outcome("failed", None, f"远程地址无效：{exc}")
        except asyncio.CancelledError:
            raise
        except Exception:
            return outcome("failed", None, "取名片失败：请求失败")

        try:
            from a2a.client.client import ClientConfig
            from a2a.client.client_factory import ClientFactory
            config = ClientConfig(streaming=False, polling=True, use_client_preference=True,
                                  supported_protocol_bindings=["JSONRPC", "HTTP+JSON"],
                                  httpx_client=http_client)
            factory = ClientFactory(config)
            client = factory.create(card)
        except Exception:
            return outcome("failed", None, "远程 A2A Agent 名片没有可用的传输协议")

        # 3. Send one text message; never retried. The local limit starts once
        # the remote task exists, so the waiting/over_limit path always has a
        # remote task id to cancel.
        from a2a.types.a2a_pb2 import GetTaskRequest, Message, Part, Role, SendMessageRequest
        request = SendMessageRequest(message=Message(
            role=Role.ROLE_USER, message_id=uuid.uuid4().hex,
            context_id=context_id, parts=[Part(text=str(instruction or ""))]))

        async def first_response():
            async for stream_response in client.send_message(request):
                return stream_response
            return None

        send_task = asyncio.create_task(first_response())
        try:
            response = await asyncio.shield(send_task)
        except asyncio.CancelledError:
            # Best effort: let an in-flight send deliver its task id so the
            # remote task can be cancelled, then finish as cancelled locally.
            try:
                response = await asyncio.wait_for(asyncio.shield(send_task), timeout=1.0)
            except BaseException:
                send_task.cancel()
                try:
                    await send_task
                except BaseException:
                    pass
                return outcome("cancelled", None, "本轮已取消")
            if response is not None and response.WhichOneof("payload") == "task":
                task_id = str(response.task.id or "")
            await _cancel_remote(client, task_id)
            return outcome("cancelled", None, "本轮已取消", task_id)
        except Exception as exc:
            return outcome("failed", None, _rpc_error_text(exc))
        if response is None:
            return outcome("failed", None, "远程 A2A 返回了空响应")
        payload = response.WhichOneof("payload")
        if payload == "message":
            return outcome("succeeded", _message_text(response.message), None, "")
        if payload != "task":
            return outcome("failed", None, "远程 A2A 返回了空响应")
        task = response.task
        task_id = str(task.id or "")
        deadline = (time.monotonic() + limit) if limit > 0 else None

        # 4. Poll a non-terminal task every POLL_EVERY_S until terminal.
        while True:
            mapped = map_task(task)
            if mapped is not None:
                return mapped
            if _is_cancelled(cancel):
                await _cancel_remote(client, task_id)
                return outcome("cancelled", None, "本轮已取消", task_id)
            if deadline is not None and time.monotonic() >= deadline:
                await _cancel_remote(client, task_id)
                return outcome("over_limit", None, over_limit_error(), task_id)
            sleep_for = POLL_EVERY_S
            if deadline is not None:
                sleep_for = min(sleep_for, max(0.0, deadline - time.monotonic()))
            await _sleep_or_cancel(sleep_for, cancel)
            if _is_cancelled(cancel):
                await _cancel_remote(client, task_id)
                return outcome("cancelled", None, "本轮已取消", task_id)
            if deadline is not None and time.monotonic() >= deadline:
                await _cancel_remote(client, task_id)
                return outcome("over_limit", None, over_limit_error(), task_id)
            try:
                task = await _await_with_deadline(client.get_task(GetTaskRequest(id=task_id)), deadline)
            except asyncio.TimeoutError:
                await _cancel_remote(client, task_id)
                return outcome("over_limit", None, over_limit_error(), task_id)
            except asyncio.CancelledError:
                await _cancel_remote(client, task_id)
                return outcome("cancelled", None, "本轮已取消", task_id)
            except Exception as exc:
                return outcome("failed", None, _rpc_error_text(exc), task_id)
    except asyncio.CancelledError:
        if client is not None and task_id:
            await _cancel_remote(client, task_id)
        return outcome("cancelled", None, "本轮已取消", task_id)
    finally:
        if http_client is not None:
            try:
                await http_client.aclose()
            except Exception:
                pass
