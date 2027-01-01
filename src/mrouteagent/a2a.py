"""A2A 1.0 server adapter (ADR 0142, 0144, 0145; spec §3).

The a2a-sdk protocol layer lives entirely in this module. Task truth stays in
TaskManager / SQLite; the SDK task store holds only the protocol view of A2A
tasks for the lifetime of a response, keyed by the A2A task id (the service's
receipt id). Token isolation is checked against `tasks.meta.a2a_token_id`,
never by parsing the caller string (security-a2a-shared-files-design risk 3).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Match, Route

from . import access, agents, shared
from .auth import extract_token

log = logging.getLogger(__name__)

A2A_WAIT_MAX_S = 120
A2A_VERSION = "1.0"
A2A_JSON = "application/json"
FINAL_STATUSES = ("succeeded", "failed", "over_limit", "cancelled")
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}


def _sdk():
    """Import the SDK lazily so non-A2A callers need no dependency."""
    from a2a.server.context import ServerCallContext
    from a2a.server.routes.common import DefaultServerCallContextBuilder
    from a2a.server.request_handlers import DefaultRequestHandler
    from a2a.server.routes import create_jsonrpc_routes, create_rest_routes
    from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
    from a2a.types import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
                           Message, Part, Task, TaskState, TaskStatus,
                           Artifact, UnsupportedOperationError)
    from a2a.utils.constants import PROTOCOL_VERSION_1_0
    return locals()


def _data_dir(db) -> Path:
    return Path(db.path).parent if db.path != ":memory:" else Path.cwd()


def safe_segment(text: str, limit: int = 60) -> str:
    """A single directory name safe on POSIX and Windows (spec §3.3)."""
    name = re.sub(r"[^\w.-]", "_", str(text or "")).strip("._")[:limit] or "_"
    if name.split(".")[0].upper() in WINDOWS_RESERVED:
        name = "_" + name
    return name


def workdir_for(db, token: dict, agent_name: str = "main", context_id: str = "") -> str:
    """`<数据目录>/a2a/<令牌名>-<令牌编号>/[agent/<contextId>-<摘要>/]`."""
    base = _data_dir(db) / "a2a" / safe_segment(f"{token['name']}-{token['id']}")
    if agent_name and agent_name != "main":
        short = hashlib.sha256((context_id or "").encode()).hexdigest()[:8]
        base = base / safe_segment(agent_name) / safe_segment(f"{context_id or 'none'}-{short}", 80)
    base.mkdir(parents=True, exist_ok=True)
    return str(base)


def published_agents(state) -> list[dict]:
    """Flat catalog of published agents (spec §3.1); evaluated per request."""
    db = state.db
    out = []
    if db.get_setting("a2a_main"):
        out.append({"name": "main", "main": True, "a2a": True,
                    "display_name": "通用 Agent", "description": "General agent",
                    "icon": "🤖", "problems": []})
    root = agents.system_agents_dir()
    for item in agents.list_agents(system_dir=root):
        if item["source"] != "system" or item["shadowed"] or not item["ok"]:
            continue
        if not item.get("a2a"):
            continue
        out.append({"name": item["name"], "main": False, "a2a": True,
                    "display_name": item.get("display_name") or item["name"],
                    "description": item.get("description") or "",
                    "icon": item.get("icon") or "🤖", "problems": item.get("errors") or []})
    return out[:100]


def _base_url(request: Request | None, db) -> str:
    public_url = (db.get_setting("public_url") or "").rstrip("/")
    if public_url:
        return public_url
    if request is None:
        return ""
    host = request.headers.get("host") or (f"{request.url.hostname}:{request.url.port}" if request.url.port else "")
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    return f"{scheme}://{host}"


def card_url_for(base: str, name: str) -> str:
    return f"{base}/.well-known/agent-card.json" if name == "main" else \
        f"{base}/a2a/agents/{quote(name, safe='')}/.well-known/agent-card.json"


def rpc_url_for(base: str, name: str) -> str:
    return f"{base}/a2a/agents/{quote(name, safe='')}"


def _system_definition(name: str) -> dict | None:
    """A published custom agent's definition: system directory only (ADR 0142 §4)."""
    path = agents.find_system(name)
    if not path:
        return None
    try:
        return agents.load(path, name)
    except agents.AgentError:
        return None


