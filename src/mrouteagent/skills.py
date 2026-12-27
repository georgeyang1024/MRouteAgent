"""Skills of the task working directory, plus the system's own.

A skill is a directory with a SKILL.md: front matter that names and describes
it, then instructions for one kind of work. Only its name, description and
path go into the system prompt; the model reads the file itself when the work
calls for it, so a skill costs a line until it is used.

Project skills are taken from the working directory and its parents up to the
repository root. System skills come from this service's own skills directory
(under the data directory) and are available everywhere; the panel manages
them (git / zip / local directory import). What an agent gets depends on
where it works, with the system's skills added on top; a project skill of the
same name wins over a system one.
"""

from __future__ import annotations

import math
import os
import re
import sys

from .defaults import COMPACTION_THRESHOLD_MAX, COMPACTION_THRESHOLD_MIN
from .winproc import hidden_creationflags

SKILL_DIRS = (os.path.join(".claude", "skills"), os.path.join(".agents", "skills"))
SKILL_FILE = "SKILL.md"
MAX_SKILLS = 50
MAX_DESCRIPTION_CHARS = 600
MAX_SKILL_CHARS = 40_000  # of one SKILL.md put into a message because the user named the skill
MAX_LEVELS = 8  # how far above the working directory a repository root is looked for

# Module-level override for the system skills directory (used by tests). When
# None, system_skills_dir() resolves it from the environment / data directory.
SYSTEM_SKILLS_ROOT: str | None = None


def system_skills_dir() -> "Path":
    """Where this service keeps its system skills: ``<data_dir>/skills``.
    ``MROUTEAGENT_HOME`` (or ``MROUTEAGENT_SYSTEM_SKILLS_DIR``) overrides the data dir,
    and ``SYSTEM_SKILLS_ROOT`` overrides everything (used by tests)."""
    from pathlib import Path
    if SYSTEM_SKILLS_ROOT:
        return Path(SYSTEM_SKILLS_ROOT)
    override = os.environ.get("MROUTEAGENT_SYSTEM_SKILLS_DIR") or os.environ.get("MROUTEAGENT_HOME")
    base = Path(override) if override else Path.home() / ".mrouteagent"
    return base / "skills"


# Per-session switches (sessions.options). Everything is on unless turned off.
# `mcp` is the legacy single switch kept only for reading old sessions; new
# sessions use project_mcp / system_mcp.
DEFAULT_OPTIONS = {"project_mcp": True, "system_mcp": True, "skills": True, "system": True, "schedules": True, "bash_bg": True, "tasks": True, "modify_exec": True, "project_instructions": True, "system_instructions": True, "vision": False, "image_gen": False, "video_gen": False, "skills_off": []}


def _seconds(val) -> float | None:
    """A stored time limit: seconds ≥ 0 (0 = no limit), or None when missing
    or not a finite number (a bool is not one)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
        return None
    return float(val)


def _fraction(val) -> float | None:
    """A stored compaction threshold: a number in [0.2, 0.95], or None when
    missing or out of range (a bool is not one)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        return None
    return float(val) if COMPACTION_THRESHOLD_MIN <= val <= COMPACTION_THRESHOLD_MAX else None


