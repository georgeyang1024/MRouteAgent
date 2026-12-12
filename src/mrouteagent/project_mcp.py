"""Project-level MCP servers: read from a repository's ``.mcp.json``.

The file lives at the repository root (or the directory itself when it is not in
a repository) and uses the common ``mcpServers`` top-level key, the same shape
Claude Code and VS Code's portable format use. This module only reads and
parses it; the panel never manages these servers.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import asyncio
import json

from .downstream import Connection, parse_mcp_servers, run_connection, tool_name as mcp_tool_name
from .attachments import mcp_images


def repo_root(cwd: str) -> str:
    """The repository root for ``cwd``, or ``cwd`` itself when not in a repo.
    The home directory never counts as a repository root's parent boundary in
    the sense that a stray ``.git`` there would make everything a repo; we just
    walk up to the first ``.git`` or filesystem root, like the skill scanner."""
    home = os.path.realpath(os.path.expanduser("~"))
    path = os.path.abspath(cwd)
    for _ in range(8):
        if os.path.exists(os.path.join(path, ".git")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return os.path.abspath(cwd)


def mcp_path(cwd: str) -> str:
    return os.path.join(repo_root(cwd), ".mcp.json")


def load(cwd: str) -> dict[str, dict]:
    """The servers declared in the repository's ``.mcp.json``, or ``{}`` when
    there is none or it cannot be parsed. Never raises."""
    path = mcp_path(cwd)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return {}
    try:
        return parse_mcp_servers(text)
    except (ValueError, json.JSONDecodeError):
        return {}


def load_text(cwd: str) -> str:
    """Raw file contents, or '' when missing."""
    try:
        with open(mcp_path(cwd), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""

class ProjectMcpManager:
    """Connections for project-level (``.mcp.json``) servers, keyed by repo root.

    The whole system shares one manager: servers of the same root are connected
    once and reused by every session in that repository. Reference counting is
    derived from the sessions that exist for a root rather than tracked by hand.
    """

    def __init__(self) -> None:
        self.roots: dict[str, dict[str, Connection]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, root: str) -> asyncio.Lock:
        return self._locks.setdefault(root, asyncio.Lock())

    async def ensure(self, cwd: str, only: set[str] | None = None) -> None:
        """Connect (or reconnect) the project servers of ``cwd``'s repository.
        ``only`` narrows the pass to those server names (ADR 0116: a task
        running an agent that lists project servers connects just those, so
        the agent's picks never start a command it did not name)."""
        root = repo_root(cwd)
        lock = self._lock(root)
        async with lock:
            cfgs = load(root)
            if only is not None:
                cfgs = {name: cfg for name, cfg in cfgs.items() if name in only}
            conns = self.roots.setdefault(root, {})
            # drop servers that disappeared from the file
            for name in [n for n in list(conns) if n not in cfgs]:
                await self._shutdown(conns.pop(name))
            for name, cfg in cfgs.items():
                conn = conns.get(name)
                if conn is not None and conn.config == cfg and conn.state in ("connected", "connecting"):
                    continue
                if conn is not None:
                    await self._shutdown(conn)
                conn = Connection(id=0, name=name, config=cfg)
                conn.root = root  # type: ignore[attr-defined]
                conns[name] = conn
                conn.runner = asyncio.create_task(run_connection(conn), name=f"project-mcp:{root}:{name}")

    async def _shutdown(self, conn: Connection) -> None:
        conn.stop.set()
        if conn.runner is not None:
            try:
                await asyncio.wait_for(conn.runner, 10)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                conn.runner.cancel()
        conn.runner = None

    def tools_for(self, cwd: str) -> list[tuple[str, dict, Connection, str]]:
        """Connected project tools of this repository, as (function name, schema, conn, original)."""
        root = repo_root(cwd)
        out = []
        seen: set[str] = set()
        for conn in self.roots.get(root, {}).values():
            if conn.state != "connected":
                continue
            for t in conn.tools:
                name = mcp_tool_name(conn.name, t["name"])
                if name in seen:
                    continue
                seen.add(name)
                out.append((name, {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": (t["description"] or "")[:4000],
                        "parameters": t["input_schema"],
                    },
                }, conn, t["name"]))
        return out

    async def call(self, conn: Connection, tool: str, arguments: dict) -> tuple:
        from .downstream import DownstreamManager
        # reuse downstream's call logic by delegating to a temporary manager-less call
        client = conn.client
        if client is None:
            return f"MCP server {conn.name} is not connected ({conn.error or conn.state}).", True
        try:
            result = await client.call_tool(tool, arguments, read_timeout_seconds=300)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            return f"MCP tool call failed: {e}", True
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
        if len(text) > 50_000:
            text = text[:50_000] + f"\n\n[Result truncated.]"
        if images:
            return text or "(the tool returned images only)", bool(result.is_error), images
        return text or "(no output)", bool(result.is_error)

    async def reload(self, cwd: str) -> None:
        await self.ensure(cwd)

    async def release(self, root: str) -> None:
        lock = self._lock(root)
        async with lock:
            for conn in list(self.roots.pop(root, {}).values()):
                await self._shutdown(conn)

    def status(self, cwd: str) -> list[dict]:
        root = repo_root(cwd)
        out = []
        for conn in self.roots.get(root, {}).values():
            out.append({
                "name": conn.name, "state": conn.state, "error": conn.error,
                "tools": [{"name": t["name"], "description": t["description"]} for t in conn.tools],
                "config": conn.config,
            })
        return out