def build_card(state, name: str, request: Request | None = None):
    """Build the SDK AgentCard for a published agent."""
    sdk = _sdk()
    item = next((a for a in published_agents(state) if a["name"] == name), None)
    if item is None:
        return None
    base = _base_url(request, state.db)
    rpc_url = rpc_url_for(base, name)
    if item["main"]:
        skills = [sdk["AgentSkill"](id="general", name="通用 Agent",
                                    description="Run AgentTasks on the user's machine",
                                    tags=["general"])]
    else:
        definition = _system_definition(name) or {"keys": {}}
        names = definition["keys"].get("skills") or []
        skills = [sdk["AgentSkill"](id=str(s), name=str(s),
                                    description=str(s), tags=["agent"]) for s in names] \
            or [sdk["AgentSkill"](id=name, name=item["display_name"],
                                  description=item["description"], tags=["agent"])]
    interfaces = [
        sdk["AgentInterface"](url=rpc_url, protocol_binding="HTTP+JSON",
                              protocol_version=sdk["PROTOCOL_VERSION_1_0"]),
        sdk["AgentInterface"](url=rpc_url, protocol_binding="JSONRPC",
                              protocol_version=sdk["PROTOCOL_VERSION_1_0"]),
    ]
    return sdk["AgentCard"](
        name=item["display_name"],
        description=item["description"],
        version="1.0",
        supported_interfaces=interfaces,
        capabilities=sdk["AgentCapabilities"](streaming=False, push_notifications=False),
        default_input_modes=["text/plain", A2A_JSON],
        default_output_modes=["text/plain", A2A_JSON],
        skills=skills,
    )


_GRPC_STATUS = {400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED",
                404: "NOT_FOUND"}


def _error(status: int, code: str, message: str) -> JSONResponse:
    """Simple JSON error for the token-free card/catalog endpoints."""
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def _a2a_error(status: int, reason: str, message: str, *, rpc: bool = False) -> JSONResponse:
    """Task-interface error in the shape spec §3.2/§3.2a pins for each binding."""
    if rpc:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32000, "message": message,
                                       "data": {"code": reason}}}, status_code=status)
    return JSONResponse({
        "error": {
            "code": status,
            "status": _GRPC_STATUS.get(status, "UNKNOWN"),
            "message": message,
            "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                         "reason": reason, "domain": "a2a-protocol.org", "metadata": {}}],
        }}, status_code=status)


def _gate(request: Request, state, name: str | None = None, *, rpc: bool = False) -> JSONResponse | dict:
    """Auth/version order mandated by spec §3.2: 404 all-off -> 401 -> 403 ->
    version -> 404 agent, ahead of the SDK. Both bindings get the same status
    and reason code, wrapped in the shape that binding expects."""
    db = state.db
    if not access.api_enabled(db):
        return _a2a_error(404, "NOT_FOUND", "A2A is not available", rpc=rpc)
    row = db.find_token(extract_token(request.headers))
    if row is None:
        return _a2a_error(401, "UNAUTHENTICATED", "missing or invalid access token", rpc=rpc)
    if not access.has_api(row):
        return _a2a_error(403, "A2A_NOT_ALLOWED", "this access token may not use A2A", rpc=rpc)
    version = request.headers.get("A2A-Version") or request.query_params.get("A2A-Version")
    if version != A2A_VERSION:
        return _a2a_error(400, "VERSION_NOT_SUPPORTED",
                          f"A2A version '{version or ''}' is not supported; expected '{A2A_VERSION}'",
                          rpc=rpc)
    if name is not None and name not in {a["name"] for a in published_agents(state)}:
        return _a2a_error(404, "AGENT_NOT_FOUND", "agent not found", rpc=rpc)
    db.touch_token(row["id"])
    return row


def _task_meta(task: dict) -> dict:
    try:
        meta = json.loads(task.get("meta") or "{}")
        return meta if isinstance(meta, dict) else {}
    except (TypeError, ValueError):
        return {}


