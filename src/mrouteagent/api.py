"""HTTP API behind the panel."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import os
import platform
import re
import time
from typing import Any, Iterable
from pathlib import Path
from urllib.parse import quote, urlparse, urlsplit, urlunsplit

import httpx
import yaml
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

from . import SERVER_NAME, __version__, a2a, access, agents, asr, attachments, assistant, changes, computers, computer_transport, files, generation, integrations, llm, ocr, remote_agent, shared, skills
from . import modelimport
from . import project_mcp
from . import schedules as sched
from . import activity
from . import prices
from . import terminal
from .assistant import ASSISTANT_CALLER
from .db import FINAL_STATUSES, LastAdminError
from .tools import bgshell
from .agent import compaction_threshold, model_label, session_mode, session_options, system_instructions_file, turn_options
from .auth import WRITE_METHODS, extract_token
from .defaults import (ARCHIVE_RETENTION_MAX, ARCHIVE_RETENTION_MIN, RETENTION_MAX, RETENTION_MIN,
                       COMPACTION_THRESHOLD_MAX,
                       COMPACTION_THRESHOLD_MIN, DEFAULT_MODE_PROMPTS, DEFAULT_SETTINGS,
                       DEFAULT_SYSTEM_PROMPT, DEFAULT_TOOL_DESCRIPTIONS)
from .downstream import parse_mcp_servers
from .memory import GUIDANCE_MAX_CHARS, GUIDANCE_MAX_ENTRIES, MemoryInputError
from .tasktools import DESCRIPTIONS_KEY, INPUT_SCHEMAS, model_tool_name, tool_descriptions
from .scheduler import Scheduler
from .tasks import (TEAM_SOURCE, TEAM_TITLE, MAIN_AGENT_NAME, parse_mentions, team_member_names,
                    team_dispatch, team_timeline_listener, team_turn_meta,
                    TurnNotInterruptible, prerequisite_results)
from .tools.shell import local_cwd
from .tools import builtin_tools

# A masked secret is shown with this in place of the hidden part; a value that
# holds it comes back from the panel as "unchanged". OLD_MASK is the marker of
# earlier versions, still recognised from a page loaded before an upgrade.
MASK = "•"
OLD_MASK = "…"
SECRET_SETTINGS = ("tavily_api_key", "firecrawl_api_key")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
def normalize_origin(value: str) -> str:
    """A browser origin in canonical `scheme://host[:port]` form, or "" when
    the value is not one (e.g. `null` or a URL with a path)."""
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except ValueError:
        return ""
    if (parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username
            or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        return ""
    netloc = parsed.netloc.lower()
    if port == (443 if parsed.scheme == "https" else 80):  # browsers omit default ports
        name = (parsed.hostname or "").lower()
        netloc = f"[{name}]" if ":" in name else name
    return f"{parsed.scheme}://{netloc}"


def parse_allowed_origins(value: str | None) -> tuple[str, ...]:
    """Exact browser origins trusted through a named reverse proxy, from
    `MROUTEAGENT_ALLOWED_ORIGINS` (comma/semicolon separated). Empty by default:
    trusting a name is an explicit act, not something a caller can arrange by
    pointing its own DNS at this service (ADR 0044)."""
    items = (value or "").replace(";", ",").split(",")
    return tuple(sorted({o for o in (normalize_origin(i) for i in items) if o}))


def allowed_origin(origin: str, host: str, extra: Iterable[str] = ()) -> bool:
    """Whether a browser page from `origin` may use the API.

    A page on this machine always may, as does an origin explicitly trusted by
    the operator. Beyond that only the panel itself: a page whose origin is the
    very address the request went to (`host`, the Host header), and only when
    that address is a literal IP. Any web page can point a DNS name of its own
    at this service and then look same-origin; it cannot do that with an IP
    (ADR 0044)."""
    key = normalize_origin(origin)
    if not key:
        return False
    if key in extra:
        return True
    parsed = urlparse(origin)
    name = parsed.hostname or ""
    if name in LOCAL_HOSTS:
        return True
    if not parsed.netloc or parsed.netloc.lower() != (host or "").lower():
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def mask(secret: str) -> str:
    """A secret at about its real length: the first few and last 4 characters
    with a bullet for each hidden one (24 at most), so a saved key looks like a
    key. Shorter than 16 characters, none of it is shown."""
    if not secret:
        return ""
    n = len(secret)
    if n < 16:
        return MASK * max(n, 8)
    head = min(8, n // 4)
    return secret[:head] + MASK * min(n - head - 4, 24) + secret[-4:]


def keep_or_replace(new: str | None, old: str) -> str:
    """A masked or missing secret from the panel means 'unchanged'."""
    if new is None or MASK in new or OLD_MASK in new:
        return old
    return new.strip()


GEN_KINDS = ("image", "video")
GEN_PROTOCOLS = ("openai", "comfyui", "comfy_router")
GEN_PROBE_TIMEOUT_S = 8.0  # 连通性探测固定 8 秒，与生成请求自己的超时分开


class GenerationServiceIn(BaseModel):
    """一张生成服务卡片（ADR 0091）。字段留空表示沿用已保存的值；
    `api_key` 为空串或打码串永远表示「不改」，所以 GET 不返回原文。"""
    protocol: str | None = None
    base_url: str | None = None
    api_key: str = ""
    timeout_s: Any = None
    model: str | None = None
    size: str | None = None
    batch_size: Any = None
    workflow_template: str | None = None
    body_template: str | None = None


class ProviderIn(BaseModel):
    name: str
    base_url: str
    api_key: str | None = None
    api_key_env: str = ""
    api_protocol: str = "chat_completions"  # chat_completions | responses | anthropic (ADR 0115)
    enabled: bool = True


class ModelIn(BaseModel):
    provider_id: int
    model: str
    label: str = ""
    tier: int = 1
    context_window: int
    max_output_tokens: int | None = None
    concurrency: int = 0  # calls in flight at once; 0 means no limit
    effort_param: str = ""  # thinking-strength request field; empty means not sent
    effort_value: str = ""
    vision: bool = False  # takes images, ticked by hand (ADR 0053)
    enabled: bool = True
    # yuan per million tokens for the estimated bill (ADR 0105); input and
    # output both empty: not billed; cache empty: cached input at the input price
    price_input: float | None = None
    price_output: float | None = None
    price_cache: float | None = None


# The thinking-strength fields the panel may pick and the levels each accepts.
# Values are strings here; effort_body() types them on the way out.
EFFORT_PARAMS = {
    "reasoning_effort": ("minimal", "low", "medium", "high"),  # OpenAI style
    "reasoning": ("low", "medium", "high"),
    "enable_thinking": ("true", "false"),
    "reasoning_budget": ("0", "1024", "8192", "16384", "32768"),
}


class ModelImportIn(BaseModel):
    """模型导入请求：从之前的一次扫描里导入一个 agent 勾选的模型（ADR 0072）。"""
    scan_id: str  # POST /import/models/scan 返回的扫描 id
    agent: str  # 扫描结果里 agent 的 key，"<id>@<主目录>"
    picks: list[str]  # 要导入的模型条目，扫描结果里的 pick
    include_failed: bool = False  # 是否也导入探测失败的模型


# 扫描结果可用于导入的时长（秒）：够人勾选，又不至于让写入的内容和看到的对不上（ADR 0072）。
IMPORT_SCAN_TTL_S = 600


# How long the stats page's refresh waits for Magpie's log before going on (ADR 0105).
PROVIDER_COSTS_WAIT_S = 10.0


class SettingsIn(BaseModel):
    model_config = {"extra": "allow"}  # 退役的旧键被显式 400 拒绝，而不是静默忽略
    mcp_enabled: bool | None = None
    currency: str | None = None  # "CNY" or "USD" (ADR 0105)
    max_concurrency: int | None = None
    task_timeout_s: float | None = None
    chat_timeout_s: float | None = None
    idle_timeout_s: float | None = None
    command_timeout_s: float | None = None
    command_timeout_max_s: float | None = None
    first_token_timeout_s: float | None = None
    max_steps_task: int | None = None
    max_steps_chat: int | None = None
    default_session_project_instructions: bool | None = None  # the project-instructions default of a new chat session (ADR 0030)
    default_session_system_instructions: bool | None = None  # the same, for the system's own AGENTS.md (ADR 0030)
    model_sort_chat: str | None = None  # auto selection order for chat turns: low | high | usage | delivery | speed
    model_sort_task: str | None = None  # the same, for MCP tasks; also "random" (ADR 0033)
    # the model choice a new chat dialog opens with: "last" (ADR 0027), "random" (ADR 0033) or an auto order
    default_chat_choice: str | None = None
    default_session_mcp: bool | None = None  # the project-MCP default of a new chat session
    default_session_system_mcp: bool | None = None  # the system-MCP default; unset follows the one above
    default_session_skills: bool | None = None
    default_session_system: bool | None = None
    default_session_schedules: bool | None = None
    default_session_tasks: bool | None = None  # the task-tools default of a new chat session
    default_session_bash_bg: bool | None = None  # the background-shell switch a new chat session starts with
    default_session_modify_exec: bool | None = None  # the common modify-and-execute switch a new chat session starts with
    task_bash_background: bool | None = None  # whether a task's model gets the background shell tools (ADR 0026)
    task_modify_exec: bool | None = None  # whether a task's model gets the common modify-and-execute tools (write, edit, bash, powershell, execute_sql)
    task_system_mcp: bool | None = None  # whether a task's model gets the system MCP servers' tools (ADR 0035)
    task_system_skills: bool | None = None  # the same, for the system skills
    task_system_instructions: bool | None = None  # the same, for the system's own AGENTS.md
    default_session_vision: bool | None = None  # the image switch a new chat session starts with (ADR 0053)
    default_session_image_gen: bool | None = None  # image-generation switch for new chat sessions (ADR 0091)
    default_session_video_gen: bool | None = None  # video-generation switch for new chat sessions (ADR 0091)
    task_vision: bool | None = None  # whether an AgentTask keeps tool images and gets view_image (ADR 0053)
    task_generate_image: bool | None = None  # whether AgentTasks get image-generation tools (ADR 0091)
    task_generate_video: bool | None = None  # whether AgentTasks get video-generation tools (ADR 0091)
    default_session_memory: bool | None = None  # the memory switch a new chat session starts with (ADR 0054)
    task_memory: bool | None = None  # whether an AgentTask gets the memory tools (ADR 0054)
    cooldown_s: float | None = None
    pinned_model_retries: int | None = None  # extra calls on a pinned model after a failed call
    auto_model_retries: int | None = None  # extra same-model calls before an automatic model cools down
    auto_failover_models: int | None = None  # max distinct models tried in one automatic turn
    # The chat default of the compaction threshold, a fraction of the context window (ADR 0059).
    compaction_threshold_chat: float | None = None
    # 群聊摘要阈值（票 09）：未摘要活跃时间线的字符数，正整数。
    team_summary_threshold_chars: int | None = None
    retention_days: float | None = None
    # How long a hard-deleted session's archive is kept (ADR 0067).
    archive_retention_days: float | None = None
    probe_programs: str | None = None
    tavily_api_key: str | None = None
    firecrawl_api_key: str | None = None
    system_prompt: str | None = None
    mode_prompts: dict[str, str] | None = None
    tool_descriptions: dict[str, str] | None = None
    # The integration settings (ADR 0057, 0058): the switch, and what every
    # integration session runs under; the working root is fixed.
    public_url: str | None = None
    a2a_main: bool | None = None
    shared_upload_max_mb: int | None = None
    integration_model_id: int | None = None  # 0 = automatic
    integration_model_sort: str | None = None
    integration_max_steps: int | None = None  # 0 = no cap
    integration_timeout_s: int | None = None  # 0 = no limit
    integration_compaction_threshold: float | None = None  # a fraction of the context window (ADR 0059)
    integration_switches: dict[str, bool] | None = None
    integration_agent: str | None = None  # '' = main agent; otherwise resolved in <data>/integrations


class AgentWriteIn(BaseModel):
    """A system agent definition from the settings page: raw YAML, with the
    name in the path (ADR 0116 §8)."""
    yaml: str
    name: str | None = None  # only used when creating a new system agent


class AgentImportIn(BaseModel):
    """Import an agent from a file on the service machine. Uploads use the
    same handler with a multipart ``file`` field instead."""
    path: str
    name: str | None = None


class RemoteAgentCreateIn(BaseModel):
    name: str = ""
    display_name: str | None = None
    icon: str | None = None
    description: str | None = None
    url: str = ""
    protocol: str = ""
    token: str | None = None


class RemoteAgentUpdateIn(BaseModel):
    name: str | None = None
    display_name: str | None = None
    icon: str | None = None
    description: str | None = None
    url: str | None = None
    protocol: str | None = None
    token: str | None = None


class RemoteProbeIn(BaseModel):
    url: str = ""
    protocol: str = ""
    token: str | None = None


class AgentRenderIn(BaseModel):
    """The settings form's rows, sent back as YAML (票 04): a row is only
    written when its 定义 box is ticked; lists keep empty definitions."""
    rows: list[dict]

    def rows_to_yaml(self) -> dict:
        out = {}
        for row in self.rows:
            if not row.get("defined"):
                continue
            key, value = str(row.get("key") or ""), row.get("value")
            if key not in agents.ALL_KEYS:
                continue
            if isinstance(value, list):
                out[key] = [str(v).strip() for v in value if str(v or "").strip()]
            elif value in ("", None):
                continue
            elif key in ("compaction_threshold", "max_steps", "timeout_s"):
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"{key} 必须是数字")
                out[key] = number if key == "compaction_threshold" else int(number)
            elif key in agents.BOOL_KEYS:
                out[key] = bool(value)
            elif key == "model" and isinstance(value, dict):
                out[key] = value
            else:
                out[key] = str(value)
        return out


class DownstreamImport(BaseModel):
    json_text: str


class DownstreamIn(BaseModel):
    """One system MCP server as the edit dialog sends it: its name and its
    config object (the value under its name in an mcpServers JSON)."""
    name: str
    config: dict


class SessionUpdateIn(BaseModel):
    title: str | None = None
    # The session's model choice, two exclusive shapes: a positive `model_id`
    # pins the session to that model (no automatic switching), `auto_order` —
    # one of the scheduler's sort orders, or "auto" meaning the system setting
    # `model_sort_chat` — selects automatically. Setting one clears the other;
    # the legacy 0/-1 sentinels are gone: 0 and negatives are rejected.
    model_id: int | None = None
    auto_order: str | None = None
    # Draw one model at random, now, and pin the session to it (ADR 0033): a
    # one-shot action, not a stored state. Exclusive with the two above.
    random_model: bool | None = None
    project_mcp: bool | None = None  # whether this session's turns get the repository's .mcp.json tools
    system_mcp: bool | None = None  # whether they get the panel's servers and the task tools
    mcp: bool | None = None  # legacy single switch: maps to system_mcp
    skills: bool | None = None  # whether they get the skills of the working directory at all
    system: bool | None = None  # whether they also get the system's skills
    skills_off: list[str] | None = None  # names of the skills switched off one by one
    schedules: bool | None = None  # whether this session's model gets the schedule_* tools
    tasks: bool | None = None  # whether its top-level turns get this service's four task tools
    bash_bg: bool | None = None  # whether it gets the background shell tools (ADR 0026)
    modify_exec: bool | None = None  # whether it gets the common modify-and-execute tools (write, edit, bash, powershell, execute_sql)
    vision: bool | None = None  # the image switch: images can be sent, tool images are kept, view_image (ADR 0053)
    image_gen: bool | None = None  # the image-generation switch (ADR 0091)
    video_gen: bool | None = None  # the video-generation switch (ADR 0091)
    memory: bool | None = None  # the memory switch: memory tools plus their prompt section (ADR 0054)
    max_steps: int | None = None  # the tool-call (step) limit per turn; omitted keeps the current one, null follows the system default, 0 = no limit
    # The time limit per turn in seconds, the same way: omitted keeps it, null follows
    # the chat setting chat_timeout_s, 0 = no limit. The new-chat dialog sets it at
    # creation and the conversation settings dialog can change it later (ADR 0047).
    timeout_s: float | None = None
    # The compaction threshold, a fraction of the context window in [0.2, 0.95],
    # the same way: omitted keeps it, null follows the chat setting
    # compaction_threshold_chat (ADR 0059).
    compaction_threshold: float | None = None
    # The agent this conversation runs under from the next turn on (spec 0116):
    # a name (project agent first, then a system one); '' or null is the main
    # agent. Selecting one also sets the session's model from the agent's
    # `model` key and rejects any session switch or single-turn limit.
    agent: str | None = None
    marker: str | None = None  # an emoji shown in front of the turn count in the list; '' clears it
    # The mark status (ADR 0056): in_progress, follow_up, done, cancelled, or '' to clear the status shown
    # until the next turn moves (stored as "cleared"). Not part of a new session.
    flag: str | None = None


class SessionIn(SessionUpdateIn):
    """A new conversation: the working directory it lives in plus, as the panel's
    new-session dialog sends them, the settings it starts with. Every settings
    field means what it means on `PUT /sessions/{id}`, and a field left out keeps
    the value the service would have chosen on its own."""
    cwd: str
    # "last" pins the session to the last-used model (ADR 0027), a snapshot of
    # settings.last_chat_model_id taken when the conversation is created.
    last_model: bool | None = None
    # agent 团队（ADR 0121）：真即建群而不是普通对话；agent 字段被忽略。
    team: bool | None = None


# 改动抽屉的请求体（spec 0113）：路径必须给；逐条撤回带记录序号；应用带全文；收起带动作汇总。
class ChangesPathIn(BaseModel):
    path: str

class ChangesRevertIn(BaseModel):
    path: str
    index: int

class ChangesHunkIn(BaseModel):
    path: str
    index: int
    # 前端看到的那一块：@@ 行与逐行内容（带 +/- 前缀），服务端比对，确认 diff 没在两次请求之间变过
    header: str | None = None
    body: list[str] | None = None

class ChangesApplyIn(BaseModel):
    path: str
    content: str
    # 编辑器打开时看到的磁盘内容：给了就多一道外部修改检测（磁盘 ≠ base → 409），
    # 对记录已吸收（applied 状态）的文件是唯一可用的检测手段。
    base: str | None = None

class ChangesRevertAction(BaseModel):
    path: str
    index: int

class ChangesApplyAction(BaseModel):
    path: str

class ChangesCloseIn(BaseModel):
    reverts: list[ChangesRevertAction] = []  # 逐条撤回（整文件撤回=该文件全部未撤序号）
    applies: list[ChangesApplyAction] = []


# The settings fields of both bodies, everything but the working directory: what
# a new session may be given, and what an existing one may be changed to.
_SESSION_SETTINGS_FIELDS = ("title", "model_id", "last_model", "random_model", "auto_order", "agent", "project_mcp", "system_mcp", "mcp", "skills",
                            "system", "skills_off", "schedules", "tasks", "bash_bg", "modify_exec", "vision", "image_gen", "video_gen", "memory", "max_steps",
                            "timeout_s", "compaction_threshold", "marker")

# What a session with a selected agent may not change (ADR 0116 §6): the
# switches and the single-turn limits belong to the agent's assembled
# configuration, so the request carrying one is refused. Titles, marks, the
# model (the picker beside the editor keeps working) and the agent itself are not.
_AGENT_LOCKED_FIELDS = ("project_mcp", "system_mcp", "mcp", "skills", "system", "skills_off", "schedules", "tasks",
                        "bash_bg", "modify_exec", "vision", "image_gen", "video_gen", "memory", "max_steps",
                        "timeout_s", "compaction_threshold")


# The marks a user can set on a session (ADR 0056). "cancelled" is shown like a
# cancelled turn; it and "done" give way to the next turn. "in_progress" and
# "follow_up" stay; while a turn runs, "in_progress" shows it running.
MARKS = ("in_progress", "follow_up", "done", "cancelled")


def _check_threshold(name: str, value: Any) -> None:
    """A compaction threshold as the API takes it: a fraction of the context
    window in [0.2, 0.95] (ADR 0049, 0059)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not COMPACTION_THRESHOLD_MIN <= value <= COMPACTION_THRESHOLD_MAX:
        raise HTTPException(400, f"{name} must be between {COMPACTION_THRESHOLD_MIN} and {COMPACTION_THRESHOLD_MAX}")


def _show_flag(row: dict) -> None:
    """One row of the session list as it is shown (ADR 0056): one status, the
    mark the user set or else the last turn's. `turn_status` keeps the turn's
    own, which the panel watches to notice a turn finishing; `flag` is the mark
    in force, '' when none."""
    flag = row.get("flag") or ""
    row["turn_status"] = row.get("status")
    if flag == "in_progress" and row["turn_status"] == "running":
        row["status"] = "running"  # the running dots, as for any turn at work
    elif flag in MARKS:
        row["status"] = flag
    elif flag == "cleared":
        row["status"] = None
    row["flag"] = flag if flag in MARKS else ""


class TaskIn(BaseModel):
    instruction: str
    cwd: str
    timeout_s: float | None = None
    # Every AgentTask uses the General agent (ADR 0133): no agent field.
    # Task-level computer binding (ADR 0134 revision): empty means local.
    computer: str = ""
    # The panel's new-task dialog one-off overrides (spec 0118, ADR 0120):
    # a field left out follows the task defaults. The MCP path passes none.
    model_id: int | None = None
    max_steps: int | None = None
    compaction_threshold: float | None = None


class TaskModelIn(BaseModel):
    model_id: int


class MessageIn(BaseModel):
    text: str
    caller: str = "panel"
    interrupt: bool = False  # cut in: stop the turn in progress and start at once (ADR 0036)
    attachments: list[str] = []  # ids of uploaded images the message carries (ADR 0053)
    shared_files: list[str] = []  # relative paths in the session's shared dir (ADR 0143)


class CompactIn(BaseModel):
    instructions: str = ""
    caller: str = "panel"
    caller: str = "panel"


class ScheduleIn(BaseModel):
    prompt: str
    kind: str = "cron"
    cron: str = ""
    at: str | float | None = None
    interval_s: int | None = None
    enabled: bool = True


class ScheduleUpdateIn(BaseModel):
    enabled: bool | None = None
    prompt: str | None = None


class EnabledIn(BaseModel):
    enabled: bool


class SystemInstructionsIn(BaseModel):
    content: str


class SystemSkillImportIn(BaseModel):
    source: str  # git | zip | dir
    value: str


class TokenIn(BaseModel):
    name: str = ""
    api: bool | None = None  # API 接入（三入口合一，ADR 0144/0145）
    panel: bool = True  # 界面操作（默认勾着，ADR 0146）
    admin: bool = False  # may manage the tokens (ADR 0061)
    terminal: bool | None = None  # may use the web terminal (ADR 0062); left out it follows admin
    computer: bool = False  # may call the computer transport endpoints (ADR 0130)
    # 旧名收下并按「或」合并进 api；响应不再输出
    external: bool | None = None
    webhook: bool | None = None
    a2a: bool | None = None


class TokenUpdateIn(BaseModel):
    """The permissions to change; one left out keeps its value (ADR 0061/0144–0146)."""
    api: bool | None = None
    panel: bool | None = None
    admin: bool | None = None
    terminal: bool | None = None
    computer: bool | None = None
    external: bool | None = None
    webhook: bool | None = None
    a2a: bool | None = None


class PublicUrlVerifyIn(BaseModel):
    public_url: str = ""


class ComputerIn(BaseModel):
    id: str = ""
    name: str = ""
    backend: str = "mrouteagent"
    target: str = ""
    url: str = ""
    token: str = ""
    workdir: str = ""
    model: str = ""
    enabled: bool = True


class ComputerUpdateIn(BaseModel):
    id: str | None = None
    name: str | None = None
    backend: str | None = None
    target: str | None = None
    url: str | None = None
    token: str | None = None
    workdir: str | None = None
    model: str | None = None
    enabled: bool | None = None


class ComputerTestIn(BaseModel):
    id: str | None = None
    backend: str = "mrouteagent"
    target: str = ""
    url: str = ""
    token: str | None = None
    workdir: str = ""


class ComputerModelsIn(BaseModel):
    id: str | None = None
    backend: str = "mrouteagent"
    target: str = ""
    url: str = ""
    token: str | None = None


class ComputerProbeIn(BaseModel):
    """Form-side hello probe: url/token (+ saved record) -> the remote's backends."""
    id: str | None = None
    target: str = ""
    url: str = ""
    token: str | None = None


class MemoryEntryIn(BaseModel):
    """A memory entry as the panel writes it (ADR 0054). On PUT a field left
    out keeps its value; folder_name "" makes the entry general."""
    content: str | None = None
    keywords: str | None = None
    folder_name: str | None = None


class MemoryDeleteIn(BaseModel):
    ids: list[int]


class GuidanceIn(BaseModel):
    """One operation guidance entry as the panel writes it (ADR 0110)."""
    text: str


