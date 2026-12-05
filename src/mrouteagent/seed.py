"""Copy what the user's home already has into the system config, once.

A fresh install starts with an empty system skills directory and no system MCP
servers, while the person who installed the service usually keeps both in
their home for their own coding agent: skills under ``~/.claude/skills`` and
``~/.agents/skills``, servers under the ``mcpServers`` key of ``~/.mcp.json``
or ``~/.claude.json``. The first ``mrouteagent serve`` of an install copies them
into this service's own system config — skill directories into
``<data dir>/skills``, servers into the ``downstream`` table the panel's
**System MCP** page reads — so the work does not start from zero.

This is a copy, not a source: ADR 0015 stands. Afterwards the service reads
only its data directory and its database, never the home, and the panel stays
the only place system config is managed. ``<data dir>/seed.json`` records what
was taken and makes the seed run exactly once; delete it to take from the home
again, or point ``MROUTEAGENT_SEED_HOME`` at one directory to choose the source.
An interrupted copy leaves no marker, so the next start finishes the job —
names already in place are kept as they are.

Inside WSL the home of the Windows side is a second source, since the service
runs in Linux while the person's skills and servers live under
``/mnt/<drive>/Users/<name>``. Sources are read in order and the first one
that holds a name wins; nothing already in the system config is overwritten.
The skill directories are copied on a daemon thread: such a mount is slow
(measured 25 seconds for a few hundred files) and no start of the panel or the
MCP endpoint should wait for it. The server rows land before the service
starts, so they connect on this very start.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

MARKER = "seed.json"
# Home files that hold MCP servers in the portable top-level `mcpServers` shape.
MCP_FILES = (".mcp.json", ".claude.json")
# Windows account folders that are not a person's home.
_NOT_HOMES = {"default", "default user", "all users", "public", "wdsystem", "defaultapp"}


def marker_path() -> Path:
    """The file that says the seed already ran: beside the skills it filled."""
    from .skills import system_skills_dir
    return system_skills_dir().parent / MARKER


def home_candidates() -> list[Path]:
    """The homes to take config from, in order. ``MROUTEAGENT_SEED_HOME`` replaces
    the search with a single directory."""
    override = (os.environ.get("MROUTEAGENT_SEED_HOME") or "").strip()
    if override:
        return [Path(override).expanduser()]
    from .tools.shell import running_in_wsl
    out = [Path.home()]
    if running_in_wsl():
        out.extend(windows_homes())
    return out


def windows_homes(mnt: Path = Path("/mnt")) -> list[Path]:
    """The Windows user folders of the drives WSL mounts under ``mnt``, the
    ones that hold any of the sources. A slow scan, and only ever on WSL."""
    return [folder for folder in windows_user_folders(mnt)
            if any(home_skill_dirs(folder)) or any(home_mcp_files(folder))]


def windows_user_folders(mnt: Path = Path("/mnt")) -> list[Path]:
    """WSL 挂在 ``mnt`` 下各盘的 ``<盘>/Users`` 里每个人的目录；模型导入也读它们（ADR 0072）。"""
    found: list[Path] = []
    for users in sorted(mnt.glob("*/Users")):
        try:
            entries = sorted(users.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for folder in entries:
            if folder.name.lower() in _NOT_HOMES or folder.name.startswith("."):
                continue
            try:
                if not folder.is_dir():
                    continue
            except OSError:
                continue
            found.append(folder)
    return found


def home_skill_dirs(home: Path) -> list[Path]:
    """The skill folders of one home: ``.claude/skills``, ``.agents/skills``."""
    from .skills import SKILL_DIRS
    return [home / rel for rel in SKILL_DIRS if (home / rel).is_dir()]


def home_mcp_files(home: Path) -> list[Path]:
    """The MCP config files of one home that are there."""
    return [home / rel for rel in MCP_FILES if (home / rel).is_file()]


INSTRUCTION_FILES = (".agents/AGENTS.md", ".claude/AGENTS.md", "AGENTS.md")


def home_instruction_file(homes: list[Path]) -> str | None:
    """The first home instruction file found, in ADR 0030's order:
    ``.agents/AGENTS.md``, then ``.claude/AGENTS.md``, then ``AGENTS.md``. The
    system's own AGENTS.md starts as a copy of it; the copy is not a source
    (ADR 0015)."""
    for home in homes:
        for rel in INSTRUCTION_FILES:
            file = home / rel
            if file.is_file():
                try:
                    return file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
    return None


def copy_home_instructions(homes: list[Path]) -> bool:
    """Copy the home's instruction file into the system's own AGENTS.md, once
    (the system's own copy wins over the home's, like skills)."""
    from .agent import system_instructions_file
    target = Path(system_instructions_file())
    if target.exists():
        return False
    text = home_instruction_file(homes)
    if text is None:
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


def home_skills(home: Path) -> list[tuple[str, Path]]:
    """(name, directory) for every skill of one home. The SKILL.md front
    matter names a skill and the directory name is the fallback, the rule an
    import uses too."""
    from .skills import SKILL_FILE, _collect_skill_dirs, front_matter

    out: list[tuple[str, Path]] = []
    for base in home_skill_dirs(home):
        for folder in _collect_skill_dirs(base):
            try:
                meta = front_matter((folder / SKILL_FILE).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            name = (meta.get("name") or folder.name).strip()
            if _usable(name):
                out.append((name, folder))
    return out


def home_mcp_servers(home: Path) -> dict[str, dict]:
    """The MCP servers configured in one home, normalized and in file order.
    Only a top-level ``mcpServers`` object counts, and a server this service
    cannot run is skipped rather than fatal — the rest still come through."""
    from .downstream import parse_mcp_servers

    out: dict[str, dict] = {}
    for path in home_mcp_files(home):
        try:
            obj = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        servers = obj.get("mcpServers") if isinstance(obj, dict) else None
        if not isinstance(servers, dict):
            continue
        for name, cfg in servers.items():
            if name in out or not _usable(name):
                continue
            try:
                out[name] = parse_mcp_servers({name: cfg})[name]
            except (ValueError, KeyError):
                continue
    return out


def _usable(name: str) -> bool:
    """A name that can become a directory of its own. Front matter is external
    input, so a path in it is dropped rather than resolved."""
    return bool(name) and "/" not in name and "\\" not in name and name not in (".", "..")


def copy_home_skills(homes: list[Path]) -> list[str]:
    """The names of the skills the homes hold that the system directory does
    not have yet, copied in. Each lands under a temporary name and is moved
    into place, so a session that reads the directory mid-copy never sees a
    skill whose SKILL.md is still on its way."""
    from .skills import system_skills_dir

    dest = system_skills_dir()
    taken: list[str] = []
    for home in homes:
        for name, folder in home_skills(home):
            target = dest / name
            if target.exists():  # the system's own copy wins over the home's
                continue
            staging = dest / f".seed-{name}"
            try:
                dest.mkdir(parents=True, exist_ok=True)
                shutil.rmtree(staging, ignore_errors=True)
                shutil.copytree(folder, staging)
                os.replace(staging, target)
            except OSError:
                shutil.rmtree(staging, ignore_errors=True)
                continue
            taken.append(name)
    return taken


def insert_home_servers(db, homes: list[Path]) -> list[str]:
    """The home's MCP servers as rows of the system table, the way the panel's
    System MCP page shows them. A name the database already has is left alone."""
    servers: dict[str, dict] = {}
    for home in homes:
        for name, cfg in home_mcp_servers(home).items():
            servers.setdefault(name, cfg)
    added: list[str] = []
    for name, cfg in servers.items():
        if db.one("SELECT id FROM downstream WHERE name = ?", (name,)):
            continue
        db.execute(
            "INSERT INTO downstream(name, config, enabled) VALUES(?, ?, 1)",
            (name, json.dumps(cfg, ensure_ascii=False)),
        )
        added.append(name)
    return added


def seed_once(db, homes: list[Path] | None = None, force: bool = False,
              on_done=None, background: bool = True) -> dict:
    """Take the home's skills and MCP servers into the system config, unless it
    was done before. The server rows go in here, before the caller starts the
    downstream connections; the skill copy runs on a thread when
    ``background`` is on (the CLI), and the marker is written only once it is
    through. ``on_done`` gets the finished result — from the thread when there
    was one, at once otherwise — and is what makes the startup report appear."""
    marker = marker_path()
    if marker.exists() and not force:
        return {"homes": [], "skills": [], "mcp": [], "skipped": True}

    homes = list(homes if homes is not None else home_candidates())
    result: dict = {"homes": [str(h) for h in homes], "skills": [], "mcp": [], "instructions": False, "running": False}
    result["mcp"] = insert_home_servers(db, homes)
    result["instructions"] = copy_home_instructions(homes)

    def work() -> None:
        result["skills"] = copy_home_skills(homes)
        result["running"] = False
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            json.dumps({
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "homes": [str(h) for h in homes],
                "skills": result["skills"],
                "mcp": result["mcp"],
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if on_done is not None:
            try:
                on_done(result)
            except Exception:  # a report never outlives the copy it reports
                pass

    if background:
        # the caller gets its own snapshot: the thread finishes into `result`
        # and may do so before the caller looks at it
        snapshot = dict(result, running=True)
        threading.Thread(target=work, name="mrouteagent-seed", daemon=True).start()
        return snapshot
    work()
    return result
