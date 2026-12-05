"""The scratchpad (ADR 0045): one fixed directory where the model puts its
temporary files instead of /tmp or the working directory. Every session and
AgentTask shares it.

It is `%TEMP%/mrouteagent` when this process can write there, and otherwise
`<data dir>/tmp`, next to the database, which the service always writes to.
Which of the two is decided once per process, the first time it is needed,
so the path the prompt names never changes between turns. It is never the
current directory: that would put temporary files into the project.

The system prompt names it for every turn whose tools can create files
(`{scratch}`, see SCRATCH_PROMPT in defaults.py), and such a turn creates it
again if it went missing. The service's six-hourly cleanup deletes what in it
went unchanged for the data retention (`sweep`, ADR 0106); the directory
itself stays.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time

from .db import default_data_dir
from .defaults import SCRATCH_PROMPT
from .tools.shell import IS_WINDOWS, wsl_path

log = logging.getLogger(__name__)

# The tools with which a model can create files. A turn with none of them is
# not told about the scratchpad: it could not use it.
WRITING_TOOLS = frozenset({"write", "bash", "powershell", "bash_background", "powershell_background"})

# (preferred, fallback) -> the directory chosen, "" when neither works.
_chosen: dict[tuple[str, str], str] = {}


def temp_dir() -> str:
    """The system temp directory, read from the environment: TEMP (else TMP)
    on Windows, TMPDIR (else /tmp) elsewhere; "" on a Windows with neither.
    Not `tempfile.gettempdir()`: it silently skips a directory it cannot
    write to and can end up in the current directory, i.e. the project."""
    if IS_WINDOWS:
        return (os.environ.get("TEMP") or os.environ.get("TMP") or "").strip()
    return (os.environ.get("TMPDIR") or "").strip() or "/tmp"


def preferred() -> str:
    """`%TEMP%/mrouteagent`, or "" when there is no temp directory to put it in."""
    temp = temp_dir()
    return os.path.join(temp, "mrouteagent") if temp else ""


def fallback(db_path: str) -> str:
    """`<data dir>/tmp`: next to the database, which the service writes to
    anyway. An in-memory database has no directory; the default data
    directory stands in for it."""
    if db_path and db_path != ":memory:":
        base = os.path.dirname(os.path.abspath(db_path))
    else:
        base = str(default_data_dir())
    return os.path.join(base, "tmp")


def _writable(where: str) -> bool:
    """Whether files can be created in `where`, creating it when missing:
    tried for real, since permissions alone do not tell on Windows."""
    try:
        os.makedirs(where, exist_ok=True)
        fd, probe = tempfile.mkstemp(dir=where, prefix=".mrouteagent-probe-")
        os.close(fd)
        os.remove(probe)
        return True
    except OSError as e:
        log.warning("scratchpad: cannot write to %s (%s)", where, e)
        return False


def path(db_path: str) -> str:
    """The scratchpad of the service whose database is `db_path`: the
    preferred directory if it can be written to, else the fallback, else ""
    (no scratchpad). Decided once and then kept."""
    key = (preferred(), fallback(db_path))
    if key not in _chosen:
        chosen = next((where for where in key if where and _writable(where)), "")
        if chosen != key[0]:
            log.warning("scratchpad: %s", f"using {chosen}" if chosen else "none can be written to; the prompt leaves it out")
        _chosen[key] = chosen
    return _chosen[key]


def sweep(db_path: str, days: float) -> int:
    """The data retention's pass over the scratchpad (ADR 0106): files and
    links nobody changed for `days` are deleted, then the directories that
    are left empty - by this pass, or long enough ago. The scratchpad itself
    stays. A link is removed, never followed, so nothing outside the
    scratchpad is touched; an entry that can't be removed is left. Returns how
    many entries went."""
    where = path(db_path)
    if not where or not os.path.isdir(where):
        return 0
    cutoff = time.time() - days * 86400
    gone = 0
    emptied: set[str] = set()  # directories this pass removed something from
    for root, dirs, files in os.walk(where, topdown=False, followlinks=False):
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for name in files + links:
            entry = os.path.join(root, name)
            try:
                if os.lstat(entry).st_mtime < cutoff:
                    os.unlink(entry)
                    gone += 1
                    emptied.add(root)
            except OSError:
                pass
        if root == where:  # the scratchpad itself stays
            continue
        try:
            if not os.listdir(root) and (root in emptied or os.lstat(root).st_mtime < cutoff):
                os.rmdir(root)
                gone += 1
                emptied.add(os.path.dirname(root))
        except OSError:
            pass
    return gone


def ensure(db_path: str) -> str:
    """The scratchpad, created again if it went missing since it was chosen;
    "" when there is none."""
    where = path(db_path)
    if where:
        os.makedirs(where, exist_ok=True)
    return where


def prompt_section(tool_names: list[str], db_path: str) -> str:
    """The text for `{scratch}`: empty when this turn has no tool that can
    create files, or when there is no scratchpad, so the variable is removed
    from the prompt. When bash runs inside WSL beside a native powershell,
    the path is given both ways."""
    if not WRITING_TOOLS.intersection(tool_names):
        return ""
    where = path(db_path)
    if not where:
        return ""
    shown = where
    if "powershell" in tool_names and "bash" in tool_names:
        in_bash = wsl_path(where)
        if in_bash != where:
            shown = f"{where} (from bash: {in_bash})"
    return SCRATCH_PROMPT.replace("{path}", shown)