async def _probe_url(url: str, *, timeout_s: float = 5.0) -> dict:
    """One server-side GET with strict limits (spec §5): no redirect, no proxy,
    max 64KiB, identity encoding only. Returns a result dict, never raises."""
    import ssl

    try:
        async with httpx.AsyncClient(timeout=timeout_s, follow_redirects=False,
                                     trust_env=False, headers={"Accept-Encoding": "identity"}) as client:
            async with client.stream("GET", url) as resp:
                if 300 <= resp.status_code < 400:
                    return {"ok": False, "reason": "redirect", "status": resp.status_code}
                chunks = []
                size = 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > 65536:
                        break
                    chunks.append(chunk)
                body = b"".join(chunks)
                if resp.status_code != 200:
                    return {"ok": False, "reason": "status", "status": resp.status_code}
                return {"ok": True, "status": 200, "body": body}
    except httpx.TimeoutException:
        return {"ok": False, "reason": "timeout"}
    except ssl.SSLCertVerificationError:
        return {"ok": False, "reason": "certificate"}
    except (ssl.SSLError, httpx.ConnectError) as e:
        cause = str(e.__cause__ or "").lower()
        if "getaddrinfo" in cause or "name or service not known" in cause or "nodename nor servname" in cause:
            return {"ok": False, "reason": "dns"}
        if url.startswith("https://") and (isinstance(e, ssl.SSLError) or "ssl" in cause or "tls" in cause):
            return {"ok": False, "reason": "tls"}
        return {"ok": False, "reason": "connect"}
    except httpx.HTTPError:
        return {"ok": False, "reason": "not_http"}


async def _verify_public_url(state: Any, url: str) -> dict:
    ping_url = f"{url}/shared/-/ping"
    ping = await _probe_url(ping_url)
    if ping.get("ok"):
        try:
            payload = json.loads(ping.pop("body"))
        except (ValueError, UnicodeDecodeError):
            ping = {"ok": False, "reason": "not_mrouteagent"}
        else:
            value = payload.get("mrouteagent") if isinstance(payload, dict) else None
            if not isinstance(value, str) or not value:
                ping = {"ok": False, "reason": "not_mrouteagent"}
            elif value != getattr(state, "ping_id", ""):
                ping = {"ok": False, "reason": "other_instance"}
    db = state.db
    card = None
    if access.api_enabled(db):
        if db.get_setting("a2a_main"):
            card_url = f"{url}/.well-known/agent-card.json"
        else:
            card_url = ""
            # First published custom agent (safe fallback: A2A routes choose the same).
            from . import agents as _agents
            for info in _agents.list_agents(system_dir=_agents.system_agents_dir()):
                if info.get("source") == "system" and info.get("ok") and info.get("a2a") \
                        and not info.get("shadowed"):
                    card_url = f"{url}/a2a/agents/{info['name']}/.well-known/agent-card.json"
                    break
        if card_url:
            probe = await _probe_url(card_url)
            if probe.get("ok"):
                body = probe.pop("body")
                try:
                    payload = json.loads(body)
                except (ValueError, UnicodeDecodeError):
                    card = {"ok": False, "reason": "not_card"}
                else:
                    card_addr = _card_endpoint(payload)
                    if not card_addr:
                        card = {"ok": False, "reason": "not_card"}
                    elif not card_addr.startswith(url):
                        card = {"ok": False, "reason": "card_address"}
                    else:
                        card = {"ok": True}
            else:
                card = probe
        if db.get_setting("public_url") != url:
            card = {"ok": False, "reason": "card_unsaved"}
    return {"ping": ping, "card": card}