def options(raw: dict | None) -> dict:
    """A session's switches with the defaults filled in and odd values dropped.
    Old sessions stored a single ``mcp`` switch: it maps to ``system_mcp``;
    ``project_mcp`` defaults to on, so the two are distinguished."""
    raw = raw if isinstance(raw, dict) else {}
    off = raw.get("skills_off")
    legacy_mcp = raw.get("mcp")
    project_mcp = raw.get("project_mcp")
    system_mcp = raw.get("system_mcp")
    if project_mcp is None:
        project_mcp = True
    if system_mcp is None:
        system_mcp = (legacy_mcp is not False) if legacy_mcp is not None else True
    out = {
        "project_mcp": project_mcp is not False,
        "system_mcp": system_mcp is not False,
        "skills": raw.get("skills") is not False,
        "system": raw.get("system") is not False,
        # The scheduled-task switch: whether the model gets the schedule_* tools.
        # Session-only, like the MCP switches; existing tasks keep firing.
        "schedules": raw.get("schedules") is not False,
        # The background-shell switch (ADR 0026): whether the model gets the
        # bash_background / powershell_background trio. Session-only.
        "bash_bg": raw.get("bash_bg") is not False,
        # The task-tools switch: whether this conversation's model gets the
        # six task tools and the parallel-tasks prompt section. Session-only,
        # like schedules and bash_bg.
        "tasks": raw.get("tasks") is not False,
        # The common modify-and-execute switch: whether the model gets the
        # file-modification and shell tools (write, edit, bash, powershell)
        # at all. Session-only, like the rest.
        "modify_exec": raw.get("modify_exec") is not False,
        # The instruction-file switches (ADR 0030): whether the working
        # directory's AGENTS.md / CLAUDE.md (project) and the system's own
        # <data dir>/AGENTS.md (system) go into the prompt. Session-only,
        # like the rest; both default on.
        "project_instructions": raw.get("project_instructions") is not False,
        "system_instructions": raw.get("system_instructions") is not False,
        # The image switch (ADR 0053): whether this conversation can take
        # images, keep the ones tools return and has view_image. Unlike the
        # others it is OFF unless turned on. Session-only.
        "vision": raw.get("vision") is True,
        # Generation switches (ADR 0091): external generation can spend money,
        # so conversations start with both groups off.
        "image_gen": raw.get("image_gen") is True,
        "video_gen": raw.get("video_gen") is True,
        # The memory switch (ADR 0054): whether this conversation's model
        # gets the memory tools, and the memory prompt section.
        # On unless turned off. Session-only.
        "memory": raw.get("memory") is not False,
        # The per-session step limit (a tool-call cap per turn). None means
        # the system default applies, 0 lifts the cap; a task session, which
        # carries no switches, always follows the system setting.
        "max_steps": int(raw["max_steps"]) if isinstance(raw.get("max_steps"), (int, float)) and int(raw["max_steps"]) >= 0 else None,
        # The per-session time limit of a turn, in seconds, the same way: None
        # follows the chat setting chat_timeout_s, 0 lifts the limit (ADR 0047).
        "timeout_s": _seconds(raw.get("timeout_s")),
        # The per-session compaction threshold (ADR 0059): a fraction of the
        # context window in [0.2, 0.95]; None follows the default of its kind
        # (compaction_threshold_chat, or integration_compaction_threshold).
        "compaction_threshold": _fraction(raw.get("compaction_threshold")),
        "skills_off": sorted({str(n) for n in off}) if isinstance(off, list) else [],
    }
    # Carry cached scan results (underscore-prefixed) through unchanged.
    for key, value in raw.items():
        if isinstance(key, str) and key.startswith("_"):
            out[key] = value
    return out


def project_options(raw: dict | None) -> dict:
    """A project's switches (projects.options): like a session's, without the
    MCP switches, the background-shell and task-tools switches and the cached
    scan results (which belong to each conversation alone)."""
    # (the instruction-file switches stay, as they are session-only too)
    return {k: v for k, v in options(raw).items()
            if k not in ("project_mcp", "system_mcp", "bash_bg", "tasks", "max_steps", "timeout_s", "compaction_threshold", "vision") and not (isinstance(k, str) and k.startswith("_"))}


