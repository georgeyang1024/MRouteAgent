"""The processing loop of one task: call the model, run the tools it asks for,
repeat until it answers without tool calls.

Three things can change the model mid-task:
- failover: a model failed twice, so it cools down and another takes over;
- busy swap: the model is at its concurrency limit and another has a free slot;
- compaction: the context is nearly full, so the history is replaced by a progress summary.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
from pathlib import Path
import math
import os
import platform
import time
from typing import Any, Callable

import httpx

from . import agents, assistant, attachments, computers, generation, integrations, llm, memory, runclock, scratch, skills
from .assistant import ASSISTANT_CALLER, prompt_section as assistant_prompt_section
from .schedules import schedule_tools
from .db import Database, exchange_model, voids_delivery
from .defaults import (ASSISTANT_COMPACTION_THRESHOLD, CALLER_MESSAGE_MARKER, CALLER_MESSAGE_RULES,
                       COMPACTION_ACK, COMPACTION_FOCUS, COMPACTION_PROMPT,
                       COMPACTION_REASON_FULL, COMPACTION_REASON_MANUAL, COMPACTION_RESUME,
                       COMPACTION_THRESHOLD_MAX, COMPACTION_THRESHOLD_MIN, DEFAULT_MODE_PROMPTS,
                       DEFAULT_PARALLEL_MEMORY, DEFAULT_SETTINGS, MAIN_AGENT_NAME,
                       DEFAULT_SYSTEM_PROMPT, GUIDANCE_LEAD, OVER_LIMIT_NOT_RUN, OVER_LIMIT_PROMPT,
                       OVER_LIMIT_REASONS, SHARED_PROMPT, TASK_COMPACTION_THRESHOLD)
from .downstream import DownstreamManager
from .scheduler import Scheduler
from .tools import MODIFY_EXEC_TOOLS, ToolContext, ToolError, builtin_tools
from .tools import bgshell
from .tools import generate as generate_tools
from .tools import images as image_tools
from .tools.base import ToolResult
from .tasktools import INPUT_SCHEMAS, model_tool_name, task_tools
from .tools.shell import cached_versions, shell_notes

Emit = Callable[[str, dict], None]


class TaskFailed(Exception):
    """The task cannot continue; the message is the failure reason shown to the caller."""


class OverLimit(Exception):
    """The turn used up its steps or its time and wrapped up (ADR 0103).
    `conclusion` is what the model wrote when told to stop, empty when it wrote
    nothing or the wrap-up call failed; `reason` is the failure reason shown to
    the caller."""

    def __init__(self, conclusion: str, reason: str):
        super().__init__(reason)
        self.conclusion = conclusion
        self.reason = reason


class _ManualModelSwitch(Exception):
    """A manual model switch (ADR 0132) interrupted a wait or a call; the
    main loop applies the new model at its next iteration."""


def over_limit_reason(kind: str, limit: float) -> str:
    """The failure reason of a turn over its limit, as the caller sees it."""
    if kind == "steps":
        return f"Reached the limit of {int(limit)} steps."
    return f"Reached the time limit of {limit:g} seconds."


def load_settings(db: Database) -> dict[str, Any]:
    return {k: db.get_setting(k) for k in DEFAULT_SETTINGS}


INTERRUPTED = "[Interrupted before this tool call finished.]"
RETRY_DELAY_S = 5.0  # pinned retries wait 5/10/15s; an automatic same-model retry waits one fixed 5s
# A turn that waited for a slot or switched away from a busy model keeps out
# of the delivery flow. A call that failed and was retried on the same model
# counts once the turn succeeds: the person waited through the failure and the
# backoff (ADR 0052, 2026-11-30 revision). A turn ending in a timeout is still
# held to the stricter timeout rule (ADR 0100). Switching models is seen in the
# turn's model list, not here (see `voids_delivery`).


def non_retryable(status: int | None) -> bool:
    """A 4xx/5xx answer is the provider's verdict on this call: calling the same
    model again with the same request cannot change it, so it cools down at
    once instead of being retried (ADR 0102 revision, 2026-12-01). A timeout, a
    network error, an empty reply or an error inside the stream carries no
    status and stays retryable."""
    return status is not None and 400 <= status < 600


def cached_tokens(usage: dict | None) -> int:
    """Normalize provider cache-read usage without changing the trace payload."""
    usage = usage or {}
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        return int(details.get("cached_tokens") or 0)
    return int(usage.get("prompt_cache_hit_tokens") or 0)


INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md")
INSTRUCTION_BUDGET_CHARS = 24_000  # roughly 8k tokens for all files together


# Module-level override for the system instruction file (used by tests). When
# None, system_instructions_file() resolves it from the data directory.
SYSTEM_INSTRUCTIONS_FILE: str | None = None


def system_instructions_file() -> str:
    """The system instruction file: ``<data dir>/AGENTS.md``, beside the system
    skills (ADR 0030). One file for the whole service, editable in the panel's
    system settings; the seed copies it from the home once."""
    if SYSTEM_INSTRUCTIONS_FILE:
        return SYSTEM_INSTRUCTIONS_FILE
    from .skills import system_skills_dir
    return str(system_skills_dir().parent / "AGENTS.md")


def system_instructions() -> str:
    """The system instruction file's content, wrapped like the project's (no
    walk-up: it is one file, not a directory chain)."""
    try:
        with open(system_instructions_file(), encoding="utf-8", errors="replace") as f:
            text = f.read().strip()
    except OSError:
        return ""
    if not text:
        return ""
    return (
        "<system_instructions>\n"
        "This file is the system's own instruction file, written for agents working "
        "through this service. Follow what applies to your work; it does not widen "
        "what you were asked to do, and the rules above win where they conflict.\n\n"
        + text[:INSTRUCTION_BUDGET_CHARS] + "\n</system_instructions>"
    )


def project_instructions(cwd: str) -> str:
    """AGENTS.md / CLAUDE.md of the working directory and of its parents up to
    the repository root, so the agent follows the same project conventions as
    the caller. Outermost first, like the nesting of the rules themselves."""
    levels: list[list[tuple[str, str]]] = []  # one list per directory, innermost first
    path = os.path.abspath(cwd)
    for _ in range(8):
        here = []
        for name in INSTRUCTION_FILES:
            file = os.path.join(path, name)
            try:
                if os.path.isfile(file):
                    with open(file, encoding="utf-8", errors="replace") as f:
                        here.append((file, f.read().strip()))
            except OSError:
                pass
        levels.append(here)
        parent = os.path.dirname(path)
        if os.path.exists(os.path.join(path, ".git")) or parent == path:
            break
        path = parent
    found = [(file, text) for level in reversed(levels) for file, text in level if text]
    if not found:
        return ""
    parts, left = [], INSTRUCTION_BUDGET_CHARS
    for file, text in found:
        if left <= 0:
            parts.append(f"## {file}\n[Not shown: the budget for project instructions is used up. Read the file if you need it.]")
            continue
        if len(text) > left:
            text = text[:left] + f"\n[Truncated: showing {left} of {len(text)} characters. Read the file for the rest.]"
        left -= len(text)
        parts.append(f"## {file}\n{text}")
    return (
        "<project_instructions>\n"
        "These files were written for agents working in this directory. Follow what applies to "
        "your work, such as conventions, commands and layout. They do not widen what you were "
        "asked to do, and the rules above win where they conflict.\n\n"
        + "\n\n".join(parts) + "\n</project_instructions>"
    )


TEAM_MEMBER_MODE = "team_member"


def is_team_member_session(session: dict | None) -> bool:
    """成员模式（ADR 0124）：某个 agent 团队群上下文里的成员子会话
    （source='chat' 且 team_id 非空）。群容器 source='team' 与普通会话不算。"""
    return bool(session and session.get("source") == "chat" and session.get("team_id"))


def session_mode(session: dict | None) -> str:
    """会话的派生模式（ADR 0124）：成员会话为 team_member，其余按 source。"""
    if is_team_member_session(session):
        return TEAM_MEMBER_MODE
    if session and session.get("source") == "chat":
        return "chat"
    return str((session or {}).get("source") or "")


class TeamModelFallback:
    """一轮内最多一次：团队成员会话（含成员派出的子任务）的模型走入死路时，
    改用团队（父群）会话正在选用的模型（ADR 0128）。

    资格：成员会话（source='chat' 且 team_id 非空，含 chat/compact 轮）取
    team_id；mode='task'、会话非 chat/team、无 ext_source 且 task.meta.team_group_id
    非空的委派子任务（含嵌套）取该 id；其余一律不参与（group_id 为空，失败文案也不加注）。
    父群实时读取：必须存在、未删除、source='team'。候选必须此刻就能接住：本轮未试过
    （exclude_ids 由调用方给出）、可用（未禁用/未冷却）、vision 兼容、不在并发上限；
    自动候选还要满足 context_needed。回退不写、不清任何冷却，也不改会话持久化的模型选择。
    """

    def __init__(self, agent: "Agent", task: dict | None, session: dict | None):
        self.agent = agent
        self.db = agent.db
        self.task = task or {}
        self.session = session
        self.group_id = self._group_id()
        self.used = False
        self.reason = ""

    def _group_id(self) -> str:
        if is_team_member_session(self.session):
            return str(self.session.get("team_id") or "")
        task = self.task
        if (task.get("mode") or "task") != "task":
            return ""
        session = self.session
        if session is not None and (session.get("source") in ("chat", "team")
                                    or session.get("ext_source")):
            return ""
        raw = task.get("meta")
        try:
            meta = json.loads(raw) if isinstance(raw, str) and raw else raw
        except (TypeError, ValueError):
            meta = None
        if not isinstance(meta, dict):
            return ""
        return str(meta.get("team_group_id") or "")

    def take(self, *, vision: bool = False, exclude_ids: set[int] | None = None,
             context_needed: int = 0) -> dict | None:
        """The team model that can take the next call now, or None; a hit uses
        up this turn's one fallback."""
        model = self.pick(vision=vision, exclude_ids=exclude_ids, context_needed=context_needed)
        if model is not None:
            self.used = True
        return model

    def pick(self, *, vision: bool = False, exclude_ids: set[int] | None = None,
             context_needed: int = 0) -> dict | None:
        self.reason = ""
        if not self.group_id:
            return None
        if self.used:
            self.reason = "the team model fallback was already used this turn"
            return None
        group = self.db.get_session(self.group_id)
        if group is None:
            self.reason = "the team conversation no longer exists"
            return None
        if group.get("deleted_at"):
            self.reason = "the team conversation was deleted"
            return None
        if group.get("source") != "team":
            self.reason = "the team conversation is not a team"
            return None
        exclude = set(exclude_ids or ())
        scheduler = self.agent.scheduler
        pinned = int(group.get("model_id") or 0)
        if pinned > 0:
            model = self.db.get_model(pinned)
            if model is None:
                self.reason = "the team's pinned model no longer exists"
                return None
            if model["id"] in exclude:
                self.reason = "the team's pinned model was already tried this turn"
                return None
            if not scheduler.usable(model):
                self.reason = "the team's pinned model is disabled or cooling down"
                return None
            if vision and not model.get("vision"):
                self.reason = "the team's pinned model does not take images"
                return None
            if scheduler.full(model):
                self.reason = "the team's pinned model is at its concurrency limit"
                return None
            return model
        order = group.get("auto_order")
        if not isinstance(order, str) or order not in Scheduler.TASK_ORDERS:
            order = None  # Scheduler resolves it to model_sort_chat
        model = scheduler.pick_free(order=order, vision=vision, exclude_ids=exclude,
                                    context_needed=context_needed)
        if model is None:
            available = scheduler.available(vision, context_needed, exclude)
            self.reason = ("no team model has a free concurrency slot" if available
                           else "no team model is enabled, available and compatible")
        return model

    def note(self) -> str:
        """Suffix appended before the failure's `Last error`; empty without a team."""
        if not self.group_id:
            return ""
        if self.used:
            return " Team model fallback was already used this turn."
        return f" Team model fallback unavailable: {self.reason or 'no model could take the call'}."


def team_member_prompt_section(db: Database, session: dict) -> str:
    """成员模式的 `<mode>` 段落（ADR 0124）：整段替换普通对话的 chat 段，
    说明当前在团队成员模式、要做的团队协作、实时成员名单与 @ 点名规则，
    不能使用子智能体。成员名单从所属群实时读取，不写入提示词快照（快照存
    `{mode}` 占位符，每轮渲染时替换）。"""
    if not is_team_member_session(session):
        return ""
    team_id = session.get("team_id") or ""
    team = db.get_session(team_id)
    if not team or team.get("deleted_at"):
        return ""
    members = db.team_members(team_id, deleted=False)
    if not members:
        return ""
    cwd = team.get("cwd") or session.get("cwd") or "."

    def token(agent: str) -> str:
        # 点名一律用 agent 名（YAML 文件名）：文本与存储里都是 @id，显示名只在
        # 括号里给人看（2026-12-27）。@main 指通用成员（ADR 0124）。
        return "@" + (agent or MAIN_AGENT_NAME)

    def listed(agent: str) -> str:
        tok = token(agent)
        if not agent:
            return f"{tok} (General agent)"
        who = agents.display_name(cwd, agent, db=db)
        if who and who != agent and who != MAIN_AGENT_NAME and not any(ch.isspace() for ch in who):
            return f"{tok}({who})"
        return tok

    names = [listed(m["agent"] or "") for m in members]
    me_agent = session.get("agent") or ""
    me = token(me_agent)
    # 举例点名用一个真实存在的其他成员（@id），没有别的成员时退回通用成员。
    others = [token(m["agent"] or "") for m in members if (m["agent"] or "") != me_agent]
    example = others[0] if others else token("")
    title = team.get("title") or "agent team"
    return (
        "<mode>\n"
        f"Mode: team member — you are {me} in the group chat of the agent team \"{title}\". "
        "You work in team collaboration: your replies go to the group timeline, where the user and the "
        "other members read them; earlier group turns are above.\n\n"
        "Your job: carry out what the group asks of you, directly. Sub-agents / AgentTasks are not "
        "available in a team member conversation: do not try to start them; handle the work yourself, "
        "or hand it to another member with a mention.\n\n"
        f"Your teammates: {', '.join(names)}\n\n"
        "Collaborating: to ask another member to act, mention them by their @id (the agent name, the "
        "part before any parentheses) at the start of your reply or after a space — for example: "
        f"\"{example} please check ...\". All valid member mentions in one reply are relayed in order. "
        f"@{MAIN_AGENT_NAME} reaches the General agent; mentioning yourself, non-members or @all is "
        "ignored. Your reply text stays in the group timeline.\n\n"
        "Reply directly and briefly; back what you say with evidence where it matters (`path:line`, "
        "commands with their key output, URLs); ask one short question in the group when an ambiguity "
        "would change what you do.\n"
        "</mode>"
    )


def session_options(session: dict | None) -> dict:
    """The session's own switches: MCP tools, skills, the system's skills, and
    each skill (skills.py)."""
    try:
        return skills.options(json.loads((session or {}).get("options") or "{}"))
    except ValueError:
        return skills.options(None)