def _card_endpoint(payload: Any) -> str:
    """The endpoint address of an agent card: A2A 1.0 lists interfaces in
    `supportedInterfaces` (snake_case too), 0.3 carries a top-level `url`."""
    if not isinstance(payload, dict):
        return ""
    for key in ("supportedInterfaces", "supported_interfaces",
                "additionalInterfaces", "additional_interfaces"):
        items = payload.get(key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"]:
                    return item["url"]
    url = payload.get("url")
    return url if isinstance(url, str) else ""


def build_api(state: Any, allowed_origins: Iterable[str] = ()) -> FastAPI:
    api = FastAPI(title=SERVER_NAME, version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    db = state.db
    trusted_origins = frozenset(allowed_origins)

    @api.middleware("http")
    async def local_origin_only(request: Request, call_next):
        # The panel can configure tools that run commands, so a web page opened
        # in the same browser must not be able to drive this API.
        origin = request.headers.get("origin")
        if origin and not allowed_origin(origin, request.headers.get("host", ""), trusted_origins):
            return JSONResponse({"detail": "cross-origin requests are not allowed"}, status_code=403)
        # Writes need an access token; reads stay open so the panel can browse.
        # The MCP endpoint is checked separately, in McpSwitch.
        if request.method in WRITE_METHODS:
            row = db.find_token(extract_token(request.headers))
            if row is None:
                return JSONResponse({"detail": "missing or invalid access token"}, status_code=401,
                                    headers={"WWW-Authenticate": "Bearer"})
            db.touch_token(row["id"])
            if (not access.has_panel(row)
                    and not access.is_api_entry_path(request.method, request.url.path)
                    and not request.scope.get("mrouteagent_api_entry")):
                return JSONResponse({"detail": "这个令牌只用于 API 接入，没有界面操作权限",
                                     "code": "panel_forbidden"}, status_code=403)
        return await call_next(request)

    # -- meta ----------------------------------------------------------------
    @api.get("/meta")
    def meta():
        settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
        on = access.api_enabled(db)
        return {
            "name": SERVER_NAME, "version": __version__, "mcp_enabled": bool(settings["mcp_enabled"]),
            "os": f"{platform.system()} {platform.release()}",
            "builtin_tools": [{"name": t.name, "description": t.description} for t in builtin_tools(settings)],
            # the task tools: their name on the MCP endpoint, and the name the model of a chat
            # message or panel task calls them by
            "task_tools": [{"name": name, "model_name": model_tool_name(name)} for name in INPUT_SCHEMAS],
            # Text recognition for models that cannot see images, an optional install (ADR 0053).
            "ocr": {"available": ocr.available(), "install": ocr.INSTALL_HINT},
            # 语音输入的本机识别：运行时与模型的状态，面板据此显示下载进度或失败原因（ADR 0060）。
            "asr": state.asr.status(),
            # API 接入现算：是否有令牌勾着 api（ADR 0145）。integrations_enabled 保留兼容。
            "api_enabled": on,
            "integrations_enabled": on,
            # Whether the top bar shows the assistant tab (ADR 0073).
            "assistant_enabled": bool(settings["assistant_enabled"]),
        }

    @api.get("/computer-backends")
    def node_computer_backends(request: Request):
        """Backends this node can run (ADR 0134); token required, no secrets."""
        if db.find_token(extract_token(request.headers)) is None:
            raise HTTPException(401, "missing or invalid access token")
        return {"backends": computers.P0_BACKENDS(db)}

    # -- sessions ------------------------------------------------------------
    # Handlers that start or cancel work are `async def`: they must run on the
    # event loop, where the task manager lives, not in FastAPI's thread pool.
    @api.get("/sessions")
    def list_sessions(source: str = "", q: str = "", limit: int = 50, offset: int = 0):
        # Deleted sessions live in the recycle bin (GET /trash), not in any list here;
        # integration sessions only on the integration page (ADR 0057), the
        # assistant's session only on the assistant tab (ADR 0073).
        where, params = ["s.deleted_at IS NULL", "s.ext_source = ''", "s.caller != 'assistant'",
                         "s.team_id = ''", "s.source != 'computer'",
                         "NOT (s.source = 'chat' AND s.caller LIKE 'a2a:%')"], []
        if source:
            where.append("s.source = ?")
            params.append(source)
        for word in q.split():  # every word must appear somewhere in the session
            where.append("(s.title LIKE ? OR s.cwd LIKE ? OR s.id IN (SELECT session_id FROM tasks "
                         "WHERE instruction LIKE ? OR id LIKE ? OR IFNULL(result, '') LIKE ?))")
            params += [f"%{word}%"] * 5
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        total = db.one(f"SELECT COUNT(*) AS n FROM sessions s {clause}", params)["n"]
        rows = db.all(
            f"SELECT s.id, s.title, s.cwd, s.source, s.caller, s.marker, s.flag, s.agent, s.created_at, s.updated_at, "
            f"s.options, s.ext_source, "
            # 群对话的回数 = 群时间线里未撤回的用户消息数（ADR 0123）；
            # 普通对话照旧数任务行，群的一次多成员接力仍算一回。
            f"(CASE WHEN s.source = 'team' THEN "
            f"(SELECT COUNT(*) FROM team_messages tm WHERE tm.group_id = s.id "
            f"AND tm.kind = 'user' AND tm.withdrawn = 0) "
            f"ELSE (SELECT COUNT(*) FROM tasks t WHERE t.session_id = s.id) END) AS turns, "
            # 群容器自己不起轮，状态取成员会话里在跑/排队的轮（ADR 0121）：成员工作时
            # 列表行照常亮「工作中」动画；普通会话保持原逻辑（先看在跑的再退回最后一条）。
            f"(CASE WHEN s.source = 'team' THEN "
            f"(SELECT t.status FROM tasks t JOIN sessions ms ON ms.id = t.session_id "
            f"WHERE ms.team_id = s.id AND ms.deleted_at IS NULL AND t.status IN ('queued', 'running') "
            f"ORDER BY (t.status = 'running') DESC, t.rowid LIMIT 1) "
            f"ELSE COALESCE((SELECT status FROM tasks t WHERE t.session_id = s.id AND t.status IN ('queued', 'running') "
            f"ORDER BY t.rowid LIMIT 1), "  # the turn in progress, not a message waiting behind it
            f"(SELECT status FROM tasks t WHERE t.session_id = s.id ORDER BY created_at DESC LIMIT 1)) END) AS status, "
            f"(SELECT t.context_tokens FROM tasks t WHERE t.session_id = s.id AND t.context_tokens > 0 AND t.context_window > 0 "
            f"ORDER BY t.created_at DESC LIMIT 1) AS context_tokens, "
            f"(SELECT t.context_window FROM tasks t WHERE t.session_id = s.id AND t.context_tokens > 0 AND t.context_window > 0 "
            f"ORDER BY t.created_at DESC LIMIT 1) AS context_window "
            f"FROM sessions s {clause} ORDER BY s.updated_at DESC LIMIT ? OFFSET ?",
            [*params, max(1, min(limit, 200)), max(0, offset)],
        )
        defaults = {key: db.get_setting(key) for key in ("compaction_threshold_chat", "integration_compaction_threshold")}
        cache: dict = {}  # agent file -> parsed definition, so a list of one agent reads it once
        for row in rows:
            _show_flag(row)
            # The agent each conversation runs under (ADR 0116 §6): its icon
            # and name in the row, red when the file is gone or invalid.
            row["agent"] = row.get("agent") or ""
            row["agent_info"] = (_agent_brief(row["cwd"], row["agent"], cache) if row["agent"] else None)
            # Where this conversation's next turn compacts, for the list's 🧮 marking (ADR 0059).
            row["compaction_threshold"] = compaction_threshold(
                row, "chat" if row["source"] == "chat" else "task", defaults)
            del row["options"], row["ext_source"]
        return {"total": total, "items": rows, "running": len(state.tasks.running), "queued": len(state.tasks.queue)}

    @api.get("/trash")
    def list_trash(limit: int = 10, offset: int = 0):
        """Sessions the user deleted, newest deletion first. The panel shows
        them 20 to a page and the page size is fixed, so the cap is 20."""
        return {
            "total": db.count_trash(),
            "items": db.list_trash(max(1, min(limit, 20)), max(0, offset)),
        }

    def _agent_definition(cwd: str, name: str) -> dict:
        """The selected agent's parsed definition (ADR 0116): project agents
        first, then system ones. A name that resolves to nothing, or a file
        that is invalid, is refused here — the turn would fail on it anyway."""
        path = agents.find(cwd, name)
        if path is None:
            if remote_agent.resolve_remote(db, cwd, name) is not None:
                return {"name": name, "path": "", "keys": {}, "notes": [], "remote": True}
            names = [a["name"] for a in agents.available(cwd, db=db)]
            hint = f"；可用的 agent：{', '.join(names)}" if names else "（该目录与系统目录都没有可用的 agent）"
            raise HTTPException(400, f"找不到 agent <{name}>：工作目录到仓库根的 .agents/agents 与系统目录都查过了{hint}")
        try:
            return agents.load(path, name)
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from e

    def _agent_model_fields(cwd: str, name: str) -> dict:
        """The session model fields an agent's `model` key becomes (ADR 0116
        §6): `pin` pins that provider/model, `auto` stores that sort order,
        `auto: random` draws one now and pins it (ADR 0033), and no `model` key
        goes back to the choice of the chat settings. A pin pointing at no
        usable model falls back to the chat setting — a note, not a failure
        (ADR 0116 §7). A remote A2A agent has no model key and leaves the
        session's model fields untouched."""
        if remote_agent.resolve_remote(db, cwd, name) is not None:
            return None
        model = _agent_definition(cwd, name)["keys"].get("model")
        if not model:
            return {"model_id": None, "auto_order": None}
        if "pin" in model:
            label = model["pin"].strip()
            row = db.one("SELECT m.id, m.enabled, p.enabled AS provider_enabled FROM models m "
                         "JOIN providers p ON p.id = m.provider_id "
                         "WHERE p.name || '/' || m.model = ?", (label,))
            if row is None or not row["enabled"] or not row["provider_enabled"]:
                return {"model_id": None, "auto_order": None}
            return {"model_id": int(row["id"]), "auto_order": None}
        order = str(model["auto"]).strip()
        if order == "random":
            return {"model_id": _draw_model()["id"], "auto_order": None}
        if order not in Scheduler.SORT_ORDERS:
            raise HTTPException(400, f"agent <{name}> 的 model.auto 只能是 random 或: {', '.join(Scheduler.SORT_ORDERS)}")
        return {"model_id": None, "auto_order": order}

    def _agent_brief(cwd: str, name: str, cache: dict | None = None) -> dict:
        """A session's selected agent as the lists and the header show it
        (ADR 0116 §6): its icon, whether the file is usable, and the reason it
        is not. A missing or invalid agent shows in red; the turn fails on it."""
        brief = {"name": name, "display_name": name, "icon": "🤖", "status": "ok",
                 "error": "", "description": "", "computer": None, "internal": False}
        path = agents.find(cwd, name) if name else None
        if path is None:
            remote_row = remote_agent.resolve_remote(db, cwd, name) if name else None
            if remote_row is not None:
                return remote_agent.brief(remote_row)
            brief.update(status="missing", error=f"agent <{name}> 找不到（工作目录与系统目录都查过了）")
            return brief
        try:
            definition = (cache or {}).get(path) or agents.load(path, name)
        except agents.AgentError as e:
            brief.update(status="error", error=str(e))
            return brief
        if cache is not None:
            cache[path] = definition
        keys = definition["keys"]
        brief.update(display_name=keys.get("name") or name,
                     icon=keys.get("icon", "🤖"), description=keys.get("description", ""),
                     source="project" if not path.startswith(agents.system_agents_dir()) else "system",
                     internal=bool(keys.get("internal")),
                     computer=computers.binding_view(db, keys.get("computer")))
        return brief

    def _binding_for_agent(cwd: str, name: str) -> dict | None:
        """The computer binding view of an agent in `cwd`, or None when unbound."""
        if not name:
            return None
        path = agents.find(cwd, name)
        if path is None:
            return None
        try:
            keys = agents.load(path, name)["keys"]
        except agents.AgentError:
            return None
        return computers.binding_view(db, keys.get("computer"))

    def _computer_binding_warning(binding: dict | None) -> str:
        if not binding:
            return ""
        if not binding.get("exists"):
            return f"绑定的电脑「{binding.get('id')}」不存在（可能已被删除）"
        if not binding.get("enabled"):
            return f"绑定的电脑「{binding.get('name')}」已停用"
        if binding.get("status") == "offline":
            return f"绑定的电脑「{binding.get('name')}」当前离线"
        return ""

    def _agent_config(session: dict, cache: dict | None = None) -> dict:
        """The selected agent's assembled configuration for the chat position,
        for the panel's actual-config card and the info dialog (ADR 0116 §6).
        The full Skill text and the composed prompt are not sent: the info
        dialog already carries the composed system prompt."""
        name = (session.get("agent") or "")
        if not name:
            return {}
        remote_row = remote_agent.session_remote_agent(db, session)
        if remote_row is not None:
            return {"brief": remote_agent.brief(remote_row), "config": None}
        try:
            assembled = state.agent.agent_config(session, {k: db.get_setting(k) for k in DEFAULT_SETTINGS})
        except agents.AgentError as e:
            brief = _agent_brief(session["cwd"], name, cache)
            brief.update(error=str(e), status=brief.get("status") if brief.get("status") != "ok" else "error")
            return {"brief": brief, "config": None}
        out = {k: v for k, v in assembled.items() if k not in ("agent_skills", "prompt")}
        return {"brief": {"name": assembled["name"],
                          "display_name": assembled.get("display_name") or assembled["name"],
                          "icon": assembled["keys"].get("icon", {}).get("value", "🤖"),
                          "status": "ok", "error": "", "source": assembled.get("source", ""),
                          "internal": bool(assembled["keys"].get("internal", {}).get("value")),
                          "description": assembled["keys"].get("description", {}).get("value", "")},
                "config": out}

    def _draw_model() -> dict:
        """The model a "random" choice lands on (ADR 0033): uniform over the
        enabled models that are not cooling down. None to draw from is the
        caller's answer, not a silent fallback to some other choice."""
        model = state.scheduler.draw()
        if model is None:
            raise HTTPException(400, "no model to draw from: none configured, or all are disabled or cooling down")
        return model

    def _attachments_out(raw: str | None) -> list[dict]:
        """The images of a message as the panel and the TUI draw them; one
        whose file is gone is still listed, marked missing (ADR 0053)."""
        out = []
        for image_id in json.loads(raw or "[]"):
            if attachments.LEGACY_AUDIO_ID_RE.match(image_id):
                continue  # 改写前的语音输入留下的录音，不再显示（ADR 0060）
            row = state.agent.store.get(image_id)
            out.append({"id": image_id, "mime": row["mime"] if row else "",
                        "width": row["width"] if row else 0, "height": row["height"] if row else 0,
                        "missing": row is None})
        return out

    def _session(session_id: str) -> dict:
        session = db.get_session(session_id)
        if not session or session["deleted_at"]:
            raise HTTPException(404, "session not found")
        del session["messages"]  # the model-side history; the panel shows the trace instead
        session["flag"] = session["flag"] if session["flag"] in MARKS else ""
        session["options"] = session_options(session)
        # 派生模式（ADR 0124）：成员会话为 team_member，其它按 source。
        session["mode"] = session_mode(session)
        # 成员会话附带所属群（ADR 0123），供详情页标题旁的返回入口与上下文取数；
        # 群容器和普通会话为 None。
        session["team"] = None
        if session.get("team_id"):
            team = db.get_session(session["team_id"])
            if team and not team["deleted_at"]:
                session["team"] = {"id": team["id"], "title": team["title"]}
        tasks = db.all("SELECT * FROM tasks WHERE session_id = ? ORDER BY created_at", (session_id,))
        for t in tasks:
            t["models"] = json.loads(t["models"])
            t["attachments"] = _attachments_out(t.get("attachments"))
            if t["status"] == "queued" and t["id"] in state.tasks.queue:
                t["queue_position"] = list(state.tasks.queue).index(t["id"]) + 1
            _decorate_task_view(t)
        session["tasks"] = tasks
        # The selected agent of the conversation (ADR 0116): what the header,
        # the settings dialog and the composer's chip show.
        session["agent"] = session.get("agent") or ""
        if session["agent"]:
            info = _agent_config(session)
            session["agent_info"] = info.get("brief") or {}
            session["agent_config"] = info.get("config")
        else:
            session["agent_info"] = None
            session["agent_config"] = None
        return session


    @api.post("/sessions")
    async def create_session(body: SessionIn):
        cwd = os.path.abspath(os.path.expanduser(local_cwd(body.cwd.strip())))
        if not os.path.isdir(cwd):
            raise HTTPException(400, f"not a directory: {cwd}")
        agent_raw = (body.agent or "").strip()[:64] if ("agent" in body.model_fields_set and body.agent) else ""
        if agent_raw and remote_agent.resolve_remote(db, cwd, agent_raw) is not None:
            # A remote A2A agent has no local model: creating a session with one
            # applies no model fields at all (ADR 0149 §4).
            skip = ("model_id", "auto_order", "random_model", "last_model")
            body = body.model_copy(update={k: None for k in skip})
            for key in skip:
                body.model_fields_set.discard(key)
        if body.random_model:
            # "Random" in the new-session dialog (ADR 0033): one model drawn now
            # and pinned like any other. Drawn before the session exists, so
            # nothing to draw from creates nothing.
            if body.last_model or body.model_id is not None or body.auto_order is not None:
                raise HTTPException(400, "random_model excludes model_id, auto_order and last_model")
            body = body.model_copy(update={"model_id": _draw_model()["id"], "random_model": None})
        if body.last_model:
            # Pin the new conversation to the last-used model, a one-shot snapshot
            # (ADR 0027). The dialog offers the choice even with no record, or one
            # pointing at a deleted model: creating then fails, and like the
            # random draw it is checked before the session exists, so a refusal
            # leaves nothing behind.
            last_id = int(state.db.get_setting("last_chat_model_id") or 0)
            last_model = db.get_model(last_id) if last_id >= 1 else None
            if last_model is None or not last_model["provider_enabled"]:
                raise HTTPException(400, "no last-used model")
            body = body.model_copy(update={"model_id": last_id, "last_model": None})
        if "agent" in body.model_fields_set and (body.agent or "").strip():
            # A new conversation with an agent: it is checked before anything
            # is created, and its model applies instead of the dialog's choice
            # (ADR 0116 §6), so the same handler serves creation and later
            # changes and the two can never disagree.
            body = body.model_copy(update={"agent": body.agent.strip()[:64]})
            _agent_model_fields(cwd, body.agent)
        if body.team:
            # agent 团队（ADR 0121）：建群＝一条群容器会话（source='team'，列表可见，
            # 永不跑轮次）加每个成员一条真实会话（不进列表，team_id 指回群容器，
            # ext_source 留空：成员按对话位置装配）。成员是建群时刻全部可用的 agent 全量拉入，
            # 通用 agent（agent=''）隐式在场、排第一。
            gid = state.tasks.create_session(cwd, source=TEAM_SOURCE,
                                             title=(body.title or "").strip() or TEAM_TITLE)
            if any(getattr(body, name) is not None for name in _SESSION_SETTINGS_FIELDS):
                rename_session(gid, body)
            member_agents = [""]  # 通用 agent 隐式在场，排第一
            for a in agents.available(cwd, db=db):
                if a.get("name") and a["name"] not in member_agents:
                    member_agents.append(a["name"])
            summary = db.get_team_summary(gid)  # 建群后的摘要边界（新群没有，游标为 0）
            for name in member_agents:
                mid = state.tasks.create_session(cwd, title=name or TEAM_TITLE)
                # 票 09：摘要后新建的成员直接从游标开始；不重放已摘要的旧原文。
                fields = {"agent": name, "team_id": gid,
                          "team_seen": int(summary["through_id"]) if summary else 0}
                if name:
                    # 成员 YAML 的 model key 与 ADR 0116 §6 一致：建群时应用到成员会话
                    # 的模型选择（与 PUT /sessions 切 agent 同一语义），成员轮才真的
                    # 用自己定义的模型。没定义 model 的走各自位置系统配置。
                    sync = _agent_model_fields(cwd, name)
                    if sync and (sync.get("model_id") is not None or sync.get("auto_order") is not None):
                        fields.update(sync)
                db.update_session(mid, **fields)
                if not name:
                    # ADR 0121 §6：通用成员的模型、限额与开关用建群时选的会话配置。
                    # 名字、群标题与 agent 字段不带给成员（通用成员 agent=''）。
                    extra = body.model_copy(update={"title": None, "agent": None, "team": None,
                                                     "cwd": None, "last_model": None, "random_model": None})
                    for skipped in ("title", "agent", "team", "cwd", "last_model", "random_model"):
                        extra.model_fields_set.discard(skipped)
                    if extra.model_fields_set:
                        rename_session(mid, extra)
            return _session(gid)

        # Regular session creation (existing behavior)
        session_id = state.tasks.create_session(cwd, title=(body.title or "").strip())
        body = body.model_copy(update={"flag": None})  # a new session starts unmarked (ADR 0056)
        # The settings the dialog chose go through the same handler the dialog
        # uses afterwards, so the two can never disagree about a field. Nothing
        # chosen means nothing to apply: the session keeps the system defaults
        # it was created with (ADR 0025).
        if any(getattr(body, name) is not None for name in _SESSION_SETTINGS_FIELDS):
            rename_session(session_id, body)
        return _session(session_id)

    # Registered before /sessions/{session_id}: the word "defaults" must not be
    # read as a session id.
    @api.get("/sessions/defaults")
    def session_defaults(cwd: str = ""):
        """The switches a new conversation would start with — the system
        defaults of the chat settings page, the same everywhere (ADR 0025),
        shown in the panel's new-session dialog. `cwd` is accepted but no
        longer changes the answer."""
        if cwd.strip():
            cwd = os.path.abspath(os.path.expanduser(local_cwd(cwd.strip())))
            if not os.path.isdir(cwd):
                raise HTTPException(400, f"not a directory: {cwd}")
        else:
            cwd = ""
        opts = skills.options(state.tasks.new_session_switches(cwd))
        # The last-used model, for the new-session dialog's "last used" choice:
        # offered only when a record exists and the model still does (ADR 0027),
        # its provider open — a closed provider's model is no choice.
        last_id = int(state.db.get_setting("last_chat_model_id") or 0)
        last_model = db.get_model(last_id) if last_id >= 1 else None
        if last_model and not last_model["provider_enabled"]:
            last_model = None
        return {"cwd": cwd,
                "last_model": ({"id": last_model["id"], "label": model_label(last_model)}
                               if last_model else None),
                **{k: v for k, v in opts.items() if not k.startswith("_")}}

    # The agent settings page (spec 0116, ADR 0116 §8). These routes read the
    # same files and the same assembly kernel a turn uses: the panel never
    # keeps a second copy of an agent's definition.
    def _agent_cwd(cwd: str = "", slot: str = "chat") -> str:
        """The directory an agent name resolves in. The two background slots
        have fixed working directories unless the caller names one."""
        here = os.path.abspath(os.path.expanduser(local_cwd(cwd.strip()))) if cwd.strip() else ""
        if not here and slot == "integration":
            here = str(integrations.root(db))
        elif not here and slot == "assistant":
            here = str(assistant.root(db))
        return here or "."

    def _agent_slot(slot: str) -> str:
        if slot not in agents.SLOTS:
            raise HTTPException(400, f"slot must be one of: {', '.join(agents.SLOTS)}")
        return slot

    def _agent_session(slot: str, name: str, here: str) -> dict:
        session = {"cwd": here, "agent": name, "source": "chat", "caller": "", "ext_source": "",
                   "mode": "chat"}
        if slot == "integration":
            session["ext_source"] = "api"  # 只用于选位置，不发消息
        elif slot == "assistant":
            session["caller"] = assistant.ASSISTANT_CALLER
        return session

    def _agent_used(name: str) -> dict:
        """Who holds this agent (ADR 0116 §8): the two background settings are
        booleans; sessions and turns are counted by their stored name."""
        return {
            "integration": str(db.get_setting("integration_agent") or "") == name,
            "assistant": str(db.get_setting("assistant_agent") or "") == name,
            "sessions": db.one("SELECT COUNT(*) AS n FROM sessions WHERE agent = ?", (name,))["n"],
            "running_tasks": db.one("SELECT COUNT(*) AS n FROM tasks WHERE agent = ? "
                                     "AND status IN ('queued', 'running')", (name,))["n"],
        }

    def _agent_warnings(cfg: dict) -> list[str]:
        """Notes that do not fail a turn but mark the list row as 有提示."""
        out = list(cfg.get("warnings") or [])
        for key, entry in (cfg.get("keys") or {}).items():
            note = entry.get("note") or ""
            if note and not note.startswith("走系统配置") and note != "默认值" and note != "不过滤":
                out.append(f"{key}: {note}")
        return out

    def _agent_assembled(slot: str, name: str, here: str) -> dict:
        try:
            cfg = agents.resolve(slot, name, here, {k: db.get_setting(k) for k in DEFAULT_SETTINGS},
                                 system_prompt=db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT,
                                 outbound=slot == "assistant" and bool(state.agent.assistant
                                                                       and state.agent.assistant.has_outbound()),
                                 **state.agent.system_limits())
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from e
        binding = computers.binding_view(db, cfg.get("computer"))
        warn = _computer_binding_warning(binding)
        if warn:
            cfg.setdefault("warnings", []).append(warn)
        return cfg

    @api.get("/agents")
    def list_agents(cwd: str = ""):
        """System agents plus the project agents of `cwd`, with their status,
        model, notes and who uses them. A selected background agent whose file
        is gone is listed as missing so the page can show it in red."""
        here = _agent_cwd(cwd)
        items = agents.list_agents(here)
        local_names = {str(a["name"]).lower() for a in items}
        for row in remote_agent.list_remote(db):
            items.append(remote_agent.list_item(row, shadowed=str(row["name"]).lower() in local_names))
        known = {a["name"] for a in items}
        settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
        for name in (settings.get("integration_agent"), settings.get("assistant_agent")):
            name = str(name or "").strip()
            if name and name not in known:
                items.append({"name": name, "display_name": name, "path": "", "source": "system", "system": True,
                              "ok": False, "errors": [f"agent <{name}> 找不到（文件已删除或改名）"],
                              "notes": [], "description": "", "icon": "🤖", "model": None,
                              "subagents": None, "internal": False, "parent": "", "shadowed": False})
                known.add(name)
        for name in [r["agent"] for r in db.all("SELECT DISTINCT agent FROM sessions WHERE agent != ''")]:
            if name not in known:
                items.append({"name": name, "display_name": name, "path": "", "source": "system", "system": True,
                              "ok": False, "errors": [f"agent <{name}> 找不到（文件已删除或改名）"],
                              "notes": [], "description": "", "icon": "🤖", "model": None,
                              "subagents": None, "internal": False, "parent": "", "shadowed": False})
                known.add(name)
        # 已核过的 parent 与树先序（ADR 0148 补充二）；仍返回全部条目（含
        # shadowed 与 internal），由前端按 internal/parent 自己决定选择器展示。
        items = agents.resolve_tree(items)
        for item in items:
            used = _agent_used(item["name"])
            # A name resolves differently by directory: system rows shadowed
            # by a project agent in this cwd cannot be the one a session named.
            if item["source"] == "system" and item["shadowed"]:
                used = {**used, "sessions": 0, "running_tasks": 0}
            item["used"] = used
            raw_computer = item.get("computer") or ""
            item["computer_id"] = raw_computer
            item["computer"] = computers.binding_view(db, raw_computer)
            if item.get("kind") == "remote":
                item["status"] = "ok"
                continue
            if not item["ok"]:
                item["status"] = "missing" if not item.get("path") else "error"
                continue
            here_slot = here
            slot = "chat"
            if str(db.get_setting("assistant_agent") or "") == item["name"]:
                here_slot, slot = str(assistant.root(db)), "assistant"
            elif str(db.get_setting("integration_agent") or "") == item["name"]:
                here_slot, slot = str(integrations.root(db)), "integration"
            try:
                cfg = state.agent.agent_config(_agent_session(slot, item["name"], here_slot), settings)
                notes = _agent_warnings(cfg)
                # parent 的提示与列表的 status: warn 口径一致（ADR 0148）。
                notes += [n for n in (item.get("notes") or [])
                          if n.startswith(agents.PARENT_NOTE_PREFIX)]
                item["status"] = "warn" if notes else "ok"
                item["errors"] = list(item["errors"]) + notes
            except agents.AgentError:
                item["status"] = "warn" if item["notes"] else "ok"
        return {"cwd": here, "items": items, "system_dir": agents.system_agents_dir()}

    @api.get("/agents/catalog")
    def agents_catalog(cwd: str = ""):
        """The picker's data: system/project skills and system/project MCP
        servers, grouped by source, with the switched-off and disabled ones
        shown but marked so the form cannot select them."""
        here = _agent_cwd(cwd)
        off = skills.system_off(db)
        skill_groups = [
            {"source": "system", "dir": str(skills.system_skills_dir()),
             "items": [{"name": s["name"], "description": s["description"],
                        "path": s["path"], "chars": 0, "off": s["name"] in off}
                       for s in skills.system_skills()]},
        ]
        project_skills = [s for s in skills.discover(here, system=False) if not s.get("system")]
        skill_groups.append({"source": "project", "dir": here,
                             "items": [{"name": s["name"], "description": s["description"],
                                        "path": s["path"], "chars": 0, "off": False}
                                       for s in project_skills]})
        for group in skill_groups:
            for item in group["items"]:
                try:
                    with open(item["path"], encoding="utf-8", errors="replace") as f:
                        text = f.read(agents.MAX_SKILL_CHARS + 1)
                    if text.lstrip().startswith("---"):
                        import re as _re
                        m = _re.search(r"^(---|\.\.\.)[ \t]*$", text.lstrip()[3:], _re.M)
                        if m:
                            text = text.lstrip()[3 + m.end():]
                    item["chars"] = len(text.strip())
                except OSError:
                    item["chars"] = 0
        live = {c["name"]: c for c in state.downstream.status()}
        system = []
        for row in db.all("SELECT * FROM downstream ORDER BY name"):
            conn = live.get(row["name"], {})
            system.append({"name": row["name"], "description": (conn.get("info") or {}).get(
                "title", ""), "tools": len(conn.get("tools") or []),
                "disabled": not bool(row["enabled"]), "off": not bool(row["enabled"])})
        project = [{"name": name, "description": "（本机启动的服务器）",
                    "tools": len(cfg.get("tools") or []), "disabled": False, "source": "project"}
                   for name, cfg in project_mcp.load(here).items()]
        return {"cwd": here, "skills": skill_groups,
                "mcp": [{"source": "system", "dir": "", "items": system},
                        {"source": "project", "dir": project_mcp.mcp_path(here), "items": project}],
                "max_skill_chars": agents.MAX_SKILLS_CHARS}

    @api.post("/agents/render")
    def render_agent(body: AgentRenderIn):
        """Turn the settings form's key rows into YAML for validation and
        saving (ADR 0116 §8): only checked rows are written back, unchecked
        ones stay absent so they keep following the system configuration."""
        out = body.rows_to_yaml()
        return {"yaml": yaml.safe_dump(out, allow_unicode=True, sort_keys=False, width=4096)}

    # 远程 A2A 自定义 Agent（ADR 0149；spec 0149 §2）。写方法走 panel 中间件；
    # 响应永不含 token，只回 has_token。这些路由必须注册在 /agents/{name} 之前。
    @api.get("/agents/remote")
    def list_remote_agents():
        return [remote_agent.public_remote(row) for row in remote_agent.list_remote(db)]

    @api.post("/agents/remote")
    def create_remote_agent(body: RemoteAgentCreateIn):
        try:
            row = remote_agent.create_remote(
                db, body.name, body.url, body.protocol, token=body.token or "",
                display_name=body.display_name or "", description=body.description or "",
                icon=body.icon or "🤖")
        except remote_agent.RemoteAgentError as e:
            raise HTTPException(400, str(e)) from None
        return {**remote_agent.public_remote(row), "ok": True}

    @api.post("/agents/remote/probe")
    async def probe_remote_agent(body: RemoteProbeIn):
        try:
            url = remote_agent.validate_remote_url(body.url)
        except remote_agent.RemoteAgentError as e:
            return JSONResponse(status_code=400,
                                content={"detail": str(e), "ok": False, "reason": "url"})
        if body.protocol not in remote_agent.PROTOCOLS:
            raise HTTPException(400, "协议只能是 0.3.0 或 1.0")
        token = body.token or ""
        if len(token) > remote_agent.MAX_TOKEN_CHARS:
            raise HTTPException(400, f"令牌最多 {remote_agent.MAX_TOKEN_CHARS} 个字符")
        return await remote_agent.probe_card(url, body.protocol, token)

    @api.put("/agents/remote/{name}")
    def update_remote_agent(name: str, body: RemoteAgentUpdateIn):
        fields = {key: getattr(body, key) for key in body.model_fields_set}
        try:
            row = remote_agent.update_remote(db, name, fields)
        except remote_agent.RemoteAgentError as e:
            raise HTTPException(400, str(e)) from None
        if row is None:
            raise HTTPException(404, f"找不到远程 Agent <{name}>")
        return {**remote_agent.public_remote(row), "ok": True}

    @api.delete("/agents/remote/{name}")
    def delete_remote_agent(name: str):
        if not remote_agent.delete_remote(db, name):
            raise HTTPException(404, f"找不到远程 Agent <{name}>")
        return {"ok": True}

    @api.get("/agents/{name}/raw")
    def agent_raw(name: str, cwd: str = ""):
        """The unmodified YAML text and parsed keys of a system or project
        agent, for the raw-YAML tab and for copying a project agent."""
        here = _agent_cwd(cwd)
        path = agents.find(here, name)
        if path is None:
            if remote_agent.resolve_remote(db, here, name) is not None:
                raise HTTPException(400, "远程 A2A Agent 没有本地定义")
            raise HTTPException(404, f"找不到 agent <{name}>")
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            raise HTTPException(400, f"读不了 agent 文件（{path}）：{e}") from e
        try:
            keys = agents.load(path, name)["keys"]
        except agents.AgentError:
            keys = {}
        return {"name": name, "display_name": keys.get("name") or name, "path": path,
                "yaml": text, "keys": keys}

    @api.get("/agents/{name}/preview")
    def agent_preview(name: str, cwd: str = "", slot: str = "chat"):
        """The full composed system prompt of one agent at one position. The
        front end folds the Skill blocks (which are part of the text)."""
        slot = _agent_slot(slot)
        here = _agent_cwd(cwd, slot)
        if agents.find(here, name) is None:
            if remote_agent.resolve_remote(db, here, name) is not None:
                raise HTTPException(400, "远程 A2A Agent 没有本地提示词")
            raise HTTPException(404, f"找不到 agent <{name}>")
        cfg = _agent_assembled(slot, name, here)
        settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
        session = _agent_session(slot, name, here)
        # A preview composes without touching a session's stored snapshot:
        # the panel is showing what would be sent, not changing a conversation.
        prompt = state.agent.session_system_prompt(
            None, "chat", here, [],
            turn_options(db, session, settings, cfg), assembled=cfg)
        return {"name": name, "slot": slot, "cwd": here,
                "system_prompt": prompt, "tools": [], "tool_definitions": "[]",
                "variables": ["{cwd}", "{date}", "{os}", "{session_id}"],
                "tokens": llm.estimate_tokens(prompt), "keys": cfg["keys"],
                "skill_files": cfg["skill_files"], "mcp": cfg["mcp"],
                "warnings": cfg["warnings"], "notes": cfg["notes"]}

    @api.get("/agents/{name}")
    def get_agent(name: str, cwd: str = "", slot: str = "chat"):
        """One agent at one position: the assembled per-key values with their
        source, inactive marks, Skill/MCP statuses and the notes of a turn."""
        slot = _agent_slot(slot)
        here = _agent_cwd(cwd, slot)
        remote_row = remote_agent.resolve_remote(db, here, name)
        if remote_row is not None:
            return remote_agent.detail_response(remote_row)
        brief = _agent_brief(here, name)
        try:
            cfg = _agent_assembled(slot, name, here)
        except HTTPException as e:
            brief.update(status="error", error=str(e.detail))
            cfg = None
        if cfg is None:
            if agents.find(here, name) is None:
                raise HTTPException(404, f"找不到 agent <{name}>")
            return {"brief": brief, "config": None, "name": name, "slot": slot, "cwd": here,
                    "internal": bool(brief.get("internal")),
                    "scenario_limits": agents.scenario_limits()}
        system_cfg = agents.system_config(slot, {k: db.get_setting(k) for k in DEFAULT_SETTINGS})
        # 没勾「定义」的 prompt 行显示系统模板的前段（角色 + <rules>），让人不勾也知道现在是什么。
        system_cfg["prompt"] = agents.split_template(
            db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT)[0]
        info = {"brief": brief, "config": {k: v for k, v in cfg.items()
                                            if k not in ("agent_skills", "prompt")}}
        # parent 的提示与列表一致（详情里的 parent 行仍是写下的原值，来自
        # config.keys['parent']；校验后的值只用于列表/树）。
        parent_notes = [n for entry in agents.resolve_tree(agents.list_agents(here))
                        if entry.get("name") == name and not entry.get("shadowed")
                        for n in (entry.get("notes") or [])
                        if n.startswith(agents.PARENT_NOTE_PREFIX)]
        info.update(name=name, display_name=cfg.get("display_name") or name, slot=slot, cwd=here,
                    internal=bool(((cfg.get("keys") or {}).get("internal") or {}).get("value")),
                    system_config=system_cfg,
                    computer=computers.binding_view(db, cfg.get("computer")),
                    scenario_limits=agents.scenario_limits(),
                    warnings=cfg["warnings"], notes=list(cfg["notes"]) + parent_notes,
                    skill_files=cfg["skill_files"], mcp=cfg["mcp"],
                    used=_agent_used(name))
        return info

    def _system_agent_path(name: str) -> Path:
        problem = agents.name_problem(name)
        if problem:
            raise HTTPException(400, f"agent <{name}> 不合规：{problem}")
        return Path(agents.system_agents_dir()) / (name + ".yaml")

    def _save_system_agent(name: str, text: str) -> dict:
        try:
            definition = agents.parse(text, name)
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from e
        target = _system_agent_path(name)
        if not target.exists() and remote_agent.remote_name_taken(db, name):
            raise HTTPException(400, f"agent <{name}> 与远程 A2A Agent 重名（不分大小写）")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as e:
            raise HTTPException(400, f"写不了 agent 文件（{target}）：{e}") from e
        return {"name": name, "path": str(target), "notes": definition["notes"]}

    @api.post("/agents/system")
    def create_agent(body: AgentWriteIn):
        name = (body.name or "").strip()
        _system_agent_path(name)  # name rules, including the reserved main
        if _system_agent_path(name).exists():
            raise HTTPException(409, f"系统 agent <{name}> 已存在，不能覆盖")
        return _save_system_agent(name, body.yaml)

    @api.put("/agents/system/{name}")
    def update_agent(name: str, body: AgentWriteIn | dict[str, Any], cwd: str = ""):
        # A2A 开关请求体只有 {"a2a": bool}；YAML 编辑请求体仍是 AgentWriteIn。
        if isinstance(body, dict):
            if set(body) != {"a2a"} or not isinstance(body["a2a"], bool):
                raise HTTPException(400, "请求体只能是 {\"a2a\": true|false}")
            return _update_agent_a2a(name, body["a2a"], cwd)
        path = _system_agent_path(name)
        if not path.is_file():
            if remote_agent.remote_name_taken(db, name):
                raise HTTPException(400, f"agent <{name}> 与远程 A2A Agent 重名（不分大小写）")
            # 项目 agent 只读：项目里的同名文件不能用系统写接口盖掉
            if agents.find(_agent_cwd(cwd), name) is not None:
                raise HTTPException(409, f"agent <{name}> 是项目 agent，只读，不能修改")
            raise HTTPException(404, f"找不到系统 agent <{name}>")
        return _save_system_agent(name, body.yaml)

    @api.delete("/agents/system/{name}")
    def delete_agent(name: str, cwd: str = ""):
        path = _system_agent_path(name)
        if not path.is_file() and agents.find(_agent_cwd(cwd), name) is not None:
            raise HTTPException(409, f"agent <{name}> 是项目 agent，只读，不能删除")
        used = _agent_used(name)
        blockers = []
        if used["integration"]:
            blockers.append("接入")
        if used["assistant"]:
            blockers.append("值守")
        if blockers:
            raise HTTPException(409, f"agent <{name}> 还被{'、'.join(blockers)}用着，请先在对应设置里换掉")
        if not path.is_file():
            # 文件已经不在了：没有东西可删，清掉还指着这个名字的会话与任务，
            # 列表里那一行才消失（空名字 = 通用 agent）。
            with db.transaction() as tx:
                sessions = tx.execute("UPDATE sessions SET agent = '' WHERE agent = ?", (name,)).rowcount
                tasks = tx.execute("UPDATE tasks SET agent = '' WHERE agent = ?", (name,)).rowcount
            return {"ok": True, "name": name, "missing": True, **used,
                    "sessions": sessions, "tasks": tasks}
        try:
            path.unlink()
        except OSError as e:
            raise HTTPException(400, f"删不了 agent 文件（{path}）：{e}") from e
        return {"ok": True, "name": name, **used}

    def _import_agent_file(path: Path, name: str | None = None, upload: bool = False) -> dict:
        try:
            resolved = path.resolve(strict=True)
            text = resolved.read_text(encoding="utf-8")
        except UnicodeError as e:
            raise HTTPException(400, f"agent 文件必须是 UTF-8 文本：{e}") from e
        except OSError as e:
            raise HTTPException(400, f"读不了 agent 文件（{path}）：{e}") from e
        finally:
            if upload:
                path.unlink(missing_ok=True)
        name = (name or "").strip() or resolved.stem
        problem = agents.name_problem(name)
        if problem:
            raise HTTPException(400, f"agent <{name}> 不合规：{problem}")
        target = _system_agent_path(name)
        if target.exists():
            raise HTTPException(409, f"系统 agent <{name}> 已存在，不能覆盖")
        return _save_system_agent(name, text)

    @api.post("/agents/import")
    async def import_agent(request: Request):
        form = None
        if "multipart/form-data" in (request.headers.get("content-type") or ""):
            form = await request.form()
        file = form.get("file") if form is not None else None
        body = {}
        if form is not None:
            path = str(form.get("path") or "")
        else:
            try:
                body = await request.json()
            except ValueError:
                body = {}
            path = str(body.get("path") or "")
        if file is not None:
            filename = file.filename or ""
            if not filename.lower().endswith(agents.SUFFIXES):
                raise HTTPException(400, "agent 文件必须是 .yaml 或 .yml")
            name, _ = os.path.splitext(os.path.basename(filename))
            try:
                raw = await file.read(agents.MAX_PROMPT_CHARS + 10_000)
            except OSError as e:
                raise HTTPException(400, f"读不了上传的文件：{e}") from e
            return _import_agent_file(_upload_temp(raw), name, upload=True)
        if not path.strip():
            raise HTTPException(400, "上传 .yaml 文件或填写本机路径")
        return _import_agent_file(Path(os.path.abspath(os.path.expanduser(local_cwd(path.strip())))),
                                  str(body.get("name") or "") or (str(form.get("name") or "") if form is not None else ""))

    def _upload_temp(raw: bytes) -> Path:
        """Validate the upload from a temporary file: the import handler does
        not need to trust the browser-supplied name beyond its suffix."""
        import tempfile
        fd, temp = tempfile.mkstemp(prefix="agent-import-", suffix=".yaml")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
        except OSError:
            os.unlink(temp)
            raise
        return Path(temp)

    @api.get("/sessions/{session_id}")
    def get_session(session_id: str, request: Request, shared_links: bool = False):
        out = _session(session_id)
        share_id = _share_id_for_session(session_id) if access.panel_token(db, request.headers) else ""
        out["share_id"] = share_id
        _sid, base, on = _shared_links_ctx(request, shared_links)
        if on and share_id and base:
            for t in out["tasks"]:
                if not t.get("result"):
                    continue
                try:
                    refs = json.loads(t.get("shared_files") or "[]")
                except (TypeError, ValueError):
                    refs = []
                if refs:
                    t["result"] = _rewrite_result(t["result"], refs, share_id, base)
        return out

    @api.get("/sessions/{session_id}/info")
    def session_info(session_id: str):
        """Facts about a session for the panel's info dialog: when it was made,
        how much work it has seen, and the system prompt its next turn gets."""
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        tasks = db.all("SELECT id, mode, status, models, rounds, tool_calls, prompt_tokens, completion_tokens "
                       "FROM tasks WHERE session_id = ? ORDER BY created_at", (session_id,))
        by_tool: dict[str, int] = {}
        for row in db.all("SELECT e.data FROM events e JOIN tasks t ON t.id = e.task_id "
                          "WHERE t.session_id = ? AND e.type = 'tool_result'", (session_id,)):
            name = json.loads(row["data"]).get("name") or "?"
            by_tool[name] = by_tool.get(name, 0) + 1
        models: list[str] = []
        for t in tasks:
            for m in json.loads(t["models"]):
                if m not in models:
                    models.append(m)
        mode = tasks[-1]["mode"] if tasks else ("chat" if session["source"] == "chat" else "task")
        turns = len(tasks)
        if session["source"] == TEAM_SOURCE:
            # 群时间线里未撤回的用户消息数，与 /sessions 的回数同口径（ADR 0123）。
            turns = int(db.one("SELECT COUNT(*) AS n FROM team_messages WHERE group_id = ? "
                               "AND kind = 'user' AND withdrawn = 0", (session_id,))["n"])
        return {
            "id": session["id"], "title": session["title"], "cwd": session["cwd"], "source": session["source"],
            "caller": session["caller"], "created_at": session["created_at"], "updated_at": session["updated_at"],
            "mode": mode, "turns": turns, "rounds": sum(t["rounds"] for t in tasks),
            "tool_calls": sum(t["tool_calls"] for t in tasks),
            "tool_calls_by_name": dict(sorted(by_tool.items(), key=lambda kv: (-kv[1], kv[0]))),
            "prompt_tokens": sum(t["prompt_tokens"] for t in tasks),
            "completion_tokens": sum(t["completion_tokens"] for t in tasks),
            "models": models,
            # The agent the next turn runs under, with its per-key actual
            # configuration (ADR 0116 §6); describe() composes the prompt the
            # agent makes, so the dialog shows that prompt too.
            "agent": _agent_config(session) if (session.get("agent") or "") else None,
            **state.agent.describe(session, mode),
        }

    @api.put("/sessions/{session_id}")
    def rename_session(session_id: str, body: SessionUpdateIn):
        current = _session_writable(session_id)
        _not_integration(current)
        fields: dict[str, Any] = {}
        # The agent (ADR 0116 §6): a name selects it for the next turn, '' or
        # None goes back to the main agent. A conversation with an agent runs
        # under its assembled configuration, so a request that also carries a
        # session switch or a single-turn limit is refused instead of silently
        # ignored; the model picker beside the editor is the one exception.
        agent_given = "agent" in body.model_fields_set
        selected = (body.agent or "").strip()[:64] if agent_given else ""
        agent_now = (current.get("agent") or "")
        if selected:
            _agent_definition(current["cwd"], selected)  # 400 when it is not usable
        if selected or (agent_given and not selected):
            fields["agent"] = selected
        effective_agent = selected if agent_given else agent_now
        remote_selected = bool(selected and remote_agent.resolve_remote(db, current["cwd"], selected) is not None)
        effective_remote = bool(effective_agent and (
            remote_selected or remote_agent.resolve_remote(db, current["cwd"], effective_agent) is not None))
        if effective_agent and not effective_remote:
            blocked = [k for k in _AGENT_LOCKED_FIELDS if k in body.model_fields_set]
            if blocked:
                raise HTTPException(400, f"this session runs under agent <{effective_agent}>: "
                                         f"{', '.join(sorted(blocked))} come from the agent's configuration "
                                         "and cannot be set on the session (switch to the General agent first)")
        if body.title is not None:
            fields["title"] = body.title.strip()[:200]
        if body.marker is not None:
            # One emoji (possibly a multi-codepoint sequence), or '' for none.
            fields["marker"] = body.marker.strip()[:16]
        if body.flag is not None:
            if body.flag not in (*MARKS, ""):
                raise HTTPException(400, "flag must be in_progress, follow_up, done, cancelled or '' (clear)")
            fields["flag"] = body.flag or "cleared"
        # A selected agent's own `model` key replaces whatever the body says
        # about the model (ADR 0116 §6): the session keeps the applied choice
        # as its own, so the picker beside the editor still works afterwards.
        model_sync = None if effective_remote else (_agent_model_fields(current["cwd"], selected) if selected else None)
        if not effective_remote:
            if model_sync is None and "model_id" in body.model_fields_set and "auto_order" in body.model_fields_set:
                raise HTTPException(400, "model_id and auto_order are exclusive")
            if model_sync is None and body.random_model:
                # Draw now and pin (ADR 0033); the TUI's `/model random`.
                if "model_id" in body.model_fields_set or "auto_order" in body.model_fields_set:
                    raise HTTPException(400, "random_model excludes model_id and auto_order")
                body = body.model_copy(update={"model_id": _draw_model()["id"], "random_model": None})
            if model_sync is not None:
                fields.update(model_sync)
            elif "model_id" in body.model_fields_set:
                # A positive id pins the session to that model; there is no sentinel.
                if not body.model_id or body.model_id < 1:
                    raise HTTPException(400, "model_id must be a positive model id")
                if db.get_model(body.model_id) is None:
                    raise HTTPException(400, "model not found")
                fields["model_id"] = body.model_id
                fields["auto_order"] = None
            elif "auto_order" in body.model_fields_set:
                if body.auto_order not in ("auto", *Scheduler.SORT_ORDERS):
                    raise HTTPException(400, f"auto_order must be one of: auto, {', '.join(Scheduler.SORT_ORDERS)}")
                # "auto" stores NULL: the turn follows the system's model_sort_chat.
                fields["auto_order"] = body.auto_order if body.auto_order != "auto" else None
                fields["model_id"] = None
        if body.mcp is not None and body.system_mcp is None:
            body.system_mcp = body.mcp  # the legacy single switch maps to the system's
        switches = {k: v for k, v in (("project_mcp", body.project_mcp), ("system_mcp", body.system_mcp),
                                      ("skills", body.skills), ("system", body.system),
                                      ("schedules", body.schedules), ("tasks", body.tasks),
                                      ("bash_bg", body.bash_bg),
                                      ("modify_exec", body.modify_exec),
                                      ("vision", body.vision),
                                      ("image_gen", body.image_gen),
                                      ("video_gen", body.video_gen),
                                      ("memory", body.memory),
                                      ("max_steps", body.max_steps),
                                      ("skills_off", body.skills_off)) if v is not None}
        if "max_steps" in body.model_fields_set:
            # An explicit null clears the limit back to "follow the system
            # default" — the settings dialog's checkbox (ADR 0032) sends the
            # whole draft, so the field is always present; None must land too.
            switches["max_steps"] = body.max_steps
        if "timeout_s" in body.model_fields_set:
            # Like max_steps: an explicit null goes back to the chat setting.
            if body.timeout_s is not None and not (math.isfinite(body.timeout_s) and body.timeout_s >= 0):
                raise HTTPException(400, "timeout_s must be 0 (no limit) or a number of seconds")
            switches["timeout_s"] = body.timeout_s
        if "compaction_threshold" in body.model_fields_set:
            # Like max_steps: an explicit null goes back to the chat setting (ADR 0059).
            if body.compaction_threshold is not None:
                _check_threshold("compaction_threshold", body.compaction_threshold)
            switches["compaction_threshold"] = body.compaction_threshold
        if switches:
            before = session_options(current)
            merged = skills.options({**before, **switches})
            if merged != before:
                fields["options"] = json.dumps(merged, ensure_ascii=False)
                # The switches change the system prompt, so the session's stored
                # snapshot refreshes at once on the next turn (ADR 0110). Saving
                # the same values again leaves the snapshot alone.
                db.mark_prompt_snapshot_stale(session_id)
                # Generation switches are also project defaults: existing sessions
                # keep their own value, while a new session in this folder inherits it.
                gen = {k: merged[k] for k in ("image_gen", "video_gen") if k in switches}
                if gen:
                    project = db.get_project(current["cwd"])
                    try:
                        project_opts = json.loads(project["options"]) if project else {}
                    except (TypeError, ValueError):
                        project_opts = {}
                    project_opts.update(gen)
                    db.set_project_options(current["cwd"], json.dumps(project_opts, ensure_ascii=False))
        if fields:
            if fields.get("agent", agent_now) != agent_now:
                # A different agent is a different configuration: the session's
                # stored prompt version is rebuilt on the next turn (ADR 0110,
                # 0116 §5), even when the composed text happens to match.
                db.mark_prompt_snapshot_stale(session_id)
            db.update_session(session_id, updated_at=current["updated_at"], **fields)
        return {"ok": True}

    @api.get("/sessions/{session_id}/paths")
    def session_paths(session_id: str):
        """Where this session's skills and MCP config come from, for the
        conversation settings dialog."""
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        mcp_json = project_mcp.mcp_path(session["cwd"])
        root = project_mcp.repo_root(session["cwd"])
        return {
            "system_skills_dir": str(skills.system_skills_dir()),
            "project_root": project_mcp.repo_root(session["cwd"]),
            "project_skills_dirs": [os.path.join(root, d) for d in skills.SKILL_DIRS],
            "mcp_json": mcp_json,
            "mcp_json_exists": os.path.isfile(mcp_json),
        }

    # -- 改动抽屉（spec 0113）：会话改动的重放与撤回、仓库改动。读打开，写靠中间件的令牌 --
    @api.get("/sessions/{session_id}/changes/session")
    def session_changes_view(session_id: str):
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        return changes.session_changes(db, session_id)

    @api.get("/sessions/{session_id}/changes/repository")
    def session_changes_repository(session_id: str, refresh: bool = False):
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        return changes.git_changes_summary(db, session_id, refresh=refresh)

    @api.get("/sessions/{session_id}/changes/repository/diff")
    def session_changes_repository_diff(session_id: str, path: str = ""):
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        if not path:
            raise HTTPException(400, "path is required")
        return changes.git_file_diff(db, session_id, path)

    @api.post("/sessions/{session_id}/changes/revert-record")
    def session_revert_record(session_id: str, body: ChangesRevertIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.revert_record(db, session_id, body.path, body.index)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.post("/sessions/{session_id}/changes/revert-file")
    def session_revert_file(session_id: str, body: ChangesPathIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.revert_file(db, session_id, body.path)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.post("/sessions/{session_id}/changes/apply")
    def session_apply_edit(session_id: str, body: ChangesApplyIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.apply_edit(db, session_id, body.path, body.content, body.base)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.post("/sessions/{session_id}/changes/close")
    def session_changes_close(session_id: str, body: ChangesCloseIn):
        """抽屉收起时把本次的逐条撤回与应用合并记一条动作（ADR 0113）。"""
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        # 状态在每步撤回/应用时已立即入库；这条只是人可读的汇总（ADR 0113）。
        changes.log_action(db, session_id, {"summary": True,
                                            "reverts": [r.model_dump() for r in body.reverts],
                                            "applies": [a.model_dump() for a in body.applies]})
        return {"ok": True}

    @api.post("/sessions/{session_id}/git-changes/discard")
    def session_git_discard(session_id: str, body: ChangesPathIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.git_discard(db, session_id, body.path)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.post("/sessions/{session_id}/git-changes/discard-hunk")
    def session_git_discard_hunk(session_id: str, body: ChangesHunkIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.git_discard_hunk(db, session_id, body.path, body.index, body.header, body.body)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.post("/sessions/{session_id}/git-changes/apply")
    def session_git_apply(session_id: str, body: ChangesApplyIn):
        if not db.get_session(session_id):
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        ok, detail, code = changes.git_apply(db, session_id, body.path, body.content)
        if not ok:
            raise HTTPException(code, detail)
        return {"ok": True}

    @api.get("/sessions/{session_id}/skills")
    def session_skills(session_id: str):
        """The skills found for the session's working directory, each with
        whether this session can use it."""
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        opts = session_options(session)
        off = skills.system_off(db)
        cached = skills.cached_skills(opts)
        discovered = cached if cached is not None else skills.discover(session["cwd"], opts["system"])
        return [{**s, "enabled": s["name"] not in opts["skills_off"]
                                  and not (s.get("system") and s["name"] in off)}
                for s in discovered]

    @api.post("/sessions/{session_id}/refresh")
    async def refresh_session(session_id: str):
        """Re-scan the project's skills and MCP config into this session's
        cache, and reconnect any changed project MCP servers."""
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        opts = session_options(session)
        opts["_skills"] = skills.discover(session["cwd"], system=True,
                                           system_off=skills.system_off(db))
        opts["_project_mcp"] = project_mcp.load(session["cwd"])
        db.update_session(session_id, options=json.dumps(opts, ensure_ascii=False))
        # The refreshed cache can change the prompt, so the stored snapshot
        # refreshes at once on the next turn (ADR 0110).
        db.mark_prompt_snapshot_stale(session_id)
        if state.project_mcp is not None:
            try:
                await state.project_mcp.ensure(session["cwd"])
            except Exception:
                pass
        return {"ok": True, "options": opts}

    # -- scheduled tasks (ADR 0015): prompts that fire into this conversation --
    @api.get("/sessions/{session_id}/schedules")
    def list_schedules(session_id: str):
        _session(session_id)  # 404 for unknown or deleted sessions
        return {"items": sched.list_schedules(db, session_id)}

    @api.post("/sessions/{session_id}/schedules")
    def create_schedule(session_id: str, body: ScheduleIn):
        _session_writable(session_id)
        try:
            row = sched.create_schedule(db, session_id, body.prompt, body.kind, body.cron,
                                        body.at, body.interval_s, body.enabled)
        except sched.ScheduleLimit as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return row

    @api.put("/schedules/{schedule_id}")
    def update_schedule(schedule_id: str, body: ScheduleUpdateIn):
        _a2a_readonly_schedule(schedule_id, disable_only=True, body=body)
        row = sched.set_schedule(db, schedule_id, body.enabled, body.prompt)
        if row is None:
            raise HTTPException(404, "schedule not found")
        return {"ok": True, "item": row}

    @api.delete("/schedules/{schedule_id}")
    def remove_schedule(schedule_id: str):
        if not sched.delete_schedule(db, schedule_id):
            raise HTTPException(404, "schedule not found")
        return {"ok": True}

    # -- activity (ADR 0034): what hangs on this conversation --------------------
    @api.get("/sessions/{session_id}/activity")
    def session_activity(session_id: str):
        _session(session_id)
        return activity.snapshot(db, state.tasks, session_id)

    @api.get("/sessions/{session_id}/shells/{bg_id}")
    def session_shell(session_id: str, bg_id: str):
        """One background shell with the tail of its output. Read-only: the
        model's own incremental query is not disturbed."""
        _session(session_id)
        info = bgshell.peek(session_id, bg_id)
        if info is None:
            raise HTTPException(404, "background shell not found")
        return info

    @api.post("/sessions/{session_id}/shells/{bg_id}/kill")
    async def kill_session_shell(session_id: str, bg_id: str):
        _session(session_id)
        info = await bgshell.kill(session_id, bg_id)
        if info is None:
            raise HTTPException(404, "background shell not found")
        return {"ok": True, "item": info}

    @api.delete("/sessions/{session_id}")
    async def delete_session(session_id: str):
        """Soft-delete: the session goes to the recycle bin, from where the
        panel can restore it."""
        session = _session(session_id)
        if session["source"] == TEAM_SOURCE:
            # agent 团队（ADR 0121）：删群级联删全部成员会话；
            # 群时间线行不删——回收站恢复后消息还在，彻底删除时才清。
            for member in db.team_members(session_id):
                await state.tasks.delete_session(member["id"])
        await state.tasks.delete_session(session_id)
        # The next message of its outside conversation starts a new session (ADR 0057).
        state.integrations.forget_session(session_id)
        # When no other live conversation works in the same repository, its
        # project MCP servers have no user left and their connections close.
        if state.project_mcp is not None:
            root = project_mcp.repo_root(session["cwd"])
            others = [s["cwd"] for s in db.all(
                "SELECT cwd FROM sessions WHERE deleted_at IS NULL AND id != ?", (session_id,))
                if project_mcp.repo_root(s["cwd"]) == root]
            if not others:
                try:
                    await state.project_mcp.release(root)
                except Exception:
                    pass
        return {"ok": True}

    @api.post("/sessions/{session_id}/restore")
    def restore_session(session_id: str):
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        db.restore_session(session_id)
        if session["source"] == TEAM_SOURCE:
            # agent 团队（ADR 0121）：群回回收站时成员跟着回。
            for member in db.team_members(session_id):
                db.restore_session(member["id"])
        return {"ok": True}

    @api.delete("/trash/{session_id}")
    async def purge_session(session_id: str):
        """Remove a session from the recycle bin for good: its tasks and
        traces go with it. Only sessions already in the bin can be purged."""
        session = db.get_session(session_id)
        if not session or not session["deleted_at"]:
            raise HTTPException(404, "session not in the recycle bin")
        if session["source"] == TEAM_SOURCE:
            # agent 团队（ADR 0121）：彻底删群时成员会话与群时间线一起清。
            for member in db.team_members(session_id):
                db.purge_session(member["id"])
            db.purge_team_messages(session_id)
        await state.tasks.delete_session(session_id)
        db.purge_session(session_id)
        return {"ok": True}

    # -- archives (ADR 0067) -------------------------------------------------
    # Read-only: the panel lists what the hard deletions kept, the retention
    # clears the expired ones; there is no manual delete and no restore.
    @api.get("/archives")
    def list_archives(limit: int = 20, offset: int = 0):
        return {"total": db.count_archived(), "items": db.list_archived(limit, offset)}

    @api.get("/archives/{session_id}")
    def get_archive(session_id: str):
        row = db.get_archived(session_id)
        if row is None:
            raise HTTPException(404, "archive not found")
        return row

    def _check_images(session_id: str, ids: list[str]) -> list[str]:
        """The rules a message with images has to pass before it is queued (ADR 0053):
        at most five known images, the session's image switch on, and a model
        that takes images to answer it — the pinned one, or any enabled one."""
        session = db.get_session(session_id)
        if not session or session["deleted_at"]:
            raise HTTPException(404, "session not found")
        ids = list(dict.fromkeys(ids))
        if len(ids) > attachments.MAX_PER_MESSAGE:
            raise HTTPException(400, f"a message may carry at most {attachments.MAX_PER_MESSAGE} images")
        for image_id in ids:
            if state.agent.store.get(image_id) is None:
                raise HTTPException(400, f"image {image_id} is not known or has expired; add it again")
        if not session_options(session).get("vision"):
            raise HTTPException(400, "images are off in this session: turn on its image switch first")
        if session["model_id"]:
            model = db.get_model(int(session["model_id"]))
            if model is not None and not model.get("vision"):
                raise HTTPException(400, f"the pinned model {model_label(model)} does not take images")
        elif not state.scheduler.has_vision():
            raise HTTPException(400, "no enabled model takes images: tick \"takes images\" on a model first")
        return ids

    def _not_integration(session: dict | None) -> None:
        """An integration session only shows in the panel (ADR 0057): its
        messages come through the integration API and its settings from the
        integration settings."""
        if session and session.get("ext_source"):
            raise HTTPException(409, "this is an integration session: it takes messages only through "
                                     "the integration API and follows the integration settings")

    @api.post("/sessions/{session_id}/messages")
    async def send_message(session_id: str, request: Request, body: MessageIn):
        _session_writable(session_id)
        session = db.get_session(session_id)
        _not_integration(session)
        shared_files = getattr(body, "shared_files", None) or []
        if not body.text.strip():
            if body.attachments or shared_files:
                raise HTTPException(400, "a message with files needs text too")
            raise HTTPException(400, "the message is empty")
        base = shared.shared_dir(db, session_id)
        non_team_remote = None
        if not (session and session["source"] == TEAM_SOURCE):
            non_team_remote = remote_agent.session_remote_agent(db, session)
            if non_team_remote is not None:
                # Remote A2A agents take text only (ADR 0149 §4).
                if body.attachments or shared_files:
                    raise HTTPException(400, "远程 A2A Agent 会话只收文字，不能发送图片或共享文件")
                if remote_agent.FILE_REF_RE.search(body.text):
                    raise HTTPException(400, remote_agent.FILE_REF_ERROR)
        if shared_files:
            _uploadable_session(session_id)
        uploads = []
        if shared_files:
            for rel in shared_files:
                f = base / str(rel)
                if not rel or not f.is_file() or not f.resolve().is_relative_to(base.resolve()):
                    raise HTTPException(400, f"共享文件不存在：{rel}")
                uploads.append({"path": str(rel), "size": f.stat().st_size})
        text = shared.attach_uploaded(body.text.strip(), uploads, base) if uploads else body.text.strip()
        # The delivered text (with <uploaded_files>) is what TaskManager.send
        # parses mentions from: validate the delivered member on the same text.
        remote_row = non_team_remote
        if session and session["source"] == TEAM_SOURCE:
            members = team_member_names(db, session_id, db.team_members(session_id, deleted=False))
            general = next((m for m in members if not m["agent"]), None)
            mentions = parse_mentions(text, members)
            target = next((m for m in members if m["agent"] == mentions[0]), None) if mentions else general
            target_session = db.get_session(target["id"]) if target and target.get("id") else None
            remote_row = remote_agent.session_remote_agent(db, target_session)
        if remote_row is not None:
            if body.attachments or shared_files:
                raise HTTPException(400, "远程 A2A Agent 会话只收文字，不能发送图片或共享文件")
            if remote_agent.FILE_REF_RE.search(text):
                raise HTTPException(400, remote_agent.FILE_REF_ERROR)
        via_panel = body.caller.strip() == "panel" and bool(request.headers.get("origin"))
        if session and session["source"] == TEAM_SOURCE:
            # agent 团队（ADR 0121）：路由、接力与时间线落库都在 TaskManager.send
            # 里做（定时任务与回送同一条路）；这里只做图片的会话级校验。
            general = next((m for m in db.team_members(session_id, deleted=False) if not m["agent"]), None)
            ids = _check_images(general["id"], body.attachments) if body.attachments else []
            task_id = state.tasks.send(session_id, text, caller=body.caller.strip() or "panel",
                                       interrupt=body.interrupt, attachments=ids,
                                       meta={**({"uploads": uploads} if uploads else {}), **({"via": "panel"} if via_panel else {})} or None)
            return {"task_id": task_id, "is_team": True, "waiting": state.tasks.is_waiting(task_id)}
        ids = _check_images(session_id, body.attachments) if body.attachments else []
        try:
            task_id = state.tasks.send(session_id, text, caller=body.caller.strip() or "panel",
                                       interrupt=body.interrupt, attachments=ids,
                                       meta={**({"uploads": uploads} if uploads else {}), **({"via": "panel"} if via_panel else {})} or None)
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        # A person's message clears any mark, follow-up and in progress too; a
        # scheduled message (which does not come this way) leaves those (ADR 0056).
        db.clear_flag(session_id)
        # waiting: an earlier turn is still going, so this message starts when that one ends
        return {"task_id": task_id, "waiting": state.tasks.is_waiting(task_id)}

    @api.get("/sessions/{session_id}/team-messages")
    def list_team_messages(session_id: str, after: int = 0):
        """群时间线（ADR 0121）：建群以来的用户消息与成员回复，after 之后增量。"""
        session = db.get_session(session_id)
        if not session or session["deleted_at"] or session["source"] != TEAM_SOURCE:
            raise HTTPException(404, "session not found")
        return {"items": db.list_team_messages(session_id, after=after),
                "summary": db.team_summary_info(session_id)}

    @api.get("/sessions/{session_id}/team-members")
    def list_team_members(session_id: str):
        """群成员（ADR 0121）：通用 agent（agent=''）排第一，每个成员带 agent brief。"""
        session = db.get_session(session_id)
        if not session or session["deleted_at"] or session["source"] != TEAM_SOURCE:
            raise HTTPException(404, "session not found")
        cwd = session["cwd"]
        cache: dict = {}
        items = []
        for member in db.team_members(session_id, deleted=False):
            brief = ({"name": "", "icon": "🤖", "status": "ok", "error": "", "description": "通用成员",
                      "computer": None}
                     if not member["agent"] else _agent_brief(cwd, member["agent"], cache))
            items.append({"session_id": member["id"], "agent": member["agent"],
                          "team_id": session_id, **brief,
                          "computer": brief.get("computer") or _binding_for_agent(cwd, member["agent"])})
        return {"items": items}

    def _team_session(session_id: str) -> dict:
        session = db.get_session(session_id)
        if not session or session["deleted_at"] or session["source"] != TEAM_SOURCE:
            raise HTTPException(404, "team session not found")
        return session

    @api.post("/sessions/{session_id}/team-stop")
    async def stop_team(session_id: str):
        """群顶停止（票 06）：停掉整个群在跑与排队的成员轮，清空接力 job。"""
        _team_session(session_id)
        return state.tasks.team_stop(session_id)

    @api.get("/sessions/{session_id}/team-queue")
    def list_team_queue(session_id: str):
        """待处理群消息（票 06）：群视图输入框上方那张列表的取数口。"""
        _team_session(session_id)
        return {"items": _team_pending(session_id)}

    @api.post("/sessions/{session_id}/team-messages/{message_id}/withdraw")
    async def withdraw_team_message(session_id: str, message_id: int):
        """撤回一条群消息：删掉它及直接派生的群行、停掉它派出的轮、删它的 job。"""
        _team_session(session_id)
        result = state.tasks.team_withdraw_message(session_id, message_id)
        if result is None:
            raise HTTPException(404, "team message not found")
        return result

    @api.post("/sessions/{session_id}/team-messages/{message_id}/interject")
    async def interject_team_message(session_id: str, message_id: int):
        """让一条待处理群消息立即开跑（ADR 0036：压缩中不能插话）。"""
        _team_session(session_id)
        try:
            result = state.tasks.team_interject_message(session_id, message_id)
        except TurnNotInterruptible as e:
            raise HTTPException(409, str(e)) from e
        if result is None:
            raise HTTPException(409, "this message is already running or finished")
        return result

    @api.get("/sessions/{session_id}/team-stream")
    def stream_team_messages(session_id: str, after: int = 0, limit: int = 500):
        """群事件流（ADR 0121，票 05）：backlog = 群时间线行（按页，最多 limit 条）+
        成员运行状态快照，caught_up 之后实时推新行、成员状态变化与正在流式的回复
        增量。群容器专用；GET team-messages 仍在，作为不跟流时的取数口。"""
        session = db.get_session(session_id)
        if not session or session["deleted_at"] or session["source"] != TEAM_SOURCE:
            raise HTTPException(404, "session not found")
        return _team_sse(session_id, max(0, int(after)), max(1, min(int(limit), 500)))

    # -- images (ADR 0053) ----------------------------------------------------
    @api.post("/attachments")
    async def upload_attachment(file: UploadFile = File(...),
                                form_session: str = Form("", alias="session_id"),
                                query_session: str = Query("", alias="session_id")):
        """One image, already shrunk by the client: kept by content, its id is
        the file name. A write like any other: it needs an access token."""
        sid = form_session or query_session
        if sid:
            upload_session = db.get_session(sid)
            if (upload_session and not upload_session["deleted_at"]
                    and remote_agent.session_remote_agent(db, upload_session) is not None):
                raise HTTPException(409, "远程 A2A Agent 会话只收文字，不能上传图片")
        data = await file.read(attachments.MAX_BYTES + 1)
        try:
            row = await asyncio.to_thread(state.agent.store.save, data)
        except attachments.ImageError as e:
            raise HTTPException(e.status, str(e)) from None
        return {"id": row["id"], "mime": row["mime"], "width": row["width"], "height": row["height"],
                "bytes": row["bytes"]}

    @api.get("/attachments/{image_id}")
    def get_attachment(image_id: str):
        """The image itself, for the panel's thumbnails. A read: no token."""
        row = state.agent.store.get(image_id)
        if row is None:
            raise HTTPException(404, "image not found")
        return FileResponse(state.agent.store.path(image_id), media_type=row["mime"],
                            headers={"Cache-Control": "private, max-age=86400, immutable"})

    # -- 上传的文件（spec 0103）：与图片附件同一节，写操作都要令牌 ------------------
    @api.post("/files")
    async def upload_file(file: UploadFile = File(...), form_session: str = Form("", alias="session_id"),
                          query_session: str = Query("", alias="session_id")):
        """浏览器拿不到本地路径时的兜底：收任意单文件，按内容只存一份，
        记下原名、字节数和它挂在哪个会话名下；没有下载或预览接口。"""
        session_id = form_session or query_session
        session = db.get_session(session_id)
        # 回收站里和没这个会话都不能挂文件：否则保留期清理看不到它。
        if not session or session["deleted_at"]:
            raise HTTPException(404, "session not found")
        if remote_agent.session_remote_agent(db, session) is not None:
            raise HTTPException(409, "远程 A2A Agent 会话只收文字，不能上传文件")
        data = await file.read(files.MAX_BYTES + 1)
        store = files.Store(db)
        try:
            row = await asyncio.to_thread(store.save, data, file.filename or "", session_id)
        except files.FileError as e:
            raise HTTPException(e.status, str(e)) from None
        return {"id": row["id"], "path": str(store.path(row["id"])), "name": row["name"],
                "bytes": row["bytes"], "session_id": session_id}

    # -- 语音输入的本机识别（ADR 0060） -------------------------------------------
    @api.post("/asr")
    async def recognize_speech(file: UploadFile = File(...)):
        """上传一段 WAV，返回识别出的文字；录音识别完就丢，不保存。写操作，要令牌。"""
        data = await file.read(asr.MAX_BYTES + 1)
        try:
            text = await state.asr.transcribe(data)
        except asr.AsrError as e:
            raise HTTPException(400, str(e)) from None
        return {"text": text}

    @api.post("/asr/warm")
    def warm_speech():
        """录音一开始就预热识别器，把加载时间藏在说话的那几秒里。"""
        return {"warming": state.asr.warm(), "asr": state.asr.status()}

    @api.post("/asr/download")
    def download_speech_model():
        """面板上的「重试」：模型不在、也没在下载时重新开始后台下载。"""
        return {"started": state.asr.start_download(), "asr": state.asr.status()}

    @api.post("/sessions/{session_id}/compact")
    async def compact_session(session_id: str, body: CompactIn | None = None):
        """Replace the session's history by a progress summary. It is a turn of
        the session: it waits behind a turn in progress and shows in the trace."""
        body = body or CompactIn()
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        _not_integration(session)
        if remote_agent.session_remote_agent(db, session) is not None:
            raise HTTPException(400, "远程 A2A Agent 会话不支持压缩（上下文在远端）")
        if json.loads(session["messages"]) == [] and not db.one(
                "SELECT 1 AS x FROM tasks WHERE session_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (session_id,)):
            raise HTTPException(409, "nothing to compact: this session has no history yet")
        task_id = state.tasks.compact(session_id, body.instructions.strip(), caller=body.caller.strip() or "panel")
        return {"task_id": task_id, "waiting": state.tasks.is_waiting(task_id)}

    @api.get("/sessions/{session_id}/stream")
    def stream_session(session_id: str, request: Request, after: int = 0, limit: int = 500,
                       shared_links: bool = False):
        _session(session_id)
        _sid, base, on = _shared_links_ctx(request, shared_links)
        share_id = _share_id_for_session(session_id) if access.panel_token(db, request.headers) else ""
        return _sse(session_id, db.list_session_events(session_id, after, limit),
                    shared_links=on, share_id=share_id, base=base)

    # -- 接入会话查看器按页取轮次概要（ADR 0069） ------------------------------
    def _turn_brief(row: dict, counts: dict, *, share_id: str = "", base: str = "") -> dict:
        """一轮收起时要显示的东西：消息、状态、时间、模型、步数与工具调用数、
        成功时的最终结果、失败原因、轮换与压缩次数；压缩轮另带压缩前后的 token 数。
        进展详情（事件）不在这里，展开时另取。"""
        compact = row["mode"] == "compact"
        brief = {k: row[k] for k in ("id", "mode", "status", "instruction", "created_at", "started_at",
                                     "finished_at", "rounds", "tool_calls", "error",
                                     "context_tokens", "context_window")}
        brief["models"] = json.loads(row["models"])
        brief["attachments"] = _attachments_out(row.get("attachments"))
        brief["shared_files"] = json.loads(row.get("shared_files") or "[]")
        brief["uploads"] = (json.loads(row.get("meta") or "{}") or {}).get("uploads", [])
        # 成功结果、超限结论和生成的结论都能在收起的轮次下直接看到，状态一律是库里的原状态
        # （ADR 0103）；压缩轮的结果是进展摘要，展开后能看到
        brief["result"] = row["result"] if (row.get("result") and not compact) else None
        if share_id and base and brief["result"] and brief["shared_files"]:
            brief["result"] = _rewrite_result(brief["result"], brief["shared_files"], share_id, base)
        brief["switches"] = counts.get("switches", 0)
        # 压缩轮自己的那次压缩不算「这一轮里自动压缩过」
        brief["compactions"] = 0 if compact else counts.get("compactions", 0)
        if compact:
            brief["compaction"] = counts.get("compaction")
        if row["status"] == "queued" and row["id"] in state.tasks.queue:
            brief["queue_position"] = list(state.tasks.queue).index(row["id"]) + 1
        return brief

    @api.get("/sessions/{session_id}/turns")
    def list_turns(session_id: str, request: Request, before: str = "", limit: int = 50,
                   start: str = Query("", alias="from"), shared_links: bool = False):
        """按页取会话的轮次概要，从旧到新：不带游标是最近 `limit` 轮，`before` 往前翻页，
        `from` 取某一轮和之后的全部（实时补拉）。`last_event_id` 是订阅事件流的起点。"""
        # 先读事件编号再取轮次：两次读取之间写入的事件会由事件流补上，不会漏
        last_event_id = db.latest_event_id()
        session = db.get_session(session_id)
        if not session or session["deleted_at"]:
            raise HTTPException(404, "session not found")
        got = db.list_turns(session_id, before=before.strip(), start=start.strip(), limit=limit)
        if got is None:
            raise HTTPException(404, "turn not found in this session")
        rows, remaining = got
        counts = db.turn_event_counts([r["id"] for r in rows])
        _sid, base, on = _shared_links_ctx(request, shared_links)
        share_id = _share_id_for_session(session_id) if access.panel_token(db, request.headers) else ""
        return {
            "items": [_turn_brief(r, counts.get(r["id"], {}), share_id=share_id if on else "", base=base)
                       for r in rows],
            "remaining": remaining,
            "last_event_id": last_event_id,
            "session": {**{k: session[k] for k in ("id", "title", "cwd", "source", "ext_source")},
                        "share_id": share_id},
        }

    # -- choosing a working directory --------------------------------------------
    @api.get("/fs/dirs")
    def list_dirs(path: str = ""):
        """Sub-directories of `path` for the working-directory picker. An empty
        path means the home directory; on Windows the path "/" lists the drives."""
        if os.name == "nt" and path == "/":
            drives = [f"{c}:\\" for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{c}:\\")]
            return {"path": "/", "parent": None, "dirs": [{"name": d, "path": d} for d in drives]}
        full = os.path.abspath(os.path.expanduser(path or "~"))
        if not os.path.isdir(full):
            raise HTTPException(400, f"not a directory: {full}")
        try:
            names = sorted((e.name for e in os.scandir(full) if e.is_dir()), key=str.lower)
        except OSError as e:
            raise HTTPException(400, f"cannot list {full}: {e.strerror or e}") from e
        parent = os.path.dirname(full)
        if parent == full:  # a root: on Windows go up to the drive list
            parent = "/" if os.name == "nt" else None
        return {"path": full, "parent": parent,
                "dirs": [{"name": n, "path": os.path.join(full, n)} for n in names]}

    @api.get("/fs/recent")
    def recent_dirs():
        # A2A 工作目录不进「最近用过的目录」（spec §3.3）：通用 Agent 任务是
        # source='a2a'，自定义 Agent 会话是 caller 以 a2a: 开头的对话；远程 A2A
        # 团队成员的会话目录同理不列。
        rows = db.all(
            "SELECT cwd, MAX(updated_at) AS t FROM sessions WHERE deleted_at IS NULL "
            "AND source != 'a2a' AND NOT (source = 'chat' AND caller LIKE 'a2a:%') "
            "AND NOT (team_id != '' AND agent != '' AND EXISTS ("
            "SELECT 1 FROM remote_agents r WHERE lower(r.name) = lower(sessions.agent))) "
            "GROUP BY cwd ORDER BY t DESC LIMIT 8")
        return [r["cwd"] for r in rows if os.path.isdir(r["cwd"])]

    # -- memory (ADR 0054) ---------------------------------------------
    # The memory DB's entries, for the panel's Memory page.
    # Reads are open like every other read; writes need the access token
    # (the middleware).
    mem = state.agent.memory

    def _entries_out(rows: list[dict]) -> list[dict]:
        """Each entry with its session's title, source and
        whether that session is still there (out of the trash), so the panel
        links it or says it is gone. An entry written by an AgentTask belongs
        to that task's own session, which the chat view does not open:
        `task_id` names the task to link to instead."""
        ids = sorted({r["session_id"] for r in rows if r.get("session_id")})
        sessions, tasks = {}, {}
        if ids:
            marks = ", ".join("?" * len(ids))
            sessions = {r["id"]: r for r in db.all(
                f"SELECT id, title, source, deleted_at FROM sessions WHERE id IN ({marks})", ids)}
            tasks = {r["session_id"]: r["id"] for r in db.all(
                f"SELECT session_id, id FROM tasks WHERE session_id IN ({marks}) ORDER BY created_at DESC", ids)}
        out = []
        for r in rows:
            found = sessions.get(r.get("session_id") or "") or {}
            source = found.get("source") or ""
            out.append({**r, "session_title": found.get("title") or "", "session_source": source,
                        "session_exists": bool(found and found.get("deleted_at") is None),
                        "task_id": tasks.get(r.get("session_id")) if found and source != "chat" else None})
        return out

    @api.get("/memory/info")
    def memory_info():
        return mem.info()

    @api.get("/memory/entries")
    def list_memory_entries(q: str = "", folder_name: str = "", session_id: str = "", limit: int = 50, offset: int = 0):
        try:
            total, rows = mem.search(q, folder_name, session_id, max(1, min(limit, 200)), max(0, offset))
        except MemoryInputError as e:
            raise HTTPException(400, str(e))
        return {"total": total, "items": _entries_out(rows), "folder_names": mem.folder_names()}

    @api.post("/memory/entries")
    def create_memory_entry(body: MemoryEntryIn):
        try:
            row = mem.create(body.content, body.keywords, body.folder_name)
        except MemoryInputError as e:
            raise HTTPException(400, str(e))
        return _entries_out([row])[0]

    @api.put("/memory/entries/{entry_id}")
    def update_memory_entry(entry_id: int, body: MemoryEntryIn):
        if mem.get(entry_id) is None:
            raise HTTPException(404, f"no memory entry #{entry_id}")
        try:
            row = mem.update(entry_id, body.content, body.keywords, body.folder_name)
        except MemoryInputError as e:
            raise HTTPException(400, str(e))
        return _entries_out([row])[0]

    @api.post("/memory/entries/delete")
    def delete_memory_entries(body: MemoryDeleteIn):
        return {"deleted": len(mem.delete(body.ids))}

    # -- operation guidance (ADR 0110) ---------------------------------------
    # The standing instructions injected into the prompt, another kind of
    # memory under the same switch. The model only adds entries (a full list
    # evicts the smallest id itself); here the panel gets all three, delete
    # and edit included.
    @api.get("/memory/guidance")
    def list_guidance():
        return {"items": mem.guidance_list(), "updated_at": mem.guidance_rev(),
                "max_entries": GUIDANCE_MAX_ENTRIES, "max_chars": GUIDANCE_MAX_CHARS}

    @api.post("/memory/guidance")
    def create_guidance(body: GuidanceIn):
        try:
            return mem.guidance_add(body.text)
        except MemoryInputError as e:
            raise HTTPException(400, str(e))

    @api.put("/memory/guidance/{guidance_id}")
    def update_guidance(guidance_id: int, body: GuidanceIn):
        if mem.guidance_get(guidance_id) is None:
            raise HTTPException(404, f"no guidance entry #{guidance_id}")
        try:
            return mem.guidance_update(guidance_id, body.text)
        except MemoryInputError as e:
            raise HTTPException(400, str(e))

    @api.post("/memory/guidance/delete")
    def delete_guidance_entries(body: MemoryDeleteIn):
        return {"deleted": len(mem.guidance_delete(body.ids))}

    # -- tasks ---------------------------------------------------------------
    # The panel lists and filters tasks by their stored status: a generated
    # conclusion never changes it and has no status of its own (ADR 0101, 0103).

    @api.get("/tasks")
    def list_tasks(status: str = "", q: str = "", limit: int = 50, offset: int = 0):
        """Tasks submitted over MCP. Chat turns are tasks too, but they are shown in their sessions.

        Every AgentTask runs under the General agent (ADR 0133): there is no
        agent filter or agent column on this list. Remote computer tasks are
        listed too, even when their mode is chat (ADR 0130 §4); they are the
        audit record of what ran on this node."""
        where, params = ["(t.mode = 'task' OR s.source = 'computer')"], []
        if status:
            where.append("t.status = ?")
            params.append(status)
        for word in q.split():  # every word must appear somewhere in the task
            where.append("(t.instruction LIKE ? OR t.id LIKE ? OR t.caller LIKE ? OR t.cwd LIKE ? "
                         "OR IFNULL(t.result, '') LIKE ? OR IFNULL(t.error, '') LIKE ?)")
            params += [f"%{word}%"] * 6
        clause = "WHERE " + " AND ".join(where)
        total = db.one(
            f"SELECT COUNT(*) AS n FROM tasks t LEFT JOIN sessions s ON s.id = t.session_id {clause}",
            params)["n"]
        rows = db.all(
            f"SELECT t.id, substr(t.instruction, 1, 300) AS instruction, t.cwd, t.caller, t.status, t.created_at, "
            f"t.started_at, t.finished_at, t.models, t.rounds, t.tool_calls, t.prompt_tokens, t.completion_tokens, "
            f"t.timeout_s, t.gen_ms, t.context_tokens, t.context_window, t.meta "
            f"FROM tasks t LEFT JOIN sessions s ON s.id = t.session_id {clause} "
            f"ORDER BY t.created_at DESC LIMIT ? OFFSET ?",
            [*params, max(1, min(limit, 200)), max(0, offset)],
        )
        for r in rows:
            r["models"] = json.loads(r["models"])
            _decorate_task_view(r)
        counts = {r["status"]: r["n"] for r in db.all(
            "SELECT t.status, COUNT(*) AS n FROM tasks t LEFT JOIN sessions s ON s.id = t.session_id "
            "WHERE (t.mode = 'task' OR s.source = 'computer') GROUP BY t.status")}
        return {"total": total, "items": rows, "counts": counts,
                "default_timeout_s": db.get_setting("task_timeout_s")}

    def _stats_payload(start: str = "", end: str = "", model: str = "", date: str = "") -> dict:
        """Model usage by date, by model, and by both, with the totals. A `date`
        stands for that whole day on its own."""
        if date:
            start = end = date
        currency = prices.currency(db)
        try:
            # one pass for the three groupings; costs in the chosen currency,
            # each day at its own price and dollar rate (ADR 0105)
            views = db.stats_views(start or None, end or None, model or None, currency)
        except ValueError as e:
            raise HTTPException(400, f"bad date filter: {e}") from e
        items = views["items"]
        total = {key: sum(r[key] for r in items)
                 for key in ("prompt_tokens", "completion_tokens", "total_tokens", "calls",
                             "gen_ms", "timed_tokens", "exchanges", "cached_tokens")}
        # the estimated bill: None when nothing in range has a price
        costs = [r["cost"] for r in items if r["cost"] is not None]
        total["cost"] = sum(costs) if costs else None
        return {**views, "total": total, "currency": currency}

    @api.post("/stats/provider-costs")
    async def sync_provider_costs():
        """Read Magpie's request log now (ADR 0105), as the stats page's refresh
        does; the service also reads it every few minutes on its own. A long
        first read is not waited for past a few seconds: it carries on in the
        background, and the page shows what is in so far (`done` false)."""
        job = asyncio.ensure_future(state.magpie.sync_now())
        try:
            return {"rows": await asyncio.wait_for(asyncio.shield(job), PROVIDER_COSTS_WAIT_S), "done": True}
        except asyncio.TimeoutError:
            job.add_done_callback(lambda j: j.cancelled() or j.exception())  # retrieved: no warning
            return {"rows": 0, "done": False}

    @api.get("/stats")
    @api.get("/usage")
    def get_stats(start: str = "", end: str = "", model: str = "", date: str = ""):
        return _stats_payload(start, end, model, date)

    @api.get("/stats/{date}")
    @api.get("/usage/{date}")
    def get_stats_date(date: str, model: str = ""):
        return _stats_payload(date=date, model=model)

    @api.get("/tasks/prompt-preview")
    def task_prompt_preview():
        """The prompt an AgentTask would get under the settings of right now,
        with what the caller decides left as variables (ADR 0033, 0035)."""
        out = state.agent.preview_task()
        out["user_message"] = "{instruction}"
        out["prerequisites"] = prerequisite_results([("{index}", "{receipt}", "{prerequisite_result}")]).lstrip("\n")
        out["variables"] += ["{instruction}", "{index}", "{receipt}", "{prerequisite_result}"]
        return out

    @api.post("/tasks")
    async def create_task(body: TaskIn):
        """A task created in the panel: same thing as an MCP submit, by a person.
        Every AgentTask uses the General agent (ADR 0133), so `timeout_s` is
        always applied (never ignored for an agent)."""
        instruction = body.instruction.strip()
        cwd = os.path.abspath(os.path.expanduser(local_cwd(body.cwd.strip()))) if body.cwd.strip() else ""
        if not instruction:
            raise HTTPException(400, "the instruction is empty")
        if not os.path.isdir(cwd):
            raise HTTPException(400, f"not a directory: {cwd or '(empty)'}")
        timeout_s = body.timeout_s
        if timeout_s is not None and timeout_s <= 0:
            raise HTTPException(400, "the time limit must be greater than 0")
        if body.model_id is not None and (body.model_id <= 0 or not db.get_model(body.model_id)):
            raise HTTPException(400, "unknown model")
        if body.max_steps is not None and body.max_steps < 0:
            raise HTTPException(400, "the step limit must be 0 or more")
        threshold = body.compaction_threshold
        if threshold is not None and not COMPACTION_THRESHOLD_MIN <= threshold <= COMPACTION_THRESHOLD_MAX:
            raise HTTPException(400, f"the compaction threshold must be between "
                                     f"{COMPACTION_THRESHOLD_MIN} and {COMPACTION_THRESHOLD_MAX}")
        computer = str(body.computer or "").strip()
        if computer:
            problem = computers.computer_id_problem(computer)
            if problem:
                raise HTTPException(400, problem)
        return {"id": state.tasks.submit(instruction, cwd, "panel", timeout_s, source="panel",
                                        model_id=body.model_id, max_steps=body.max_steps,
                                        compaction_threshold=threshold, computer=computer)}

    def _task_meta_of(task: dict) -> dict:
        try:
            meta = json.loads(task.get("meta") or "{}")
            return meta if isinstance(meta, dict) else {}
        except (TypeError, ValueError):
            return {}

    def _decorate_task_view(task: dict) -> dict:
        """Add the computer view and returned-output download links (ADR 0130)."""
        meta = _task_meta_of(task)
        # 合并轮（ADR 0138）：把 meta.merged_from 解析成结构化字段给前端，
        # 缺失或坏数据给 []，前端不再自己 parse meta 字符串。
        required = ("index", "id", "caller", "created_at", "text")
        raw = meta.get("merged_from")
        entries = raw if isinstance(raw, list) else []
        task["merged_from"] = [dict(e) for e in entries
                               if isinstance(e, dict) and all(k in e for k in required)]
        task["computer"] = computers.task_computer_view(db, meta)
        task["remote_task_id"] = str(meta.get("remote_task_id") or "")
        task["computer_hop"] = int(meta.get("computer_hop") or 0)
        task["computer_error_code"] = str(meta.get("computer_error_code") or "")
        task["computer_stats"] = meta.get("computer_stats") if isinstance(meta.get("computer_stats"), dict) else None
        task["computer_remote"] = bool(meta.get("computer_remote"))
        task["computer_origin"] = meta.get("computer_origin") if isinstance(meta.get("computer_origin"), dict) else None
        task["computer_warnings"] = meta.get("computer_warnings") if isinstance(meta.get("computer_warnings"), list) else []
        outputs = []
        for item in meta.get("computer_outputs") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            outputs.append({**item, "name": name,
                            "url": f"/api/tasks/{quote(task['id'])}/computer-outputs/{quote(name)}"})
        task["computer_outputs"] = outputs
        return task

    def _task(task_id: str) -> dict:
        task = state.tasks.get(task_id)
        if not task:
            raise HTTPException(404, "task not found")
        task["models"] = json.loads(task["models"])
        task["attachments"] = _attachments_out(task.get("attachments"))  # as the session detail gives them
        task["agent"] = task.get("agent") or ""
        _decorate_task_view(task)
        return task

    @api.get("/tasks/{task_id}")
    def get_task(task_id: str, request: Request, shared_links: bool = False):
        out = _task(task_id)
        _sid, base, on = _shared_links_ctx(request, shared_links)
        share_id = (_share_id_for_session(out["session_id"]) if out.get("session_id") else "") \
            if access.panel_token(db, request.headers) else ""
        out["share_id"] = share_id
        if on and share_id and base and out.get("result"):
            try:
                refs = json.loads(out.get("shared_files") or "[]")
            except (TypeError, ValueError):
                refs = []
            out["result"] = _rewrite_result(out["result"], refs, share_id, base)
        return out

    @api.get("/tasks/{task_id}/computer-outputs/{path:path}")
    def get_task_computer_output(task_id: str, path: str):
        task = db.get_task(task_id)
        if task is None:
            raise HTTPException(404, "task not found")
        meta = _task_meta_of(task)
        computer_id = str(meta.get("computer_id") or "")
        if not computer_id:
            raise HTTPException(404, "task has no returned computer outputs")
        try:
            file = computers.resolve_output(db, computer_id, task_id, path)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if file is None:
            raise HTTPException(404, "computer output not found")
        return FileResponse(str(file), filename=Path(path).name)

    @api.get("/tasks/{task_id}/events")
    def get_events(task_id: str, after: int = 0):
        _task(task_id)
        return db.list_events(task_id, after)

    @api.delete("/tasks/{task_id}")
    async def withdraw_task(task_id: str):
        """Take back a chat message that has not started yet; it is removed."""
        _task(task_id)
        _a2a_readonly_task(task_id)
        task = state.tasks.withdraw(task_id)
        if task is None:
            raise HTTPException(409, "only a chat message that has not started can be taken back")
        return {"ok": True, "text": task["instruction"]}

    @api.post("/tasks/{task_id}/interrupt")
    async def interrupt_task(task_id: str):
        """Let a waiting chat message cut in: the turn in progress is stopped
        and this message starts next, ahead of the others waiting (ADR 0036)."""
        _task(task_id)
        try:
            state.tasks.interrupt(task_id)
        except TurnNotInterruptible as e:
            raise HTTPException(409, str(e)) from e
        return {"ok": True}

    @api.post("/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str):
        _task(task_id)
        state.tasks.cancel(task_id)
        return {"ok": True}

    @api.post("/tasks/{task_id}/model")
    async def switch_task_model(task_id: str, body: TaskModelIn):
        """Switch a queued or running AgentTask to another model (ADR 0132)."""
        task = _task(task_id)
        if (task.get("mode") or "task") != "task":
            raise HTTPException(409, "only an AgentTask can switch its model")
        if task["status"] not in ("queued", "running"):
            raise HTTPException(409, "only a queued or running AgentTask can switch its model")
        model = db.get_model(body.model_id)
        if model is None:
            raise HTTPException(404, "model not found")
        if not model["enabled"] or not model["provider_enabled"]:
            raise HTTPException(400, "the model is disabled")
        db.update_session(task["session_id"], model_id=model["id"], auto_order=None)
        if task["status"] == "running":
            state.agent.request_model_switch(task_id, model["id"])
        return {"ok": True, "model_id": model["id"], "model": model_label(model)}

    def _live_receipts(key: str) -> list[tuple[str, str]]:
        """这个流键下正在 running 的任务（任务 id, 会话 id）：任务流看自己，
        会话流看该会话的在跑轮，全局流（'*'）不带快照。"""
        if key == "*":
            return []
        task = db.get_task(key)
        if task is not None:
            return [(key, task["session_id"])] if task["status"] == "running" else []
        rows = db.all("SELECT id, session_id FROM tasks WHERE session_id = ? AND status = 'running'",
                      (key,))
        return [(r["id"], r["session_id"]) for r in rows]

    def _team_live_receipts(group_id: str) -> list[tuple[str, str]]:
        rows = db.all(
            "SELECT t.id, t.session_id FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.team_id = ? AND s.deleted_at IS NULL AND t.status = 'running' "
            "ORDER BY t.created_at, t.rowid", (group_id,))
        return [(r["id"], r["session_id"]) for r in rows]

    def _live_delta_events(receipts: list[tuple[str, str]]) -> list[dict]:
        """把正在跑的轮的流式尾巴（思考/回复文字）编成 delta 事件，在 caught_up
        之后补发给新连上的流。先 reset 再全文，重连时替换而不是追加两份。"""
        out = []
        for receipt, session_id in receipts:
            tail = state.tasks.live_stream(receipt)
            if tail is None:
                continue
            base = {"id": None, "task_id": receipt, "session_id": session_id,
                    "ts": time.time(), "type": "delta"}
            out.append({**base, "data": {"kind": "reset", "text": ""}})
            if tail["content"]:
                out.append({**base, "data": {"kind": "content", "text": tail["content"]}})
            if tail["reasoning"]:
                out.append({**base, "data": {"kind": "reasoning", "text": tail["reasoning"]}})
        return out

    def _sse(key: str, backlog: list[dict], *, shared_links: bool = False,
             share_id: str = "", base: str = "") -> StreamingResponse:
        async def gen():
            # 流式尾巴快照要在订阅前同步取：之后到达的 delta 进队列 q，
            # 顺序排在快照之后，不会重复。
            live = _live_delta_events(_live_receipts(key))
            q = state.tasks.subscribe(key)
            try:
                last = 0
                for ev in backlog:
                    last = ev["id"]
                    ev = await _sse_shared(ev, share_id, base)
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                # Marker after the replay: a subscriber that needs the whole
                # history on screen at once (the chat hides it behind a
                # loading state) waits for this before showing anything.
                yield 'data: {"type": "caught_up"}\n\n'
                for ev in live:
                    yield _sse_data(ev)
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    ev = await _sse_shared(ev, share_id, base)
                    if ev["id"] is None:  # streamed text, not stored
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    elif ev["id"] > last:
                        last = ev["id"]
                        yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            finally:
                state.tasks.unsubscribe(key, q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def _sse_shared(ev: dict, share_id: str, base: str) -> dict:
        if not share_id or not base:
            return ev
        data = ev.get("data")
        if not isinstance(data, dict):
            return ev
        if data.get("status") in FINAL_STATUSES and data.get("result"):
            task = db.get_task(data.get("task_id") or data.get("id") or ev.get("task_id") or "")
            if task:
                try:
                    refs = json.loads(task.get("shared_files") or "[]")
                except (TypeError, ValueError):
                    refs = []
                if not refs and task.get("session_id"):
                    # Recognition may still be running when the status event
                    # arrives: detect now so the live event carries links too.
                    refs = await asyncio.to_thread(
                        shared.detect_refs, shared.shared_dir(db, task["session_id"]),
                        data["result"])
                if refs:
                    out = dict(ev)
                    new_data = dict(data)
                    new_data["result"] = _rewrite_result(data["result"], refs, share_id, base)
                    out["data"] = new_data
                    return out
        return ev

    def _sse_data(payload: dict) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    def _team_pending(group_id: str) -> list[dict]:
        """待处理消息（票 06）：群里还有在跑/排队轮或未完成 job 的 user 行。
        点名按建群成员表解析（接力途中从 job 取），前端据此画 @ 标记。"""
        members = team_member_names(db, group_id, db.team_members(group_id, deleted=False))
        items = []
        for row in db.team_pending_messages(group_id):
            tasks = db.team_tasks_for_message(group_id, row["id"])
            jobs = db.team_jobs_for_message(group_id, row["id"])
            mentions = (jobs[0]["mentions"] if jobs else parse_mentions(row["text"], members))
            items.append({
                "id": row["id"], "text": row["text"], "created_at": row["created_at"],
                "mentions": mentions,
                "status": "running" if any(t["status"] == "running" for t in tasks) else "queued",
                "task_ids": [t["id"] for t in tasks],
                "relay": bool(jobs),
            })
        return items

    def _team_state(group_id: str) -> dict:
        """群的成员运行状态快照（票 05）+ 待处理队列（票 06）：每个在世成员
        一条，带它当前在跑/排队的轮与队列位（没有轮就是 task: null）。
        群视图的「处理中」卡和输入框上方的排队列表都画这个。"""
        active = {r["session_id"]: r for r in db.team_active_tasks(group_id)}
        members = []
        for member in team_member_names(db, group_id, db.team_members(group_id, deleted=False)):
            task = active.get(member["id"])
            item = {"session_id": member["id"], "agent": member["agent"] or "",
                    "display_name": member.get("display_name") or member["agent"] or "", "task": None,
                    "computer": _binding_for_agent(
                        db.get_session(group_id)["cwd"] if db.get_session(group_id) else ".",
                        member["agent"] or "")}
            if task:
                position = None
                if task["status"] == "queued" and task["id"] in state.tasks.queue:
                    position = list(state.tasks.queue).index(task["id"]) + 1
                try:
                    task_meta = json.loads(task.get("meta") or "{}")
                except (TypeError, ValueError):
                    task_meta = {}
                item["task"] = {"id": task["id"], "status": task["status"], "mode": task["mode"],
                                "queue_position": position, "started_at": task["started_at"],
                                "created_at": task["created_at"],
                                "computer": computers.task_computer_view(db, task_meta)}
            members.append(item)
        return {"members": members, "queue": _team_pending(group_id),
                "summary": db.team_summary_info(group_id)}

    def _team_sse(group_id: str, after: int, limit: int) -> StreamingResponse:
        async def gen():
            # 先订阅再读 backlog：窗口里写入的行两边都会出现，事件带行 id，客户端
            # 按 id 去重（followTrace 的 after 语义），既不画两张也不丢。
            # 成员在跑轮的流式尾巴（delta 不落库）在订阅前同步取快照，
            # caught_up 后补发，打开群/重连时已思考出的内容不丢。
            live = _live_delta_events(_team_live_receipts(group_id))
            q = state.tasks.subscribe("*")
            try:
                for row in db.list_team_messages(group_id, after=after, limit=limit):
                    yield _sse_data({"id": row["id"], "type": "team_message", "data": row})
                snapshot = _team_state(group_id)
                yield _sse_data({"type": "team_state", "data": snapshot})
                # Marker after the replay (the same contract as `_sse`): the view
                # waits for it before showing the history it just received.
                yield 'data: {"type": "caught_up"}\n\n'
                for ev in live:
                    yield _sse_data(ev)
                member_ids = {m["session_id"] for m in snapshot["members"]}
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    type_ = ev.get("type")
                    if type_ in ("team_message", "team_summary"):
                        # Only this group's events: '*' carries every group's writes.
                        if ev.get("session_id") == group_id:
                            yield _sse_data(ev)
                            # 新行、撤回标记或新摘要都会改变快照，提示条要跟着更新。
                            fresh = _team_state(group_id)
                            if fresh != snapshot:
                                snapshot = fresh
                                member_ids = {m["session_id"] for m in fresh["members"]}
                                yield _sse_data({"type": "team_state", "data": fresh})
                    elif type_ == "status":
                        # Any turn moving can change a member's state or its queue
                        # position (another session freeing a slot counts too), so
                        # recompute and push only when it differs.
                        fresh = _team_state(group_id)
                        if fresh != snapshot:
                            snapshot = fresh
                            member_ids = {m["session_id"] for m in fresh["members"]}
                            yield _sse_data({"type": "team_state", "data": fresh})
                    elif type_ == "delta" and ev.get("session_id") in member_ids:
                        # Streamed text of a member's turn: the running card's tail.
                        yield _sse_data(ev)
            finally:
                state.tasks.unsubscribe("*", q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @api.get("/tasks/{task_id}/stream")
    def stream_task(task_id: str, after: int = 0):
        _task(task_id)
        return _sse(task_id, db.list_events(task_id, after))

    @api.get("/stream")
    def stream_all():
        """Status changes of every task, so the task list can refresh itself."""
        return _sse("*", [])

    # -- providers -----------------------------------------------------------
    def _check_protocol(raw: str) -> str:
        proto = (raw or "chat_completions").strip().lower()
        if proto not in llm.API_PROTOCOLS:
            raise HTTPException(400, f"api_protocol must be one of {', '.join(llm.API_PROTOCOLS)}")
        return proto

    def _provider_out(p: dict) -> dict:
        p = dict(p)
        p["api_key"] = mask(p["api_key"])
        p["api_protocol"] = p.get("api_protocol") or "chat_completions"
        p["enabled"] = bool(p["enabled"])
        return p

    @api.get("/providers")
    def list_providers():
        return [_provider_out(p) for p in db.list_providers()]

    @api.post("/providers")
    def create_provider(body: ProviderIn):
        proto = _check_protocol(body.api_protocol)
        cur = db.execute(
            "INSERT INTO providers(name, base_url, api_key, api_key_env, api_protocol, enabled) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (body.name.strip(), body.base_url.strip(), keep_or_replace(body.api_key, ""),
             body.api_key_env.strip(), proto, int(body.enabled)),
        )
        return {"id": cur.lastrowid}

    @api.put("/providers/{pid}")
    def update_provider(pid: int, body: ProviderIn):
        old = db.one("SELECT * FROM providers WHERE id = ?", (pid,))
        if not old:
            raise HTTPException(404, "provider not found")
        proto = _check_protocol(body.api_protocol)
        db.execute(
            "UPDATE providers SET name = ?, base_url = ?, api_key = ?, api_key_env = ?, "
            "api_protocol = ?, enabled = ? WHERE id = ?",
            (body.name.strip(), body.base_url.strip(), keep_or_replace(body.api_key, old["api_key"]),
             body.api_key_env.strip(), proto, int(body.enabled), pid),
        )
        # A renamed provider renames its models' usage labels: their prices
        # follow from today (ADR 0105).
        for row in db.all("SELECT id FROM models WHERE provider_id = ?", (pid,)):
            prices.sync(db, row["id"])
        return {"ok": True}

    @api.delete("/providers/{pid}")
    def delete_provider(pid: int):
        db.execute("DELETE FROM providers WHERE id = ?", (pid,))
        return {"ok": True}

    @api.get("/providers/{pid}/models")
    async def provider_models(pid: int):
        """The model IDs the provider itself offers, from its /v1/models endpoint.

        The panel uses this to offer a pick list next to the Model ID field,
        so a new model does not have to be typed by hand. Providers follow the
        OpenAI listing shape {"data": [{"id": ...}, ...]}; anything that does
        not match comes back as an error the panel can show.
        """
        p = db.one("SELECT * FROM providers WHERE id = ?", (pid,))
        if not p:
            raise HTTPException(404, "provider not found")
        headers = {}
        key = llm.resolve_api_key(p)
        if key:
            headers["Authorization"] = f"Bearer {key}"
            if (p.get("api_protocol") or "") == "anthropic":
                headers["x-api-key"] = key
                headers["anthropic-version"] = llm.ANTHROPIC_VERSION
        base = p["base_url"].rstrip("/")
        url = base + "/models"
        try:
            resp = await llm.get_through_outlets(url, headers)
            # Anthropic SDK style base URLs omit /v1; retry /v1/models once on bare-host 404.
            if resp.status_code == 404 and not urlsplit(base).path.rstrip("/"):
                alt = base + "/v1/models"
                alt_resp = await llm.get_through_outlets(alt, headers)
                if alt_resp.status_code == 200:
                    url, resp = alt, alt_resp
        except httpx.HTTPError as e:
            raise HTTPException(502, f"network error: {type(e).__name__}: {e} (GET {url})")
        if resp.status_code != 200:
            raise HTTPException(502, f"HTTP {resp.status_code}: {resp.text[:200]} (GET {url})")
        try:
            data = resp.json().get("data") or []
        except ValueError:
            raise HTTPException(502, "the provider answered, but not with a model list")
        ids = sorted({m["id"] for m in data if isinstance(m, dict) and m.get("id")})
        return {"models": ids}

    # -- generation services (ADR 0091) --------------------------------------
    # Two global cards, one row each, separate from providers/models. The key
    # never leaves this module: GET reports only whether one is saved. The test
    # reads the key and makes an outbound request, so it is a POST and there is
    # no automatic probe on page load.
    def _generation_saved(kind: str) -> dict:
        if kind not in GEN_KINDS:
            raise HTTPException(404, "unknown generation kind")
        return db.get_generation_service(kind)

    def _generation_out(row: dict) -> dict:
        out = dict(row)
        out["api_key_set"] = bool(out.pop("api_key", ""))
        out["configured"] = bool(out["base_url"].strip())
        out["available"] = generation.service_available(
            {"protocol": out["protocol"], "base_url": out["base_url"], "api_key": out["api_key_set"]})
        return out

    def _generation_number(raw: Any, old: float, name: str, maximum: float) -> float:
        if raw is None:
            value = old
        else:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                raise HTTPException(400, f"{name} must be a number")
        if not math.isfinite(value) or value <= 0 or value > maximum:
            raise HTTPException(400, f"{name} must be a positive number no greater than {maximum:g}")
        return value

    def _generation_merge(body: GenerationServiceIn, saved: dict) -> dict:
        # A field left out keeps its saved value; an explicit empty string
        # clears it (except the key, which empty always means 'unchanged').
        def field(name: str) -> Any:
            value = getattr(body, name)
            return saved[name] if value is None else value

        cfg = dict(saved)
        cfg["protocol"] = str(field("protocol") or saved["protocol"]).strip()
        cfg["base_url"] = str(field("base_url") or "").strip()
        cfg["model"] = str(field("model") or "").strip()
        cfg["size"] = str(field("size") or "").strip()
        cfg["workflow_template"] = str(field("workflow_template") or "")
        cfg["body_template"] = str(field("body_template") or "")
        cfg["timeout_s"] = _generation_number(field("timeout_s"), saved["timeout_s"], "timeout_s", 86400)
        count = _generation_number(field("batch_size"), saved["batch_size"], "batch_size", 100)
        if count != int(count):
            raise HTTPException(400, "batch_size must be a whole number")
        cfg["batch_size"] = int(count)
        # An empty key from the panel means 'keep the saved one'; there is no
        # way to clear it short of replacing the whole database row.
        cfg["api_key"] = keep_or_replace(body.api_key.strip() or None, saved["api_key"])
        return cfg

    def _generation_check(cfg: dict) -> None:
        if cfg["protocol"] not in GEN_PROTOCOLS:
            raise HTTPException(400, f"protocol must be one of {', '.join(GEN_PROTOCOLS)}")
        if not cfg["base_url"]:
            raise HTTPException(400, "base_url must not be empty (地址不能为空)")

    async def _generation_probe(cfg: dict) -> dict:
        """One cheap GET for this protocol. Failure is an answer, not an error:
        the panel marks this one card and keeps everything the user typed."""
        base = cfg["base_url"].rstrip("/")
        key = cfg["api_key"]
        started = time.monotonic()
        if cfg["protocol"] == "openai":
            url = base + "/models"
            headers = {"Authorization": f"Bearer {key}"} if key else {}
        elif cfg["protocol"] == "comfyui":
            url = base + "/system_stats"
            headers = {}
        else:
            parts = [p.strip() for p in cfg["model"].split("/", 1)]
            if len(parts) != 2 or not all(parts):
                raise HTTPException(400, "model must be provider/model for comfy_router")
            provider, name = (quote(p, safe="") for p in parts)
            url = f"{base}/v2/models/{provider}/{name}"
            headers = {"X-API-Key": key} if key else {}
        # Only the path is shown in a failure: a base URL may carry userinfo
        # or a query token, and no key may come back from this endpoint.
        shown = urlsplit(url)
        shown_url = urlunsplit((shown.scheme, shown.netloc.split("@")[-1], shown.path, "", ""))
        try:
            resp = await llm.get_through_outlets(url, headers, timeout=GEN_PROBE_TIMEOUT_S)
        except httpx.TimeoutException:
            return {"ok": False, "latency_ms": int((time.monotonic() - started) * 1000),
                    "error": f"timed out after {GEN_PROBE_TIMEOUT_S:g}s (GET {shown_url})"}
        except httpx.HTTPError as e:
            return {"ok": False, "latency_ms": int((time.monotonic() - started) * 1000),
                    "error": f"cannot reach the service: {type(e).__name__}: {shown_url}"}
        latency = int((time.monotonic() - started) * 1000)
        if resp.status_code != 200:
            return {"ok": False, "latency_ms": latency,
                    "error": f"HTTP {resp.status_code} {resp.reason_phrase or ''} (GET {shown_url})".strip()}
        return {"ok": True, "latency_ms": latency}

    @api.get("/generation")
    def list_generation_services():
        return [_generation_out(_generation_saved(kind)) for kind in GEN_KINDS]

    @api.put("/generation/{kind}")
    def save_generation_service(kind: str, body: GenerationServiceIn):
        saved = _generation_saved(kind)
        cfg = _generation_merge(body, saved)
        _generation_check(cfg)
        db.save_generation_service(kind, cfg)
        return _generation_out(db.get_generation_service(kind))

    @api.delete("/generation/{kind}")
    def reset_generation_service(kind: str):
        """Restore one card to its unsaved defaults; the saved key is gone.

        Clearing the switches here also fixes sessions that were saved while
        the card only had an address (spec 0117).
        """
        _generation_saved(kind)  # unknown kinds still 404
        return _generation_out(db.reset_generation_service(kind))

    @api.post("/generation/{kind}/test")
    async def test_generation_service(kind: str, body: GenerationServiceIn | None = None):
        """Probe the saved card, or the draft sent by the panel, once. An
        omitted field uses the saved value; a blank key keeps the saved key."""
        saved = _generation_saved(kind)
        cfg = _generation_merge(body or GenerationServiceIn(), saved)
        _generation_check(cfg)
        return await _generation_probe(cfg)

    # -- models --------------------------------------------------------------
    def _model_out(m: dict, money: "prices.Money") -> dict:
        now = time.time()
        return {
            "id": m["id"], "provider_id": m["provider_id"], "provider_name": m["provider_name"],
            "model": m["model"], "label": m["label"], "tier": m["tier"], "context_window": m["context_window"],
            "max_output_tokens": m["max_output_tokens"], "concurrency": m["concurrency"],
            "effort_param": m["effort_param"], "effort_value": m["effort_value"],
            "vision": bool(m.get("vision")),
            "enabled": bool(m["enabled"]),
            "provider_enabled": bool(m["provider_enabled"]),
            "cooldown_until": m["cooldown_until"] if m["cooldown_until"] > now else 0,
            "last_error": m["last_error"],
            # per million tokens in the chosen currency (ADR 0105); None: not set
            "price_input": money.shown(m.get("price_input")), "price_output": money.shown(m.get("price_output")),
            "price_cache": money.shown(m.get("price_cache")),
        }

    @api.get("/models")
    def list_models():
        money = prices.Money(db)  # the currency, read once for the list
        return [_model_out(m, money) for m in db.list_models()]

    def _check_model(body: ModelIn) -> None:
        if not db.one("SELECT id FROM providers WHERE id = ?", (body.provider_id,)):
            raise HTTPException(400, "provider not found")
        if not 1 <= body.tier <= 99:
            raise HTTPException(400, "tier must be between 1 and 99")
        if body.context_window <= 0:
            raise HTTPException(400, "context_window must be a positive number of tokens")
        if body.concurrency < 0:
            raise HTTPException(400, "concurrency must be 0 (no limit) or greater")
        param = body.effort_param.strip()
        if param and param not in EFFORT_PARAMS:
            raise HTTPException(400, f"unknown thinking-strength parameter: {param}")
        if param and body.effort_value.strip() not in EFFORT_PARAMS[param]:
            raise HTTPException(400, f"effort_value must be one of {', '.join(EFFORT_PARAMS[param])}")
        if not param:
            body.effort_param, body.effort_value = "", ""
        try:
            body.price_input, body.price_output, body.price_cache = prices.check(body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        provider = db.one("SELECT name FROM providers WHERE id = ?", (body.provider_id,))
        if prices.is_magpie(provider["name"]):
            # Magpie prices every call itself: its models keep no price here (ADR 0105)
            body.price_input = body.price_output = body.price_cache = None
        # typed in the chosen currency, stored in yuan (ADR 0105)
        money = prices.Money(db)
        body.price_input, body.price_output, body.price_cache = (
            money.stored(body.price_input), money.stored(body.price_output), money.stored(body.price_cache))

    @api.post("/models")
    def create_model(body: ModelIn):
        _check_model(body)
        cur = db.execute(
            "INSERT INTO models(provider_id, model, label, tier, context_window, max_output_tokens, "
            "concurrency, effort_param, effort_value, vision, enabled, price_input, price_output, price_cache) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (body.provider_id, body.model.strip(), body.label.strip()[:40], body.tier, body.context_window,
             body.max_output_tokens or None, body.concurrency,
             body.effort_param.strip(), body.effort_value.strip(), int(body.vision), int(body.enabled),
             body.price_input, body.price_output, body.price_cache),
        )
        prices.sync(db, cur.lastrowid)  # the price of today, for the bill (ADR 0105)
        return {"id": cur.lastrowid}

    @api.get("/models/price-guess")
    def model_price_guess(model: str = ""):
        """The built-in default price table's match for a model ID, which the
        model dialog fills its price boxes from (ADR 0105); {} when none."""
        found = prices.guess(model.strip())
        if not found:
            return {}
        money = prices.Money(db)
        return {**found, **{key: money.shown(found[key]) for key in prices.FIELDS}, "currency": money.currency}

    @api.put("/models/{mid}")
    def update_model(mid: int, body: ModelIn):
        _check_model(body)
        # A price shown in dollars comes back rounded: within a hair of what is
        # stored, it is the stored price, not a change (ADR 0105).
        old = db.one("SELECT price_input, price_output, price_cache FROM models WHERE id = ?", (mid,)) or {}
        for key in ("price_input", "price_output", "price_cache"):
            new, was = getattr(body, key), old.get(key)
            if new is not None and was is not None and abs(new - was) <= 1e-5:
                setattr(body, key, was)
        db.execute(
            "UPDATE models SET provider_id = ?, model = ?, label = ?, tier = ?, context_window = ?, "
            "max_output_tokens = ?, concurrency = ?, effort_param = ?, effort_value = ?, vision = ?, enabled = ?, "
            "price_input = ?, price_output = ?, price_cache = ? WHERE id = ?",
            (body.provider_id, body.model.strip(), body.label.strip()[:40], body.tier, body.context_window,
             body.max_output_tokens or None, body.concurrency,
             body.effort_param.strip(), body.effort_value.strip(), int(body.vision), int(body.enabled),
             body.price_input, body.price_output, body.price_cache, mid),
        )
        prices.sync(db, mid)  # a changed price (or name) counts from today (ADR 0105)
        # A raised concurrency limit must wake calls waiting for a slot.
        state.scheduler.notify(mid)
        return {"ok": True}

    @api.delete("/models/{mid}")
    def delete_model(mid: int):
        db.execute("DELETE FROM models WHERE id = ?", (mid,))
        return {"ok": True}

    @api.post("/models/{mid}/reset-cooldown")
    def reset_cooldown(mid: int):
        state.scheduler.clear_cooldown(mid)
        return {"ok": True}

    @api.post("/models/{mid}/test")
    async def test_model(mid: int):
        """One real call that also checks whether the model can call tools."""
        model = db.get_model(mid)
        if not model:
            raise HTTPException(404, "model not found")
        ping = {
            "type": "function",
            "function": {
                "name": "ping", "description": "Reply to a ping.",
                "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
            },
        }
        started = time.monotonic()
        try:
            resp = await llm.chat(
                model, [{"role": "user", "content": "Call the ping tool with text \"ok\"."}], [ping],
                idle_timeout=float(db.get_setting("idle_timeout_s")),
                first_token_timeout=float(db.get_setting("first_token_timeout_s")),
            )
        except llm.LLMError as e:
            return {"ok": False, "error": str(e), "latency_ms": int((time.monotonic() - started) * 1000)}
        msg = resp["message"]
        return {
            "ok": True, "tool_calling": bool(msg.get("tool_calls")), "content": msg.get("content") or "",
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    # -- 模型导入（ADR 0072） ------------------------------------------------------
    # 两个接口都是 POST，都要写令牌：扫描会读主目录里的密钥并拿它们发请求，服务监听非本机地址时
    # 读接口不校验令牌，不能让谁都能触发。扫描结果在内存里保留一段时间，导入按扫描结果点名模型。
    import_scans: dict[str, modelimport.ScanResult] = {}  # 扫描 id -> 扫描结果

    @api.post("/import/models/scan")
    async def scan_model_import():
        """发现外部 agent 并探测供应商，返回打码后的结果和扫描 id；顺手清掉过期的扫描。"""
        result = await modelimport.scan(db)
        now = time.time()
        for sid in [k for k, v in import_scans.items() if now - v.created > IMPORT_SCAN_TTL_S]:
            del import_scans[sid]
        import_scans[result.id] = result
        return modelimport.view(result, mask=mask)

    @api.post("/import/models")
    def run_model_import(body: ModelImportIn):
        """按扫描结果导入勾选的模型；扫描过期返回 409，点名不存在返回 400。"""
        result = import_scans.get(body.scan_id)
        if result is None or time.time() - result.created > IMPORT_SCAN_TTL_S:
            raise HTTPException(409, "the scan has expired, scan again")
        try:
            return modelimport.apply(db, result, body.agent, body.picks, include_failed=body.include_failed)
        except modelimport.ImportInputError as e:
            raise HTTPException(400, str(e))

    # -- settings, system prompt, tool descriptions ----------------------------
    @api.get("/settings")
    def get_settings():
        out = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
        # The system-MCP default has no built-in value of its own: an install
        # that never saved the split setting is shown the shared MCP default
        # it has been following, so the checkbox does not lie about what new
        # conversations get.
        out["default_session_system_mcp"] = db.get_setting(
            "default_session_system_mcp", db.get_setting("default_session_mcp"))
        for key in SECRET_SETTINGS:
            out[key] = mask(out[key])
        out["integration_agent_cwd"] = str(integrations.root(db))
        out["system_prompt"] = db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT
        out["mode_prompts"] = {m: db.get_setting(f"mode_prompt_{m}") or text for m, text in DEFAULT_MODE_PROMPTS.items()}
        out["tool_descriptions"] = tool_descriptions(db)
        out["defaults"] = {
            **{k: v for k, v in DEFAULT_SETTINGS.items() if k not in SECRET_SETTINGS},
            "system_prompt": DEFAULT_SYSTEM_PROMPT,
            "mode_prompts": DEFAULT_MODE_PROMPTS,
            "tool_descriptions": DEFAULT_TOOL_DESCRIPTIONS,
        }
        return out

    @api.put("/settings")
    async def put_settings(request: Request, body: SettingsIn):
        data = body.model_dump(exclude_none=True)
        raw = body.model_dump(exclude_unset=True)
        retired = [k for k in access.RETIRED_SETTINGS if k in raw]
        if retired:
            key = retired[0]
            raise HTTPException(400, f"{key} 已取消：{access.RETIRED_SETTINGS[key]}")
        admin = access.admin_token(db, request.headers) is not None
        if ("public_url" in data or "a2a_main" in data) and not admin:
            raise HTTPException(403, "只有管理员令牌可以修改对外地址与 A2A 设置")
        if "public_url" in data:
            try:
                db.set_setting("public_url", access.validate_public_url(data["public_url"]))
            except access.PublicUrlError as e:
                raise HTTPException(400, str(e)) from None
        if "a2a_main" in data:
            db.set_setting("a2a_main", bool(data["a2a_main"]))
        if "shared_upload_max_mb" in data:
            value = int(data["shared_upload_max_mb"])
            if not 1 <= value <= 10240:
                raise HTTPException(400, "shared_upload_max_mb must be between 1 and 10240")
            db.set_setting("shared_upload_max_mb", value)
        if "currency" in data:
            if data["currency"] not in prices.CURRENCIES:
                raise HTTPException(400, f"currency must be one of {', '.join(prices.CURRENCIES)}")
            db.set_setting("currency", data["currency"])
        for key in ("command_timeout_s", "command_timeout_max_s"):
            if key in data:
                if data[key] < 1:
                    raise HTTPException(400, f"{key} must be at least 1")
                db.set_setting(key, data[key])
        for key in ("max_steps_task", "max_steps_chat", "chat_timeout_s"):  # 0 = no limit
            if key in data:
                if data[key] < 0:
                    raise HTTPException(400, f"{key} must be 0 or greater")
                db.set_setting(key, data[key])
        if "pinned_model_retries" in data:
            value = int(data["pinned_model_retries"])
            if not 0 <= value <= 20:
                raise HTTPException(400, "pinned_model_retries must be between 0 and 20")
            db.set_setting("pinned_model_retries", value)
        if "auto_model_retries" in data:
            value = int(data["auto_model_retries"])
            if not 1 <= value <= 10:
                raise HTTPException(400, "auto_model_retries must be between 1 and 10")
            db.set_setting("auto_model_retries", value)
        if "auto_failover_models" in data:
            value = int(data["auto_failover_models"])
            if not 1 <= value <= 99:
                raise HTTPException(400, "auto_failover_models must be between 1 and 99")
            db.set_setting("auto_failover_models", value)
        for key in ("max_concurrency", "task_timeout_s", "idle_timeout_s", "first_token_timeout_s", "cooldown_s"):
            if key in data:
                if data[key] <= 0:
                    raise HTTPException(400, f"{key} must be greater than 0")
                db.set_setting(key, data[key])
        if "retention_days" in data:  # the data retention (ADR 0106)
            value = float(data["retention_days"])
            if not RETENTION_MIN <= value <= RETENTION_MAX:
                raise HTTPException(400, f"retention_days must be between {RETENTION_MIN} and {RETENTION_MAX}")
            db.set_setting("retention_days", value)
        if "archive_retention_days" in data:
            value = float(data["archive_retention_days"])
            if not ARCHIVE_RETENTION_MIN <= value <= ARCHIVE_RETENTION_MAX:
                raise HTTPException(400, f"archive_retention_days must be between "
                                         f"{ARCHIVE_RETENTION_MIN} and {ARCHIVE_RETENTION_MAX}")
            db.set_setting("archive_retention_days", value)
        if "compaction_threshold_chat" in data:
            _check_threshold("compaction_threshold_chat", data["compaction_threshold_chat"])
            db.set_setting("compaction_threshold_chat", float(data["compaction_threshold_chat"]))
        if "team_summary_threshold_chars" in data:
            if int(data["team_summary_threshold_chars"]) < 1:
                raise HTTPException(400, "team_summary_threshold_chars must be at least 1")
            db.set_setting("team_summary_threshold_chars", int(data["team_summary_threshold_chars"]))
        if "probe_programs" in data:
            value = (data["probe_programs"] or "").strip()
            if value != str(db.get_setting("probe_programs") or ""):
                db.set_setting("probe_programs", value)
                await state.probe_runtime()  # a changed list is probed again at once
        for key in ("mcp_enabled", "default_session_mcp", "default_session_system_mcp",
                    "default_session_skills", "default_session_system", "default_session_schedules",
                    "default_session_tasks", "default_session_bash_bg", "default_session_modify_exec",
                    "default_session_project_instructions", "default_session_system_instructions",
                    "task_bash_background", "task_modify_exec",
                    "task_system_mcp", "task_system_skills", "task_system_instructions",
                    "default_session_vision", "default_session_image_gen", "default_session_video_gen",
                    "task_vision", "task_generate_image", "task_generate_video", "default_session_memory", "task_memory"):
            if key in data:
                db.set_setting(key, bool(data[key]))
        for key in ("model_sort_chat", "model_sort_task"):
            if key in data:
                fallback = "high" if key == "model_sort_chat" else "speed"
                value = str(data[key] or fallback)
                # "random" is an order for tasks only (ADR 0033): a conversation
                # draws once at creation and pins, it never follows it per turn.
                allowed = Scheduler.SORT_ORDERS if key == "model_sort_chat" else Scheduler.TASK_ORDERS
                if value not in allowed:
                    raise HTTPException(400, f"{key} must be one of: {', '.join(allowed)}")
                db.set_setting(key, value)
        if "default_chat_choice" in data:
            value = str(data["default_chat_choice"] or "high")
            if value not in ("last", "random") and value not in Scheduler.SORT_ORDERS:
                raise HTTPException(400, "default_chat_choice must be 'last', 'random' or one of: "
                                    + ", ".join(Scheduler.SORT_ORDERS))
            db.set_setting("default_chat_choice", value)
            # One setting drives the dialog and the runtime: an auto order is
            # mirrored into model_sort_chat (the chat turn / scheduler order);
            # "last" and "random" (both pin at creation) keep whatever order
            # is saved, so sessions that follow the system are left alone.
            if value in Scheduler.SORT_ORDERS:
                db.set_setting("model_sort_chat", value)
        for key in SECRET_SETTINGS:
            if key in data:
                db.set_setting(key, keep_or_replace(data[key], db.get_setting(key)))
        _put_integration_settings(data)
        if "system_prompt" in data:
            text = data["system_prompt"]
            if not text.strip() or text == DEFAULT_SYSTEM_PROMPT:
                db.delete_setting("system_prompt")  # back to the built-in default
            else:
                db.set_setting("system_prompt", text)
        for mode, text in (data.get("mode_prompts") or {}).items():
            if mode not in DEFAULT_MODE_PROMPTS:
                continue
            if not text.strip() or text == DEFAULT_MODE_PROMPTS[mode]:
                db.delete_setting(f"mode_prompt_{mode}")
            else:
                db.set_setting(f"mode_prompt_{mode}", text)
        if "tool_descriptions" in data:
            custom = {
                name: text for name, text in data["tool_descriptions"].items()
                if name in DEFAULT_TOOL_DESCRIPTIONS and text.strip() and text != DEFAULT_TOOL_DESCRIPTIONS[name]
            }
            changed = custom != (db.get_setting(DESCRIPTIONS_KEY) or {})
            db.set_setting(DESCRIPTIONS_KEY, custom)
            if changed:
                await state.mcp.notify_tools_changed()
        # The saved prompt-affecting settings reach the sessions' stored
        # snapshots by the snapshot rules (ADR 0110): a task switch is a prompt
        # change those sessions take at once. A template or section edit waits
        # for the sessions' next natural invalidation — the day rollover — so a
        # warm cache is not broken the moment it is saved; new sessions take it
        # at once either way.
        if any(k in data for k in ("task_bash_background", "task_modify_exec", "task_system_mcp",
                                   "task_system_skills", "task_system_instructions", "task_vision",
                                   "task_generate_image", "task_generate_video", "task_memory")):
            db.mark_task_prompt_snapshots_stale()
        state.tasks._pump()  # a higher concurrency limit takes effect at once
        return {"ok": True}

    def _put_integration_settings(data: dict) -> None:
        """The integration settings (ADR 0057): checked, saved, then written
        onto every integration session so its next turn runs under them."""
        keys = [k for k in data if k.startswith("integration_")]
        if not keys:
            return
        # "random" draws afresh every turn of an integration session (ADR 0033)
        if "integration_model_sort" in data and data["integration_model_sort"] not in Scheduler.TASK_ORDERS:
            raise HTTPException(400, f"integration_model_sort must be one of: {', '.join(Scheduler.TASK_ORDERS)}")
        if "integration_model_id" in data:
            value = int(data["integration_model_id"] or 0)
            if value < 0 or (value > 0 and db.get_model(value) is None):
                raise HTTPException(400, "integration_model_id must be 0 (automatic) or an existing model")
        for key in ("integration_max_steps", "integration_timeout_s"):
            if key in data and data[key] < 0:
                raise HTTPException(400, f"{key} must be 0 or greater")
        if "integration_compaction_threshold" in data:
            _check_threshold("integration_compaction_threshold", data["integration_compaction_threshold"])
        if "integration_switches" in data:
            unknown = set(data["integration_switches"]) - set(integrations.SWITCH_KEYS)
            if unknown:
                raise HTTPException(400, f"unknown integration switches: {', '.join(sorted(unknown))}")
        if "integration_agent" in data:
            try:
                data["integration_agent"] = agents.check_selection(data["integration_agent"],
                                                                    str(integrations.root(db)), db=db)
            except agents.AgentError as e:
                raise HTTPException(400, str(e)) from None
        if "integration_model_sort" in data:
            db.set_setting("integration_model_sort", data["integration_model_sort"])
        if "integration_model_id" in data:
            db.set_setting("integration_model_id", int(data["integration_model_id"] or 0))
        for key in ("integration_max_steps", "integration_timeout_s"):
            if key in data:
                db.set_setting(key, int(data[key]))
        if "integration_compaction_threshold" in data:
            db.set_setting("integration_compaction_threshold", float(data["integration_compaction_threshold"]))
        if "integration_switches" in data:
            saved = integrations.switches(db)
            saved.update({k: bool(v) for k, v in data["integration_switches"].items()})
            db.set_setting("integration_switches", saved)
        if "integration_agent" in data:
            db.set_setting("integration_agent", data["integration_agent"])
        state.integrations.sync_sessions()

    # -- public_url verify (ADR 0145 §3) ------------------------------------------
    @api.post("/settings/public-url/verify")
    async def verify_public_url(request: Request, body: PublicUrlVerifyIn):
        """Server-side check of `<public_url>/shared/-/ping` (and the agent card
        when API access is on). Only administrators; the result is not stored."""
        if access.admin_token(db, request.headers) is None:
            raise HTTPException(403, "只有管理员令牌可以验证对外地址")
        try:
            url = access.validate_public_url(body.public_url)
        except access.PublicUrlError as e:
            raise HTTPException(400, str(e)) from None
        if not url:
            raise HTTPException(400, "public_url 不能为空")
        return await _verify_public_url(state, url)

    # -- shared links on read outputs (ADR 0143; spec §4.6) -------------------------
    def _shared_links_ctx(request: Request | None, shared_links: bool):
        """Return (share_id, base, refs_enabled) for a read response."""
        token = access.panel_token(db, request.headers) if request is not None else None
        if token is None:
            return "", "", False
        sid = request.query_params.get("session_id") or ""
        enabled = bool(shared_links)
        base = shared.link_base(db.get_setting("public_url"), request) if enabled else ""
        return sid, base, enabled

    def _rewrite_result(result: str | None, refs: list[str], share_id: str, base: str) -> str | None:
        if result is None or not refs or not share_id or not base:
            return result
        return shared.rewrite_links(result, refs, share_id, base)

    def _share_id_for_session(session_id: str) -> str:
        row = db.one("SELECT share_id FROM sessions WHERE id = ?", (session_id,))
        return (row or {}).get("share_id") or ""

    # -- shared file upload (ADR 0143; spec §4.3) ----------------------------------
    def _uploadable_session(session_id: str) -> dict:
        session = _session_writable(session_id)
        source = session.get("source") or ""
        caller = session.get("caller") or ""
        allowed = (source == "team" or
                   (source == "chat" and not session.get("ext_source")
                    and not session.get("team_id") and not caller.startswith("a2a:")))
        if not allowed:
            raise HTTPException(409, "该会话不能上传共享文件（只有人在面板里说话的对话与团队会话可以）")
        if remote_agent.session_remote_agent(db, session) is not None:
            raise HTTPException(409, "远程 A2A Agent 会话只收文字，不能上传共享文件")
        return session

    @api.post("/sessions/{session_id}/shared-files")
    async def upload_shared_file(session_id: str, file: UploadFile = File(...)):
        _uploadable_session(session_id)
        limit = int(db.get_setting("shared_upload_max_mb"))

        def reader(size: int = 64 * 1024):
            return file.file.read(size)

        try:
            return await asyncio.to_thread(shared.save_upload, db, session_id,
                                           file.filename or "", reader, limit)
        except shared.TooLarge as e:
            raise HTTPException(413, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    # -- A2A panel views (ADR 0145 §5–6; spec §5) ----------------------------------
    @api.get("/a2a/agents")
    def a2a_agents():
        """Catalog for the A2A settings page (read open, per ADR 0145)."""
        root = Path(agents.system_agents_dir())
        out = [{"name": "main", "display_name": "通用 Agent", "main": True,
                "a2a": bool(db.get_setting("a2a_main")),
                "description": "General agent", "icon": "🤖", "status": "ok", "problems": []}]
        base = (db.get_setting("public_url") or "").rstrip("/")
        for item in agents.list_agents(system_dir=str(root)):
            if item["source"] != "system" or item["shadowed"]:
                continue
            published = bool(item["ok"] and item.get("a2a"))
            out.append({"name": item["name"], "display_name": item.get("display_name") or item["name"],
                        "main": False, "a2a": published,
                        "description": item.get("description") or "", "icon": item.get("icon") or "🤖",
                        "status": "ok" if item["ok"] else "error",
                        "problems": item.get("errors") or [],
                        "card_url": a2a.card_url_for(base, item["name"]) if published and base else ""})
        if out[0]["a2a"] and base:
            out[0]["card_url"] = a2a.card_url_for(base, "main")
        else:
            out[0]["card_url"] = ""
        return out[:100]

    def _update_agent_a2a(name: str, enabled: bool, cwd: str = ""):
        """In-place edit of only the `a2a` YAML key, preserving comments,
        key order and line endings (spec §5)."""
        path = _system_agent_path(name)
        if not path.is_file():
            if agents.find(_agent_cwd(cwd), name) is not None:
                raise HTTPException(409, f"agent <{name}> 是项目 agent，只读，不能修改")
            raise HTTPException(404, f"找不到系统 agent <{name}>")
        try:
            before = agents.parse(path.read_text(encoding="utf-8"), name)
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from None
        text = path.read_text(encoding="utf-8")
        nl = "\r\n" if "\r\n" in text else "\n"
        lines = text.splitlines(keepends=True)
        idx = next((i for i, line in enumerate(lines) if re.match(r"^\s*a2a\s*:", line)), None)
        if idx is not None:
            lines[idx] = re.sub(r"^(\s*a2a\s*:\s*).*?((\r?\n)?$)",
                                lambda m: m.group(1) + ("true" if enabled else "false") + (m.group(2) or nl),
                                lines[idx])
            new_text = "".join(lines)
        else:
            new_text = text
            if new_text and not new_text.endswith(("\n", "\r")):
                new_text += nl
            new_text += f"a2a: {'true' if enabled else 'false'}{nl}"
        try:
            after = agents.parse(new_text, name)
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from None
        if {k: v for k, v in before["keys"].items() if k != "a2a"} != \
                {k: v for k, v in after["keys"].items() if k != "a2a"}:
            raise HTTPException(400, "改写 a2a 会影响其它配置，已拒绝")
        path.write_text(new_text, encoding="utf-8")
        return {"ok": True, "name": name, "a2a": enabled}

    @api.get("/a2a/sessions")
    def a2a_sessions():
        """Custom-agent A2A conversations for the read-only viewer (read open)."""
        rows = db.all(
            "SELECT s.id, s.agent, s.title, s.caller, s.updated_at, s.deleted_at, "
            "(SELECT COUNT(*) FROM tasks t WHERE t.session_id = s.id) AS turns, "
            "(SELECT t.status FROM tasks t WHERE t.session_id = s.id ORDER BY t.created_at DESC LIMIT 1) AS status "
            "FROM sessions s WHERE s.source = 'chat' AND s.caller LIKE 'a2a:%' AND s.agent != '' "
            "ORDER BY s.updated_at DESC LIMIT 100")
        out = []
        for r in rows:
            meta = a2a._task_meta(db.one("SELECT meta FROM tasks WHERE session_id = ? ORDER BY created_at LIMIT 1",
                                         (r["id"],)) or {})
            out.append({"id": r["id"], "agent": r["agent"], "title": r["title"],
                        "context_id": meta.get("a2a_context_id", ""),
                        "token_name": meta.get("a2a_token_name", ""),
                        "turns": r["turns"], "updated_at": r["updated_at"],
                        "status": r["status"] or "", "deleted": bool(r["deleted_at"])})
        return out

    @api.get("/a2a/prompt-preview")
    def a2a_prompt_preview(session: str = "", agent: str = ""):
        """Prompt preview for an A2A session or a new conversation with an agent."""
        if session:
            row = db.get_session(session)
            if row is None:
                raise HTTPException(400, "session not found")
            settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
            assembled = None
            if (row.get("agent") or ""):
                try:
                    assembled = state.agent.agent_config(row, settings)
                except agents.AgentError:
                    assembled = None
            out = state.agent._preview(row, "chat", settings,
                                       bool(session_options(row).get("system_mcp")),
                                       bool(session_options(row).get("system")),
                                       assembled=assembled)
            return out
        if agent == "main":
            return state.agent.preview_task()
        if not agent:
            raise HTTPException(400, "session or agent is required")
        path = _system_agent_path(agent)
        if not path.is_file() or agents.find_system(agent) != str(path):
            raise HTTPException(400, f"agent <{agent}> 找不到或不可发布")
        try:
            definition = agents.parse(path.read_text(encoding="utf-8"), agent)
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from None
        settings = {k: db.get_setting(k) for k in DEFAULT_SETTINGS}
        try:
            assembled = agents.assemble(
                "a2a", definition, "{cwd}", settings,
                system_prompt=db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT,
                **state.agent.system_limits())
        except agents.AgentError as e:
            raise HTTPException(400, str(e)) from None
        out = state.agent._preview({"source": "chat", "cwd": "{cwd}", "options": "{}"},
                                   "chat", settings, False, False, assembled=assembled)
        return out

    # -- access tokens ---------------------------------------------------------
    @api.post("/auth/check")
    def auth_check(request: Request):
        """Tells the panel whether the token it holds is valid and what it may do
        (ADR 0061, 0146). A token without `panel` is refused with 403 by the
        middleware, and the login box shows that it is API-only."""
        row = db.find_token(extract_token(request.headers)) or {}
        return {"ok": True, "admin": bool(row.get("admin")), "terminal": bool(row.get("terminal")),
                "computer": bool(row.get("computer")), "panel": bool(row.get("panel")),
                "api": bool(row.get("api"))}

    def _token_out(t: dict) -> dict:
        out = {"id": t["id"], "name": t["name"], "prefix": t["prefix"],
               "created_at": t["created_at"], "last_used_at": t["last_used_at"],
               "api": bool(t.get("api")), "panel": bool(t.get("panel")),
               "admin": bool(t.get("admin")), "terminal": bool(t.get("terminal")),
               "computer": bool(t.get("computer"))}
        if t.get("token"):
            out["token"] = t["token"]  # stored in plain text, so the panel can copy it again
        return out

    def _api_from_body(body) -> bool | None:
        """Fold legacy external/webhook/a2a names into `api` (spec §2)."""
        if body.api is not None:
            return bool(body.api)
        legacy = [bool(v) for v in (body.external, body.webhook, body.a2a) if v is not None]
        return any(legacy) if legacy else None

    def _check_token_permissions(body, *, creating: bool, current=None) -> tuple[bool, bool | None, bool | None]:
        api = _api_from_body(body)
        panel = bool(body.panel) if creating or body.panel is not None else None
        if creating:
            admin = bool(body.admin)
            terminal = body.terminal
        else:
            admin = body.admin
            terminal = body.terminal
        if panel is False:
            if admin is True or body.admin is True:
                raise HTTPException(400, "先取消管理员，才能取消界面操作")
            if terminal is True or body.terminal is True:
                raise HTTPException(400, "先取消终端，才能取消界面操作")
            if current is not None and (current.get("admin") or current.get("terminal")) and (
                    body.admin is None and body.terminal is None):
                raise HTTPException(400, "先取消管理员与终端，才能取消界面操作")
        if terminal is True and panel is None and current is not None and not current.get("panel"):
            raise HTTPException(400, "先勾上界面操作，才能勾终端")
        if admin is True and panel is None:
            panel = True
        if creating and admin and terminal is None:
            terminal = True
        explicit_panel = "panel" in getattr(body, "model_fields_set", set())
        if creating and not explicit_panel and panel is True \
                and not any((api, admin, terminal)) and body.computer:
            panel = False
        return api, panel, terminal

    def _a2a_readonly(session_id: str) -> None:
        """Panel writes to A2A custom-agent conversations are refused (spec §3.4)."""
        session = db.get_session(session_id)
        if session and session["source"] == "chat" and (session.get("caller") or "").startswith("a2a:"):
            raise HTTPException(409, "A2A 会话只读：请通过 A2A 接口继续对话，或在面板里删除/停用该会话")

    def _session_writable(session_id: str) -> dict:
        session = db.get_session(session_id)
        if not session or session["deleted_at"]:
            raise HTTPException(404, "session not found")
        _a2a_readonly(session_id)
        return session

    def _a2a_readonly_task(task_id: str) -> None:
        task = db.get_task(task_id)
        if task and task.get("session_id"):
            session = db.get_session(task["session_id"])
            if session and session["source"] == "chat" and (session.get("caller") or "").startswith("a2a:"):
                raise HTTPException(409, "A2A 会话只读：请用 POST /api/tasks/{id}/cancel 取消，而不是删行")

    def _a2a_readonly_schedule(schedule_id: str, *, disable_only: bool = False,
                               body: Any = None) -> None:
        row = sched.get_schedule(db, schedule_id)
        if row is None:
            return
        session = db.get_session(row["session_id"])
        if not (session and session["source"] == "chat" and (session.get("caller") or "").startswith("a2a:")):
            return
        if not disable_only:
            raise HTTPException(409, "A2A 会话只读：新建定时任务不可用")
        if body is None:
            raise HTTPException(409, "A2A 会话只读：定时任务只能停用或删除")
        raw = body.model_dump(exclude_unset=True)
        # 只允许 {"enabled": false}（spec §3.4）：启用、改 prompt 或混合请求都 409。
        if set(raw) != {"enabled"} or raw.get("enabled") is not False:
            raise HTTPException(409, "A2A 会话只读：定时任务只能停用或删除")

    def _admin(request: Request) -> dict:
        """Only an administrator token manages the tokens, the list included
        (ADR 0061, replacing the open list of ADR 0012)."""
        row = db.find_token(extract_token(request.headers))
        if row is None:
            raise HTTPException(401, "missing or invalid access token", headers={"WWW-Authenticate": "Bearer"})
        if not row.get("admin"):
            raise HTTPException(403, "only an administrator token may manage the access tokens")
        return row

    @api.get("/tokens")
    def list_tokens(request: Request):
        _admin(request)
        return [_token_out(t) for t in db.list_tokens()]

    @api.post("/tokens")
    def create_token(request: Request, body: TokenIn):
        """The server generates the value; it is returned this once and cannot be retrieved later."""
        _admin(request)
        api, panel, terminal = _check_token_permissions(body, creating=True)
        out = db.create_token(body.name, api=bool(api), panel=bool(panel),
                              admin=bool(body.admin), terminal=terminal, computer=body.computer,
                              explicit_panel="panel" in body.model_fields_set)
        return {**_token_out(out), "token": out["token"]}

    # Async: taking the terminal away drops that token's terminal connections,
    # which live on the event loop.
    @api.put("/tokens/{tid}")
    async def update_token(request: Request, tid: int, body: TokenUpdateIn):
        """Tick or untick the token's permissions (ADR 0061, 0144–0146)."""
        _admin(request)
        current = db.one("SELECT * FROM tokens WHERE id = ?", (tid,))
        if current is None:
            raise HTTPException(404, "token not found")
        api, panel, terminal = _check_token_permissions(body, creating=False, current=current)
        try:
            row = db.update_token(tid, api=api, panel=panel, admin=body.admin,
                                  terminal=terminal, computer=body.computer)
        except LastAdminError as e:
            raise HTTPException(400, str(e)) from None
        if row is None:
            raise HTTPException(404, "token not found")
        if not row["terminal"] or not row["panel"]:
            state.terminal.revoke(tid)
        return {"ok": True, "token": _token_out(row)}

    @api.delete("/tokens/{tid}")
    async def delete_token(request: Request, tid: int):
        _admin(request)
        try:
            deleted = db.delete_token(tid)
        except LastAdminError as e:
            raise HTTPException(400, str(e)) from None
        if not deleted:
            raise HTTPException(404, "token not found")
        state.terminal.revoke(tid)
        return {"ok": True}

    # -- computers (ADR 0130) ----------------------------------------------------
    @api.get("/computers")
    def list_computers(cwd: str = ""):
        return {"items": computers.list_items(db, cwd)}

    def _self_origin(request: Request) -> str:
        """This service's own address as the caller reached it (ADR 0135)."""
        return computers.normalize_url(str(request.base_url))

    @api.post("/computers")
    def create_computer(body: ComputerIn, request: Request, cwd: str = ""):
        data = body.model_dump()
        try:
            target = "remote" if data.get("target") in (None, "") else str(data["target"]).strip().lower()
            if target == "self":
                data["target"] = "self"
                data["url"] = _self_origin(request)
                data["token"] = computers.ensure_self_token(db)
            return computers.create(db, data, cwd)
        except computers.ComputerConflict as e:
            raise HTTPException(409, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @api.put("/computers/{computer_id}")
    def update_computer(computer_id: str, body: ComputerUpdateIn, request: Request, cwd: str = ""):
        data = body.model_dump(exclude_unset=True)
        try:
            saved = db.get_computer(computer_id)
            if saved is None:
                raise KeyError(computer_id)
            effective = data.get("target") if data.get("target") is not None else (saved.get("target") or "remote")
            if str(effective).strip().lower() == "self":
                data["target"] = "self"
                data["url"] = _self_origin(request)
                data["token"] = computers.ensure_self_token(db)
            return computers.update(db, computer_id, data, cwd)
        except KeyError:
            raise HTTPException(404, "computer not found") from None
        except computers.ComputerConflict as e:
            raise HTTPException(409, str(e)) from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None

    @api.delete("/computers/{computer_id}")
    def delete_computer(computer_id: str):
        if not computers.delete(db, computer_id):
            raise HTTPException(404, "computer not found")
        return {"ok": True}

    def _test_warning(url: str) -> str:
        if computers.is_public_http(url):
            return "公网 http:// 地址会明文传输令牌与内容；请置于 HTTPS 隧道、VPN 或带鉴权的反向代理之后"
        return ""

    @api.post("/computers/test")
    async def test_computer(body: ComputerTestIn, request: Request):
        token = (body.token or "").strip()
        try:
            workdir = computers.normalize_workdir(body.workdir)
            backend = "mrouteagent" if body.backend in (None, "") else str(body.backend).strip().lower()
            if backend not in computers.BACKENDS:
                raise ValueError(f"不支持的后端：{backend}")
            if str(body.target or "").strip().lower() == "self":
                problem = computers.self_backend_problem(backend, "self")
                if problem:
                    raise ValueError(problem)
                url = _self_origin(request)
                token = computers.ensure_self_token(db)
            else:
                url = computers.normalize_url(body.url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if (not token or "•" in token or "…" in token) and body.id:
            saved = db.get_computer(body.id)
            if saved is not None:
                token = saved["token"]
        if not token:
            raise HTTPException(400, "电脑令牌不能为空")
        result = await computers.test_connection(db, url=url, token=token, workdir=workdir,
                                                 backend=backend, computer_id=body.id)
        warning = _test_warning(url)
        if warning:
            result["warning"] = warning
        return result

    @api.post("/computers/models")
    async def computer_models(body: ComputerModelsIn, request: Request):
        """List the models the target node's backend currently offers (ADR 0135)."""
        token = (body.token or "").strip()
        try:
            backend = "mrouteagent" if body.backend in (None, "") else str(body.backend).strip().lower()
            if backend not in computers.BACKENDS:
                raise ValueError(f"不支持的后端：{backend}")
            if str(body.target or "").strip().lower() == "self":
                problem = computers.self_backend_problem(backend, "self")
                if problem:
                    raise ValueError(problem)
                url = _self_origin(request)
                token = computers.ensure_self_token(db)
            else:
                url = computers.normalize_url(body.url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if (not token or "•" in token or "…" in token) and body.id:
            saved = db.get_computer(body.id)
            if saved is not None:
                token = saved["token"]
        if not token:
            raise HTTPException(400, "电脑令牌不能为空")
        return await computers.fetch_models(db, url=url, token=token, backend=backend)

    @api.post("/computers/probe")
    async def probe_computer(body: ComputerProbeIn, request: Request):
        """Hello-only probe for the form: the backends a target node declares (ADR 0136)."""
        token = (body.token or "").strip()
        try:
            if str(body.target or "").strip().lower() == "self":
                url = _self_origin(request)
                token = computers.ensure_self_token(db)
            else:
                url = computers.normalize_url(body.url)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        if (not token or "•" in token or "…" in token) and body.id:
            saved = db.get_computer(body.id)
            if saved is not None:
                token = saved["token"]
        if not token:
            raise HTTPException(400, "电脑令牌不能为空")
        return await computers.probe_backends(db, url=url, token=token)

    @api.post("/computers/{computer_id}/test")
    async def test_saved_computer(computer_id: str):
        row = db.get_computer(computer_id)
        if row is None:
            raise HTTPException(404, "computer not found")
        result = await computers.test_connection(
            db, url=row["url"], token=row["token"], workdir=row["workdir"],
            backend=row["backend"], computer_id=computer_id)
        computers.write_connect_result(db, computer_id, result)
        warning = _test_warning(row["url"])
        if warning:
            result["warning"] = warning
        result["status"] = (db.get_computer(computer_id) or {}).get("status") or ""
        return result

    # -- web terminal (ADR 0062) ---------------------------------------------------
    @api.websocket("/terminal")
    async def terminal_socket(ws: WebSocket):
        # Browsers do not hold WebSockets to the same-origin rule, and the HTTP
        # middleware above does not see them: check the page's origin here.
        origin = ws.headers.get("origin")
        if origin and not allowed_origin(origin, ws.headers.get("host", ""), trusted_origins):
            await ws.close(code=terminal.CLOSE_FORBIDDEN)
            return
        await ws.accept()
        # A browser WebSocket cannot carry headers, so the token comes in the first message.
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), terminal.AUTH_TIMEOUT_S))
        except (asyncio.TimeoutError, ValueError, KeyError, RuntimeError, WebSocketDisconnect):
            first = None
        if not isinstance(first, dict) or first.get("type") != "auth":
            await ws.close(code=terminal.CLOSE_BAD_REQUEST)
            return
        row = db.find_token(str(first.get("token") or ""))
        if row is None:
            await ws.close(code=terminal.CLOSE_UNAUTHORIZED)
            return
        if not row.get("terminal") or not access.has_panel(row):
            await ws.close(code=terminal.CLOSE_FORBIDDEN)
            return
        db.touch_token(row["id"])

        def allowed() -> bool:
            # every message re-checks: the token may have lost the terminal or be gone,
            # also through `mrouteagent token --reset` from another process
            now = db.one("SELECT terminal, panel FROM tokens WHERE id = ?", (row["id"],))
            return bool(now and now["terminal"] and now["panel"])

        await state.terminal.serve(ws, row["id"], first, allowed)

    # -- integrations (ADR 0057, 0144, 0145) ---------------------------------------
    def _integrations_on() -> None:
        if not access.api_enabled(db):
            raise HTTPException(404, "API 接入未启用：给令牌勾「API 接入」")

    def _external(request: Request) -> None:
        """The integration API wants an existing token ticked for API access."""
        _integrations_on()
        row = db.find_token(extract_token(request.headers))
        if row is None:
            raise HTTPException(401, "missing or invalid access token", headers={"WWW-Authenticate": "Bearer"})
        if not access.has_api(row):
            raise HTTPException(403, "this access token may not use the API: tick "
                                     "\"API 接入\" for it under the access tokens")
        db.touch_token(row["id"])

    def _integration(fn, *args):
        try:
            return fn(*args)
        except integrations.IntegrationError as e:
            raise HTTPException(e.status, str(e)) from None

    # Handlers that queue or cancel turns are `async def`: they run on the
    # event loop, where the task manager lives.
    @api.post("/integrations/messages")
    async def integration_message(request: Request, body: dict[str, Any]):
        _external(request)
        return _integration(state.integrations.receive, body)

    @api.post("/integrations/new")
    async def integration_new(request: Request, body: dict[str, Any]):
        _external(request)
        return _integration(state.integrations.new, body)

    @api.post("/integrations/stop")
    async def integration_stop(request: Request, body: dict[str, Any]):
        _external(request)
        return _integration(state.integrations.stop, body)

    @api.post("/integrations/compact")
    async def integration_compact(request: Request, body: dict[str, Any]):
        _external(request)
        return _integration(state.integrations.compact, body)

    @api.get("/integrations/status")
    async def integration_status(request: Request, source: str = "", conversation: str = ""):
        _external(request)
        return _integration(state.integrations.status, source, conversation)

    @api.get("/integrations/events")
    async def integration_events(request: Request, source: str = "", after: int = 0):
        """The events of one source's integration sessions, from the one after
        `after` (or the Last-Event-ID header) on, then as they happen. A
        negative `after` means from now on: nothing kept is replayed. The
        stream opens with a `ready` event telling where it starts."""
        _external(request)
        if not integrations.SOURCE_RE.match(source):
            raise HTTPException(400, "source must be 1-32 characters of a-z, 0-9, '_' or '-'")
        last_seen = (request.headers.get("last-event-id") or "").strip()
        if last_seen.isdigit():
            after = max(after, int(last_seen))
        hub = state.integrations

        async def gen():
            # Watched before the first read: an event recorded meanwhile sets
            # the flag, and the next read picks it up from the database.
            flag = hub.watch(source)
            last = hub.latest_event_id() if after < 0 else after
            try:
                yield f"event: ready\ndata: {json.dumps({'type': 'ready', 'after': last})}\n\n"
                while True:
                    flag.clear()
                    while True:
                        rows = hub.events_after(source, last)
                        for ev in rows:
                            last = ev["id"]
                            yield f"id: {ev['id']}\nevent: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                        if len(rows) < 500:
                            break
                    # Every event re-checks the token: losing `api` ends the stream.
                    now = db.find_token(extract_token(request.headers))
                    if not access.api_enabled(db) or not access.has_api(now):
                        return
                    try:
                        await asyncio.wait_for(flag.wait(), 15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                hub.unwatch(source, flag)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @api.get("/integrations/prompt-preview")
    def integration_prompt_preview():
        """The prompt a turn of an integration session would get under the
        integration settings of right now (ADR 0058), with what each message
        decides left as variables, like the AgentTask preview (ADR 0033)."""
        _integrations_on()
        out = state.agent.preview_integration(integrations.session_fields(db)["options"])
        out["user_message"] = integrations.shown_message("{source_name}", "{conversation_name}", "{sender}", "{text}")
        out["variables"] += ["{source_name}", "{conversation_name}", "{sender}", "{text}"]
        out["cwd"] = str(integrations.root(db))
        return out

    # 面板的接入会话管理（列表/预览/停止/撤排队）同样经 _integrations_on()：
    # 「API 接入」关着时全部 404（spec 0142 §2；与旧 integration_enabled=false 一致）。
    def _panel_integration_session(session_id: str) -> dict:
        session = db.get_session(session_id)
        if session is None or not session["ext_source"]:
            raise HTTPException(404, "integration session not found")
        return session

    @api.post("/integrations/sessions/{session_id}/stop")
    async def integration_panel_stop(request: Request, session_id: str):
        _integrations_on()
        _panel_integration_session(session_id)
        row = db.find_token(extract_token(request.headers)) or {}
        return _integration(state.integrations.panel_cancel, session_id, "stop", str(row.get("name") or ""))

    @api.post("/integrations/sessions/{session_id}/cancel-queued")
    async def integration_panel_cancel_queued(request: Request, session_id: str):
        _integrations_on()
        _panel_integration_session(session_id)
        row = db.find_token(extract_token(request.headers)) or {}
        return _integration(state.integrations.panel_cancel, session_id, "queued", str(row.get("name") or ""))

    @api.get("/integrations/sessions")
    def integration_sessions(limit: int = 50, offset: int = 0):
        """The integration page's list: an open read like the other panel lists."""
        _integrations_on()
        return state.integrations.list_sessions(limit, offset)

    # -- assistant (ADR 0073) -----------------------------------------------------
    def _assistant_on() -> None:
        if not assistant.enabled(db):
            raise HTTPException(404, "the sentinel is off: switch it on in the sentinel settings")

    def _assistant(fn, *args):
        try:
            return fn(*args)
        except assistant.AssistantError as e:
            raise HTTPException(e.status, str(e)) from None

    @api.get("/assistant")
    def get_assistant():
        """The assistant's settings and runtime state. Readable while off: the
        settings page needs the switches to turn it on."""
        return state.assistant.view()

    @api.put("/assistant")
    def put_assistant(body: dict[str, Any]):
        _assistant(state.assistant.apply_settings, body)
        # Off means the sentinel does not exist: nothing queued or held survives.
        if not assistant.enabled(db):
            state.assistant.discard_all()
        return state.assistant.view()

    @api.post("/assistant/stop")
    def assistant_stop():
        _assistant_on()
        return {"cancelled": state.assistant.stop_current()}

    @api.get("/assistant/queue")
    def assistant_queue():
        """The pending queue's contents (ADR 0078): what the assistant tab's
        queue badge counts, listed oldest first for its queue dialog."""
        _assistant_on()
        return {"items": state.assistant.queue_items()}

    @api.delete("/assistant/queue/{item_id}")
    def assistant_queue_cancel(item_id: int):
        """Remove one pending event by id — the queue dialog's cancel button
        (ADR 0079). removed=False when the queue moved on meanwhile."""
        _assistant_on()
        return {"removed": state.assistant.cancel_queued(item_id)}

    @api.get("/assistant/prompt-preview")
    def assistant_prompt_preview(trigger: str = "input"):
        """What a turn of the assistant session would be given under the
        settings of right now (ADR 0083): the trigger's mode paragraph is part
        of the system prompt (ADR 0073), so the preview shows it where it
        lands. Readable while off: the settings page assembles the prompts
        before the switch goes on, and the preview only assembles text. The
        user message is a sample per trigger — only the trigger content ever
        reaches the model as a message (ADR 0073)."""
        if trigger not in ("heartbeat", "input"):
            raise HTTPException(400, "trigger must be heartbeat or input")
        out = state.agent.preview_assistant(trigger)
        if trigger == "heartbeat":
            # one turn per enabled inspection content, in list order (ADR 0104)
            out["user_blocks"] = [{"text": item["text"]} for item in assistant.inspection_items(db) if item["enabled"]]
        else:
            # one sample per input (ADR 0104): a page message, a turn of webhook instructions, a turn of events
            sample = {"text": "{text}", "source_name": "{source_name}", "priority": "{priority}", "extra": None}
            out["user_blocks"] = [{"text": "（输入任务来源：值守页面）\n\n{text}"}] + [
                {"text": assistant.webhook_turn(kind, [{"id": 1, "priority": 0,
                                                        "block": assistant.webhook_block(kind, sample)}])}
                for kind in assistant.WEBHOOK_INPUTS]
            out["variables"] += ["{text}", "{source_name}", "{priority}"]
        out["cwd"] = str(assistant.root(db))
        return out

    @api.post("/assistant/session")
    def assistant_session():
        """Create the resident conversation now, so the settings page's
        session-level switches and the assistant tab have it to work with."""
        _assistant_on()
        sid = _assistant(state.assistant.ensure_session)
        session = db.get_session(sid)
        return {"session_id": sid, "cwd": session["cwd"]}

    @api.post("/assistant/message")
    async def assistant_message(body: MessageIn):
        """A message typed in the assistant tab joins the pending queue and is
        handled in order when the window opens (or on the next assistant tick)."""
        _assistant_on()
        text = (body.text or "").strip()
        if not text:
            raise HTTPException(400, "the message is empty")
        return state.assistant.receive_panel_message(text)

    def _webhook_token(request: Request) -> None:
        """The webhook is the assistant's trust boundary (ADR 0073): the token
        must be ticked for it, and the master switch must be on."""
        row = db.find_token(extract_token(request.headers))
        if row is None:
            raise HTTPException(401, "missing or invalid access token", headers={"WWW-Authenticate": "Bearer"})
        if not access.api_enabled(db):
            raise HTTPException(404, "API 接入未启用：给令牌勾「API 接入」")
        if not access.has_api(row):
            raise HTTPException(403, "this access token may not use the assistant webhook: tick "
                                     "\"API 接入\" for it under the access tokens")
        if not assistant.enabled(db):
            raise HTTPException(404, "sentinel is off: switch it on in the sentinel settings")
        db.touch_token(row["id"])

    @api.post("/assistants/webhook")
    async def assistant_webhook(request: Request, body: dict[str, Any]):
        """The outside world's way in, for instructions: what the sentinel is
        asked to do (ADR 0073, 0104). Strictly separate from the integration
        messages: a DingTalk message never wakes the sentinel, a webhook
        request never lands in an integration session."""
        _webhook_token(request)
        return _assistant(state.assistant.receive_webhook, body)

    @api.post("/assistants/events")
    async def assistant_events(request: Request, body: dict[str, Any]):
        """The way in for events: what happened, reported to the sentinel
        (ADR 0104). They wait in the pending queue and go to the model
        together, as one turn; there is no receipt."""
        _webhook_token(request)
        return _assistant(state.assistant.receive_event, body)

    @api.get("/assistants/webhook/tasks/{task_id}")
    def assistant_webhook_task(request: Request, task_id: str, shared_links: bool = False):
        """The pusher pulls its turn's status and result — the service never
        calls out. Only turns of the assistant session, only while on."""
        _webhook_token(request)
        task = db.get_task(task_id)
        session = db.get_session(task["session_id"]) if task and task["session_id"] else None
        if task is None or session is None or (session["caller"] or "") != ASSISTANT_CALLER:
            raise HTTPException(404, "no such sentinel turn")
        try:
            refs = json.loads(task.get("shared_files") or "[]")
        except (TypeError, ValueError):
            refs = []
        _sid, base, on = _shared_links_ctx(request, shared_links)
        share_id = _share_id_for_session(session["id"]) if access.panel_token(db, request.headers) else ""
        result = task["result"]
        if on and share_id and base and result and refs:
            result = _rewrite_result(result, refs, share_id, base)
        return {"task_id": task["id"], "status": task["status"], "result": result,
                "shared_files": refs, "share_id": share_id,
                "error": task["error"], "created_at": task["created_at"], "finished_at": task["finished_at"]}

    # -- downstream MCP servers ------------------------------------------------
    @api.get("/downstream")
    def list_downstream():
        live = {c["id"]: c for c in state.downstream.status()}
        out = []
        for row in db.all("SELECT * FROM downstream ORDER BY id"):
            c = live.get(row["id"], {})
            cfg = json.loads(row["config"])
            if cfg.get("headers"):
                cfg["headers"] = {k: mask(v) for k, v in cfg["headers"].items()}
            if cfg.get("env"):
                cfg["env"] = {k: mask(v) for k, v in cfg["env"].items()}
            out.append({
                "id": row["id"], "name": row["name"], "enabled": bool(row["enabled"]), "config": cfg,
                "state": c.get("state", "disabled"), "error": c.get("error", ""), "tools": c.get("tools", []),
                "info": c.get("info", {}), "instructions": c.get("instructions", ""),
            })
        return out

    @api.post("/downstream/import")
    async def import_downstream(body: DownstreamImport):
        try:
            servers = parse_mcp_servers(body.json_text)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        ids = []
        for name, cfg in servers.items():
            db.execute(
                "INSERT INTO downstream(name, config) VALUES(?, ?) "
                "ON CONFLICT(name) DO UPDATE SET config = excluded.config",
                (name, json.dumps(cfg, ensure_ascii=False)),
            )
            ids.append(db.one("SELECT id FROM downstream WHERE name = ?", (name,))["id"])
        for i in ids:
            await state.downstream.reload(i)
        return {"imported": list(servers)}

    @api.put("/downstream/{did}")
    async def update_downstream(did: int, body: DownstreamIn):
        """Edit one server: rename it and replace its config. The list shows the
        values of env and headers masked; a masked value that comes back keeps
        what is stored under that key, so a secret need not be typed again."""
        old = db.one("SELECT * FROM downstream WHERE id = ?", (did,))
        if not old:
            raise HTTPException(404, "server not found")
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "a server needs a name")
        try:
            cfg = parse_mcp_servers({name: body.config})[name]
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        stored = json.loads(old["config"])
        for field in ("env", "headers"):
            if field in cfg:
                before = stored.get(field) or {}
                cfg[field] = {k: keep_or_replace(v, before.get(k, "")) if isinstance(v, str) else v
                              for k, v in cfg[field].items()}
        if db.one("SELECT id FROM downstream WHERE name = ? AND id != ?", (name, did)):
            raise HTTPException(409, f"a server named {name!r} already exists")
        db.execute("UPDATE downstream SET name = ?, config = ? WHERE id = ?",
                   (name, json.dumps(cfg, ensure_ascii=False), did))
        await state.downstream.reload(did)
        return {"ok": True}

    @api.put("/downstream/{did}/enabled")
    async def enable_downstream(did: int, body: EnabledIn):
        db.execute("UPDATE downstream SET enabled = ? WHERE id = ?", (int(body.enabled), did))
        await state.downstream.reload(did)
        return {"ok": True}

    @api.post("/downstream/{did}/reconnect")
    async def reconnect_downstream(did: int):
        await state.downstream.reload(did)
        return {"ok": True}

    @api.delete("/downstream/{did}")
    async def delete_downstream(did: int):
        db.execute("DELETE FROM downstream WHERE id = ?", (did,))
        await state.downstream.reload(did)
        return {"ok": True}

    # -- system instruction file (ADR 0030) -----------------------------------
    @api.get("/system-instructions")
    def get_system_instructions():
        """The system's own AGENTS.md: the file the system-instructions switch
        injects into every prompt when it is on."""
        path = system_instructions_file()
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                return {"path": path, "content": f.read()}
        except OSError:
            return {"path": path, "content": ""}

    @api.put("/system-instructions")
    def put_system_instructions(body: SystemInstructionsIn):
        """Edit the system's own AGENTS.md. The prompt is rebuilt every turn,
        so the next turn picks the change up."""
        path = Path(system_instructions_file())
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body.content, encoding="utf-8")
        except OSError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    # -- system skills ---------------------------------------------------------
    @api.get("/system-skills")
    def list_system_skills():
        """Every skill of the system directory, each with whether it is
        switched on globally: a switched-off one is not offered to any
        conversation until it is switched back on here."""
        off = skills.system_off(db)
        return [{**s, "enabled": s["name"] not in off} for s in skills.system_skills()]

    @api.put("/system-skills/{name}/enabled")
    def set_system_skill_enabled(name: str, body: EnabledIn):
        """Switch one system skill on or off for every conversation (the
        setting ``system_skills_off``); the directory and the session switches
        are not touched."""
        if name not in {s["name"] for s in skills.system_skills()}:
            raise HTTPException(404, "skill not found")
        off = skills.system_off(db)
        (off.discard if body.enabled else off.add)(name)
        db.set_setting("system_skills_off", sorted(off))
        return {"ok": True, "enabled": bool(body.enabled)}

    @api.post("/system-skills/import")
    def import_system_skill(body: SystemSkillImportIn):
        try:
            installed = skills.install_system_skill(body.source, body.value.strip())
        except (ValueError, OSError) as e:
            raise HTTPException(400, str(e))
        return {"installed": installed}

    @api.delete("/system-skills/{name}")
    def delete_system_skill(name: str):
        if not skills.delete_system_skill(name):
            raise HTTPException(404, "skill not found")
        return {"ok": True}

    # -- project MCP (read-only view of a session's repository) ---------------
    @api.get("/sessions/{session_id}/project-mcp")
    async def session_project_mcp(session_id: str):
        session = db.get_session(session_id)
        if not session:
            raise HTTPException(404, "session not found")
        if state.project_mcp is not None:
            try:
                await state.project_mcp.ensure(session["cwd"])
            except Exception:
                pass
        return state.project_mcp.status(session["cwd"]) if state.project_mcp else []

    computer_transport.register(api, state)
    return api