def front_matter(text: str) -> dict[str, str]:
    """The top-level `key: value` pairs of a file's YAML front matter. Handles
    what skill files use: quoted values, block scalars (`>`, `|`) and values
    continued on indented lines. Anything nested is ignored."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() in ("---", "..."):
            break
        if line[:1] in (" ", "\t"):  # continues the value above
            if key is not None and line.strip():
                out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            key = None
            continue
        key, value = name.strip(), value.strip()
        if value[:1] in (">", "|"):  # block scalar: the text is on the lines below
            value = ""
        elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def _levels(cwd: str) -> list[str]:
    """The working directory, then its parents up to the repository root. A
    directory outside any repository stands alone. The home directory is never
    a project level."""
    home = os.path.realpath(os.path.expanduser("~"))
    path = os.path.abspath(cwd)
    chain = []
    for _ in range(MAX_LEVELS):
        chain.append(path)
        if os.path.exists(os.path.join(path, ".git")):
            break
        parent = os.path.dirname(path)
        if parent == path:
            chain = chain[:1]
            break
        path = parent
    else:
        chain = chain[:1]
    return [p for p in chain if os.path.realpath(p) != home]


def _scan(levels: list[tuple[str, bool]]) -> list[dict]:
    """The skills under the given (directory, is-system) levels, by name:
    {name, description, path, system}. A level earlier in the list wins when a
    name repeats, so a project skill beats a system one of the same name."""
    found: dict[str, dict] = {}
    for level, is_system in levels:
        # A system level is a skills container of its own: its immediate
        # sub-directories are skills. A project level only counts under
        # .claude/skills or .agents/skills.
        subs = [""] if is_system else []
        subs += SKILL_DIRS
        for sub in subs:
            root = os.path.join(level, sub) if sub else level
            try:
                entries = sorted(os.listdir(root))
            except OSError:
                continue
            for entry in entries:
                file = os.path.join(root, entry, SKILL_FILE)
                try:
                    with open(file, encoding="utf-8", errors="replace") as f:
                        meta = front_matter(f.read(16_000))
                except OSError:
                    continue
                name = (meta.get("name") or entry).strip()
                if name in found:
                    continue
                description = " ".join((meta.get("description") or "").split())
                if len(description) > MAX_DESCRIPTION_CHARS:
                    description = description[:MAX_DESCRIPTION_CHARS].rstrip() + "…"
                found[name] = {"name": name, "description": description, "path": file,
                               "system": is_system}
    return sorted(found.values(), key=lambda s: s["name"])[:MAX_SKILLS]


def system_off(db) -> set[str]:
    """The names of system skills switched off on the panel's System skills
    page (the setting ``system_skills_off``): they are not offered to any
    conversation, on top of whatever each session switches. A skill the
    directory no longer has simply stays in the list until re-enabled — a
    stale name never matches, so it costs nothing."""
    try:
        off = db.get_setting("system_skills_off")
    except Exception:
        return set()
    return {str(n) for n in off} if isinstance(off, list) else set()


def _drop_system_off(found: list[dict], off) -> list[dict]:
    """System skills switched off globally. A project skill of the same name
    has ``system`` False and survives; only the system's copy is dropped."""
    if not off:
        return found
    off = off if isinstance(off, (set, frozenset)) else set(off)
    return [s for s in found if not (s.get("system") and s["name"] in off)]


def discover(cwd: str, system: bool = True, system_dir: str | None = None,
             system_off: set[str] | list[str] | None = None) -> list[dict]:
    """The skills a task in this directory can use, by name: {name,
    description, path, system}. A skill closer to the working directory
    replaces one of the same name further up, and any project skill replaces
    a system one. `system` switched off leaves only the project's. `system_dir`
    overrides where system skills are read from (defaults to system_skills_dir()).
    `system_off` drops the system skills switched off globally (system_off())."""
    levels = [(level, False) for level in _levels(cwd)]
    if system:
        levels.append((str(system_dir if system_dir is not None else system_skills_dir()), True))
    return _drop_system_off(_scan(levels), system_off)


def system_skills(system_dir: str | None = None) -> list[dict]:
    """The skills of the system directory alone, the same in every project."""
    root = system_dir if system_dir is not None else system_skills_dir()
    return _scan([(str(root), True)])


def _collect_skill_dirs(src: "Path") -> list["Path"]:
    """Skill directories found under ``src``: every directory with a SKILL.md
    in it, at any depth. A skill directory is not descended into, so bundled
    resources never count as skills of their own."""
    from pathlib import Path
    found: list[Path] = []
    skip: set[Path] = set()
    for base, dirs, files in os.walk(src):
        here = Path(base)
        if any(here == s or here.is_relative_to(s) for s in skip):
            dirs[:] = []
            continue
        if SKILL_FILE in files:
            found.append(here)
            skip.add(here)
            dirs[:] = []
    return sorted(found)


