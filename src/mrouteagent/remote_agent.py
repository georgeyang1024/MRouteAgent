"""Remote A2A custom agents (ADR 0149; spec 0149): URL validation, card probing
for protocol 0.3/1.0, and turn execution via a2a-sdk's client.

All SDK imports stay inside this module; callers only see the service's own
(session, instruction, outcome) shape.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import access, agents

log = logging.getLogger(__name__)

MAX_CARD_BYTES = 256 * 1024
PROBE_TIMEOUT_S = 10.0
POLL_EVERY_S = 2.0
CANCEL_TIMEOUT_S = 5.0
PROTOCOLS = ("0.3.0", "1.0")
NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,63})\Z")
_HOST_RE = re.compile(r"^[a-zA-Z0-9.-]+$")
_BAD_CHARS = set("\"'\\<> (){}|^` \t\r\n")


class RemoteAgentError(ValueError):
    """A bad remote definition or protocol response."""


def validate_remote_url(value: str) -> str:
    """http(s) host with optional port/path prefix; no credentials/query/fragment."""
    url = str(value or "").strip()
    if not url or any(ord(c) < 0x20 or ord(c) == 0x7f or access.unicode_invisible(c) or c in _BAD_CHARS
                      for c in url):
        raise RemoteAgentError("远程地址含有不允许的字符")
    if "?" in url or "#" in url or "@" in url:
        raise RemoteAgentError("远程地址不能含凭据、查询串或片段")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise RemoteAgentError("远程地址必须是 http:// 或 https://")
    host = parts.hostname
    if not host or not _HOST_RE.match(host) or host.startswith(".") or host.endswith(".") or ".." in host:
        raise RemoteAgentError("远程地址主机名不合法")
    try:
        port = parts.port
    except ValueError:
        raise RemoteAgentError("远程地址端口不合法") from None
    expected = host + (f":{port}" if port is not None else "")
    if parts.netloc.lower() != expected:
        raise RemoteAgentError("远程地址主机名或端口不合法")
    if parts.path and (not parts.path.startswith("/") or ".." in parts.path.split("/") or "//" in parts.path):
        raise RemoteAgentError("远程地址路径前缀不合法")
    return url.rstrip("/")


def list_remote(db) -> list[dict]:
    return db.list_remote_agents()


def get_remote(db, name: str) -> dict | None:
    return db.get_remote_agent(name)


def create_remote(db, name: str, url: str, protocol: str, token: str = "",
                  display_name: str = "", description: str = "", icon: str = "🌐") -> dict:
    if not NAME_RE.match(name or "") or name == "main":
        raise RemoteAgentError("远程 Agent 名字不合规（小写/大写字母、数字、-、_，不能用 main）")
    if protocol not in PROTOCOLS:
        raise RemoteAgentError("协议只能是 0.3.0 或 1.0")
    url = validate_remote_url(url)
    # Case-insensitive mutual exclusion with system/project YAML names.
    existing = {a["name"].lower() for a in agents.list_agents(system_dir=agents.system_agents_dir())}
    if name.lower() in existing or db.get_remote_agent(name):
        raise RemoteAgentError(f"agent <{name}> 已存在")
    return db.create_remote_agent(name, url, protocol, token, display_name or name, description, icon)


def update_remote(db, name: str, **fields: Any) -> dict:
    if "url" in fields:
        fields["url"] = validate_remote_url(fields["url"])
    if "protocol" in fields and fields["protocol"] not in PROTOCOLS:
        raise RemoteAgentError("协议只能是 0.3.0 或 1.0")
    row = db.update_remote_agent(name, **fields)
    if row is None:
        raise RemoteAgentError("远程 Agent 不存在")
    return row


def delete_remote(db, name: str) -> bool:
    return db.delete_remote_agent(name)


def is_remote(db, cwd: str, name: str) -> bool:
    if not name:
        return False
    # Project/system YAML always wins over a remote row of the same name.
    try:
        agents.load(agents.find(cwd, name) or "", name)
        return False
    except (agents.AgentError, TypeError, OSError):
        pass
    try:
        agents.load(str(Path(agents.system_agents_dir()) / (name + ".yaml")), name)
        return False
    except (agents.AgentError, OSError):
        pass
    return db.get_remote_agent(name) is not None


def _headers(token: str) -> dict[str, str]:
    h = {"Accept": "application/json", "Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def probe_card(url: str, protocol: str, token: str = "") -> dict:
    """Fetch and validate an A2A agent card for protocol 0.3.0 or 1.0."""
    url = validate_remote_url(url)
    if protocol not in PROTOCOLS:
        raise RemoteAgentError("协议只能是 0.3.0 或 1.0")
    card_url = f"{url}/.well-known/agent-card.json"
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S, follow_redirects=False,
                                 trust_env=True) as client:
        try:
            resp = await client.get(card_url, headers=_headers(token))
        except httpx.HTTPError as e:
            raise RemoteAgentError(f"取不到名片：{type(e).__name__}") from None
    if resp.status_code != 200:
        raise RemoteAgentError(f"名片返回 HTTP {resp.status_code}")
    raw = resp.content[:MAX_CARD_BYTES + 1]
    if len(raw) > MAX_CARD_BYTES:
        raise RemoteAgentError("名片超过 256KiB")
    try:
        card = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise RemoteAgentError("名片不是合法 JSON") from None
    if not isinstance(card, dict):
        raise RemoteAgentError("名片必须是 JSON 对象")
    if protocol == "1.0":
        interfaces = card.get("supportedInterfaces") or []
        if not isinstance(interfaces, list):
            raise RemoteAgentError("1.0 名片缺少 supportedInterfaces")
        ok = any(isinstance(i, dict) and str(i.get("protocolVersion", "")).startswith("1.0")
                 and i.get("url", "").rstrip("/").startswith(url) for i in interfaces)
        if not ok:
            raise RemoteAgentError("1.0 名片没有匹配本地址的 supportedInterfaces")
    else:
        pv = str(card.get("protocolVersion") or card.get("version") or "")
        if not pv.startswith("0.3"):
            raise RemoteAgentError("0.3 名片的 protocolVersion 不匹配")
        if url not in str(card.get("url") or ""):
            raise RemoteAgentError("0.3 名片地址不匹配")
    return {"name": str(card.get("name") or ""), "description": str(card.get("description") or ""),
            "version": str(card.get("version") or card.get("protocolVersion") or ""),
            "protocol": protocol, "url": url}


def _text_from_parts(parts: Any) -> str:
    out = []
    for p in parts or []:
        if isinstance(p, dict) and p.get("text"):
            out.append(str(p["text"]))
    return "\n".join(out).strip()


def _text_from_task(task: dict) -> str:
    for art in task.get("artifacts") or []:
        if isinstance(art, dict):
            text = _text_from_parts(art.get("parts"))
            if text:
                return text
    status = task.get("status") or {}
    return _text_from_parts((status.get("message") or {}).get("parts")) if isinstance(status, dict) else ""


async def _rpc(client: httpx.AsyncClient, url: str, token: str, protocol: str,
               method: str, params: dict) -> dict:
    version = "0.3" if protocol == "0.3.0" else "1.0"
    method = method if version == "1.0" else {"SendMessage": "message/send",
                                             "GetTask": "tasks/get",
                                             "CancelTask": "tasks/cancel"}[method]
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    resp = await client.post(url, json=payload, headers={**_headers(token), "A2A-Version": version})
    if resp.status_code != 200:
        raise RemoteAgentError(f"远程 A2A 返回 HTTP {resp.status_code}")
    body = resp.json()
    if not isinstance(body, dict) or body.get("error"):
        raise RemoteAgentError(str((body or {}).get("error") or "远程 A2A 协议错误"))
    return body.get("result") or {}


async def run_turn(remote: dict, instruction: str, session_id: str, *,
                   time_limit: float = 0, cancelled: asyncio.Event | None = None,
                   cancel_remote: bool = False) -> dict:
    """Run one chat turn against a remote A2A agent; never retries."""
    url, protocol, token = remote["url"], remote["protocol"], remote.get("token") or ""
    rpc_url = url if protocol == "0.3.0" else f"{url}/a2a"  # overridable by card url below
    try:
        card = await probe_card(url, protocol, token)
        if protocol == "1.0":
            interfaces = card.get("supportedInterfaces") or []
        rpc_url = url
    except RemoteAgentError:
        rpc_url = url
    deadline = time.monotonic() + time_limit if time_limit > 0 else None
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S, follow_redirects=False,
                                 trust_env=True) as client:
        try:
            msg = {"messageId": f"msg_{session_id}_{int(time.time() * 1000)}",
                   "contextId": session_id, "role": "ROLE_USER" if protocol == "1.0" else "user",
                   "parts": [{"text": instruction}]}
            result = await _rpc(client, rpc_url, token, protocol, "SendMessage", {"message": msg})
            if result.get("kind") == "message" or "parts" in result:
                return {"status": "succeeded", "result": _text_from_parts(result.get("parts")),
                        "error": None}
            task = result
            while True:
                state = str((task.get("status") or {}).get("state") or "").lower()
                if "completed" in state:
                    return {"status": "succeeded", "result": _text_from_task(task), "error": None}
                if "failed" in state or "rejected" in state or "error" in state:
                    return {"status": "failed", "result": None,
                            "error": _text_from_parts((task.get("status") or {}).get("message", {}).get("parts"))
                            or "远程 A2A 任务失败"}
                if "canceled" in state or "cancelled" in state:
                    return {"status": "cancelled", "result": None, "error": "远程 A2A 任务已取消"}
                if cancelled is not None and cancelled.is_set():
                    raise asyncio.CancelledError()
                if deadline is not None and time.monotonic() >= deadline:
                    if cancel_remote:
                        try:
                            await asyncio.wait_for(
                                _rpc(client, rpc_url, token, protocol, "CancelTask", {"id": task.get("id")}),
                                CANCEL_TIMEOUT_S)
                        except (asyncio.TimeoutError, httpx.HTTPError, RemoteAgentError):
                            pass
                    return {"status": "over_limit", "result": None, "error": "远程 A2A 任务超时"}
                await asyncio.sleep(POLL_EVERY_S)
                task = await _rpc(client, rpc_url, token, protocol, "GetTask", {"id": task.get("id")})
        except asyncio.CancelledError:
            if cancel_remote and 'task' in locals() and task.get("id"):
                try:
                    await asyncio.wait_for(
                        _rpc(client, rpc_url, token, protocol, "CancelTask", {"id": task.get("id")}),
                        CANCEL_TIMEOUT_S)
                except (asyncio.TimeoutError, httpx.HTTPError, RemoteAgentError):
                    pass
            raise
        except RemoteAgentError as e:
            return {"status": "failed", "result": None, "error": str(e)}
        except httpx.HTTPError as e:
            return {"status": "failed", "result": None, "error": f"远程 A2A 连接失败：{type(e).__name__}"}
