"""Search tools: glob finds files by name.

Pure Python, so it behaves the same on every platform and needs nothing
installed. Version-control and dependency directories are skipped; .gitignore
files are not read. Content search is left to grep in the shell.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path

from .base import Tool, ToolContext, ToolError
from .fs import resolve_path

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache",
    ".pytest_cache", ".gradle", ".idea", ".next", ".nuxt", "Pods", "DerivedData", ".dart_tool",
}
MAX_BYTES = 50 * 1024
TIME_BUDGET_S = 30.0
GLOB_LIMIT = 1000


def glob_to_regex(pattern: str) -> re.Pattern:
    """Translate a glob into a regex over a /-separated relative path.
    `**` crosses directories, `*` and `?` do not. A pattern without `/`
    matches the file name at any depth."""
    pattern = pattern.replace("\\", "/").lstrip("/")
    if "/" not in pattern:
        pattern = "**/" + pattern
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "{" and "}" in pattern[i:]:
            end = pattern.index("}", i)
            out.append("(?:" + "|".join(re.escape(x) for x in pattern[i + 1:end].split(",")) + ")")
            i = end + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE if os.name == "nt" else 0)


def walk(root: Path, deadline: float):
    """Yield (relative posix path, absolute path) of files under root, skipping
    SKIP_DIRS. Stops quietly at the deadline; the caller reports it."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        if time.monotonic() > deadline:
            return
        rel_dir = os.path.relpath(dirpath, root).replace(os.sep, "/")
        for name in sorted(filenames):
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            yield rel, os.path.join(dirpath, name)


def _root(ctx: ToolContext, path: str | None) -> Path:
    root = resolve_path(ctx.cwd, path or ".")
    if not root.exists():
        raise ToolError(f"Path not found: {root}")
    return root


# -- glob --------------------------------------------------------------------
def _glob(root: Path, pattern: str, limit: int) -> str:
    if not root.is_dir():
        raise ToolError(f"{root} is not a directory.")
    regex = glob_to_regex(pattern)
    deadline = time.monotonic() + TIME_BUDGET_S
    found = []
    for rel, full in walk(root, deadline):
        if regex.match(rel):
            try:
                found.append((os.path.getmtime(full), rel))
            except OSError:
                pass
    timed_out = time.monotonic() > deadline
    if not found:
        return "No files found." + (" (search stopped after 30 seconds; narrow the path)" if timed_out else "")
    found.sort(reverse=True)  # most recently modified first
    shown = [rel for _, rel in found[:limit]]
    out = "\n".join(shown)
    notes = []
    if len(found) > limit:
        notes.append(f"showing {limit} of {len(found)} files; use a narrower pattern or path")
    if timed_out:
        notes.append("search stopped after 30 seconds; results may be incomplete")
    return out + (f"\n\n[{'; '.join(notes).capitalize()}.]" if notes else "")


async def glob(args: dict, ctx: ToolContext) -> str:
    limit = max(1, min(int(args.get("limit") or GLOB_LIMIT), GLOB_LIMIT))
    return await asyncio.to_thread(_glob, _root(ctx, args.get("path")), args["pattern"], limit)


TOOLS = [
    Tool(
        name="glob",
        description=(
            "Find files by name with a glob pattern such as `**/*.kt`, `src/**/test_*.py` or "
            "`*.{json,yaml}`. `**` crosses directories; a pattern without `/` matches the file "
            "name at any depth. Returns paths relative to the search directory, most recently "
            "modified first, up to 1000. Skips .git, node_modules and similar directories."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern to match files against"},
                "path": {"type": "string", "description": "Directory to search in (default: the working directory); returned paths are relative to it"},
                "limit": {"type": "number", "description": "Maximum number of files to return (default 1000)"},
            },
            "required": ["pattern"],
        },
        handler=glob,
    ),
]