def compaction_threshold(session: dict | None, mode: str, settings: dict,
                         assembled: dict | None = None) -> float:
    """The fraction of the context window at which a turn compacts in place
    with the current model (ADR 0059, 0102). A chat turn (or compaction) of a
    conversation
    takes the conversation's own, else the default of its kind: the
    integration setting for an integration session, the chat setting for
    any other. A selected agent's assembled threshold wins over both (ADR 0116).
    A task session (spec 0118, ADR 0120) carries its own when the panel's
    new-task dialog set one; without it an AgentTask keeps the fixed one."""
    own = session_options(session).get("compaction_threshold")
    if assembled is not None:  # a selected agent's value wins over everything (ADR 0116)
        return float(assembled["compaction_threshold"])
    if own is not None and (not session or session.get("source") in ("chat", "mcp", "panel")):
        return float(own)
    if mode not in ("chat", "compact") or not session or session.get("source") != "chat":
        return TASK_COMPACTION_THRESHOLD
    key = "integration_compaction_threshold" if session.get("ext_source") else "compaction_threshold_chat"
    try:
        value = float(settings.get(key))
    except (TypeError, ValueError):
        return float(DEFAULT_SETTINGS[key])
    return min(COMPACTION_THRESHOLD_MAX, max(COMPACTION_THRESHOLD_MIN, value))


def turn_options(db: Database, session: dict | None, settings: dict, assembled: dict | None = None) -> dict:
    """The switches a turn of this session works under. A conversation follows
    its own. An AgentTask (MCP, subtask, panel-created) follows the task
    settings and nothing else (ADR 0035): nothing of the project is loaded —
    no `.mcp.json`, no project skills, no AGENTS.md / CLAUDE.md — and the
    system's MCP servers, skills and instruction file are each given only
    when their task setting is on (all off by default). Whatever switches an
    older task session stored are not read. With a selected agent, `assembled`
    (from agents.resolve) is this turn's switches instead (ADR 0116)."""
    team_member = is_team_member_session(session)
    if assembled is not None:
        opts = skills.options(dict(assembled["switches"]))
        opts["skills_full"] = bool(assembled["switches"].get("skills_full"))
        if team_member:
            opts["tasks"] = False  # 成员模式不能用子智能体（ADR 0124）
            opts["subagents"] = False
        return opts
    if session and session["source"] == "chat":
        opts = session_options(session)
        if team_member:
            opts = {**opts, "tasks": False, "subagents": False}
        return opts
    system_skills = bool(settings.get("task_system_skills", False))
    return skills.options({
        "project_mcp": False,
        "system_mcp": bool(settings.get("task_system_mcp", False)),
        "skills": False,
        "system": system_skills,
        "project_instructions": False,
        "system_instructions": bool(settings.get("task_system_instructions", False)),
        "vision": bool(settings.get("task_vision", False)),  # the image switch of a task (ADR 0053)
        "image_gen": bool(settings.get("task_generate_image", True)),  # generation switch of a task (ADR 0091)
        "video_gen": bool(settings.get("task_generate_video", True)),  # generation switch of a task (ADR 0091)
        "memory": bool(settings.get("task_memory", True)),  # the memory switch of a task (ADR 0054)
        # the list `skills.enabled` filters: the system's alone, so the
        # working directory is never scanned for a task
        "_skills": skills.system_only(skills.system_off(db)) if system_skills else [],
    })


def images_switch(session: dict | None, settings: dict, assembled: dict | None = None) -> bool:
    """The image switch of a turn (ADR 0053): a conversation's own, or the task
    setting — what `turn_options` says, without scanning any skills. A selected
    agent's switch wins (ADR 0116)."""
    if assembled is not None:
        return bool(assembled["switches"].get("vision"))
    if session and session["source"] == "chat":
        return bool(session_options(session).get("vision"))
    return bool(settings.get("task_vision", False))


def _task_meta(task: dict | None) -> dict:
    try:
        meta = json.loads((task or {}).get("meta") or "{}")
        return meta if isinstance(meta, dict) else {}
    except (TypeError, ValueError):
        return {}


def is_a2a_chat_session(session: dict | None) -> bool:
    """A custom A2A conversation (spec §3.3): source chat, caller a2a:<token id>,
    with a selected agent. The general agent's A2A work is a normal task."""
    return bool(session) and session.get("source") == "chat" \
        and (session.get("caller") or "").startswith("a2a:") and bool(session.get("agent"))


def extra_section(db: Database, session: dict | None, task: dict | None = None) -> str:
    """Append the assistant mode paragraph selected for this turn, or the
    team-member mode paragraph (ADR 0124) that replaces `{mode}`."""
    meta = _task_meta(task)
    if meta.get("computer_remote"):
        extra = (meta.get("computer_payload") or {}).get("extra_system") or ""
        return extra if isinstance(extra, str) else ""
    if is_team_member_session(session):
        return team_member_prompt_section(db, session)
    if session is not None and (session["caller"] or "") == ASSISTANT_CALLER:
        meta = task or {}
        if isinstance(meta.get("meta"), str):
            try:
                meta = {**meta, **json.loads(meta["meta"] or "{}")}
            except (TypeError, ValueError):
                pass
        return assistant_prompt_section(db, meta.get("trigger", "input_task"), meta.get("mode"))
    return ""


# The prompt preview (ADR 0033): the working directory is only known when a
# task is created, so it stays a variable, written like the template's own.
PREVIEW_CWD = "{cwd}"
PREVIEW_SESSION = "{session_id}"


def prompt_hash(content: str) -> str:
    """The fingerprint a stored prompt version is deduped by (ADR 0110)."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def agent_signature(assembled: dict | None) -> str:
    """The fingerprint of a selected agent's assembled configuration, stored
    with the prompt snapshot (ADR 0116): editing the agent file or one of its
    skills changes it, so the next turn stores a new version instead of holding
    the old snapshot."""
    if assembled is None:
        return ""
    stamp = {"name": assembled["name"], "path": assembled["path"],
             "prompt": assembled.get("prompt") or "",
             "skills": assembled.get("agent_skills") or "",
             "switches": assembled.get("switches") or {},
             "allow": assembled.get("tools_allow") or [],
             "deny": assembled.get("tools_deny") or []}
    return prompt_hash(json.dumps(stamp, ensure_ascii=False, sort_keys=True))


def with_agent_skills(content: str, assembled: dict | None) -> str:
    """The agent's <agent_skills> section goes into the stored version, so the
    full text of its skills lives in the snapshot (ADR 0116)."""
    section = (assembled or {}).get("agent_skills") or ""
    return content.rstrip() + "\n\n" + section.strip() + "\n" if section.strip() else content


def _apply_grep_prompt(template: str) -> str:
    """Render-time grep wording (dx ADR 0148); never stored in a snapshot."""
    old = "There is no content-search tool: search file contents with grep in the shell."
    new = "Use the grep tool to search file contents."
    if old in template:
        return template.replace(old, new)
    return template.rstrip() + "\n- " + new


def compose_system_prompt(db: Database, mode: str, tool_names: list[str],
                          guidance: list[dict] | None = None, fill_mode: bool = True,
                          template: str | None = None, cwd: str | None = None,
                          instruction: str = "") -> str:
    """The shared prompt with its sections filled in, kept the way a stored
    version keeps it (ADR 0110): everything the configuration decides is in —
    the mode section, the general tool discipline, the delegation, background,
    scratchpad, guidance, memory and image sections — while the session-level
    variables ({session_id}, {cwd}, {tools}, {date}, {os}, {shell}) stay
    placeholders for `render_system_prompt` to fill per turn. `{mode}` is
    filled with the section for this mode ("task" or "chat") unless
    `fill_mode` is false: an assistant turn fills it after the render, from
    the paragraph its trigger picks, so the paragraph's own template variables
    stay literal (ADR 0084). `guidance` lists the operation guidance entries
    the standing_guidance section is rendered with, newest first (ADR 0110);
    a turn without the memory tools loses that section and the memory one
    either way. `template` is the optional agent-composed template: an agent's
    ``prompt`` replaces the head of the configured one, the rest stays the
    same (ADR 0116); existing callers leave it out."""
    template = template if template is not None else (db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT)
    section = db.get_setting(f"mode_prompt_{mode}") or DEFAULT_MODE_PROMPTS.get(mode, "")
    # The rules for appended caller messages are attached by code right after
    # the task mode paragraph, so mode text saved in the panel earlier carries
    # them too (ADR 0126).
    if mode == "task":
        section = section.rstrip() + "\n\n" + CALLER_MESSAGE_RULES
    if "{mode}" not in template:
        template = template.rstrip() + "\n\n{mode}\n"
    if "{parallel_tools}" not in template:  # a prompt saved before the variable existed
        template = template.replace("{mode}", "{mode}\n\n{parallel_tools}", 1)
    if "{parallel_tasks}" not in template:  # a prompt saved before the variable existed
        template = template.replace("{parallel_tools}", "{parallel_tools}\n\n{parallel_tasks}", 1)
    if "{shell}" not in template:  # a prompt saved before shells were described
        template = template.rstrip() + "\n\n{shell}\n"
    if "{background_funs}" not in template:  # a prompt saved before background shells existed (ADR 0026)
        if "{shell}" in template:
            template = template.replace("{shell}", "{shell}\n{background_funs}", 1)
        else:
            template = template.rstrip() + "\n\n{background_funs}\n"
    if "{scratch}" not in template:  # a prompt saved before the scratchpad existed (ADR 0045)
        template = template.replace("{background_funs}", "{background_funs}\n{scratch}", 1)
    if "{shared}" not in template:  # a prompt saved before shared files existed (ADR 0143)
        if "{scratch}" in template:
            template = template.replace("{scratch}", "{scratch}\n{shared}", 1)
        else:
            template = template.rstrip() + "\n\n{shared}\n"
    if "{vision}" not in template:  # a prompt saved before images existed (ADR 0053)
        if "{scratch}" in template:
            template = template.replace("{scratch}", "{scratch}\n{vision}", 1)
        else:
            template = template.rstrip() + "\n\n{vision}\n"
    if "{memory}" not in template:  # a prompt saved before memory existed (ADR 0054): right before {vision}
        template = template.replace("{vision}", "{memory}\n{vision}", 1)
    if "{guidance}" not in template:  # a prompt saved before the guidance existed (ADR 0110): right before {memory}
        if "{memory}" in template:
            template = template.replace("{memory}", "{guidance}\n{memory}", 1)
        elif "{vision}" in template:
            template = template.replace("{vision}", "{guidance}\n{vision}", 1)
        else:
            template = template.rstrip() + "\n\n{guidance}\n"
    if "{session_id}" not in template:  # the session id sits next to the working directory (ADR 0054)
        line = next((l for l in template.splitlines() if "{cwd}" in l), None)
        if line is not None:
            template = template.replace(line, line + "\nSession ID: {session_id}", 1)
        else:
            template = template.rstrip() + "\n\nSession ID: {session_id}\n"
    # The general tool discipline applies to every tool-bearing turn except
    # compaction, which is deliberately a no-tool turn. Everything this section
    # says about background shells is assembled from the tools actually offered
    # in this turn — the warning with the advice, so that a turn without the
    # background tools never reads a background it cannot use.
    if mode != "compact" and tool_names:
        parallel_tools = db.get_setting("mode_prompt_parallel_tools") or DEFAULT_MODE_PROMPTS["parallel_tools"]
        bg_start = next((n for n in ("bash_background", "powershell_background") if n in tool_names), "")
        if bg_start:
            bg_prefix = bg_start[:-len("_background")]
            background = ("\nWarning: background is not magic — in a serial one-call-per-turn workflow, "
                          "putting one command in the background only adds another polling round."
                          f"\nWhen a command is expected to take over 30 seconds, or is a test, build, or install, "
                          f"start it with `{bg_start}` and immediately send other independent calls. "
                          f"Later collect output and state with `{bg_prefix}_output`; use `{bg_prefix}_kill` when needed. "
                          "Background commands end with this session.")
            parallel_tools = parallel_tools.replace("{parallel_background}", background)
        else:  # no background tool this turn: the variable and the line it sits on go
            for chunk in ("\n\n{parallel_background}", "\n{parallel_background}", "{parallel_background}"):
                parallel_tools = parallel_tools.replace(chunk, "")
        template = template.replace("{parallel_tools}", parallel_tools)
    else:
        for chunk in ("{parallel_tools}\n\n", "{parallel_tools}\n", "{parallel_tools}"):
            template = template.replace(chunk, "")
    if model_tool_name("submit_tasks") in tool_names and mode != "compact":
        parallel = db.get_setting("mode_prompt_delegation") or DEFAULT_MODE_PROMPTS["delegation"]
        # What the section says about the sub-agent's memory follows the task
        # memory setting (ADR 0054): off, the bullet and its line go; a saved
        # section without the variable is used as it stands.
        if db.get_setting("task_memory"):
            parallel = parallel.replace("{parallel_memory}", DEFAULT_PARALLEL_MEMORY)
        else:
            for chunk in ("{parallel_memory}\n\n", "{parallel_memory}\n", "{parallel_memory}"):
                parallel = parallel.replace(chunk, "")
        template = template.replace("{parallel_tasks}", parallel)
    else:  # no task tools: the variable goes, with the line break (and blank line) around it
        # The variable now ends the template, so the blank line before it goes too:
        # otherwise the prompt ends with an empty line no section accounts for.
        for chunk in ("{parallel_tasks}\n\n", "\n\n{parallel_tasks}", "\n{parallel_tasks}",
                      "{parallel_tasks}\n", "{parallel_tasks}"):
            template = template.replace(chunk, "")
    # The background shell section goes where {background_funs} is, or the
    # variable goes altogether: a turn without the tools must not advertise them.
    # The run_then bullet follows the toolset (ADR 0117): only a turn that is
    # offered the tool is told about it.
    bg_section = bgshell.prompt_section(tool_names)
    if bg_section:
        template = template.replace("{background_funs}", bg_section)
    else:
        for chunk in ("\n\n{background_funs}", "\n{background_funs}", "{background_funs}"):
            template = template.replace(chunk, "")
    # The scratchpad section likewise: only a turn that can create files is told where to.
    scratch_section = scratch.prompt_section(tool_names, db.path)
    if scratch_section:
        template = template.replace("{scratch}", scratch_section)
        # Expand {shared} into the section with the session-level {session_id}
        # placeholder still intact, so snapshots stay shareable (ADR 0110/0143).
        template = template.replace("{shared}", SHARED_PROMPT)
    else:
        for chunk in ("\n\n{scratch}", "\n{scratch}", "{scratch}"):
            template = template.replace(chunk, "")
        for chunk in ("\n\n{shared}", "\n{shared}", "{shared}"):
            template = template.replace(chunk, "")
    # The memory section: only a turn with the memory switch on, which is the
    # turn that has the memory tools (ADR 0054).
    if "memory_search" in tool_names:
        template = template.replace("{memory}", db.get_setting("mode_prompt_memory") or DEFAULT_MODE_PROMPTS["memory"])
    else:
        for chunk in ("\n\n{memory}", "\n{memory}", "{memory}"):
            template = template.replace(chunk, "")
    # The operation guidance (ADR 0110): the same switch as the memory tools,
    # the session's snapshot of the entries, newest first, as bare `#id text`
    # lines inside <standing_guidance>, ahead of the memory section; gone for
    # a turn without the tools or an empty list.
    if "memory_search" in tool_names and guidance:
        listed = "\n".join(f"#{e['id']} {e['text']}" for e in guidance)
        template = template.replace(
            "{guidance}", "<standing_guidance>\n" + GUIDANCE_LEAD + "\n" + listed + "\n</standing_guidance>")
    else:
        for chunk in ("\n\n{guidance}", "\n{guidance}", "{guidance}"):
            template = template.replace(chunk, "")
    # The image section: only a turn with the image switch on, which is the
    # turn that has view_image (ADR 0053).
    if image_tools.NAME in tool_names:
        template = template.replace("{vision}", db.get_setting("mode_prompt_vision") or DEFAULT_MODE_PROMPTS["vision"])
    else:
        for chunk in ("\n\n{vision}", "\n{vision}", "{vision}"):
            template = template.replace(chunk, "")
    mode_text = section
    if mode == "task":
        # dx ADR 0148: an agent's role prompt or the task instruction can
        # override the two-section task mode format.
        if "## Conclusion" in instruction or "## Evidence" in instruction:
            mode_text = ""
    if fill_mode:
        template = template.replace("{mode}", mode_text)
    return template


def system_prompt(db: Database, mode: str, cwd: str, tool_names: list[str], options: dict | None = None,
                  session_id: str = "", extra: str = "", guidance: list[dict] | None = None) -> str:
    """The shared prompt composed and rendered fresh: the stored version's
    content with the session-level variables filled in and the per-turn parts
    appended. A session's turns do not run this every turn any more — they
    render the session's stored snapshot of the composed prompt (ADR 0110,
    `TaskManager.session_system_prompt`); this is the previews' and the
    estimates' path, which always shows the settings of right now. `extra` is
    an assistant turn's paragraph: it fills the `{mode}` slot after the render,
    so its own template variables stay literal (ADR 0084); the instruction
    files and the skills that `options` (see `turn_options`) leave on are
    appended after it."""
    assistant_mode = extra.lstrip().startswith("<mode>")
    prompt = render_system_prompt(
        compose_system_prompt(db, mode, tool_names, guidance=guidance, fill_mode=not assistant_mode),
        cwd, tool_names, session_id=session_id)
    if assistant_mode:
        prompt = prompt.replace("{mode}", extra)
        extra = ""
    return finish_system_prompt(db, prompt, cwd, tool_names, options, extra)


def finish_system_prompt(db: Database, prompt: str, cwd: str, tool_names: list[str],
                         options: dict | None = None, extra: str = "",
                         agent_skills: str = "") -> str:
    """The parts read per turn, appended after the render: the instruction
    files the switches leave on — the system's own first, then the project's,
    the more specific rules sitting closer to the work (ADR 0030) — and the
    skills list, scanned in the working directory. `extra` goes last of all.
    `agent_skills` is the agent's full-text Skill section (ADR 0116): appended
    after the instruction files, replacing the on-demand list when the agent
    defined `skills`."""
    opts = options if options is not None else {}
    if agent_skills.strip():
        prompt = prompt.rstrip() + "\n\n" + agent_skills.strip() + "\n"
    if opts.get("system_instructions", True):
        instructions = system_instructions()
        if instructions:
            prompt = prompt.rstrip() + "\n\n" + instructions + "\n"
    if opts.get("project_instructions", True):
        instructions = project_instructions(cwd)
        if instructions:
            prompt = prompt.rstrip() + "\n\n" + instructions + "\n"
    if not agent_skills.strip() and not opts.get("skills_full"):
        listed = skills.prompt_section(skills.enabled(cwd, options, skills.system_off(db)))
        if listed:
            prompt = prompt.rstrip() + "\n\n" + listed + "\n"
    if extra.strip():
        prompt = prompt.rstrip() + "\n\n" + extra.strip() + "\n"
    return prompt


def close_open_tool_calls(messages: list[dict]) -> list[dict]:
    """A turn can stop between a model's tool calls and their results (cancel,
    timeout, failure). Providers reject such a history, so the missing results
    are filled in before the history is stored for the next turn."""
    out: list[dict] = []
    for i, m in enumerate(messages):
        out.append(m)
        if m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        answered = set()
        for later in messages[i + 1:]:
            if later["role"] != "tool":
                break
            answered.add(later.get("tool_call_id"))
        if answered and len(answered) < len(m["tool_calls"]):
            continue  # partially answered cannot happen: results are appended together
        if not answered:
            out += [{"role": "tool", "tool_call_id": c["id"], "content": INTERRUPTED} for c in m["tool_calls"]]
    return out


def render_system_prompt(template: str, cwd: str, tool_names: list[str],
                         versions: dict[str, str] | None = None, session_id: str = "") -> str:
    values = {
        "cwd": cwd,
        # the session's id sits next to the working directory: the same kind
        # of fact about the session, fixed for its whole life (ADR 0054)
        "session_id": session_id or "{session_id}",
        "date": datetime.date.today().isoformat(),
        "os": f"{platform.system()} {platform.release()}",
        "tools": ", ".join(tool_names),
        "shell": shell_notes(cwd, tool_names, cached_versions() if versions is None else versions),
    }
    out = template
    for key, value in values.items():  # plain replace: the prompt may contain other braces
        out = out.replace("{" + key + "}", value)
    if "grep" in tool_names:  # dx ADR 0148: render-time wording, never stored in a snapshot
        out = _apply_grep_prompt(out)
    return out


def model_label(model: dict) -> str:
    return f"{model['provider_name']}/{model['model']}"


def effort_label(model: dict) -> str:
    """The model's thinking strength as "param=value", or "" when none is set."""
    param = (model.get("effort_param") or "").strip()
    value = (model.get("effort_value") or "").strip()
    return f"{param}={value}" if param and value else ""


