"""Built-in tools offered to the model."""

from __future__ import annotations

from . import fs, search, sqlite, web
from .base import Tool, ToolContext, ToolError
from .shell import shell_tools

__all__ = ["Tool", "ToolContext", "ToolError", "builtin_tools", "MODIFY_EXEC_TOOLS"]

# The common modify-and-execute tools: what a conversation loses when its
# "common modify-and-execute" switch is off (a task: task_modify_exec) — every
# way a model has of changing files, running commands or running SQL on a
# database file (ADR 0055).
MODIFY_EXEC_TOOLS = {"write", "edit", "bash", "powershell", "execute_sql"}

_shell_cache: list[Tool] | None = None


def builtin_tools(settings: dict) -> list[Tool]:
    """read, write, edit, glob, the platform's shell tool(s), execute_sql, web_search and web_fetch.
    The web tools need no key: without a Tavily or Firecrawl key they use the
    built-in way (see tools/web.py)."""
    # WSL detection is cached inside wsl_available(); descriptions follow settings.
    return [*fs.TOOLS, *search.TOOLS, *shell_tools(settings), *sqlite.TOOLS, *web.TOOLS]
