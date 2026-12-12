"""The MCP face of the service: submit_tasks, wait, status, cancel.

The tools are defined in tasktools.py and are the same ones a top-level turn
of this service gets for its own model. Tool descriptions come from settings
on every tools/list, so the panel can edit them; saving notifies connected
callers with tools/list_changed.
"""

from __future__ import annotations

import weakref
from typing import Any

import mcp.types as types
from mcp.server.lowlevel import NotificationOptions, Server

from . import SERVER_NAME, __version__
from .db import Database
from .tasks import TaskManager
from .tasktools import INPUT_SCHEMAS, advertised_descriptions, input_schemas, tool_settings


class _Server(Server):
    """Advertises tools.listChanged, because the panel can edit tool descriptions."""

    def create_initialization_options(self, notification_options=None, *args, **kwargs):
        return super().create_initialization_options(
            notification_options or NotificationOptions(tools_changed=True), *args, **kwargs
        )


class McpFace:
    def __init__(self, db: Database, tasks: TaskManager):
        self.db = db
        self.tasks = tasks
        self._sessions: "weakref.WeakSet[Any]" = weakref.WeakSet()
        self.server = _Server(
            SERVER_NAME,
            version=__version__,
            instructions=(
                "Runs natural-language tasks in parallel with background agents. Put all the "
                "work that does not depend on each other into one `submit_tasks` call; it "
                "returns task ids at once, and `wait` collects the results. Keep important "
                "judgment to yourself."
            ),
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
        )

    def _remember(self, ctx: Any) -> None:
        try:
            self._sessions.add(ctx.session)
        except TypeError:
            pass

    async def notify_tools_changed(self) -> None:
        for session in list(self._sessions):
            try:
                await session.send_tool_list_changed()
            except Exception:
                pass  # the caller is gone or does not listen; it sees the change on reconnect

    async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
        self._remember(ctx)
        descriptions = advertised_descriptions(self.db)
        schemas = input_schemas(self.db)
        return types.ListToolsResult(tools=[
            types.Tool(name=name, description=descriptions[name], input_schema=schemas[name])
            for name in INPUT_SCHEMAS
        ])

    async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        self._remember(ctx)
        text, is_error = await self.tasks.tools.call(
            params.name, params.arguments or {}, caller=_caller_name(ctx),
            settings=tool_settings(self.db))
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)


def _caller_name(ctx: Any) -> str:
    try:
        info = ctx.session.client_params.client_info
        return f"{info.name} {info.version}".strip()
    except Exception:
        return ""