def install_system_skill(source: str, value: str) -> list[str]:
    """Import skills into the system skills directory. ``source`` is one of
    ``git``, ``zip`` or ``dir``; ``value`` is a URL or a local path (for
    ``zip``: a local zip file when it holds no ``scheme://``, else a URL).
    Returns the names of the skills installed."""
    import shutil
    import subprocess
    import tempfile
    import urllib.request
    import zipfile
    from pathlib import Path

    source = (source or "").strip().lower()
    root = system_skills_dir()
    root.mkdir(parents=True, exist_ok=True)
    if source == "dir":
        staged = Path(value).expanduser()
        if not staged.is_dir():
            raise ValueError(f"not a directory: {value}")
        cleanup = None
    elif source == "git":
        tmp = Path(tempfile.mkdtemp())
        cleanup = tmp
        target = tmp / "repo"
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", value, str(target)],
            capture_output=True, text=True,
            **({"creationflags": hidden_creationflags()} if sys.platform == "win32" else {}),
        )
        if proc.returncode != 0:
            raise ValueError(proc.stderr.strip() or "git clone failed")
        staged = target
    elif source == "zip":
        tmp = Path(tempfile.mkdtemp())
        cleanup = tmp
        archive = tmp / "archive.zip"
        if "://" in value:
            try:
                urllib.request.urlretrieve(value, archive)
            except Exception as e:
                raise ValueError(f"download failed: {e}")
        else:
            local = Path(value).expanduser()
            if not local.is_file():
                raise ValueError(f"not a file: {value}")
            shutil.copyfile(local, archive)
        try:
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp / "extracted")
        except zipfile.BadZipFile as e:
            raise ValueError(f"bad zip file: {e}")
        staged = tmp / "extracted"
    else:
        raise ValueError(f"unknown source: {source}")

    try:
        installed: list[str] = []
        for skill_dir in _collect_skill_dirs(staged):
            try:
                meta = front_matter((skill_dir / SKILL_FILE).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            name = (meta.get("name") or skill_dir.name).strip()
            if not name:
                continue
            dest = root / name
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(skill_dir, dest)
            installed.append(name)
        if not installed:
            raise ValueError("no skills found in the given source")
        return installed
    finally:
        if cleanup is not None:
            shutil.rmtree(cleanup, ignore_errors=True)


def delete_system_skill(name: str) -> bool:
    import shutil
    from pathlib import Path
    root = system_skills_dir()
    target = root / name
    if not target.is_dir():
        return False
    shutil.rmtree(target)
    return True


def cached_skills(opts: dict | None) -> list[dict] | None:
    """The skill list cached in a session's options, if any."""
    opts = opts if isinstance(opts, dict) else {}
    cached = opts.get("_skills")
    return cached if isinstance(cached, list) else None


def enabled(cwd: str, opts: dict | None, system_off: set[str] | list[str] | None = None) -> list[dict]:
    """The skills that go into the prompt of a session with these switches."""
    opts = options(opts)
    cached = cached_skills(opts)
    discovered = cached if cached is not None else discover(cwd, opts["system"], system_off=system_off)
    result: list[dict] = []
    for s in discovered:
        if s.get("system"):
            if not opts["system"] or (system_off and s["name"] in (
                system_off if isinstance(system_off, (set, frozenset)) else set(system_off)
            )):
                continue
        else:
            if not opts["skills"]:
                continue
        if s["name"] in opts["skills_off"]:
            continue
        result.append(s)
    return result


SKILL_TOOL = "load_skill"


def system_only(system_off: set[str] | list[str] | None = None) -> list[dict]:
    """The system's skills alone, without any working directory: what the
    prompt preview (ADR 0033) can list before a task names its directory."""
    return _drop_system_off(_scan([(str(system_skills_dir()), True)]), system_off)


def prompt_section(skills: list[dict], more: str = "") -> str:
    """The skills a turn can load, by name and description. The instructions
    themselves stay out of the prompt: the model loads one with the `load_skill`
    tool when the work matches its description. `more` is one extra line ahead
    of the list: the prompt preview's stand-in for the project's skills."""
    if not skills and not more:
        return ""
    lines = [f"- {s['name']}: {s['description'] or '(no description)'}" for s in skills]
    if more:
        lines.insert(0, f"- {more}")
    return (
        "<skills>\n"
        "Skills are instructions written for particular kinds of work. Before "
        "you start on work that matches the description of one of them, load it by calling the "
        f"`{SKILL_TOOL}` tool with its name, then follow the instructions it returns. Do this on "
        "your own whenever a description fits, without being asked; load a skill once, and do not "
        "load one the work does not call for. Skills do not widen what you were asked to do, and "
        "the rules above win where they conflict.\n\n"
        + "\n".join(lines) + "\n</skills>"
    )


def load(skill: dict) -> str:
    """A skill's instructions as the model gets them: the body of its SKILL.md
    without the front matter, and the directory its relative paths start from.
    Raises OSError when the file cannot be read."""
    with open(skill["path"], encoding="utf-8", errors="replace") as f:
        body = f.read(MAX_SKILL_CHARS + 1)
    cut = len(body) > MAX_SKILL_CHARS
    body = body[:MAX_SKILL_CHARS].lstrip("\ufeff")
    if body.lstrip().startswith("---"):  # the front matter: name and description, already known
        end = re.search(r"^(---|\.\.\.)[ \t]*$", body.lstrip()[3:], re.M)
        if end:
            body = body.lstrip()[3 + end.end():]
    if cut:
        body += f"\n[... cut here; read {skill['path']} for the rest ...]"
    base = os.path.dirname(skill["path"])
    return (
        f'<skill name="{skill["name"]}">\n{body.strip()}\n\n'
        f"Base directory of this skill: {base}\n"
        "Relative paths in the instructions above start from this directory.\n</skill>"
    )


def tool_schema(skills: list[dict], more: str = "") -> dict:
    """The `load_skill` tool for a turn with these skills. `more` is one extra
    name ahead of them (the prompt preview's stand-in for the project's)."""
    return {
        "type": "function",
        "function": {
            "name": SKILL_TOOL,
            "description": (
                "Load a skill: returns its full instructions for you to follow. Call it before "
                "starting work that matches a skill's description in <skills>."
            ),
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "enum": ([more] if more else []) + [s["name"] for s in skills],
                                        "description": "The name of the skill to load."}},
                "required": ["name"],
            },
        },
    }