def _token_id_of(meta: dict, caller: str) -> int | None:
    """New rows read `meta.a2a.token_id`; legacy rows fall back to rsplit."""
    a2a = meta.get("a2a")
    if isinstance(a2a, dict) and a2a.get("token_id") is not None:
        try:
            return int(a2a["token_id"])
        except (TypeError, ValueError):
            return None
    if meta.get("a2a_token_id") is not None:
        try:
            return int(meta["a2a_token_id"])
        except (TypeError, ValueError):
            return None
    tail = (caller or "").rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _own_task(state, receipt: str, token: dict) -> dict | None:
    """Token isolation via `tasks.meta.a2a.token_id`; trashed tasks are absent."""
    db = state.db
    task = db.get_task(receipt)
    if task is None:
        return None
    session = db.get_session(task["session_id"]) if task.get("session_id") else None
    if session is None or session.get("deleted_at") is not None:
        return None
    meta = _task_meta(task)
    if _token_id_of(meta, task.get("caller") or "") != token["id"]:
        return None
    return task


def _clean_failure(error: str | None) -> str:
    text = (error or "the task failed").strip().splitlines()[0]
    return re.sub(r"https?://\S+", "", text).strip()[:300]


def _with_shared_links(state, task: dict, text: str, base: str) -> str:
    """A2A results always carry full shared links (spec §4.6): the host is
    public_url when set, else the request address; no base keeps plain text."""
    if not text or not base:
        return text
    try:
        refs = json.loads(task.get("shared_files") or "[]")
    except (TypeError, ValueError):
        refs = []
    session_id = task.get("session_id") or ""
    if not refs or not session_id:
        return text
    row = state.db.one("SELECT share_id FROM sessions WHERE id = ?", (session_id,))
    share_id = (row or {}).get("share_id") or ""
    if not share_id:
        share_id = shared.ensure_share_id(state.db, session_id)
    return shared.rewrite_links(text, refs, share_id, base) if share_id else text


def _sdk_task(state, receipt: str, row: dict, context_id: str = "", *, base: str = ""):
    """Translate a TaskManager row into the SDK Task for get/cancel."""
    sdk = _sdk()
    task = _own_task(state, receipt, row)
    if task is None:
        return None
    status = task["status"]
    meta = _task_meta(task)
    if status == "succeeded":
        state_enum = sdk["TaskState"].TASK_STATE_COMPLETED
        text = _with_shared_links(state, task, task.get("result") or "", base)
    elif status == "over_limit" and task.get("result"):
        # over_limit with a conclusion maps to COMPLETED with partial metadata (spec §3.3).
        state_enum = sdk["TaskState"].TASK_STATE_COMPLETED
        text = _with_shared_links(state, task, task.get("result") or "", base)
    elif status == "cancelled":
        state_enum = sdk["TaskState"].TASK_STATE_CANCELED
        text = _clean_failure(task.get("error"))
    elif status in ("failed", "over_limit"):
        state_enum = sdk["TaskState"].TASK_STATE_FAILED
        text = _clean_failure(task.get("error") or task.get("result"))
    else:
        state_enum = sdk["TaskState"].TASK_STATE_WORKING if status == "running" \
            else sdk["TaskState"].TASK_STATE_SUBMITTED
        text = ""
    part = sdk["Part"](text=text)
    msg = sdk["Message"](message_id="status-" + receipt, role="ROLE_AGENT", parts=[part])
    metadata: dict[str, Any] = {"a2a_status": status}
    if status == "over_limit" and task.get("result"):
        metadata.update(partial=True, reason=_clean_failure(task.get("error")))
    return sdk["Task"](
        id=receipt,
        context_id=context_id or meta.get("a2a_context_id") or receipt,
        status=sdk["TaskStatus"](state=state_enum, message=msg),
        artifacts=[sdk["Artifact"](artifact_id="result-" + receipt, name="result", parts=[part])]
        if state_enum == sdk["TaskState"].TASK_STATE_COMPLETED and text else [],
        metadata=metadata,
    )


class _TokenUser:
    """SDK User bound to the authenticated token id, isolating the in-memory store."""

    def __init__(self, token_id: int):
        self._name = str(token_id)

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def user_name(self) -> str:
        return self._name


