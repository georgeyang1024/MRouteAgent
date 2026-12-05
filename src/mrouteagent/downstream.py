"""Downstream MCP servers: this service connects to them as a client and offers
their tools to the model as mcp__<server>__<tool>.

A server whose handshake reports this service's own name is refused, so a task
can never delegate back into mrouteagent and loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from . import SERVER_NAME, __version__
from .db import Database
from .attachments import mcp_images

log = logging.getLogger(__name__)

CALL_TIMEOUT_S = 300
MAX_RESULT_CHARS = 50_000
_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")


def tool_name(server: str, tool: str) -> str:
    """Function names sent to the model must match ^[A-Za-z0-9_-]{1,64}$."""
    return _NAME_RE.sub("_", f"mcp__{server}__{tool}")[:64]


@dataclass
class Connection:
    id: int
    name: str
    config: dict
    state: str = "connecting"  # connecting | connected | error | rejected | disabled
    error: str = ""
    tools: list[dict] = field(default_factory=list)  # {"name", "description", "input_schema"}
    # What the server says about itself in the handshake: serverInfo's title,
    # version and description (only those it gave), and its instructions text.
    info: dict = field(default_factory=dict)
    instructions: str = ""
    client: Any = None
    runner: asyncio.Task | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event = field(default_factory=asyncio.Event)


def parse_mcp_servers(text_or_obj: str | dict) -> dict[str, dict]:
    """Accept Claude Code style JSON: {"mcpServers": {name: {...}}} or the inner map."""
    obj = json.loads(text_or_obj) if isinstance(text_or_obj, str) else text_or_obj
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    servers = obj.get("mcpServers", obj)
    if not isinstance(servers, dict) or not servers:
        raise ValueError('expected {"mcpServers": {"<name>": {...}}}')
    out = {}
    for name, cfg in servers.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"{name}: config must be an object")
        kind = cfg.get("type") or ("stdio" if cfg.get("command") else "http")
        if kind in ("http", "streamable-http", "streamable_http"):
            if not cfg.get("url"):
                raise ValueError(f"{name}: http server needs a url")
            out[name] = {"type": "http", "url": cfg["url"], "headers": cfg.get("headers") or {}}
        elif kind == "stdio":
            if not cfg.get("command"):
                raise ValueError(f"{name}: stdio server needs a command")
            out[name] = {
                "type": "stdio", "command": cfg["command"],
                "args": cfg.get("args") or [], "env": cfg.get("env") or {},
            }
        else:
            raise ValueError(f"{name}: unsupported type {kind!r} (supported: http, stdio)")
    return out


class DownstreamManager:
    def __init__(self, db: Database):
        self.db = db
        self.conns: dict[int, Connection] = {}

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        for row in self.db.all("SELECT * FROM downstream ORDER BY id"):
            self._launch(row)

    async def stop(self) -> None:
        conns = list(self.conns.values())
        self.conns.clear()
        await asyncio.gather(*(self._shutdown(c) for c in conns), return_exceptions=True)

    async def reload(self, row_id: int) -> None:
        """Reconnect one server after its row was added, changed or removed."""
        old = self.conns.pop(row_id, None)
        if old:
            await self._shutdown(old)
        row = self.db.one("SELECT * FROM downstream WHERE id = ?", (row_id,))
        if row:
            self._launch(row)

    def _launch(self, row: dict) -> None:
        conn = Connection(id=row["id"], name=row["name"], config=json.loads(row["config"]))
        self.conns[conn.id] = conn
        if not row["enabled"]:
            conn.state = "disabled"
            conn.ready.set()
            return
        conn.runner = asyncio.create_task(self._run(conn), name=f"downstream:{conn.name}")

    async def _shutdown(self, conn: Connection) -> None:
        conn.stop.set()
        if conn.runner:
            try:
                await asyncio.wait_for(conn.runner, 10)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                conn.runner.cancel()

    async def _run(self, conn: Connection) -> None:
        await run_connection(conn)


    # -- use ---------------------------------------------------------------
    def status(self) -> list[dict]:
        out = []
        for c in self.conns.values():
            out.append({
                "id": c.id, "name": c.name, "config": c.config, "state": c.state, "error": c.error,
                "tools": [{"name": t["name"], "description": t["description"]} for t in c.tools],
                "info": c.info, "instructions": c.instructions,
            })
        return out

    def tools(self) -> list[tuple[str, dict, Connection, str]]:
        """(function name, OpenAI tool schema, connection, original tool name) for every usable tool."""
        out = []
        seen: set[str] = set()
        for c in self.conns.values():
            if c.state != "connected":
                continue
            for t in c.tools:
                name = tool_name(c.name, t["name"])
                if name in seen:
                    continue
                seen.add(name)
                schema = {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": t["description"][:4000],
                        "parameters": t["input_schema"],
                    },
                }
                out.append((name, schema, c, t["name"]))
        return out

    async def call(self, conn: Connection, tool: str, arguments: dict) -> tuple:
        """Returns (text, is_error), or (text, is_error, images) when the tool
        returned images: (bytes, mime type) pairs, kept or not by the turn (ADR 0053)."""
        client = conn.client
        if client is None:
            return f"MCP server {conn.name} is not connected ({conn.error or conn.state}).", True
        try:
            result = await client.call_tool(tool, arguments, read_timeout_seconds=CALL_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return f"MCP tool call failed: {_describe(e)}", True
        parts = []
        for block in result.content or []:
            if getattr(block, "type", None) == "image":
                continue  # handed back as images (ADR 0053); the turn decides whether they are kept
            text = getattr(block, "text", None)
            parts.append(text if text is not None else f"[{getattr(block, 'type', 'content')} omitted]")
        images = mcp_images(result.content)
        text = "\n".join(parts)
        if not text and result.structured_content is not None:
            text = json.dumps(result.structured_content, ensure_ascii=False)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f"\n\n[Result truncated: showing {MAX_RESULT_CHARS} of {len(text)} characters.]"
        if images:
            return text or "(the tool returned images only)", bool(result.is_error), images
        return text or "(no output)", bool(result.is_error)


def server_about(info: Any) -> dict:
    """The title, version and description a server's serverInfo carries, without the empty ones."""
    if info is None:
        return {}
    about = {k: getattr(info, k, None) for k in ("title", "version", "description")}
    return {k: v.strip() for k, v in about.items() if isinstance(v, str) and v.strip()}