def run_tool(args: dict, skills: list[dict]) -> tuple[str, bool]:
    """A call of the `load_skill` tool: (text for the model, whether it is an error)."""
    name = str(args.get("name") or "").strip().lstrip("/")
    skill = next((s for s in skills if s["name"] == name), None)
    if skill is None:
        return f"Unknown skill: {name or '(none)'}. Available skills: {', '.join(s['name'] for s in skills)}", True
    try:
        return load(skill), False
    except OSError as e:
        return f"Could not read the skill {name}: {e}", True


# -- a skill named in a message ----------------------------------------------------
def mentioned(text: str, found: list[dict]) -> list[dict]:
    """The skill a message asks for in the style of a slash command: the
    message starts with `/name`, followed by white space or nothing. Only the
    start counts, so paths and slashes further on never match."""
    m = re.match(r"\s*/([^\s/]+)(?=\s|$)", text)
    if not m:
        return []
    return [skill for skill in found if skill["name"] == m.group(1)]


def _skill_pool(cwd: str, opts2: dict, system_off: set[str] | list[str] | None) -> list[dict]:
    """The skills a message in this session may name: the cached pool when the
    switches have one, else a fresh discovery, with the switched-off ones out."""
    cached = cached_skills(opts2)
    if cached is not None:
        return _drop_system_off([s for s in cached if (not s.get("system") or opts2["system"])], system_off)
    return discover(cwd, opts2["system"], system_off=system_off)


def _requested_skills_wrap(blocks: list[str]) -> str:
    return ("<requested_skills>\n"
            "The message above starts with a slash command that names a skill. Its instructions follow "
            "in full: follow them for this request; the rest of the message is what to apply them to. "
            "It is loaded already, so do not load it again.\n\n" + "\n\n".join(blocks) + "\n</requested_skills>")


def attach(text: str, cwd: str, opts: dict | None = None,
           system_off: set[str] | list[str] | None = None) -> tuple[str, list[dict]]:
    """A message as the model gets it: when it starts with `/name` of a skill
    of the working directory (or of the system), that skill's SKILL.md is
    appended in full, so the model has the instructions without having to
    decide to read them. Naming a skill is an explicit request, so it works
    for a skill the session's switches leave out of the prompt; the system
    switch is not explicit, and leaves its skills out entirely — and so does
    the global one (system_off): a skill switched off on the System skills
    page cannot be named either. Returns (content, the skills attached)."""
    blocks, used = [], []
    pool = _skill_pool(cwd, options(opts), system_off)
    for skill in mentioned(text, pool):
        try:
            blocks.append(load(skill))
        except OSError:
            continue
        used.append(skill)
    if not blocks:
        return text, []
    return f"{text}\n\n{_requested_skills_wrap(blocks)}", used


def attach_merged(texts: list[str], cwd: str, opts: dict | None = None,
                  system_off: set[str] | list[str] | None = None) -> tuple[str, list[dict]]:
    """A merged turn (ADR 0138) as the model gets it: every queued original is
    checked for a named skill with the same pool and switches as `attach`; the
    skills found are a union, each loaded once, and one `<requested_skills>`
    block carries them all. Returns (suffix to append to the merged block, the
    skills attached); the suffix is empty when nothing is named. The stored
    instruction and `meta.merged_from[].text` keep the bare originals."""
    blocks, used, seen = [], [], set()
    pool = _skill_pool(cwd, options(opts), system_off)
    for text in texts:
        for skill in mentioned(text, pool):
            if skill["name"] in seen:
                continue  # 并集去重：一条技能只附一次
            seen.add(skill["name"])
            try:
                blocks.append(load(skill))
            except OSError:
                continue
            used.append(skill)
    if not blocks:
        return "", []
    return "\n\n" + _requested_skills_wrap(blocks), used
