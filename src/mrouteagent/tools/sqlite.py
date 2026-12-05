"""execute_sql (ADR 0055): run SQL on a SQLite database file the model names
by path. It runs like shared_sql (ADR 0054) — sqlrun does the work: several
statements, one transaction, the same limits and output — with two
differences. Nothing is refused: there is no authorizer, so ATTACH, DETACH and
VACUUM INTO go through, and any file may be opened. And the file is left as it
is: its journal mode is not changed, and a file that does not exist is never
created. It is one of the common modify-and-execute tools (MODIFY_EXEC_TOOLS).
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

from .. import sqlrun
from .base import Tool, ToolContext, ToolError
from .fs import resolve_path


def database_uri(path: str) -> str:
    """A `file:` URI that opens `path` (absolute) read-write and fails rather
    than create it. Percent-encoding keeps a `?`, `#` or `%` in a name from
    being read as URI syntax; the authority stays empty, so a drive path
    (`/C:/…`) and a Windows UNC path (`//server/share/…`) both stay paths."""
    p = path.replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://" + quote(p, safe="/:") + "?mode=rw"


def _run(path: Path, sql: str, params) -> str:
    conn = sqlite3.connect(database_uri(str(path)), uri=True, timeout=sqlrun.BUSY_TIMEOUT_S,
                           isolation_level=None, check_same_thread=False)
    try:
        return sqlrun.run(conn, sql, params)
    finally:
        conn.close()


async def execute_sql(args: dict, ctx: ToolContext) -> str:
    raw = args.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("path is required: the SQLite database file.")
    if raw.strip() == ":memory:":
        raise ToolError("path must name a database file; :memory: is not one.")
    sql = args.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise ToolError("sql is required.")
    path = Path(os.path.abspath(resolve_path(ctx.cwd, raw)))
    if not path.exists():
        raise ToolError(f"File not found: {path}")
    if path.is_dir():
        raise ToolError(f"{path} is a directory, not a database file.")
    try:
        # Off the event loop: a statement may run for up to sqlrun.TIMEOUT_S.
        out = await asyncio.to_thread(_run, path, sql, args.get("params"))
    except sqlrun.SqlError as e:
        raise ToolError(str(e))
    except sqlite3.Error as e:  # the file could not be opened
        raise ToolError(f"Cannot open {path}: {e}")
    return f"Database: {path}\n{out}"


TOOLS = [
    Tool(
        name="execute_sql",
        description=(
            "Run SQL on a SQLite database file. The file must exist: it is opened as it is and never "
            "created. Several statements may be given, separated by semicolons; each returns its rows "
            "(header line first, cells joined by ' | ') or the rows it changed. The call is one "
            "transaction: an error rolls all of it back (unless the SQL has its own BEGIN/COMMIT). "
            f"At most {sqlrun.MAX_ROWS} rows per statement are shown and the call stops after "
            f"{sqlrun.TIMEOUT_S:g} seconds."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the database file (relative or absolute; relative paths resolve against the working directory)"},
                "sql": {"type": "string", "description": "The SQL to run."},
                "params": {"type": "array", "description": "Values for the ? placeholders of a single statement."},
            },
            "required": ["path", "sql"],
        },
        handler=execute_sql,
    ),
]