def _describe(e: BaseException) -> str:
    inner = getattr(e, "exceptions", None)
    if inner:
        return "; ".join(_describe(x) for x in inner)
    return f"{type(e).__name__}: {e}"[:500]


async def run_connection(conn: Connection) -> None:
    """Owns the client for its whole life: the SDK's context managers must be
    entered and exited in the same task. Reusable by the system and project
    connection managers."""
    from mcp import Client, Implementation, StdioServerParameters
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

    cfg = conn.config
    http_client = None
    try:
        if cfg["type"] == "stdio":
            target: Any = StdioServerParameters(
                command=cfg["command"], args=list(cfg.get("args") or []), env=cfg.get("env") or None
            )
        else:
            http_client = create_mcp_http_client(headers=cfg.get("headers") or None)
            target = streamable_http_client(cfg["url"], http_client=http_client)
        client = Client(target, client_info=Implementation(name=SERVER_NAME, version=__version__))
        async with client:
            info = client.server_info
            if info is not None and info.name == SERVER_NAME:
                conn.state = "rejected"
                conn.error = (
                    f"This server is {SERVER_NAME} itself. Connecting it as a downstream "
                    f"server would let tasks delegate to themselves in a loop."
                )
                return
            conn.info = server_about(info)
            conn.instructions = (client.instructions or "").strip()
            tools = []
            cursor = None
            while True:
                page = await client.list_tools(cursor=cursor)
                for t in page.tools:
                    tools.append({
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": t.input_schema or {"type": "object", "properties": {}},
                    })
                cursor = page.next_cursor
                if not cursor:
                    break
            conn.tools = tools
            conn.client = client
            conn.state = "connected"
            conn.ready.set()
            await conn.stop.wait()
    except asyncio.CancelledError:
        raise
    except BaseException as e:  # the SDK raises exception groups on transport failure
        if not conn.stop.is_set():
            conn.state = "error"
            conn.error = _describe(e)
            log.warning("mcp %s failed: %s", conn.name, conn.error)
    finally:
        conn.client = None
        conn.ready.set()
        if http_client is not None:
            try:
                await http_client.aclose()
            except Exception:
                pass