class _ContextBuilder:
    def __init__(self, token: dict):
        self.token = token

    def build(self, request: Request):
        sdk = _sdk()
        base = sdk["DefaultServerCallContextBuilder"]()
        ctx = base.build(request)
        ctx.user = _TokenUser(self.token["id"])
        ctx.state["a2a_token_id"] = self.token["id"]
        ctx.state["a2a_token_name"] = self.token["name"]
        version = request.headers.get("A2A-Version") or request.query_params.get("A2A-Version")
        headers = ctx.state.get("headers")
        if version and isinstance(headers, dict) \
                and "a2a-version" not in headers and "A2A-Version" not in headers:
            # The SDK's version validator reads the header only: mirror the
            # accepted query-parameter form so both bindings agree (spec §3.1).
            headers["A2A-Version"] = version
        if request.scope.get("a2a_message_send"):
            ctx.state["a2a_message_send"] = True
        return ctx


def sdk_state_submitted():
    return _sdk()["TaskState"].TASK_STATE_SUBMITTED


def _resolve_task_id(state, task_id: str, token: dict) -> str | None:
    """Resolve an A2A task id from TaskManager rows owned by `token`.

    Isolation is checked on `tasks.meta.a2a_token_id`, never by parsing the
    `caller` string (security-a2a-shared-files-design risk 3). The task id
    itself is stored in `tasks.meta.a2a_task_id` when the task is created.
    """
    rows = state.db.all(
        "SELECT id, meta FROM tasks WHERE meta LIKE ? ORDER BY created_at DESC LIMIT 500",
        (f'%"a2a_token_id": {token["id"]}%',))
    for r in rows:
        m = _task_meta(r)
        if m.get("a2a_token_id") == token["id"] and m.get("a2a_task_id") == task_id:
            return r["id"]
    return None


class _ReceiptIdGenerator:
    """Deterministic A2A task id referencing this token's own messageId."""

    def generate(self, context):
        msg = ((self.body or {}).get("params", {}).get("message", {}) or {}).get("messageId", "")
        raw = f"{self.token['id']}:{msg}"
        return "a2a_" + hashlib.sha256(raw.encode()).hexdigest()[:24]


class _MappingStore:
    """Maps SDK-generated A2A task ids onto the service's TaskManager receipts,
    scoped strictly to one token."""

    def __init__(self, state, token: dict, agent: str = "", base: str = ""):
        self.state = state
        self.token = token
        self.agent = agent
        self.base = base
        self._map: dict[str, str] = {}
        self._initial = None

    def bind(self, sdk_id: str, receipt: str) -> None:
        self._map[sdk_id] = receipt

    def receipt(self, sdk_id: str) -> str | None:
        return self._map.get(sdk_id)

    async def get(self, task_id: str, context):
        if getattr(self, "_initial", None) is not None and self._initial.id == task_id:
            return self._initial
        receipt = self.receipt(task_id) or _resolve_task_id(self.state, task_id, self.token)
        if receipt is None:
            return None
        task = _own_task(self.state, receipt, self.token)
        if task is None:
            return None
        # A SendMessage that names an existing taskId: custom agents reject
        # appending outright (spec §3.3); the general agent's task is handed to
        # the SDK/executor, which refuses terminal tasks and appends the rest.
        cstate = getattr(context, "state", None) or {}
        if cstate.get("a2a_message_send") and self.receipt(task_id) is None \
                and self.agent and self.agent != "main":
            raise _sdk()["UnsupportedOperationError"](
                message="custom agents do not support appending messages")
        await self.state.tasks.ensure_shared_files(receipt)
        return _sdk_task(self.state, receipt, self.token, _task_meta(task).get("a2a_context_id", ""),
                         base=self.base)

    async def save(self, task, context):
        """Keep only a fresh per-request protocol task before the executor enqueues
        status events; terminal state always comes from TaskManager via `_sdk_task`."""
        if task.status.state == sdk_state_submitted():
            self._initial = task

    async def delete(self, task_id: str, context):
        pass

    async def list(self, params, context):
        return _sdk()["ListTasksResponse"]()