def session_started(session: dict | None) -> bool:
    """Whether the session has really started: a turn stores its history when
    it ends, so an empty history means the next turn is still the first one.
    A first turn has sent nothing to the provider and has no prompt cache to
    protect, so its prompt composes from the configuration of right now
    instead of holding the stored snapshot (ADR 0110) — an entry or a setting
    saved after the session was created still reaches it, and the info
    dialog's preview shows the current composition rather than pinning one."""
    return bool(session) and session.get("messages") not in (None, "", "[]")


def render_transcript(messages: list[dict], cap: int | None) -> str:
    """The history as plain text for the summarizer. `cap` limits each tool output.
    Images become placeholder lines with their ids (ADR 0053), which the
    summary is asked to keep."""
    parts = []

    def image_lines(m: dict) -> str:
        lines = []
        for image_id in m.get("_images") or []:
            lines.append(attachments.placeholder(image_id))
        return ("\n" + "\n".join(lines)) if lines else ""

    for m in messages:
        role = m["role"]
        if role == "system":
            continue
        if role == "user":
            parts.append(f"[TASK INSTRUCTION]\n{llm._text_of(m.get('content'))}{image_lines(m)}")
        elif role == "assistant":
            text = m.get("content") or ""
            if text:
                parts.append(f"[ASSISTANT]\n{text}")
            for tc in m.get("tool_calls") or []:
                fn = tc["function"]
                parts.append(f"[TOOL CALL {fn['name']}]\n{fn['arguments']}")
        elif role == "tool":
            text = m.get("content") or ""
            if cap is not None and len(text) > cap:
                text = text[: cap // 2] + f"\n[... {len(text) - cap} characters omitted ...]\n" + text[-cap // 2:]
            parts.append(f"[TOOL RESULT]\n{text}{image_lines(m)}")
    return "\n\n".join(parts)


class Agent:
    def __init__(self, db: Database, scheduler: Scheduler, downstream: DownstreamManager | None = None,
                 http_client: httpx.AsyncClient | None = None, project_mcp=None, http_owner=None):
        self.db = db
        self.scheduler = scheduler
        self.downstream = downstream
        self.project_mcp = project_mcp
        self.http = http_client
        # The owner of the shared HTTP client (app.State): when a call ends in
        # httpx.PoolTimeout the pool is wedged for good, and only the owner can
        # replace the client (see _note_pool_wedge).
        self.http_owner = http_owner
        # The TaskManager attaches itself here after construction (avoids a
        # circular import); the task tools reach the queue through it.
        self.manager: Any = None
        # The AssistantManager likewise (app.py); the assistant session's
        # turns get its outbound tool when the allowlist has entries (ADR 0073).
        self.assistant: Any = None
        self.store = attachments.Store(db)  # the image files and rows (ADR 0053)
        self.memory = memory.Memory(db.path)  # memory entries (ADR 0054)
        # Manual model switches for running tasks (ADR 0132): task id ->
        # {"event": asyncio.Event, "model_id": int | None}.
        self._model_switches: dict[str, dict] = {}

    def request_model_switch(self, task_id: str, model_id: int) -> None:
        """Ask a running turn to switch to `model_id` now (ADR 0132). The loop
        takes it at the next safe point, waking any slot wait, retry sleep or
        active model call."""
        ch = self._model_switches.get(task_id)
        if ch is None:
            ch = {"event": asyncio.Event(), "model_id": None}
            self._model_switches[task_id] = ch
        ch["model_id"] = int(model_id)
        ch["event"].set()

    def clear_model_switch(self, task_id: str | None) -> None:
        if task_id:
            self._model_switches.pop(task_id, None)

    def _model_switch_channel(self, task_id: str) -> dict:
        ch = self._model_switches.get(task_id)
        if ch is None:
            ch = {"event": asyncio.Event(), "model_id": None}
            self._model_switches[task_id] = ch
        return ch

    def _take_requested_model(self, task_id: str) -> dict | None:
        """A model the person asked this task to switch to, consumed once."""
        ch = self._model_switches.get(task_id)
        if not ch or ch.get("model_id") is None:
            return None
        model_id = int(ch["model_id"])
        ch["model_id"] = None
        ch["event"].clear()
        return self.db.get_model(model_id)

    def _switch_pending(self, task_id: str) -> bool:
        ch = self._model_switches.get(task_id)
        return bool(ch and ch.get("model_id") is not None)

    def _note_pool_wedge(self, e: llm.LLMError) -> None:
        """A call ended in httpx.PoolTimeout: the shared client's pool never
        granted a connection and does not clear by itself, so every following
        call would fail the same way (this is how a turn can spin on timeouts
        while the panel's model test, on a fresh client, keeps succeeding).
        The owner replaces the client, and the next attempt starts on a fresh
        pool."""
        if e.pool and self.http_owner is not None:
            self.http_owner.reset_http()

    @staticmethod
    def _selected_agent(session: dict | None, task: dict | None) -> tuple[str, str]:
        """The position and name of the agent this turn runs under (ADR 0116):
        a conversation's turn uses the session's agent; an AgentTask always
        runs under the General agent (ADR 0133), even when an old task row
        still carries an agent name. An empty name means the General agent."""
        if session is None:
            return "", ""
        name = session.get("agent") or ""
        # 接入与值守都是普通 chat 会话，但对它们选的 agent 要按各自位置装配：
        # 工作目录是两个固定目录，硬限制也不同（ADR 0116 §5）。
        if session.get("ext_source"):
            return "integration", name
        if (session.get("caller") or "") == ASSISTANT_CALLER:
            return "assistant", name
        if is_a2a_chat_session(session) and (task is None or (task.get("mode") or "task") in ("chat", "compact")):
            return "a2a", name
        if task is None or (task.get("mode") or "task") in ("chat", "compact"):
            return "chat", name
        return "", ""  # AgentTask：只用通用 agent（ADR 0133）

    def agent_config(self, session: dict | None, settings: dict, cwd: str | None = None,
                     task: dict | None = None) -> dict | None:
        """The agent selected for this turn, assembled for its position (ADR
        0116): the chat, integration or assistant position for a conversation.
        An AgentTask never selects an agent (ADR 0133), so it is None there.
        None means the General agent. Raises agents.AgentError when the
        selected agent is missing or invalid: the turn then fails instead of
        quietly falling back to the General agent."""
        if _task_meta(task).get("computer_remote"):
            return computers.remote_assembled(self.db, task, settings, **self.system_limits())
        slot, name = self._selected_agent(session, task)
        if not name:
            return None
        # 两个后台位置在固定工作目录里找项目 agent，不在每条接入对话自己的
        # 子目录里找（ADR 0116 §6）。
        if slot == "integration":
            cwd = str(integrations.root(self.db))
        elif slot == "assistant":
            cwd = str(assistant.root(self.db))
        outbound = bool(self.assistant.has_outbound()) if slot == "assistant" and self.assistant else False
        return agents.resolve(slot, name, cwd or session["cwd"], settings,
                              system_prompt=self.db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT,
                              outbound=outbound, **self.system_limits())

    def system_limits(self) -> dict:
        """The system ceilings an agent's assembly closes over: the system MCP
        servers and the stopped ones, and whether the generation services are
        usable (ADR 0116 §5)."""
        try:
            status = self.downstream.status() if self.downstream else []
        except Exception:
            status = []
        known = [s["name"] for s in status]
        disabled = [s["name"] for s in status if s["state"] == "disabled"]
        return {"system_mcp": known, "system_mcp_disabled": disabled,
                "image_gen_ready": generation.service_available(self.db.get_generation_service("image")),
                "video_gen_ready": generation.service_available(self.db.get_generation_service("video"))}

    def agent_timeout(self, session: dict, cwd: str | None = None, task: dict | None = None) -> float | None:
        """The time limit the selected agent assembles for this turn (ADR 0116),
        for either the chat or the task position, or None when no agent is
        selected. A broken agent reports None here — the turn itself fails
        with the real reason."""
        if not self._selected_agent(session, task)[1]:
            return None
        try:
            assembled = self.agent_config(session, load_settings(self.db), cwd, task)
        except agents.AgentError:
            return None
        return float((assembled or {}).get("timeout_s") or 0)

    def toolset(self, session: dict | None, settings: dict, ctx: ToolContext,
                assembled: dict | None = None) -> tuple[dict, list[dict]]:
        """The tools a turn of this session gets: (handlers by name, schemas).
        `assembled` is the selected agent's configuration (ADR 0116): its
        switches, tools_allow/tools_deny and MCP list replace the session's."""
        handlers: dict[str, Callable[[dict], Any]] = {}
        schemas: list[dict] = []
        # The common modify-and-execute switch: whether the turn gets the tools
        # that change files, run commands or run SQL on a database file
        # (MODIFY_EXEC_TOOLS; execute_sql: ADR 0055). A conversation follows
        # its own switch, a task (MCP, subtask, panel-created) the task setting
        # — task sessions carry no switches of their own. Off: the prompt's
        # Available-tools line and shell notes lose them along with the tools.
        modify_exec = (bool(assembled["switches"].get("modify_exec")) if assembled is not None
                       else session_options(session).get("modify_exec", True) if session and session["source"] == "chat"
                       else bool(settings.get("task_modify_exec", True)))
        # `grep` is offered only when the selected agent's tools_allow literally
        # names it (wildcards do not qualify, dx ADR 0148); not for the General agent.
        keys = (assembled or {}).get("keys") or {}
        allow = (assembled or {}).get("tools_allow") or (keys.get("tools_allow") or {}).get("value") or []
        deny = (assembled or {}).get("tools_deny") or (keys.get("tools_deny") or {}).get("value") or []
        if "grep" in allow and "grep" not in deny:
            from .tools.search import GREP_TOOL
            tools = builtin_tools(settings) + [GREP_TOOL]
        else:
            tools = builtin_tools(settings)
        if not modify_exec:
            tools = [t for t in tools if t.name not in MODIFY_EXEC_TOOLS]
        for tool in tools:
            handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
            schemas.append(tool.schema())
        # The switches of this turn: a conversation's own, or the task settings
        # (ADR 0035: a task gets nothing of the project, and the system's MCP
        # servers and skills only when the task settings say so). A selected
        # agent's assembled switches win in either position (ADR 0116).
        if assembled is None and session and session["source"] == "chat":
            try:
                assembled = self.agent_config(session, settings, ctx.cwd)
            except agents.AgentError:
                assembled = None  # the caller of run() reports the real error
        opts = turn_options(self.db, session, settings, assembled)
        # view_image comes with the image switch, whatever model is in use, so
        # the tool list stays the same when the turn changes models (ADR 0053).
        if opts.get("vision"):
            tool = image_tools.VIEW_IMAGE
            handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
            schemas.append(tool.schema())
        # Generation (ADR 0091, spec 0117): a pair appears only when its card
        # is actually usable — an address alone is not enough for protocols
        # that send a key. This is the same predicate the panel reports, so a
        # hidden switch can never leave an old session with dead tools.
        image_enabled = opts.get("image_gen", False)
        if image_enabled and generation.service_available(self.db.get_generation_service("image")):
            for tool in generate_tools.image_tools(settings):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        video_enabled = opts.get("video_gen", False)
        if video_enabled and generation.service_available(self.db.get_generation_service("video")):
            for tool in generate_tools.video_tools(settings):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        # The skills the switches leave on are loaded by the model itself,
        # through a tool, when their description fits the work (the prompt
        # lists them: skills.prompt_section).
        available = skills.enabled(ctx.cwd, opts, skills.system_off(self.db))
        if available and not opts.get("skills_full"):  # an agent that defines skills has them in full (ADR 0116)
            async def load_skill(args: dict, found=available) -> tuple[str, bool]:
                return skills.run_tool(args, found)
            handlers[skills.SKILL_TOOL] = load_skill
            schemas.append(skills.tool_schema(available))
        # Scheduled-task tools belong to conversations only: a person asks in
        # natural language and the model registers the schedule for this
        # session. The session's switch hides the tools; MCP task sessions
        # never see them.
        if session and session["source"] == "chat" and opts.get("schedules", True):
            for tool in schedule_tools(self.db):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        # The assistant's outbound (ADR 0073): only the resident sentinel's
        # conversation gets send_message, and only when the allowlist is
        # non-empty and the integrations are on.
        if (session and (session.get("caller") or "") == ASSISTANT_CALLER
                and self.assistant is not None):
            tool = self.assistant.outbound_tool()
            handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
            schemas.append(tool.schema())
        # Background shell tools (ADR 0026): a conversation follows its own
        # switch, a task (MCP, subtask, panel-created) the task setting — task
        # sessions carry no switches of their own.
        if (opts.get("bash_bg", True) if session and session["source"] == "chat"
                else bool(settings.get("task_bash_background", True))):
            # The run_then tool rides the same gate (ADR 0117): a chat turn has
            # it when its scheduled-task switch is on, a task turn always — the
            # task setting above already gated the whole set.
            run_then = opts.get("schedules", True) if session and session["source"] == "chat" else True
            for tool in bgshell.background_tools(settings, run_then=run_then):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        # The memory tools (ADR 0054): a conversation follows its own memory
        # switch, a task the task setting (turn_options); both on by default.
        # Independent of the modify-and-execute switch.
        if opts.get("memory"):
            for tool in memory.memory_tools(self.memory):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        # The task tools go to top-level conversation turns whose sub-agents
        # switch (`tasks`) is on; an AgentTask never gets them (ADR 0035,
        # ADR 0133: task sub-agents always use the General agent and do not
        # delegate further).
        mode = (ctx.task or {}).get("mode") or ("chat" if session and session["source"] == "chat" else "task")
        top_level_turn = mode in ("chat", "compact")
        # 成员模式（ADR 0124）：不能用子智能体，哪怕会话/agent 配置开了 tasks。
        team_member = is_team_member_session(session) and top_level_turn
        has_task_tools = (opts.get("tasks", False) and (assembled is not None or top_level_turn)
                          and not team_member)
        top_level = bool(self.manager is not None and has_task_tools)
        # A downstream server configured under this service's own name would
        # produce the task tools' names; those stay with the task tools.
        # 成员模式同样屏蔽同名工具，防止经系统 MCP 绕到子智能体。
        reserved = ({model_tool_name(name) for name in INPUT_SCHEMAS}
                    if (top_level or team_member) else set())
        seen_mcp: set[str] = set()
        # Project MCP tools first: a project server of the same name wins over a
        # system one, matching the skill rule. An agent that defines `mcp` keeps
        # only the servers it lists (ADR 0116).
        allowed_servers = (None if assembled is None or "mcp" not in assembled["keys"]
                           else {s["name"] for s in assembled["mcp"] if s["ok"]})
        if opts.get("project_mcp", True) and self.project_mcp is not None:
            for name, schema, conn, original in self.project_mcp.tools_for(ctx.cwd):
                if name in handlers or name in reserved or name in seen_mcp:
                    continue
                # dx ADR 0148: the agent's `mcp` list filters system servers,
                # never the service's own mcp__mrouteagent__* task tools.
                if (allowed_servers is not None and conn.name not in allowed_servers
                        and not name.startswith("mcp__mrouteagent__")):
                    continue
                seen_mcp.add(name)
                handlers[name] = lambda args, c=conn, o=original: self.project_mcp.call(c, o, args)
                schemas.append(schema)
        if opts.get("system_mcp", True) and self.downstream:
            for name, schema, conn, original in self.downstream.tools():
                if name in handlers or name in reserved or name in seen_mcp:
                    continue
                if (allowed_servers is not None and conn.name not in allowed_servers
                        and not name.startswith("mcp__mrouteagent__")):
                    continue
                seen_mcp.add(name)
                handlers[name] = lambda args, c=conn, o=original: self.downstream.call(c, o, args)
                schemas.append(schema)
        # The task tools are this service's own, dispatched in process: the
        # sub-agents switch alone decides them (ADR 0116).
        if has_task_tools:
            for tool in task_tools(self.db, ctx.cwd):
                handlers[tool.name] = lambda args, t=tool: self._run_builtin(t, args, ctx)
                schemas.append(tool.schema())
        if assembled is not None:  # the agent's tools_allow / tools_deny (ADR 0116)
            keys = assembled.get("keys") or {}
            allow = assembled.get("tools_allow") if assembled.get("tools_allow") else (keys.get("tools_allow") or {}).get("value")
            deny = assembled.get("tools_deny") if assembled.get("tools_deny") else (keys.get("tools_deny") or {}).get("value")
            keep = set(agents.filter_tools(list(handlers), allow, deny))
            handlers = {n: h for n, h in handlers.items() if n in keep}
            schemas = [s for s in schemas if s["function"]["name"] in keep]
        return handlers, schemas

    def _snapshot_content(self, session: dict | None, mode: str, tool_names: list[str],
                          refresh: bool = False, fill_mode: bool = True,
                          assembled: dict | None = None, instruction: str = "") -> str:
        """The version text this turn's system prompt is rendered from, the
        session's stored snapshot of the composed prompt (ADR 0110). It is
        recomposed from the configuration of right now — and stored — when
        the session has none (a new session, or one from before the feature),
        when it has not started yet (no stored history: the next turn is its
        first, with no cache to protect, so the composition is never held and
        the preview stays current), when its own switches were saved since
        (its prompt changes anyway), when `refresh` forces it (a compaction:
        the history swap broke the cache anyway), and when the snapshot was
        composed on an earlier day: the date line of a new day breaks the
        provider cache regardless, so the refresh costs nothing and the global
        changes — the prompts, the guidance entries — reach the session there.
        In between the snapshot holds, so no edit ever breaks a warm cache. A
        session of None composes without storing, for the previews and the
        estimates. A selected agent's composed prompt and its full-text skills
        are part of the version (ADR 0116), so switching agents or editing the
        agent file gives a new version instead of holding the old snapshot."""
        if session is None:
            entries = self.memory.guidance_entries() if "memory_search" in tool_names else None
            content = compose_system_prompt(self.db, mode, tool_names, guidance=entries,
                                            fill_mode=fill_mode,
                                            template=assembled["prompt"] if assembled else None)
            return with_agent_skills(content, assembled)
        snap = None if refresh else self.db.get_prompt_snapshot(session["id"])
        if (snap is not None and not snap["stale"] and session_started(session)
                and time.localtime(snap["updated_at"])[:3] == time.localtime()[:3]
                and (snap.get("agent_sig") or "") == agent_signature(assembled)):
            version = self.db.get_system_prompt(snap["prompt_id"])
            # A snapshot stored before the appended-message rule existed is
            # recomposed once, so the task prompt always carries it.
            # 成员模式（ADR 0124）：旧快照存的是 chat 段（没有 `{mode}` 占位符），
            # 重算一次，让成员轮的 `<mode>` 换成团队协作段。
            team_mode = (is_team_member_session(session)
                         and bool(team_member_prompt_section(self.db, session)))
            if version and not (mode == "task" and CALLER_MESSAGE_MARKER not in version["content"]) \
                    and not (team_mode and "{mode}" not in version["content"]):
                return version["content"]
        entries = self.memory.guidance_entries() if "memory_search" in tool_names else None
        task_cwd = session.get("cwd") if session else None
        content = compose_system_prompt(self.db, mode, tool_names, guidance=entries,
                                        fill_mode=fill_mode,
                                        template=assembled["prompt"] if assembled else None,
                                        cwd=task_cwd, instruction=instruction)
        content = with_agent_skills(content, assembled)
        self.db.save_prompt_snapshot(session["id"],
                                     self.db.save_system_prompt(content, prompt_hash(content)),
                                     agent_signature(assembled))
        return content

    def session_system_prompt(self, session: dict | None, mode: str, cwd: str, tool_names: list[str],
                              options: dict, task: dict | None = None, refresh: bool = False,
                              assembled: dict | None = None) -> str:
        """The system prompt of a turn, rendered from the session's stored
        snapshot of the composed prompt (ADR 0110, `_snapshot_content`). The
        session-level variables render per turn, so the date rolls over by
        itself; the instruction files and the skills list are read per turn, as
        they always were. An assistant turn fills the `{mode}` slot from the
        paragraph its trigger picks after the render, keeping the paragraph's
        own template variables literal (ADR 0084)."""
        extra = extra_section(self.db, session, task) if session is not None else ""
        content = self._snapshot_content(session, mode, tool_names, refresh=refresh,
                                         fill_mode=not extra.lstrip().startswith("<mode>"),
                                         assembled=assembled,
                                         instruction=(task or {}).get("instruction") or "")
        prompt = render_system_prompt(content, cwd, tool_names,
                                      session_id=(task or {}).get("session_id") or (session or {}).get("id") or "")
        if extra.lstrip().startswith("<mode>"):
            prompt = prompt.replace("{mode}", extra)
            extra = ""
        return finish_system_prompt(self.db, prompt, cwd, tool_names, options, extra)

    def refresh_session_prompt(self, session: dict, mode: str, tool_names: list[str],
                               assembled: dict | None = None) -> None:
        """Recompose and store the session's prompt snapshot now (ADR 0110):
        manual compaction replaces the whole history, so the prompt cache is
        gone anyway — the newest configuration rides along for free."""
        extra = extra_section(self.db, session)
        self._snapshot_content(session, mode, tool_names, refresh=True,
                               fill_mode=not extra.lstrip().startswith("<mode>"), assembled=assembled)

    def _mark_prompt_stale_if_agent_changed(self, session: dict | None,
                                            assembled: dict | None = None) -> None:
        """After a compaction turn stored its prompt snapshot under this turn's
        agent, look at the agent selected right now: if the conversation has
        since switched (for example back to the General agent), the snapshot
        is stale again for the next turn (ADR 0148 补充一)."""
        if session is None:
            return
        row = self.db.get_session(session["id"])
        if row is None:
            return
        current = row.get("agent") or ""
        used = (assembled or {}).get("name") or ""
        if current != used:
            self.db.mark_prompt_snapshot_stale(session["id"])

    def describe(self, session: dict, mode: str, assembled: dict | None = None) -> dict:
        """What the next turn of this session would be given: the system prompt
        the tool names, the tool definitions as text, and a token estimate of
        prompt plus definitions (ADR 0033). The prompt comes from the session's
        stored snapshot, refreshed by the same rules a turn applies (ADR 0110),
        so this is the prompt the next turn would really send — and a session
        that has not started yet composes from the configuration of right now,
        so entries and settings saved after it was created show up here.
        `assembled` is the selected agent's configuration, already resolved by
        the caller when the info dialog lists the agent (ADR 0116)."""
        from . import remote_agent as _remote
        if _remote.session_remote_agent(self.db, session) is not None:
            # 远程 A2A Agent 会话的上下文在远端，没有本机提示词可合成（spec 0149 §4）。
            return {"system_prompt": "", "tools": [], "tool_definitions": "[]",
                    "preview_tokens": 0, "remote": True}
        settings = load_settings(self.db)
        if assembled is None:
            try:
                assembled = self.agent_config(session, settings)
            except agents.AgentError:
                assembled = None  # the dialog reports the agent's own error beside this
        handlers, schemas = self.toolset(session, settings, ToolContext(cwd=session["cwd"], settings=settings, db=self.db),
                                         assembled)
        prompt = self.session_system_prompt(session, mode, session["cwd"], list(handlers),
                                            turn_options(self.db, session, settings, assembled), assembled=assembled)
        return {"system_prompt": prompt, "tools": list(handlers),
                "tool_definitions": json.dumps(schemas, ensure_ascii=False, indent=2),
                "preview_tokens": llm.estimate_tokens(prompt + json.dumps(schemas, ensure_ascii=False))}

    def preview_task(self) -> dict:
        """What an AgentTask would be given under the settings of right now
        (ADR 0033): the system prompt, the tool definitions as text, and a
        token estimate of the two. Every AgentTask gets the same (ADR 0035);
        only the working directory, which the caller names, is a variable."""
        settings = load_settings(self.db)
        return self._preview({"source": "mcp", "cwd": PREVIEW_CWD, "options": "{}"}, "task", settings,
                             bool(settings.get("task_system_mcp", False)),
                             bool(settings.get("task_system_skills", False)))

    def preview_integration(self, options: str) -> dict:
        """What a turn of an integration session would be given under the
        integration settings of right now (ADR 0058), the same three parts as
        the AgentTask preview: every integration session runs under the same
        settings, so one preview covers them all. `options` are the session
        options those settings make (integrations.session_fields)."""
        settings = load_settings(self.db)
        opts = json.loads(options)
        return self._preview({"source": "chat", "cwd": PREVIEW_CWD, "options": options}, "chat", settings,
                             bool(opts.get("system_mcp")), bool(opts.get("system")))

    def preview_assistant(self, trigger: str) -> dict:
        """What a turn of the assistant session would be given under the
        settings of right now (ADR 0083), the same three parts as the other
        previews. The trigger picks the mode paragraph (ADR 0073): it lives in
        the system prompt, rebuilt every turn, so the preview shows it there —
        the history stores only the trigger content."""
        settings = load_settings(self.db)
        # The resident session's own switches when it exists; before it does,
        # the overrides ensure_session() applies over the panel defaults
        # (assistant.py) — the estimate then matches the session's creation.
        sid = str(self.db.get_setting("assistant_session_id") or "")
        row = self.db.get_session(sid) if sid else None
        options = row["options"] if row and not row["deleted_at"] else json.dumps(
            {"schedules": False, "max_steps": 90, "timeout_s": 0,
             "compaction_threshold": ASSISTANT_COMPACTION_THRESHOLD})
        opts = json.loads(options)
        extra = assistant_prompt_section(self.db, "idle_inspection" if trigger == "heartbeat" else "input_task")
        return self._preview({"source": "chat", "caller": ASSISTANT_CALLER, "cwd": PREVIEW_CWD,
                              "options": options}, "chat", settings,
                             bool(opts.get("system_mcp")), bool(opts.get("system")), extra=extra)

    def _preview(self, session: dict, mode: str, settings: dict, system_mcp_on: bool,
                 system_skills_on: bool, extra: str = "", assembled: dict | None = None) -> dict:
        handlers, schemas = self.toolset(session, settings,
                                         ToolContext(cwd=PREVIEW_CWD, settings=settings, db=self.db),
                                         assembled)
        opts = turn_options(self.db, session, settings, assembled)
        if assembled is not None:
            prompt = self.session_system_prompt(None, mode, PREVIEW_CWD, list(handlers), opts,
                                                assembled=assembled)
        else:
            prompt = system_prompt(self.db, mode, PREVIEW_CWD, list(handlers),
                                   opts, PREVIEW_SESSION, extra=extra,
                                   guidance=self.memory.guidance_entries())
        # The session id is only known when a task is created, too (ADR 0054).
        variables = [PREVIEW_CWD] + ([PREVIEW_SESSION] if PREVIEW_SESSION in prompt else [])
        counted = prompt + json.dumps(schemas, ensure_ascii=False)
        for name in variables:
            counted = counted.replace(name, "")
        # Where the definitions come from, so nobody takes the built-in tools
        # for MCP ones: an AgentTask always has the built-in tools, and the
        # other two groups only when their task setting is on.
        names = list(handlers)
        mcp_tools = [n for n in names if n.startswith("mcp__")]
        groups = {
            "builtin": len(names) - len(mcp_tools) - (skills.SKILL_TOOL in names),
            "system_mcp": len(mcp_tools), "system_mcp_on": system_mcp_on,
            "system_skills": len(skills.enabled(PREVIEW_CWD, opts,
                                                skills.system_off(self.db))),
            "system_skills_on": system_skills_on,
        }
        return {"system_prompt": prompt, "tools": json.dumps(schemas, ensure_ascii=False, indent=2),
                "tool_groups": groups, "variables": variables, "tokens": llm.estimate_tokens(counted)}

    async def run(self, task: dict, emit: Emit, time_limit: float = 0, clock: Any = None,
                  resume: bool = False) -> str:
        """Run one turn and return its answer. `time_limit` (seconds, 0 for
        none) is soft: once it has passed, the step in progress finishes and
        the turn wraps up the way a turn at its step limit does, raising
        OverLimit (ADR 0103). A compaction has no steps and ignores it.
        `resume` continues an AgentTask reopened from a final state: its
        history is already stored and the queued messages are the new input
        (ADR 0126). `clock` is the run-clock time limit shared with the task
        manager, so reading appended messages restarts it."""
        # The turn's clock starts here, the moment the task manager starts it
        # running (`started_at`): connecting its MCP servers and building its
        # prompt count too. It is the run clock - the hours the computer slept
        # do not count, for the time limit or the delivery time (ADR 0103).
        since = runclock.now()
        settings = load_settings(self.db)
        ctx = ToolContext(cwd=task["cwd"], settings=settings, manager=self.manager, task=task, db=self.db)
        session = self.db.get_session(task["session_id"])
        # Turn env vars for shell subprocesses (spec §4.4/§6, ADR 0148): the
        # position comes from _selected_agent (chat/task/integration/assistant),
        # the agent name is the one this turn really resolves to ('' = General),
        # the model is filled in by the loop as it picks/switches models, and
        # only turns without a parent task get MROUTEAGENT_SHARED_DIR.
        meta = {}
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            pass
        if not isinstance(meta, dict):
            meta = {}
        slot, _agent_name = self._selected_agent(session, task)
        ctx.env = {
            "MROUTEAGENT_SESSION_ID": task.get("session_id") or "",
            "MROUTEAGENT_TASK_ID": task.get("id") or "",
            "MROUTEAGENT_AGENT": "",
            "MROUTEAGENT_MODEL": "",
            "MROUTEAGENT_SLOT": slot or "task",
            "MROUTEAGENT_DATA_DIR": str(Path(self.db.path).parent) if self.db.path != ":memory:" else "",
        }
        is_subtask = bool(meta.get("parent_task_id")) or (
            session is not None and (session.get("source") or "") == "subtask")
        if not is_subtask:
            from . import shared as _shared
            ctx.env["MROUTEAGENT_SHARED_DIR"] = str(_shared.ensure_dir(self.db, task["session_id"]))
        # The agent selected for this conversation (ADR 0116): its assembled
        # configuration replaces the session's switches, tools, prompt and
        # limits for this turn. A missing or invalid agent fails the turn — the
        # main agent is never taken as a quiet fallback.
        try:
            assembled = self.agent_config(session, settings, task["cwd"], task)
        except agents.AgentError as e:
            raise TaskFailed(str(e)) from None
        if assembled is not None and assembled.get("name"):
            ctx.env["MROUTEAGENT_AGENT"] = str(assembled["name"])
        # 自定义 A2A 会话的模型每轮开始前按 YAML 的 model 核对一次（spec §3.5）：
        # 没有人能在面板上替它换，pin 失效回退且记说明，auto: random 建会话时
        # 抽一次钉死，YAML 改了或模型被删/停用才重抽。
        if session is not None and is_a2a_chat_session(session) \
                and (task.get("mode") or "task") in ("chat", "compact"):
            session = self._reconcile_a2a_model(session, task, emit)
        remote_meta = _task_meta(task)
        if remote_meta.get("computer_remote") and assembled is not None:
            # Remote warnings (missing skills/MCP on that node) travel back to
            # the controller in the task meta.
            warnings = list(assembled.get("warnings") or [])
            if warnings:
                old = _task_meta(self.db.get_task(task["id"]))
                old["computer_warnings"] = warnings
                self.db.update_task(task["id"], meta=json.dumps(old, ensure_ascii=False))
        if (session and (task.get("mode") or "task") in ("chat", "compact")
                and not remote_meta.get("computer_remote")):
            # The turn records the agent it actually runs under ('' = main).
            self.db.update_task(task["id"], agent=(assembled["name"] if assembled else ""))
        # The turn's images (ADR 0053): whether its image switch is on, and the
        # model in use, which the loop keeps up to date.
        images = attachments.TurnImages(self.store, images_switch(session, settings, assembled), task.get("id"))
        ctx.images = images
        # The project's .mcp.json servers serve conversations only (ADR 0035) —
        # plus, since ADR 0116, a task turn whose agent defines `mcp` with
        # project servers that resolved: only those get connected, so the
        # agent's picks never start a command it did not name.
        if self.project_mcp is not None and session and (
                session["source"] == "chat" or (assembled is not None and assembled["switches"].get("project_mcp"))):
            only = None
            if assembled is not None and "mcp" in assembled["keys"]:
                only = {s["name"] for s in assembled["mcp"] if s["ok"] and s["source"] == "project"} or None
            try:
                if only is None:
                    await self.project_mcp.ensure(task["cwd"])
                else:
                    await self.project_mcp.ensure(task["cwd"], only=only)
            except Exception:
                pass
        handlers, schemas = self.toolset(session, settings, ctx, assembled)

        # A task is one turn of a session: it continues from the session's history
        # and leaves the history behind for the next turn. The system prompt is
        # rendered from the session's stored snapshot, refreshed by the snapshot
        # rules (ADR 0110).
        history = json.loads(session["messages"]) if session else []
        mode = task.get("mode") or "task"
        if mode == "compact":
            return await self._compact_session(task, emit, settings, session, history, schemas, list(handlers),
                                               images, assembled)
        options = turn_options(self.db, session, settings, assembled)
        system = {"role": "system", "content": self.session_system_prompt(
            session, mode, task["cwd"], list(handlers), options, task=task, assembled=assembled)}
        if scratch.WRITING_TOOLS.intersection(handlers):  # the prompt names it, so it must exist (ADR 0045)
            try:
                scratch.ensure(self.db.path)
            except OSError:
                pass  # the model finds out when it writes there, and can say so
        # A message typed by a person may start with /skill-name: that skill's instructions go along with it.
        # 合并轮（ADR 0138）：task.meta.merged_from 存在时按每条排队原文挂载技能，
        # 命中并集去重后汇总一个 <requested_skills> 附在合并块末尾；落库的
        # instruction 与 merged_from[].text 都不写技能全文。
        merged_from: list[dict] = []
        try:
            _meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            _meta = {}
        if isinstance(_meta, dict) and isinstance(_meta.get("merged_from"), list):
            merged_from = [e for e in _meta["merged_from"]
                           if isinstance(e, dict) and isinstance(e.get("text"), str) and e["text"]]
        # 外来 A2A 消息以 `/技能名` 开头不触发 load_skill 点名（spec §3.5）。
        if mode == "chat" and not remote_meta.get("computer_remote") and not is_a2a_chat_session(session):
            if merged_from:
                suffix, named = skills.attach_merged([e["text"] for e in merged_from], task["cwd"],
                                                     session_options(session), skills.system_off(self.db))
                content = task["instruction"] + suffix
            else:
                content, named = skills.attach(task["instruction"], task["cwd"], session_options(session),
                                               skills.system_off(self.db))
        else:
            content, named = task["instruction"], []
        if named:
            emit("skills_attached", {"skills": [{"name": s["name"], "path": s["path"]} for s in named]})
        # agent 团队（ADR 0122）：群上下文由 team_dispatch 在派发前作为带
        # _team_broadcast 标记的历史消息写进成员会话，轮到这里只需照常读 history。
        # 不再逐轮拼临时注入文本，直接打开的成员会话也带着同一份上下文。
        user: dict = {"role": "user", "content": content}
        # The images the message carries go with it as `_images`, expanded per
        # model when the turn is sent; a message with images is answered by
        # vision models only (ADR 0053).
        carried = [i for i in json.loads(task.get("attachments") or "[]") if isinstance(i, str)] if mode == "chat" else []
        if carried:
            user["_images"] = carried
        # Task messages appended by the caller (ADR 0126): at the start a task
        # reads whatever was queued while it waited, after its own instruction
        # (or, when it was reopened, after its stored history).
        appended: list[dict] = []
        if mode == "task":
            for m in self.db.take_queued_messages(task["id"]):
                emit("caller_message", {"message_id": m["id"], "sender": m["sender"],
                                        "content": m["content"]})
                appended.append({"role": "user", "content": CALLER_MESSAGE_MARKER + "\n" + m["content"]})
        if resume:
            # The previous run already stored the original instruction and
            # everything after it in the session history; only a task that
            # ended before storing any history needs the instruction back.
            base = history if history else [{"role": "user", "content": task["instruction"]}]
            messages: list[dict] = [system, *base, *appended]
        else:
            messages = [system, *history, user, *appended]
        tools_tokens = llm.estimate_tokens(json.dumps(schemas, ensure_ascii=False))
        box = [messages]  # the loop replaces the list on compaction; `finally` needs the latest
        over: dict = {}  # set by the loop once the turn is over its limit
        try:
            return await self._loop(task, emit, settings, box, system, schemas, handlers, tools_tokens, session,
                                    images, images.on and bool(carried), time_limit=time_limit, over=over,
                                    since=since, assembled=assembled, clock=clock, resume=resume, ctx=ctx)
        except TaskFailed as e:
            if over.get("reason"):  # the wrap-up call itself failed: still over the limit
                # Text written next to refused tool calls is all the conclusion there is.
                raise OverLimit(over.get("text", ""), f"{over['reason']} The wrap-up call failed: {e}") from None
            raise
        finally:
            self.clear_model_switch(task.get("id"))
            if session:
                self.db.update_session(
                    session["id"], messages=json.dumps(close_open_tool_calls(box[0][1:]), ensure_ascii=False)
                )

    def _reconcile_a2a_model(self, session: dict, task: dict, emit: Emit) -> dict:
        """Align a custom A2A conversation's model with its YAML `model` key
        before a turn (spec §3.5). Published agents only ever come from the
        system directory. `pin` missing/disabled falls back to the chat
        selection with a trace note; `auto: random` is pinned at session
        creation and only redrawn when YAML changed or the model is gone."""
        name = session.get("agent") or ""
        path = agents.find_system(name)
        if not path:
            return session
        try:
            definition = agents.load(path, name)
        except agents.AgentError:
            return session
        model = definition["keys"].get("model")
        stamp = json.dumps(model, ensure_ascii=False, sort_keys=True) if model else ""
        try:
            opts = json.loads(session.get("options") or "{}")
        except (TypeError, ValueError):
            opts = {}
        if not isinstance(opts, dict):
            opts = {}
        changed = opts.get("a2a_model_yaml") != stamp
        if not model:
            desired = {"model_id": None, "auto_order": None}
        elif "pin" in model:
            label = str(model["pin"]).strip()
            row = self.db.one("SELECT m.id, m.enabled, p.enabled AS provider_enabled FROM models m "
                              "JOIN providers p ON p.id = m.provider_id "
                              "WHERE p.name || '/' || m.model = ?", (label,))
            if row is not None and row["enabled"] and row["provider_enabled"]:
                desired = {"model_id": int(row["id"]), "auto_order": None}
            else:
                desired = {"model_id": None, "auto_order": None}
                emit("model_unavailable", {
                    "model": label, "reason": "disabled" if row is not None else "missing",
                    "cooldown_until": 0,
                    "note": f"agent <{name}> 的 model 固定模型 {label} 不可用，本轮按对话设置的模型选择"})
        elif "auto" in model:
            order = str(model["auto"]).strip()
            if order == "random":
                current_id = int(session.get("model_id") or 0)
                current = self.db.get_model(current_id) if current_id > 0 else None
                usable_pinned = bool(current and current.get("enabled") and current.get("provider_enabled"))
                if changed or not usable_pinned:
                    drawn = self.scheduler.draw()
                    if drawn is None:
                        raise TaskFailed("No model is available: none configured, or all are disabled or cooling down.")
                    desired = {"model_id": int(drawn["id"]), "auto_order": None}
                else:
                    desired = {"model_id": current_id, "auto_order": None}
            elif order in self.scheduler.SORT_ORDERS:
                desired = {"model_id": None, "auto_order": order}
            else:
                desired = {"model_id": None, "auto_order": None}
        else:
            desired = {"model_id": None, "auto_order": None}
        updates: dict = {}
        if changed:
            opts["a2a_model_yaml"] = stamp
            updates["options"] = json.dumps(opts, ensure_ascii=False)
        if session.get("model_id") != desired["model_id"] or session.get("auto_order") != desired["auto_order"]:
            updates.update(desired)
        if not updates:
            return session
        self.db.update_session(session["id"], **updates)
        return self.db.get_session(session["id"]) or session

    @staticmethod
    def _session_choice(task: dict, session: dict | None, settings: dict) -> dict:
        """What a chat turn talks with, from the session: either a pinned model
        (no automatic switching; the agent retries it alone) or an order mode
        for the regular automatic selection. `"order"` is None for tasks, which
        follow the task order — unless the panel pinned a model on the task
        session (spec 0118, ADR 0120)."""
        meta = _task_meta(task)
        if meta.get("computer_remote"):
            cm = meta.get("computer_model")
            if isinstance(cm, dict):
                if cm.get("error"):
                    raise TaskFailed(str(cm["error"]))
                if cm.get("pinned_id"):
                    return {"pinned": int(cm["pinned_id"]), "order": None}
                if cm.get("order"):
                    return {"pinned": None, "order": str(cm["order"])}
        if (task.get("mode") or "task") not in ("chat", "compact") or not session:
            # A task turn is automatic like before — unless the panel's
            # new-task dialog pinned a model on its session (spec 0118, ADR 0120).
            if session and session.get("model_id") and int(session["model_id"]) > 0:
                return {"pinned": int(session["model_id"]), "order": None}
            return {"pinned": None, "order": None}
        if session["model_id"] and session["model_id"] > 0:
            return {"pinned": int(session["model_id"]), "order": None}
        # auto_order: NULL follows the system's model_sort_chat setting. "random"
        # is only ever set by the sentinel and integration settings: every turn
        # draws afresh (ADR 0033); a chat's random pins a model instead.
        saved = session["auto_order"]
        order = saved if saved in Scheduler.TASK_ORDERS else str(settings.get("model_sort_chat") or "high")
        return {"pinned": None, "order": order}

    def _pinned_model(self, model_id: int) -> dict | None:
        """The model a session pinned, when it still exists. A model deleted
        after being pinned is not the same choice: None back, the turn says so."""
        return self.db.get_model(model_id) if model_id and model_id > 0 else None

    async def _compact_session(self, task: dict, emit: Emit, settings: dict, session: dict | None,
                               history: list[dict], schemas: list[dict], tool_names: list[str],
                               images: Any = None, assembled: dict | None = None) -> str:
        """Compaction asked for by the user: one turn that makes no step of
        its own and replaces the session's history by a progress summary. The
        task's instruction is what the user added for the summary, if anything.
        The history is written only once the summary exists, so a turn that
        fails or is cancelled leaves it as it was."""
        if not session or not history:
            raise TaskFailed("Nothing to compact: this session has no history yet.")
        team_fb = TeamModelFallback(self, task, session)
        choice = self._session_choice(task, session, settings)
        is_chat = True
        order = choice["order"] or str(settings.get("model_sort_chat") or "high")
        retry = {"used": 0}
        model = None
        pinned_id = choice["pinned"]
        if pinned_id:
            model = self._pinned_model(pinned_id)
            if model is None:
                raise TaskFailed("The model this session pinned no longer exists; pick another in the model picker.")
            if not self.scheduler.usable(model) or self.scheduler.full(model):
                if self.scheduler.full(model):
                    reason, until = "busy", 0
                elif model["cooldown_until"] > time.time():
                    reason, until = "cooldown", model["cooldown_until"]
                else:
                    reason, until = "disabled", 0
                emit("model_unavailable", {"model": model_label(model), "reason": reason, "cooldown_until": until})
                pinned_id = 0
                model = None
            else:
                emit("model_selected", {"model": model_label(model), "tier": model["tier"], "pinned": True})
        if model is None:
            model = self.scheduler.pick(int(session["last_model_id"] or 0), order=order)
        if model is None:
            raise TaskFailed("No model is available: none configured, or all are disabled or cooling down.")
        if not pinned_id:
            emit("model_selected", {"model": model_label(model), "tier": model["tier"]})
        stats = {"models": [model_label(model)], "rounds": 0, "tool_calls": 0,
                 "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "gen_ms": 0,
                 "context_tokens": 0, "context_window": model["context_window"]}
        self._save_stats(task["id"], stats)

        # What the next turn would send: the system prompt, the tool schemas, the history.
        fixed = llm.estimate_tokens(system_prompt(self.db, "chat", task["cwd"], tool_names,
                                                  turn_options(self.db, session, settings, assembled),
                                                  task.get("session_id") or "",
                                                  extra=extra_section(self.db, session),
                                                  guidance=self.memory.guidance_entries())) \
            + llm.estimate_tokens(json.dumps(schemas, ensure_ascii=False))
        before = fixed + llm.estimate_message_tokens(history)
        summary, summarizer = await self._compact(history, model, settings, emit, stats, task["id"], choice["pinned"], retry,
                                                  reason=COMPACTION_REASON_MANUAL, focus=task["instruction"],
                                                  order=order, images=images, team_fb=team_fb)
        if not summary.strip():
            raise TaskFailed("The model returned an empty summary, so the history was left as it was.")
        messages = [{"role": "user", "content": COMPACTION_RESUME.format(summary=summary)},
                    {"role": "assistant", "content": COMPACTION_ACK}]
        after = fixed + llm.estimate_message_tokens(messages)
        if after >= before:
            raise TaskFailed(f"The history is already short ({before} tokens): a summary would not be "
                             "smaller, so it was left as it was.")
        self.db.update_session(session["id"], messages=json.dumps(messages, ensure_ascii=False))
        self.refresh_session_prompt(session, "chat", tool_names, assembled)  # the history swap broke the cache anyway (ADR 0110)
        # The conversation may have switched agent while this turn ran: the
        # snapshot was just stored under this turn's agent, so make it stale
        # again when the selection now differs (ADR 0148 补充一).
        self._mark_prompt_stale_if_agent_changed(session, assembled)
        label = model_label(summarizer)
        if label not in stats["models"]:
            stats["models"].append(label)
        stats.update(rounds=1, context_tokens=after, context_window=summarizer["context_window"])
        self._save_stats(task["id"], stats)
        emit("compaction", {"model": label, "before_tokens": before, "after_tokens": after,
                            "summary": summary, "manual": True})
        return summary

    async def _loop(self, task: dict, emit: Emit, settings: dict, box: list, system: dict,
                    schemas: list[dict], handlers: dict, tools_tokens: int, session: dict | None,
                    images: Any = None, vision: bool = False, time_limit: float = 0,
                    over: dict | None = None, since: float | None = None,
                    assembled: dict | None = None, clock: Any = None, resume: bool = False,
                    ctx: ToolContext | None = None) -> str:
        """`vision`: the message carries images, so every model of this turn
        is a vision model — the first one, failover, a busy model's stand-in,
        the compaction summarizer, retries (ADR 0053).

        `time_limit` is the turn's soft time limit; `over` receives the
        failure reason once the turn is over its steps or its time, so a
        failed wrap-up still ends over the limit (ADR 0103). `clock` is the
        shared run-clock limit state: reading appended caller messages resets
        it, together with the step budget (ADR 0126)."""
        messages: list[dict] = box[0]
        if over is None:
            over = {}
        if images is None:
            images = attachments.TurnImages(self.store, False, task.get("id"))

        def set_env_model(current: dict | None) -> None:
            """Keep MROUTEAGENT_MODEL on the model this step really talks with
            (ADR 0148): selection, manual switch, busy swap, failover, compaction."""
            if ctx is not None:
                ctx.env["MROUTEAGENT_MODEL"] = model_label(current) if current is not None else ""

        # A delivered turn is timed from the moment it started to run (ADR
        # 0052), on the run clock (see `run`). Only a wait for a slot or a busy-model switch voids
        # a delivery now: a same-model retry is part of the wait the person
        # lived through and goes into the average once the turn succeeds. The
        # trace is watched in one place, so every such path is covered here.
        since = runclock.now() if since is None else since
        ran = lambda: runclock.now() - since  # seconds this turn has run
        if clock is None and time_limit and time_limit > 0:
            clock = runclock.LimitClock()
        limit_ran = clock.ran if clock is not None else ran
        clean = [True]
        shown = emit

        def emit(type_: str, data: dict) -> None:
            if voids_delivery(type_, data):
                clean[0] = False
            shown(type_, data)

        # What this turn talks with, from the session (a task draws from the
        # task order unless the panel pinned a model on its session, ADR 0120):
        # either a pinned model — no failover, no
        # compaction-driven model change, the agent retries it alone — or an order mode that steers
        # the regular tier selection. A chat turn also stays on the model the
        # previous turn used, within the tier being drawn from, to keep the
        # prompt cache warm.
        switch_ch = self._model_switch_channel(task["id"])
        wake = switch_ch["event"]
        choice = self._session_choice(task, session, settings)
        requested = self._take_requested_model(task["id"])
        if requested is not None:
            choice = {"pinned": requested["id"], "order": None}
        manual_first = requested is not None
        pinned_id = choice["pinned"]
        chat_session = session if (task.get("mode") or "task") == "chat" else None
        last_id = int(chat_session["last_model_id"] or 0) if chat_session else 0
        is_chat = (task.get("mode") or "task") in ("chat", "compact")
        order = choice["order"] or str(settings.get("model_sort_chat" if is_chat else "model_sort_task")
                                        or ("high" if is_chat else "speed"))

        # Retries spent since the last successful call, for when every model has failed.
        retry = {"used": 0}
        # ADR 0128: one fallback to the team (parent) group's model in this turn.
        team_fb = TeamModelFallback(self, task, session)
        # A reopened task keeps its stats and prefers the last model it used,
        # so the prompt cache stays warm; when that model is unavailable the
        # normal selection takes over (ADR 0126).
        resume_last = ""
        if resume:
            labels = json.loads(task.get("models") or "[]")
            resume_last = labels[-1] if isinstance(labels, list) and labels else ""
        model = None
        if manual_first:
            model = requested
            emit("model_selected", {"model": model_label(model), "tier": model["tier"], "pinned": True,
                                    "manual": True})
        elif pinned_id:
            model = self._pinned_model(pinned_id)
            if model is None:
                if not resume:
                    raise TaskFailed("The model this session pinned no longer exists; pick another in the model picker.")
                pinned_id = 0
            elif vision and not model.get("vision"):
                raise TaskFailed(f"This message carries images, but the pinned model {model_label(model)} does not "
                                 "take images. Pin a model ticked to take images, or send the message without them.")
            elif not self.scheduler.usable(model):
                if model["cooldown_until"] > time.time():
                    reason, until = "cooldown", model["cooldown_until"]
                else:
                    reason, until = "disabled", 0
                emit("model_unavailable", {"model": model_label(model), "reason": reason, "cooldown_until": until})
                pinned_id = 0
                model = None
            else:
                # A full pinned model stays pinned: _take_call_slot either waits
                # in place or falls back to the team model (ADR 0023/0102/0128).
                emit("model_selected", {"model": model_label(model), "tier": model["tier"], "pinned": True})
        if model is None and resume_last:
            candidate = next((m for m in self.db.list_models() if model_label(m) == resume_last), None)
            if candidate and self.scheduler.usable(candidate) and (not vision or candidate.get("vision")):
                model = candidate
                emit("model_selected", {"model": model_label(model), "tier": model["tier"]})
        if model is None:
            model = self.scheduler.pick(last_id, order=order, vision=vision)
            if model is None:
                if vision:
                    raise TaskFailed("This message carries images, but no model that takes images is available: "
                                     "tick \"takes images\" on a model, or enable one.")
                raise TaskFailed("No model is available: none configured, or all are disabled or cooling down.")
            emit("model_selected", {"model": model_label(model), "tier": model["tier"]})
        images.model = model
        set_env_model(model)
        if chat_session and not is_a2a_chat_session(session):
            # the model in use when the person spoke: the global "last used" (ADR 0027)
            self.db.set_setting("last_chat_model_id", model["id"])
        if resume:
            stats = {"models": list(json.loads(task.get("models") or "[]")),
                     "rounds": int(task.get("rounds") or 0), "tool_calls": int(task.get("tool_calls") or 0),
                     "prompt_tokens": int(task.get("prompt_tokens") or 0),
                     "completion_tokens": int(task.get("completion_tokens") or 0),
                     "cached_tokens": int(task.get("cached_tokens") or 0),
                     "gen_ms": float(task.get("gen_ms") or 0),
                     "context_tokens": int(task.get("context_tokens") or 0),
                     "context_window": model["context_window"]}
            if model_label(model) not in stats["models"]:
                stats["models"].append(model_label(model))
        else:
            stats = {"models": [model_label(model)], "rounds": 0, "tool_calls": 0,
                     "prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "gen_ms": 0,
                     "context_tokens": 0, "context_window": model["context_window"]}
        self._save_stats(task["id"], stats)

        # Context accounting: `base_tokens` is what the provider reported for the
        # last call (or an estimate), covering messages[:base_index]; whatever
        # was appended since is estimated.
        base_tokens = llm.estimate_message_tokens(messages, images, images.sees(model)) + tools_tokens
        base_index = len(messages)
        just_compacted = False
        mode = task.get("mode") or "task"
        # The step limit: a conversation may carry its own max_steps in its
        # switches (None = the system default of its mode applies). A selected
        # agent carries its assembled limit instead — the single-turn session
        # limits do not apply to it (ADR 0116).
        session_limit = (int(assembled["max_steps"]) if assembled is not None
                         else session_options(session).get("max_steps") if session else None)
        # A session limit of 0 lifts the cap; otherwise None or 0 falls back to
        # the system default for the mode.
        limit_steps = int(session_limit) if isinstance(session_limit, int) and session_limit > 0 or session_limit == 0 else int(settings["max_steps_chat" if mode == "chat" else "max_steps_task"] or 0)
        steps_mark = stats["rounds"]  # the step budget starts over when messages are read (ADR 0126)
        concluding = False
        wrap_up_asks = 0  # wrap-up calls answered with tool calls only (ADR 0103)
        wrap_up_prompt = ""  # the message that told the model to stop, once over the limit
        wrap_up_text = ""  # text a wrap-up call wrote next to tool calls, kept in case the next one writes none
        timed = bool(time_limit and time_limit > 0)
        # Where this turn escalates or compacts, fixed for the turn (ADR 0059).
        threshold = compaction_threshold(session, mode, settings, assembled)

        def switch(new: dict) -> None:
            nonlocal model
            model = new
            images.model = new
            set_env_model(new)
            if model_label(new) not in stats["models"]:
                stats["models"].append(model_label(new))
                self._save_stats(task["id"], stats)

        def apply_manual_switch(new: dict) -> None:
            """Switch to a model the person picked (ADR 0132): pin it for this
            turn, reset this turn's retry history so the chosen model gets a
            fresh start, and record a manual model_selected event."""
            nonlocal pinned_id
            pinned_id = new["id"]
            retry.clear()
            retry["used"] = 0
            switch(new)
            emit("model_selected", {"model": model_label(new), "tier": new["tier"],
                                    "pinned": True, "manual": True})

        def drain_messages() -> bool:
            """Take every queued caller message at this step boundary: each becomes
            its own user message after the fixed marker, the step and time budgets
            start afresh, and an over-limit wrap-up is cancelled (ADR 0126)."""
            nonlocal steps_mark, concluding, wrap_up_asks, wrap_up_prompt, wrap_up_text
            if mode != "task":
                return False
            rows = self.db.take_queued_messages(task["id"])
            if not rows:
                return False
            for m in rows:
                emit("caller_message", {"message_id": m["id"], "sender": m["sender"],
                                        "content": m["content"]})
                messages.append({"role": "user", "content": CALLER_MESSAGE_MARKER + "\n" + m["content"]})
            steps_mark = stats["rounds"]
            if clock is not None:
                clock.reset()
            if concluding:
                concluding = False
                wrap_up_asks = 0
                wrap_up_prompt = ""
                wrap_up_text = ""
                over.clear()
            return True

        while True:
            requested = self._take_requested_model(task["id"])
            if requested is not None:
                apply_manual_switch(requested)
            drain_messages()  # a step boundary: read messages that arrived meanwhile
            used = base_tokens + llm.estimate_message_tokens(messages[base_index:], images, images.sees(model))
            limit = model["context_window"] * threshold
            if used >= limit and not just_compacted:
                # No escalation: automatic turns compact in place with the
                # current model, the same as pinned turns (ADR 0102).
                try:
                    summary, summarizer = await self._compact(messages, model, settings, emit, stats, task["id"],
                                                              pinned_id, retry, order=order, images=images,
                                                              vision=vision, team_fb=team_fb, wake=wake)
                except _ManualModelSwitch:
                    continue  # the next iteration applies the manually chosen model
                switch(summarizer)
                # The history swap breaks the prompt cache anyway, so the system
                # prompt is refreshed around the newest configuration (ADR 0110).
                system = {"role": "system", "content": self.session_system_prompt(
                    session, mode, task["cwd"], list(handlers), turn_options(self.db, session, settings, assembled),
                    task=task, refresh=True, assembled=assembled)}
                self._mark_prompt_stale_if_agent_changed(session, assembled)
                messages = [system, {"role": "user", "content": COMPACTION_RESUME.format(summary=summary)}]
                if wrap_up_prompt:  # compacted while wrapping up: the summary must not drop the order to stop
                    messages.append({"role": "user", "content": wrap_up_prompt})
                box[0] = messages
                base_tokens = llm.estimate_message_tokens(messages, images, images.sees(model)) + tools_tokens
                base_index = len(messages)
                just_compacted = True
                emit("compaction", {"model": model_label(model), "before_tokens": used,
                                    "after_tokens": base_tokens, "summary": summary})
                continue
            just_compacted = False

            # Over the limit (ADR 0103): after `limit_steps` model calls, or once
            # the time limit has passed (the step in progress has finished by
            # now), one message is appended that tells the model to stop and
            # conclude. Nothing before it changes - system prompt, tools,
            # tool_choice, history - so the provider's prompt cache still holds.
            if not concluding:
                kind = ("steps" if limit_steps and stats["rounds"] - steps_mark >= limit_steps
                        else "time" if timed and limit_ran() >= time_limit else "")
                if kind:
                    concluding = True
                    limit_of = limit_steps if kind == "steps" else time_limit
                    over["reason"] = over_limit_reason(kind, limit_of)
                    over["kind"] = kind
                    if kind == "time":
                        # Timed from the start up to here, like the cut-off it replaces (ADR 0100).
                        self.log_timeout_delivery(task["id"], limit_ran())
                    reason = OVER_LIMIT_REASONS[kind].format(limit=limit_of)
                    wrap_up_prompt = OVER_LIMIT_PROMPT.format(reason=reason)
                    messages.append({"role": "user", "content": wrap_up_prompt})
                    emit("over_limit", {"kind": kind, "limit": limit_of})

            started = time.monotonic()
            # Per-model concurrency: a call never starts on a model at its
            # limit. The task leaves it at once for a model with a free slot —
            # nothing failed, so no cooldown — and waits in place only when no
            # model has a slot left; the task's time limit still applies.
            slot_model = await self._take_call_slot(model, emit, pinned_id, order=order, vision=vision,
                                                    team_fb=team_fb, wake=wake)
            if slot_model is None:
                continue  # a manual switch woke the slot wait; the next iteration applies it
            if slot_model is not model:
                if team_fb.used and pinned_id:
                    retry["pinned_used"] = 0  # the fallback model gets its own pinned retry budget
                switch(slot_model)
                continue  # re-check the context against the new model's window
            if mode == "task" and self.db.count_queued_messages(task["id"]):
                # A message arrived while waiting for a model slot: it is read
                # before this next step's call, and the loop checks again.
                self.scheduler.release(slot_model)
                drain_messages()
                continue
            call_model = model
            switched = False
            try:
                resp, switched = await self._chat_or_switch(
                    wake,
                    call_model, messages, schemas, idle_timeout=float(settings["idle_timeout_s"]),
                    first_token_timeout=float(settings["first_token_timeout_s"]),
                    client=self.http,
                    session_id=task.get("session_id") or task["id"],
                    on_delta=lambda kind, text: emit("delta", {"kind": kind, "text": text}),
                    images=images,
                )
            except llm.LLMError as e:
                self._note_pool_wedge(e)
                emit("delta", {"kind": "reset", "text": ""})  # drop whatever was streamed from the failed call
                retry.setdefault("tried", set()).add(call_model["id"])
                if pinned_id:  # no failover on a pinned model: retry it alone
                    try:
                        model = await self._retry_pinned(call_model, str(e), emit, retry, timeout=e.timeout,
                                                         status=e.status, wake=wake)
                    except _ManualModelSwitch:
                        continue  # release the slot in finally, apply the switch at the top
                    set_env_model(model)
                    if model is None:
                        if self._switch_pending(task["id"]):
                            continue
                        failed = set(retry.get("tried") or ()) | set(retry.get("rotated") or ())
                        nxt = team_fb.take(vision=vision, exclude_ids=failed)
                        if nxt is None:
                            calls = int(self.db.get_setting("pinned_model_retries") or 0) + 1
                            raise TaskFailed(f"The pinned model {model_label(call_model)} failed {calls} times; "
                                             f"this turn stopped.{team_fb.note()} Last error: {e}")
                        retry["pinned_used"] = 0
                        emit("failover", {"from": model_label(call_model), "to": model_label(nxt),
                                          "team_fallback": True, "team": team_fb.group_id})
                        switch(nxt)
                    continue
                needed = math.ceil(used / threshold) if used and threshold > 0 else 0
                try:
                    model = await self._fail_over(model, str(e), emit, retry, order=order, vision=vision,
                                                  timeout=e.timeout, context_needed=needed, status=e.status,
                                                  team_fb=team_fb, wake=wake)
                except _ManualModelSwitch:
                    continue
                switch(model)
                continue
            finally:
                self.scheduler.release(call_model)
            if switched:
                emit("delta", {"kind": "reset", "text": ""})  # a manual switch dropped this call's stream
                continue
            self._call_succeeded(call_model, retry)
            if chat_session and not is_a2a_chat_session(session) \
                    and call_model["id"] != last_id and not team_fb.used:  # what the next turn stays on
                last_id = call_model["id"]
                self.db.update_session(chat_session["id"], last_model_id=last_id)
            # Round-start switches (failover, busy-swap, compaction) are not what
            # was in use when the person spoke; the record from round start stands.
            # (ADR 0027)
            try:
                self.db.log_model_usage(
                    time.time(), task.get("id"),
                    (session or {}).get("id") if session else None,
                    model_label(call_model),
                    int((resp.get("usage") or {}).get("prompt_tokens") or 0),
                    int((resp.get("timing") or {}).get("out_tokens") or 0),
                    gen_ms=float((resp.get("timing") or {}).get("gen_ms") or 0),
                    cached_tokens=cached_tokens(resp.get("usage")),
                    response_id=resp.get("id") or "",
                )
            except Exception:
                pass

            msg = resp["message"]
            usage = resp["usage"] or {}
            if concluding and wrap_up_asks:
                # Asked again and still only calling tools: those calls are dropped.
                msg.pop("tool_calls", None)
            no_conclusion = concluding and not msg.get("tool_calls") and not (msg.get("content") or "").strip()
            if no_conclusion:
                # The history needs some text here; the turn has no conclusion all the same.
                msg["content"] = "(Over the limit. The model did not write a conclusion; see the trace.)"
            messages.append(msg)
            timing = resp["timing"]
            stats["rounds"] += 1
            stats["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            stats["cached_tokens"] += cached_tokens(usage)
            stats["completion_tokens"] += timing["out_tokens"]
            stats["gen_ms"] += timing["gen_ms"]
            calls = msg.get("tool_calls") or []
            if not concluding:  # a wrap-up's tool calls are never run
                stats["tool_calls"] += len(calls)
            self._save_stats(task["id"], stats)
            if usage.get("prompt_tokens"):
                base_tokens = int(usage["prompt_tokens"]) + int(usage.get("completion_tokens") or 0)
            else:
                base_tokens = llm.estimate_message_tokens(messages, images, images.sees(model)) + tools_tokens
            base_index = len(messages)
            # How full the context is after this call, against the window of the model that made it.
            stats["context_tokens"], stats["context_window"] = base_tokens, model["context_window"]
            self._save_stats(task["id"], stats)

            emit("llm_call", {
                "model": model_label(model),
                "effort": effort_label(model),
                "content": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or "",
                "tool_calls": [
                    {"id": c["id"], "name": c["function"]["name"], "arguments": c["function"]["arguments"]}
                    for c in calls
                ],
                "usage": usage,
                "finish_reason": resp["finish_reason"],
                "ttft_ms": timing["ttft_ms"], "gen_ms": timing["gen_ms"], "out_tokens": timing["out_tokens"],
                "tokens_per_s": timing["tokens_per_s"], "speed_estimated": timing["estimated"],
                "context_tokens": base_tokens, "context_window": model["context_window"],
                "duration_ms": int((time.monotonic() - started) * 1000),
            })

            if concluding:
                if calls:
                    # The model still wants tools: none is run. Each call gets an
                    # answer saying so, and the model is asked once more with the
                    # same prefix (ADR 0103).
                    wrap_up_asks += 1
                    wrap_up_text = (msg.get("content") or "").strip() or wrap_up_text
                    over["text"] = wrap_up_text
                    for c in calls:
                        emit("tool_result", {"id": c["id"], "name": c["function"]["name"],
                                             "output": OVER_LIMIT_NOT_RUN, "is_error": True, "duration_ms": 0})
                        messages.append({"role": "tool", "tool_call_id": c["id"], "content": OVER_LIMIT_NOT_RUN})
                    continue
                if drain_messages():
                    continue  # a message arrived during the wrap-up: carry on with it
                if over.get("kind") == "steps" and clean[0]:
                    self._log_delivery(task, session, stats, ran() * 1000)
                if no_conclusion:
                    if wrap_up_text:  # what it wrote alongside the tool calls it was refused
                        raise OverLimit(wrap_up_text, over["reason"])
                    raise OverLimit("", f"{over['reason']} The model did not write a conclusion.")
                raise OverLimit(msg.get("content") or "", over["reason"])

            if not calls:
                if drain_messages():
                    continue  # the model finished, but a new message is waiting
                if clean[0]:
                    self._log_delivery(task, session, stats, ran() * 1000)
                return msg.get("content") or ""

            # What the model saw in this call, so view_image does not send it again (ADR 0053).
            images.visible = ({i for m in messages for i in (m.get("_images") or [])}
                              if images.sees(model) else set())
            set_env_model(model)
            results = await asyncio.gather(*(self._run_call(c, handlers, emit, images) for c in calls))
            for call, (text, image_ids) in zip(calls, results):
                result = {"role": "tool", "tool_call_id": call["id"], "content": text}
                if image_ids:
                    result["_images"] = image_ids  # expanded per model when sent (ADR 0053)
                messages.append(result)

    # -- model changes -------------------------------------------------------
    def log_delivery(self, task: dict, session: dict | None, models: list[str], tool_calls: int, ms: float,
                     *, timeout: bool = False) -> None:
        """One delivered turn goes into the delivery flow with its wall-clock time
        (ADR 0052, 0100). The caller has already left out a turn that waited for
        a slot or switched to a busy model; a same-model retry after a failed
        call is included in the elapsed time. Here go the rest of the rules: a
        turn that switched models along the way - failover, cooldown, a busy
        swap, the compaction summarizer - is left out, its time cannot be
        pinned on one model; so is a direct answer with no tool call, which is
        quick by nature and would crown the model that never works. A turn that
        ran out of time needs no tool call: the wait is what it records, and it
        may have no final answer at all (ADR 0100). A step-limit conclusion
        still delivered; manual compaction is no conversation turn and never
        reaches here. A standalone task names no session (ADR 0050)."""
        if ((task.get("mode") or "task") == "compact" or len(models) != 1 or ms <= 0
                or (not timeout and not tool_calls)):
            return
        try:
            self.db.log_model_delivery(
                time.time(), task["id"], (session or {}).get("id") if session else None,
                models[0], int(tool_calls or 0), ms,
            )
        except Exception:
            pass

    def log_timeout_delivery(self, task_id: str, ran_s: float | None = None) -> None:
        """A turn that ran out of time goes into the delivery flow too, with the
        whole wait from `started_at` up to now and no final answer needed (ADR
        0100). It still needs one model to pin the time on, no switch, and
        nothing that voids a delivery - a wait, a retry, a call that failed for
        another reason. Everything is read from the turn's own record: the task
        row for the models, the stored trace for the rest.

        Called when a turn passes its time limit and starts to wrap up (ADR
        0103), when it is stopped hard after that, and when the last model
        timing out makes it give up. `ran_s` is how long it ran on the run
        clock (runclock); without it, the wall-clock time since it started."""
        task = self.db.get_task(task_id)
        if task is None or (task.get("mode") or "task") == "compact":
            return
        model = exchange_model(task.get("models"))
        begun = float(task.get("started_at") or 0)
        if model is None or begun <= 0 or self.db.turn_voids_timeout_delivery(task_id):
            return
        self.log_delivery(task, self.db.get_session(task["session_id"]), [model],
                          int(task.get("tool_calls") or 0),
                          (ran_s if ran_s is not None else time.time() - begun) * 1000, timeout=True)

    def _log_delivery(self, task: dict, session: dict | None, stats: dict, ms: float) -> None:
        """The turn answered: its time goes into the flow if nothing voided it
        (see `log_delivery` for which turns count)."""
        self.log_delivery(task, session, stats["models"], int(stats["tool_calls"]), ms)

    async def _chat_or_switch(self, wake: asyncio.Event | None, *args: Any, **kwargs: Any) -> tuple[Any, bool]:
        """Call `llm.chat`, racing it against a manual model switch (ADR 0132).
        Returns (response, False), or (None, True) when a switch cancelled the
        call; the caller releases the concurrency slot in its own finally."""
        if wake is None:
            return await llm.chat(*args, **kwargs), False
        call_task = asyncio.create_task(llm.chat(*args, **kwargs))
        wake_task = asyncio.create_task(wake.wait())
        try:
            done, _ = await asyncio.wait({call_task, wake_task}, return_when=asyncio.FIRST_COMPLETED)
            if call_task in done:
                return call_task.result(), False
            call_task.cancel()
            return None, True
        finally:
            for t in (call_task, wake_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(call_task, wake_task, return_exceptions=True)

    async def _sleep_or_switch(self, seconds: float, wake: asyncio.Event | None) -> bool:
        """Wait `seconds`, returning True early when a manual switch arrived (ADR 0132)."""
        if wake is None:
            await asyncio.sleep(seconds)
            return False
        sleep_task = asyncio.create_task(asyncio.sleep(seconds))
        wake_task = asyncio.create_task(wake.wait())
        try:
            done, _ = await asyncio.wait({sleep_task, wake_task}, return_when=asyncio.FIRST_COMPLETED)
            return wake_task in done and sleep_task not in done
        finally:
            for t in (sleep_task, wake_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(sleep_task, wake_task, return_exceptions=True)

    async def _take_call_slot(self, model: dict, emit: Emit, pinned_id: int = 0, order: str | None = None,
                              vision: bool = False, team_fb: TeamModelFallback | None = None,
                              wake: asyncio.Event | None = None) -> dict | None:
        """Reserve a concurrency slot for one model call.

        Returns the model the call should use: the same one, with its slot
        counted; or, when it is at its concurrency limit, another model with a
        free slot (nothing failed, so no cooldown). Only when no model has a
        slot left does it wait for one on the original model and return that.
        A pinned session never switches away here: its model is the only one,
        so a full one is waited for in place — except a team member turn, which
        may fall back once to the team (parent) group's model when it has a
        free slot (ADR 0128). With `wake`, a manual model switch (ADR 0132)
        cancels the wait and returns None.
        """
        if self.scheduler.take(model):
            return model

        async def wait_in_place() -> bool:
            emit("model_wait", {"model": model_label(model), "limit": self.scheduler.limit(model)})
            if wake is None:
                await self.scheduler.wait_slot(model)
                return True
            wait_task = asyncio.create_task(self.scheduler.wait_slot(model))
            wake_task = asyncio.create_task(wake.wait())
            try:
                done, _ = await asyncio.wait({wait_task, wake_task}, return_when=asyncio.FIRST_COMPLETED)
                return wait_task in done  # True: slot taken (or finished); False: manual switch
            finally:
                for t in (wait_task, wake_task):
                    if not t.done():
                        t.cancel()
                await asyncio.gather(wait_task, wake_task, return_exceptions=True)

        if pinned_id:
            nxt = team_fb.take(vision=vision) if team_fb is not None else None
            if nxt is not None:
                emit("model_busy", {"from": model_label(model), "to": model_label(nxt),
                                    "team_fallback": True, "team": team_fb.group_id})
                return nxt
            return model if await wait_in_place() else None
        free = self.scheduler.pick_free(order=order, vision=vision)
        if free is not None and free["id"] != model["id"]:
            emit("model_busy", {"from": model_label(model), "to": model_label(free)})
            return free
        nxt = team_fb.take(vision=vision) if team_fb is not None else None
        if nxt is not None and nxt["id"] != model["id"]:
            emit("model_busy", {"from": model_label(model), "to": model_label(nxt),
                                "team_fallback": True, "team": team_fb.group_id})
            return nxt
        return model if await wait_in_place() else None

    async def _retry_pinned(self, model: dict, error: str, emit: Emit, retry: dict,
                            timeout: bool = False, status: int | None = None,
                            wake: asyncio.Event | None = None) -> dict | None:
        """A pinned model's call failed: retry it alone, as many times as the
        setting says. No failover, and no cooldown while retries remain — the
        choice is the session's. Only when a 4xx/5xx ends the run of retries does
        the model cool down, so a broken configuration is not offered to the
        next turn (ADR 0102 revision, 2026-12-01).
        Returns the model to call again, or None when the retries ran out."""
        limit = int(self.db.get_setting("pinned_model_retries") or 0)
        attempt = retry.get("pinned_used", 0) + 1
        retry["pinned_used"] = attempt
        out_of_retries = attempt > limit
        until = 0
        if out_of_retries and non_retryable(status):
            until = self.scheduler.mark_failed(model["id"], error)
        emit("model_failed", {"model": model_label(model), "error": error, "cooldown_until": until,
                              "timeout": timeout, "status": status or 0})
        if out_of_retries:
            return None
        wait_s = RETRY_DELAY_S * attempt
        emit("retry", {"model": model_label(model), "attempt": attempt, "max": limit,
                       "wait_s": wait_s})
        if await self._sleep_or_switch(wait_s, wake):
            raise _ManualModelSwitch()
        return model

    async def _fail_over(self, model: dict, error: str, emit: Emit,
                         retry: dict | None = None, order: str | None = None, vision: bool = False,
                         timeout: bool = False, context_needed: int = 0,
                         compacting: bool = False, status: int | None = None,
                         team_fb: TeamModelFallback | None = None,
                         wake: asyncio.Event | None = None) -> dict:
        """An automatic call failed. A 4xx/5xx cools the model down at once and
        rotates; any other failure retries the same model after a short wait, as
        many times as `auto_model_retries` says, and the failure after the last
        retry cools it down. Cooling models (and, outside compaction, models too
        small for the current context) are skipped and do not consume the
        rotation budget (ADR 0102). A team member turn with no model left to
        rotate to may fall back once to the team (parent) group's model
        (ADR 0128)."""
        retry = retry if retry is not None else {}
        failures = retry.setdefault("failures", {})
        rotated = retry.setdefault("rotated", set())
        retry.setdefault("tried", set()).add(model["id"])
        retries = int(self.db.get_setting("auto_model_retries") or 1)
        failures_before_cooldown = retries + 1
        n = failures.get(model["id"], 0) + 1
        failures[model["id"]] = n
        fatal = non_retryable(status)
        until = 0
        if fatal or n >= failures_before_cooldown:
            until = self.scheduler.mark_failed(model["id"], error)
        emit("model_failed", {"model": model_label(model), "error": error,
                              "cooldown_until": until, "timeout": timeout, "status": status or 0})
        if not fatal and n < failures_before_cooldown:
            emit("retry", {"model": model_label(model), "attempt": n,
                           "max": retries, "wait_s": RETRY_DELAY_S})
            if await self._sleep_or_switch(RETRY_DELAY_S, wake):
                raise _ManualModelSwitch()
            return model
        limit = max(1, int(self.db.get_setting("auto_failover_models") or 5))
        needed = 0 if compacting else context_needed
        nxt = self.scheduler.pick(order=order, vision=vision, context_needed=needed,
                                  exclude_ids=rotated)
        if nxt is None or 1 + len(rotated) >= limit:
            cand = None
            if team_fb is not None:
                failed = set(rotated) | set(retry.get("tried") or ())
                cand = team_fb.take(vision=vision, exclude_ids=failed, context_needed=needed)
            if cand is not None:
                rotated.add(cand["id"])
                emit("failover", {"from": model_label(model), "to": model_label(cand),
                                  "team_fallback": True, "team": team_fb.group_id})
                return cand
            if wake is not None and wake.is_set():
                raise _ManualModelSwitch()
            note = team_fb.note() if team_fb is not None else ""
            raise TaskFailed(
                f"No further model is available for this turn ({1 + len(rotated)}/{limit} tried).{note} "
                f"Last error from {model_label(model)}: {error}")
        rotated.add(nxt["id"])
        emit("failover", {"from": model_label(model), "to": model_label(nxt)})
        return nxt

    def _call_succeeded(self, model: dict, retry: dict) -> None:
        """A call went through: this model's failure count starts over, and a
        model retried while cooling becomes usable again for every task."""
        retry["used"] = 0
        retry.pop("pinned_used", None)
        retry.setdefault("failures", {})[model["id"]] = 0
        if model["cooldown_until"] > time.time():
            self.scheduler.clear_cooldown(model["id"])

    async def _compact(self, messages: list[dict], model: dict, settings: dict, emit: Emit,
                       stats: dict, task_id: str, pinned_id: int = 0,
                       retry: dict | None = None, reason: str = COMPACTION_REASON_FULL,
                       focus: str = "", order: str | None = None, images: Any = None,
                       vision: bool = False, team_fb: TeamModelFallback | None = None,
                       wake: asyncio.Event | None = None) -> tuple[str, dict]:
        """Have a model write the progress summary. Returns (summary, model that wrote it).
        `focus` is what the user asked the summary to pay attention to, for a manual compaction.
        `team_fb` is the turn's one team-model fallback (ADR 0128), shared with the
        main loop; compaction ignores the context-size filter while compacting."""
        max_tokens = int(settings["summary_max_tokens"])
        prompt = COMPACTION_PROMPT.format(max_tokens=max_tokens, reason=reason)
        if focus.strip():
            prompt += COMPACTION_FOCUS.format(focus=focus.strip())
        while True:
            budget = int(model["context_window"] * 0.9) - max_tokens - llm.estimate_tokens(prompt) - 200
            transcript = ""
            for cap in (None, 8000, 2000, 500, 120):
                transcript = render_transcript(messages, cap)
                if llm.estimate_tokens(transcript) <= budget:
                    break
            else:
                keep = max(2000, budget * 2)  # last resort: keep the head and the tail
                transcript = transcript[: keep // 2] + "\n[... omitted ...]\n" + transcript[-keep // 2:]
            request = [
                {"role": "system", "content": "You write progress summaries of agent work logs."},
                {"role": "user", "content": f"<work_log>\n{transcript}\n</work_log>\n\n{prompt}"},
            ]
            # Same concurrency rule as the main loop: switch away from a full
            # model, wait only when nothing has a slot left.
            slot_model = await self._take_call_slot(model, emit, pinned_id, order=order, vision=vision,
                                                    team_fb=team_fb, wake=wake)
            if slot_model is None:
                raise _ManualModelSwitch()
            if slot_model is not model:
                if team_fb is not None and team_fb.used and pinned_id and retry is not None:
                    retry["pinned_used"] = 0  # the fallback model gets its own pinned retry budget
                model = slot_model
                continue
            call_model = model
            try:
                resp, switched = await self._chat_or_switch(
                    wake,
                    call_model, request, None, idle_timeout=float(settings["idle_timeout_s"]),
                    first_token_timeout=float(settings["first_token_timeout_s"]),
                    max_tokens=max_tokens, client=self.http,
                    session_id=(self.db.get_task(task_id) or {}).get("session_id") or task_id)
                if switched:
                    raise _ManualModelSwitch()
            except llm.LLMError as e:
                self._note_pool_wedge(e)
                if retry is not None:
                    retry.setdefault("tried", set()).add(call_model["id"])
                if pinned_id:  # a pinned model is retried alone, like the main loop
                    try:
                        nxt = await self._retry_pinned(call_model, str(e), emit, retry or {}, timeout=e.timeout,
                                                       status=e.status, wake=wake)
                    except _ManualModelSwitch:
                        raise
                    if nxt is None:
                        if wake is not None and wake.is_set():
                            raise _ManualModelSwitch()
                        failed = (set((retry or {}).get("tried") or ())
                                  | set((retry or {}).get("rotated") or ()))
                        cand = (team_fb.take(vision=vision, exclude_ids=failed)
                                if team_fb is not None else None)
                        if cand is not None:
                            if retry is not None:
                                retry["pinned_used"] = 0
                            emit("failover", {"from": model_label(call_model), "to": model_label(cand),
                                              "team_fallback": True, "team": team_fb.group_id})
                            model = cand
                            continue
                        calls = int(self.db.get_setting("pinned_model_retries") or 0) + 1
                        note = team_fb.note() if team_fb is not None else ""
                        raise TaskFailed(f"The pinned model {model_label(call_model)} failed {calls} times; "
                                         f"the summary was not written.{note} Last error: {e}")
                    continue
                # Compaction's rotation skips cooling models but not models that
                # look too small for the current context: shrinking it is the
                # whole point of this step (ADR 0102).
                model = await self._fail_over(model, str(e), emit, retry, order=order, vision=vision,
                                              timeout=e.timeout, compacting=True, status=e.status,
                                              team_fb=team_fb, wake=wake)
                continue
            finally:
                self.scheduler.release(call_model)
            if retry is not None:
                self._call_succeeded(call_model, retry)
            try:
                self.db.log_model_usage(
                    time.time(), task_id, None, model_label(call_model),
                    int((resp.get("usage") or {}).get("prompt_tokens") or 0),
                    int((resp.get("timing") or {}).get("out_tokens") or 0),
                    gen_ms=float((resp.get("timing") or {}).get("gen_ms") or 0),
                    cached_tokens=cached_tokens(resp.get("usage")),
                    response_id=resp.get("id") or "",
                )
            except Exception:
                pass
            usage = resp["usage"] or {}
            stats["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            stats["cached_tokens"] += cached_tokens(usage)
            stats["completion_tokens"] += resp["timing"]["out_tokens"]
            stats["gen_ms"] += resp["timing"]["gen_ms"]
            self._save_stats(task_id, stats)
            summary = resp["message"].get("content") or ""
            over = llm.estimate_tokens(summary) / max_tokens
            if over > 1:
                summary = summary[: int(len(summary) / over)]
            return summary, model

    async def one_shot(self, task: dict, emit: Emit, prompt: str, *, start_label: str = "",
                       max_switches: int = 2, deadline_s: float,
                       max_tokens: int = 2000,
                       system: str = "You write reports about ended AgentTasks.") -> str:
        """Generate a conclusion (or a team summary, 票 09) with one tool-free model call.

        The starting model and the failover path are the ones the ended
        AgentTask used; unlike a turn, the call writes no session history and
        does not overwrite the task's model/step statistics (ADR 0101).
        `system` only changes the one line of framing: the default keeps the
        conclusion behavior exactly as it was.
        """
        settings = load_settings(self.db)
        order = str(settings.get("model_sort_task") or "speed")
        by_label = {model_label(m): m for m in self.db.list_models()}
        model = by_label.get(start_label) if start_label else None
        if model is not None and not self.scheduler.usable(model):
            model = None
        if model is None:
            model = self.scheduler.pick(order=order)
            if model is None:
                raise TaskFailed("No model is available to generate the conclusion.")
        retry = {"used": 0}
        switches = 0
        first = min(float(settings["first_token_timeout_s"] or 60), 15.0)
        idle = min(float(settings["idle_timeout_s"] or 20), 10.0)

        async def call() -> str:
            nonlocal model, switches
            while True:
                slot_model = await self._take_call_slot(model, emit, 0, order=order)
                if slot_model is not model:
                    model = slot_model
                    continue
                call_model = model
                try:
                    resp = await llm.chat(
                        call_model,
                        [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
                        None, idle_timeout=idle, first_token_timeout=first,
                        max_tokens=max_tokens, client=self.http,
                        session_id=task.get("session_id")
                        or (self.db.get_task(task["id"]) or {}).get("session_id") or task["id"])
                except llm.LLMError as e:
                    self._note_pool_wedge(e)
                    if switches >= max_switches:
                        raise TaskFailed(f"Summary failed after {switches} switches: {e}") from None
                    switches += 1
                    model = await self._fail_over(call_model, str(e), emit, retry, order=order, timeout=e.timeout,
                                                  status=e.status)
                    continue
                finally:
                    self.scheduler.release(call_model)
                if retry is not None:
                    self._call_succeeded(call_model, retry)
                try:
                    self.db.log_model_usage(
                        time.time(), task["id"], None, model_label(call_model),
                        int((resp.get("usage") or {}).get("prompt_tokens") or 0),
                        int((resp.get("timing") or {}).get("out_tokens") or 0),
                        gen_ms=float((resp.get("timing") or {}).get("gen_ms") or 0),
                        cached_tokens=cached_tokens(resp.get("usage")), response_id=resp.get("id") or "")
                except Exception:
                    pass
                return (resp["message"].get("content") or "").strip()

        return await asyncio.wait_for(call(), deadline_s)

    # -- tools ---------------------------------------------------------------
    @staticmethod
    async def _run_builtin(tool, args: dict, ctx: ToolContext) -> tuple:
        try:
            out = await tool.handler(args, ctx)
            if isinstance(out, ToolResult):  # a tool that hands back images (ADR 0053)
                return out.text, False, list(out.images)
            return out, False
        except ToolError as e:
            return str(e), True
        except KeyError as e:
            return f"Missing required parameter: {e.args[0]}", True

    async def _run_call(self, call: dict, handlers: dict, emit: Emit, images: Any = None) -> tuple[str, list[str]]:
        """Run one tool call. Returns its text and the ids of the images it
        came with (ADR 0053): ids a built-in tool hands back, or the images an
        MCP tool returned, kept by the turn's image switch."""
        name = call["function"]["name"]
        started = time.monotonic()
        is_error = True
        image_ids: list[str] = []
        try:
            raw = call["function"]["arguments"]
            try:
                args = json.loads(raw) if raw.strip() else {}
            except ValueError as e:
                text = (f"Invalid JSON in tool arguments: {e}. The call was not run; "
                        f"call the tool again with the arguments as one valid JSON object.")
            else:
                if not isinstance(args, dict):
                    text = "Tool arguments must be a JSON object."
                elif name not in handlers:
                    text = f"Unknown tool: {name}. Available tools: {', '.join(handlers)}"
                else:
                    out = await handlers[name](args)
                    text, is_error = out[0], out[1]
                    returned = out[2] if len(out) > 2 else []
                    if returned and isinstance(returned[0], tuple):  # raw images from an MCP tool
                        if images is None:
                            images = attachments.TurnImages(self.store, False)
                        image_ids, note = images.take_tool_images(returned)
                        if note:
                            text = f"{text}\n{note}" if text else note
                    else:
                        image_ids = [i for i in returned if isinstance(i, str)]
        except asyncio.CancelledError:
            raise
        except Exception as e:  # a bug in a tool must not kill the task
            text = f"Tool crashed: {type(e).__name__}: {e}"
        shown = []
        for image_id in image_ids:
            info = images.info(image_id) if images is not None else None
            shown.append({"id": image_id, "width": info["width"] if info else 0,
                          "height": info["height"] if info else 0})
        emit("tool_result", {
            "id": call["id"], "name": name, "output": text, "is_error": is_error,
            "duration_ms": int((time.monotonic() - started) * 1000),
            **({"images": shown} if shown else {}),
        })
        return text, image_ids

    def _save_stats(self, task_id: str, stats: dict) -> None:
        self.db.update_task(
            task_id, models=json.dumps(stats["models"], ensure_ascii=False), rounds=stats["rounds"],
            tool_calls=stats["tool_calls"], prompt_tokens=stats["prompt_tokens"],
            completion_tokens=stats["completion_tokens"], cached_tokens=stats["cached_tokens"],
            gen_ms=stats["gen_ms"], context_tokens=stats["context_tokens"], context_window=stats["context_window"],
        )