def _a2a_model_choice(state, definition: dict) -> tuple[dict, str]:
    """The session's model fields and YAML stamp for a new A2A custom session
    (spec §3.5): pin/order as configured, `auto: random` drawn once now and
    pinned; nothing available for random fails before any session exists."""
    model = (definition.get("keys") or {}).get("model")
    stamp = json.dumps(model, ensure_ascii=False, sort_keys=True) if model else ""
    out = {"model_id": None, "auto_order": None}
    if model:
        if "pin" in model:
            label = str(model["pin"]).strip()
            row = state.db.one("SELECT m.id, m.enabled, p.enabled AS provider_enabled FROM models m "
                               "JOIN providers p ON p.id = m.provider_id "
                               "WHERE p.name || '/' || m.model = ?", (label,))
            if row is not None and row["enabled"] and row["provider_enabled"]:
                out = {"model_id": int(row["id"]), "auto_order": None}
        elif "auto" in model:
            order = str(model["auto"]).strip()
            if order == "random":
                drawn = state.scheduler.draw()
                if drawn is None:
                    raise RuntimeError("No model is available: none configured, or all are disabled or cooling down.")
                out = {"model_id": int(drawn["id"]), "auto_order": None}
            elif order in state.scheduler.SORT_ORDERS:
                out = {"model_id": None, "auto_order": order}
    return out, stamp


def _find_bound_session(db, token_id: int, caller: str, agent: str, context_id: str) -> str | None:
    """Bound session key `(token_id, agent, contextId)` (spec §3.3): marker in
    sessions.options for new rows, recent task meta as fallback for old ones;
    an empty contextId always starts a new session."""
    if not context_id:
        return None
    rows = db.all(
        "SELECT id, options FROM sessions WHERE source = 'chat' AND caller = ? AND agent = ? "
        "AND deleted_at IS NULL AND options LIKE '%\"a2a_context_id\"%' "
        "ORDER BY updated_at DESC LIMIT 50", (caller, agent))
    for r in rows:
        try:
            opts = json.loads(r.get("options") or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(opts, dict) and opts.get("a2a_context_id") == context_id:
            return r["id"]
    # Old sessions created before the marker lived in options: look at recent
    # task meta for the same token/agent/context and confirm the session.
    rows = db.all("SELECT session_id, meta FROM tasks WHERE meta LIKE ? ORDER BY created_at DESC LIMIT 200",
                  ('%"a2a_context_id"%',))
    for r in rows:
        m = _task_meta(r)
        a2a = m.get("a2a") if isinstance(m.get("a2a"), dict) else {}
        if a2a.get("context_id") != context_id or m.get("a2a_agent") != agent:
            continue
        try:
            if int(a2a.get("token_id")) != int(token_id):
                continue
        except (TypeError, ValueError):
            continue
        sid = r.get("session_id") or ""
        session = db.get_session(sid) if sid else None
        if session and session["deleted_at"] is None and session.get("source") == "chat" \
                and (session.get("caller") or "") == caller and (session.get("agent") or "") == agent:
            return sid
    return None


def _remember_context(db, session_id: str, context_id: str) -> None:
    session = db.get_session(session_id)
    if session is None or not context_id:
        return
    try:
        opts = json.loads(session.get("options") or "{}")
    except (TypeError, ValueError):
        opts = {}
    if not isinstance(opts, dict):
        opts = {}
    if opts.get("a2a_context_id") == context_id:
        return
    opts["a2a_context_id"] = context_id
    db.update_session(session_id, options=json.dumps(opts, ensure_ascii=False))


class _Executor:
    def __init__(self, state, name: str, token: dict, store: _MappingStore):
        self.state = state
        self.name = name
        self.token = token
        self.store = store

    async def execute(self, context, event_queue) -> None:
        sdk = _sdk()
        # The SDK requires a Task event before any status event, with the exact
        # RequestContext task_id.
        await event_queue.enqueue_event(sdk["Task"](
            id=context.task_id, context_id=context.context_id,
            status=sdk["TaskStatus"](state=sdk["TaskState"].TASK_STATE_SUBMITTED)))
        updater = sdk["TaskUpdater"](event_queue, context.task_id, context.context_id)
        await updater.submit()
        parts = list(getattr(context.message, "parts", []) or [])
        text = "\n".join(p.text for p in parts if getattr(p, "text", "")).strip()
        await updater.start_work()
        try:
            receipt = await self._run(context, text)
            await self.state.tasks.ensure_shared_files(receipt)
            task = _sdk_task(self.state, receipt, self.token, context.context_id,
                             base=self.store.base)
            if task is None:
                final_text, state_enum = "A2A task failed", sdk["TaskState"].TASK_STATE_FAILED
            else:
                final_text = task.status.message.parts[0].text or ""
                state_enum = task.status.state
            # Publish a final Task event (not just a status event) so the SDK
            # can map task_id and return the full projected state.
            artifacts = [sdk["Artifact"](artifact_id="result-" + context.task_id,
                                         name="result", parts=[sdk["Part"](text=final_text)])] \
                if state_enum == sdk["TaskState"].TASK_STATE_COMPLETED and final_text else []
            await event_queue.enqueue_event(sdk["Task"](
                id=context.task_id, context_id=context.context_id,
                status=sdk["TaskStatus"](state=state_enum,
                                         message=sdk["Message"](message_id="msg-" + context.task_id,
                                                                role="ROLE_AGENT",
                                                                parts=[sdk["Part"](text=final_text)])),
                artifacts=artifacts,
                metadata=dict(task.metadata) if task is not None else {}))
        except sdk["UnsupportedOperationError"] as e:
            await event_queue.enqueue_event(sdk["Task"](
                id=context.task_id, context_id=context.context_id,
                status=sdk["TaskStatus"](state=sdk["TaskState"].TASK_STATE_FAILED,
                                         message=sdk["Message"](message_id="msg-" + context.task_id,
                                                                role="ROLE_AGENT",
                                                                parts=[sdk["Part"](text=str(e))]))))
        except Exception as e:
            log.exception("A2A execution failed")
            await event_queue.enqueue_event(sdk["Task"](
                id=context.task_id, context_id=context.context_id,
                status=sdk["TaskStatus"](state=sdk["TaskState"].TASK_STATE_FAILED,
                                         message=sdk["Message"](message_id="msg-" + context.task_id,
                                                                role="ROLE_AGENT",
                                                                parts=[sdk["Part"](text=_clean_failure(str(e)))]))))

    async def _run(self, context, text: str) -> str:
        """Runs in a worker thread; waits up to `a2a_wait_max_s` or stop() (spec §3.3)."""
        db = self.state.db
        msg_id = (getattr(context.message, "message_id", "") or "").strip()
        cfg = getattr(context, "configuration", None)
        return_immediately = bool(getattr(cfg, "return_immediately", False))
        context_id = context.context_id or ""
        caller = f"a2a:{self.token['id']}"
        a2a_meta = {"token_id": self.token["id"], "token_name": self.token["name"],
                    "agent": self.name, "context_id": context_id, "message_id": msg_id,
                    "task_id": context.task_id}
        meta = {"a2a": a2a_meta, "a2a_token_id": self.token["id"],
                "a2a_token_name": self.token["name"],
                "a2a_task_id": context.task_id, "a2a_agent": self.name,
                "a2a_context_id": context_id, "a2a_message_id": msg_id}
        # Idempotency: same token + agent + messageId -> first receipt.
        if msg_id:
            rows = db.all("SELECT id, meta FROM tasks WHERE meta LIKE ? ORDER BY created_at DESC LIMIT 200",
                          (f'%"a2a_token_id": {self.token["id"]}%',))
            for r in rows:
                m = _task_meta(r)
                if (m.get("a2a_token_id") == self.token["id"]
                        and m.get("a2a_message_id") == msg_id and m.get("a2a_agent") == self.name):
                    if _own_task(self.state, r["id"], self.token) is not None:
                        self.store.bind(context.task_id, r["id"])
                        return r["id"]
        existing = self.store.receipt(context.task_id) or _resolve_task_id(
            self.state, context.task_id, self.token)
        if existing is not None:
            current = _own_task(self.state, existing, self.token)
            if current is None:
                raise LookupError("A2A task not found")
            if current["status"] in FINAL_STATUSES:
                raise ValueError("A terminal A2A task cannot be resumed")
            if self.name != "main":
                raise ValueError("custom agents do not support appending messages")
            if text:
                self.state.tasks.send_message(existing, text, sender=caller)
            receipt = existing
        else:
            cwd = workdir_for(db, self.token, self.name, context_id)
            if self.name == "main":
                receipt = self.state.tasks.submit(text, cwd, caller=caller, source="a2a",
                                                  meta={**meta, "a2a_message_id": msg_id})
            else:
                definition = _system_definition(self.name)
                if definition is None:
                    raise LookupError(f"agent <{self.name}> not found")
                keys = definition["keys"]
                # 固定关 7 项（spec §3.5）：项目 MCP/Skills/说明、图片、定时任务、
                # 记忆默认关、任务工具默认关；YAML 明写的其它开关以 YAML 为准。
                options = {"project_mcp": False, "system_mcp": False, "skills": False,
                           "system": False, "project_instructions": False, "system_instructions": False,
                           "vision": False, "schedules": False, "bash_bg": True,
                           "memory": bool(keys.get("memory")),
                           "tasks": bool(keys.get("subagents")), "modify_exec": True,
                           "a2a_context_id": context_id}
                # Same (token, agent, contextId) continues the bound session
                # (spec §3.3); an empty contextId starts a new one every time.
                bound = _find_bound_session(db, self.token["id"], caller, self.name, context_id)
                if bound is not None:
                    _remember_context(db, bound, context_id)
                    receipt = self.state.tasks.send(bound, text, caller=caller,
                                                    meta={**meta, "a2a_message_id": msg_id})
                else:
                    model_fields, model_stamp = _a2a_model_choice(self.state, definition)
                    options["a2a_model_yaml"] = model_stamp
                    sid = self.state.tasks.create_session(cwd, source="chat", title=f"A2A {self.name}",
                                                          caller=caller,
                                                          options=json.dumps(options, ensure_ascii=False))
                    db.update_session(sid, agent=self.name, **model_fields)
                    receipt = self.state.tasks.send(sid, text, caller=caller,
                                                    meta={**meta, "a2a_message_id": msg_id})
        self.store.bind(context.task_id, receipt)
        if return_immediately:
            return receipt
        deadline = time.monotonic() + self.state.a2a_wait_max_s
        while time.monotonic() < deadline:
            if self.state.a2a_stop_event.is_set():
                break
            task = db.get_task(receipt)
            if task is None or task["status"] in FINAL_STATUSES:
                break
            await asyncio.sleep(0.1)
        return receipt

    async def cancel(self, context, event_queue) -> None:
        sdk = _sdk()
        receipt = self.store.receipt(context.task_id) or _resolve_task_id(self.state, context.task_id, self.token)
        if receipt and _own_task(self.state, receipt, self.token):
            self.state.tasks.cancel(receipt)
        await sdk["TaskUpdater"](event_queue, context.task_id, context.context_id).cancel()


def _card_response(card) -> Response:
    from google.protobuf.json_format import MessageToDict
    body = json.dumps(MessageToDict(card), ensure_ascii=False).encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    return Response(body, media_type=A2A_JSON,
                    headers={"Cache-Control": "public, max-age=60", "ETag": etag})


def _find_idempotent_receipt(state, token: dict, agent_name: str, msg_id: str) -> str | None:
    """Same token + agent + messageId -> first task receipt, if not trashed."""
    rows = state.db.all(
        "SELECT id, meta FROM tasks WHERE meta LIKE ? ORDER BY created_at LIMIT 200",
        (f'%"a2a_token_id": {token["id"]}%',))
    for r in rows:
        m = _task_meta(r)
        if (m.get("a2a_token_id") == token["id"] and m.get("a2a_message_id") == msg_id
                and m.get("a2a_agent") == agent_name):
            if _own_task(state, r["id"], token) is not None:
                return r["id"]
    return None


def _protocol_routes(state, name: str, token: dict, body: dict | None = None,
                     base: str = "") -> list[BaseRoute]:
    sdk = _sdk()
    card = build_card(state, name)
    builder = _ContextBuilder(token)
    store = _MappingStore(state, token, name, base)
    gen = _ReceiptIdGenerator()
    gen.token, gen.context_id, gen.body = token, card.name, body
    from a2a.server.agent_execution import SimpleRequestContextBuilder
    rc_builder = SimpleRequestContextBuilder(
        should_populate_referred_tasks=False, task_store=None,
        task_id_generator=gen, context_id_generator=gen,
    )
    handler = sdk["DefaultRequestHandler"](
        _Executor(state, name, token, store), store, card,
        request_context_builder=rc_builder,
    )
    prefix = rpc_url_for("", name)
    routes = list(sdk["create_jsonrpc_routes"](handler, prefix, context_builder=builder))
    routes += list(sdk["create_rest_routes"](handler, path_prefix=prefix, context_builder=builder))
    return routes


def build_a2a_routes(state) -> list[BaseRoute]:
    """Routes mounted by create_app outside /api; no panel middleware.

    Every protocol route is built per request so `a2a_main`, YAML `a2a` switches
    and `public_url` take effect immediately, and every one passes through
    `_gate` before the SDK sees it.
    """
    routes: list[BaseRoute] = []

    async def main_card(request: Request):
        if not access.api_enabled(state.db) or not state.db.get_setting("a2a_main"):
            return _error(404, "AGENT_NOT_FOUND", "main agent is not published")
        return _card_response(build_card(state, "main", request))

    async def catalog(request: Request):
        if not access.api_enabled(state.db):
            return _error(404, "NOT_FOUND", "A2A is not available")
        base = _base_url(request, state.db)
        return JSONResponse([{"name": a["name"], "display_name": a["display_name"],
                              "description": a["description"],
                              "card_url": card_url_for(base, a["name"])}
                             for a in published_agents(state)])

    routes.append(Route("/.well-known/agent-card.json", main_card, methods=["GET", "HEAD"]))
    routes.append(Route("/a2a/agents", catalog, methods=["GET"]))

    async def dynamic(request: Request):
        path = request.url.path
        # /a2a/agents/{name}/.well-known/agent-card.json
        if path.endswith("/.well-known/agent-card.json"):
            if not access.api_enabled(state.db):
                return _error(404, "NOT_FOUND", "A2A is not available")
            name = unquote(path[len("/a2a/agents/"):-len("/.well-known/agent-card.json")])
            if "/" in name or name not in {a["name"] for a in published_agents(state)}:
                return _error(404, "AGENT_NOT_FOUND", "agent not found")
            return _card_response(build_card(state, name, request))
        # /a2a/agents/{name}[/...]
        rest = path[len("/a2a/agents/"):]
        name = unquote(rest.split("/", 1)[0])
        # JSON-RPC binds exactly POST /a2a/agents/{name}; REST lives below it.
        rpc = request.method == "POST" and unquote(rest) == name
        row = _gate(request, state, name, rpc=rpc)
        if isinstance(row, JSONResponse):
            return row
        base = _base_url(request, state.db)
        body = None
        if request.method == "POST":
            try:
                parsed = await request.json()
                body = parsed if isinstance(parsed, dict) else None
            except ValueError:
                body = None
        # Mark SendMessage requests so the gate/store layer can reject custom
        # agent appends before the executor runs (both bindings).
        is_message_send = (rpc and bool(body) and body.get("method") == "SendMessage") \
            or (request.method == "POST" and unquote(rest).endswith("/message:send"))
        request.scope["a2a_message_send"] = is_message_send
        # Idempotency at the protocol edge: a replayed (token, agent,
        # messageId) returns the first task result directly and never creates
        # a new SDK ActiveTask. GetTask/CancelTask pass their own params.
        if body and body.get("method") == "SendMessage":
            params = body.get("params") or {}
            message = params.get("message") or {}
            msg_id = str(message.get("messageId") or "")
            if msg_id and not message.get("taskId"):
                receipt = _find_idempotent_receipt(state, row, name, msg_id)
                if receipt is not None:
                    sdk = _sdk()
                    from google.protobuf.json_format import MessageToDict
                    await state.tasks.ensure_shared_files(receipt)
                    meta = _task_meta(state.db.get_task(receipt))
                    task = _sdk_task(state, receipt, row, meta.get("a2a_context_id", ""), base=base)
                    task.id = meta.get("a2a_task_id") or receipt
                    from a2a.types import SendMessageResponse
                    return JSONResponse({"jsonrpc": "2.0", "id": body.get("id"),
                                         "result": MessageToDict(SendMessageResponse(task=task))})
        for route in _protocol_routes(state, name, row, body, base=base):
            match, child = route.matches(request.scope)
            if match == Match.FULL:
                # The child route's own endpoint expects its matched path_params.
                request.scope.update(child)
                return await route.endpoint(request)
        return _error(404, "NOT_FOUND", "A2A endpoint not found")

    routes.append(Route("/a2a/agents/{path:path}", dynamic, methods=["GET", "POST", "HEAD", "DELETE"]))
    return routes
