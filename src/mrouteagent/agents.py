"""Agent 配置内核（spec 0116 / ADR 0116）：YAML 解析、两级查找与一轮装配的纯函数。

一个 agent 是一个 YAML 文件定义的一组配置，在对话、接入、值守三个场景（slot）
上选中它，它就代替主 agent：定义了的 key 覆盖该场景的系统配置并锁定（空列表也
算定义了），没定义的 key 走该场景的系统配置；再经系统上限收口（系统关停的
Skill、停用的系统 MCP、没配地址的生成服务任何 agent 都拿不到）与场景钳制收口
（值守没有定时任务工具、接入不收图片，见 ``SCENARIO_CLAMPS``）。智能体任务
只用通用 agent，不在 agent 位置上（ADR 0133）。每一项都标来源（Agent 定义／系统配置），定义了也不
生效的项标 inactive。提示词只认 ``prompt`` 一个 key（2026-12-12 砍掉
``prompt_file``，文件里还留着它就判为有误）。

文件两级查找：项目 agent 在工作目录到仓库根各层的 ``.agents/agents/``（层级
与 skills._levels 一致，home 不算），系统 agent 在 ``<数据目录>/agents/``；
项目同名优先。一个位置最多 50 个，与 Skill 上限一致。

这是唯一的新接缝：三个位置的装配都改调 :func:`resolve`；通用 agent 不选 agent
时走 agent.py 原路径，不经这里。状态全部从参数传入（settings 快照、系统 MCP
名单等），本模块不做 IO 之外的决定。
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path

import yaml

from . import project_mcp, skills
from .defaults import (ASSISTANT_COMPACTION_THRESHOLD, COMPACTION_THRESHOLD_MAX, COMPACTION_THRESHOLD_MIN,
                       DEFAULT_SETTINGS, DEFAULT_SYSTEM_PROMPT)

SLOTS = ("chat", "integration", "assistant")
# Internal position for custom A2A conversations (spec §3.5): not a panel
# selectable slot; only Agent._selected_agent asks for it.
A2A_SLOT = "a2a"
ALL_SLOTS = (*SLOTS, A2A_SLOT)
SLOT_PAGES = {"chat": "对话设置", "integration": "接入设置", "assistant": "值守设置",
              A2A_SLOT: "A2A 对话"}
SLOT_NAMES = {"chat": "对话", "integration": "接入", "assistant": "值守", A2A_SLOT: "A2A"}
# 自定义 A2A 会话固定关掉的开关（spec §3.5）：YAML 写了也钳制为关（视觉、定时、
# 项目配置、说明文件与技能）；memory/subagents 默认关、YAML 明写可开。
A2A_FIXED_OFF = ("project_mcp", "skills", "project_instructions", "system_instructions",
                 "vision", "schedules")
A2A_CLAMP_REASONS = {
    "project_mcp": "A2A 会话不加载项目 MCP",
    "skills": "A2A 会话不加载项目技能",
    "project_instructions": "A2A 会话不加载项目说明文件",
    "system_instructions": "A2A 会话不加载说明文件",
    "vision": "A2A 会话不处理图片",
    "schedules": "A2A 会话没有定时任务与回送工具",
}
# 场景钳制（2026-12-12；2026-12-21 随任务位置取消只剩两项）：agent 只有一套定义，
# 但有些 key 在某些场景里用不上，装配时强制关掉；agent 定义了的项标成不生效并给出警告。
SCENARIO_CLAMPS = {
    "schedules": ("assistant",),
    "vision": ("integration",),
    "computer": ("assistant",),
}
SCENARIO_CLAMP_REASONS = {
    "schedules": "值守场景没有定时任务工具",
    "vision": "接入场景不收图片",
    "computer": "值守轮不跨机（外发工具只在本机值守管理器上装配）",
}
COMPUTER_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")
COMPUTER_RESERVED = {"local"}
AGENT_SUBDIR = (".agents", "agents")
SUFFIXES = (".yaml", ".yml")
MAX_AGENTS = 100  # 列表上限（dx ADR 0148）
MAX_NAME_CHARS = 64
RESERVED_NAMES = {"main"}  # main 留给主 agent
MAX_DESCRIPTION_CHARS = 200
MAX_PROMPT_CHARS = 40_000
MAX_SKILL_CHARS = skills.MAX_SKILL_CHARS  # 单个 SKILL.md 的上限（与点名技能同值）
MAX_SKILLS_CHARS = 120_000  # <agent_skills> 的合计上限
ASSISTANT_MAX_STEPS = 90  # 值守常驻会话的步数（assistant.ensure_session 同值）

# agent 可写的布尔开关（ADR 0116 第 4 节）；委派能力由 subagents 一项决定。
BOOL_KEYS = ("modify_exec", "bash_bg", "schedules", "subagents", "vision", "image_gen", "video_gen",
             "memory", "project_instructions", "system_instructions", "a2a", "internal")
LIST_KEYS = ("skills", "mcp", "tools_allow", "tools_deny")
ALL_KEYS = ("name", "description", "icon", "prompt", "model", "computer", *BOOL_KEYS, *LIST_KEYS,
            "compaction_threshold", "max_steps", "timeout_s", "parent")

NAME_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,63})\Z")

# 测试用：覆盖系统 agent 目录（同 skills.SYSTEM_SKILLS_ROOT 的做法）。
SYSTEM_AGENTS_ROOT: str | None = None


class AgentError(Exception):
    """agent 配置不能用于一轮：文件缺失、YAML 有误或内容越界。消息写明是
    哪个 agent、错在哪；该轮失败、不退回通用 agent（悄悄放宽权限）。"""


def system_agents_dir() -> str:
    """系统 agent 目录：``<数据目录>/agents``。``MROUTEAGENT_SYSTEM_AGENTS_DIR``
    （或 ``MROUTEAGENT_HOME``）覆盖数据目录，``SYSTEM_AGENTS_ROOT`` 覆盖一切（测试用）。"""
    if SYSTEM_AGENTS_ROOT:
        return str(SYSTEM_AGENTS_ROOT)
    override = os.environ.get("MROUTEAGENT_SYSTEM_AGENTS_DIR") or os.environ.get("MROUTEAGENT_HOME")
    base = Path(override) if override else Path.home() / ".mrouteagent"
    return str(base / "agents")


def name_problem(name: str) -> str:
    """文件名不合命名规则的原因（字母数字-_, 大小写均可、字母数字开头、≤64、main
    保留不计大小写）；合规返回空串。"""
    if name.lower() in RESERVED_NAMES:
        return "名字 main 保留给通用 agent"
    if not NAME_RE.match(name):
        return "名字只能用字母、数字、-、_，以字母或数字开头，最长 64 个字符"
    return ""


def project_dirs(cwd: str) -> list[str]:
    """工作目录到仓库根各层的 ``.agents/agents`` 目录，近层在前；层级与
    skills._levels 一致，home 永远不算一层。"""
    return [os.path.join(level, *AGENT_SUBDIR) for level in skills._levels(cwd)]


def find(cwd: str, name: str, system_dir: str | None = None) -> str | None:
    """按名字找一个 agent 的文件：项目各层近层优先，其次系统目录；名字不合规
    或找不到返回 None。只找文件，不读内容。"""
    if name_problem(name):
        return None
    directories = project_dirs(cwd) + [str(system_dir if system_dir is not None else system_agents_dir())]
    for directory in directories:
        for suffix in SUFFIXES:
            file = os.path.join(directory, name + suffix)
            if os.path.isfile(file):
                return file
    return None


def find_system(name: str, system_dir: str | None = None) -> str | None:
    """Only the system directory (published A2A agents never resolve a project
    copy of the same name; spec §3.3/ADR 0142 §4)."""
    if name_problem(name):
        return None
    directory = str(system_dir if system_dir is not None else system_agents_dir())
    for suffix in SUFFIXES:
        file = os.path.join(directory, name + suffix)
        if os.path.isfile(file):
            return file
    return None


def parse(text: str, name: str, path: str = "") -> dict:
    """解析并校验一份 agent 的 YAML 文本 → 定义 {name, path, keys, notes}。
    key 全部第一层平铺；类型或范围越界、description 缺失抛 AgentError（整个
    文件判为有误），不认识的 key 忽略并记进 notes。"""
    where = f"（{path}）" if path else ""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise AgentError(f"agent <{name}> YAML 解析失败{where}：{str(e).splitlines()[0]}") from e
    if not isinstance(data, dict):
        raise AgentError(f"agent <{name}> 的 YAML 必须是第一层平铺的 key: value 映射{where}")
    notes = [f"忽略不认识的 key：{k}" for k in data if k not in ALL_KEYS]
    keys: dict = {}
    desc = data.get("description")
    if not isinstance(desc, str) or not desc.strip():
        raise AgentError(f"agent <{name}> 缺少 description（必填字符串，最多 200 字）{where}")
    if len(desc) > MAX_DESCRIPTION_CHARS:
        raise AgentError(f"agent <{name}> 的 description 超过 {MAX_DESCRIPTION_CHARS} 字{where}")
    keys["description"] = desc
    display = data.get("name")
    if display is not None:
        if not isinstance(display, str) or not display.strip() or "\n" in display or "\r" in display:
            raise AgentError(f"agent <{name}> 的 name 必须是非空的单行字符串（最多 {MAX_NAME_CHARS} 字）{where}")
        display = display.strip()
        if len(display) > MAX_NAME_CHARS:
            raise AgentError(f"agent <{name}> 的 name 超过 {MAX_NAME_CHARS} 字{where}")
        keys["name"] = display
    icon = data.get("icon")
    if icon is not None and (not isinstance(icon, str) or not icon.strip()):
        raise AgentError(f"agent <{name}> 的 icon 必须是非空字符串{where}")
    if icon is not None:
        keys["icon"] = icon
    prompt = data.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, str) or not prompt.strip():
            raise AgentError(f"agent <{name}> 的 prompt 必须是非空字符串{where}")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise AgentError(f"agent <{name}> 的 prompt 超过 {MAX_PROMPT_CHARS} 字{where}")
        keys["prompt"] = prompt
    if "prompt_file" in data:
        raise AgentError(f"agent <{name}> 已不再支持 prompt_file，请把提示词内容写进 prompt{where}")
    model = data.get("model")
    if model is not None:
        if not isinstance(model, dict) or sorted(model) not in (["auto"], ["pin"]):
            raise AgentError(f"agent <{name}> 的 model 必须是 {{auto: 排序模式}} 或 {{pin: 供应商名/模型ID}}，只写一个{where}")
        value = model.get("auto", model.get("pin"))
        if not isinstance(value, str) or not value.strip():
            raise AgentError(f"agent <{name}> 的 model 值必须是非空字符串{where}")
        keys["model"] = model
    if "parent" in data:
        parent = data["parent"]
        if (not isinstance(parent, str) or not parent.strip() or "\n" in parent or "\r" in parent
                or not NAME_RE.match(parent.strip())):
            raise AgentError(f"agent <{name}> 的 parent 必须是合规的 agent 名{where}")
        keys["parent"] = parent.strip()
    for key in BOOL_KEYS:
        if key in data:
            if not isinstance(data[key], bool):
                raise AgentError(f"agent <{name}> 的 {key} 必须是 true/false{where}")
            keys[key] = data[key]
    computer = data.get("computer")
    if computer is not None:
        if (not isinstance(computer, str) or not computer or "\n" in computer or "\r" in computer
                or computer.strip() != computer or computer in COMPUTER_RESERVED
                or not COMPUTER_ID_RE.match(computer)):
            raise AgentError(
                f"agent <{name}> 的 computer 必须是电脑标识（小写字母、数字、-、_，以字母或数字开头，最长 32 个字符，不能是 local）{where}")
        keys["computer"] = computer
    for key in LIST_KEYS:
        if key in data:
            value = data[key]
            if not isinstance(value, list) or any(not isinstance(v, str) or not v.strip() for v in value):
                raise AgentError(f"agent <{name}> 的 {key} 必须是非空字符串的列表{where}")
            keys[key] = value
    threshold = data.get("compaction_threshold")
    if threshold is not None:
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) \
                or not (COMPACTION_THRESHOLD_MIN <= threshold <= COMPACTION_THRESHOLD_MAX):
            raise AgentError(f"agent <{name}> 的 compaction_threshold 必须是 "
                             f"{COMPACTION_THRESHOLD_MIN}–{COMPACTION_THRESHOLD_MAX} 之间的数{where}")
        keys["compaction_threshold"] = float(threshold)
    for key in ("max_steps", "timeout_s"):
        if key in data:
            value = data[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise AgentError(f"agent <{name}> 的 {key} 必须是不小于 0 的整数（0 为不限）{where}")
            keys[key] = value
    return {"name": name, "path": path, "keys": keys, "notes": notes}


def load(path: str, name: str | None = None) -> dict:
    """读入并校验一个 agent 文件 → 定义（parse）。文件读不了或有误抛
    AgentError，消息带文件路径与原因。"""
    name = name or os.path.splitext(os.path.basename(path))[0]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError as e:
        raise AgentError(f"agent <{name}> 读不了文件（{path}）：{e}") from e
    return parse(text, name, path)


def display_name(cwd: str, name: str, system_dir: str | None = None, db=None) -> str:
    """agent 对外显示的名字：YAML 的 ``name``，没定义就是 agent 名本身。
    找不到文件或文件有误时退回 agent 名，不抛错——显示名不该让一轮失败。
    给了 db 时，文件找不到再查远程 A2A Agent 的显示名（ADR 0149）。"""
    if db is None and system_dir is not None and not isinstance(system_dir, (str, os.PathLike)):
        db, system_dir = system_dir, None
    if not name:
        return ""
    path = find(cwd, name, system_dir)
    if path is None:
        if db is not None:
            try:
                row = db.get_remote_agent(name)
            except Exception:
                row = None
            if row is not None:
                return row.get("display_name") or name
        return name
    try:
        return load(path, name)["keys"].get("name") or name
    except AgentError:
        return name


def list_agents(cwd: str | None = None, system_dir: str | None = None) -> list[dict]:
    """一个位置的 agent 清单（最多 MAX_AGENTS 个）：项目各层在前、系统在后，
    按文件名排序；同名项目优先（被盖住的标 shadowed）。名字不合规或内容有误
    的文件照样列出，errors 写明原因——设置页要用这份清单收问题。"""
    # project_dirs 返回的已是拼好 .agents/agents 的目录
    levels = [(d, "project") for d in project_dirs(cwd or ".")]
    levels.append((str(system_dir if system_dir is not None else system_agents_dir()), "system"))
    found: list[dict] = []
    for directory, source in levels:
        try:
            entries = sorted(os.listdir(directory))
        except OSError:
            continue
        for entry in entries:
            file = os.path.join(directory, entry)
            if not entry.endswith(SUFFIXES) or not os.path.isfile(file):
                continue
            name = os.path.splitext(entry)[0]
            item = {"name": name, "display_name": name, "path": file, "source": source,
                    "system": source == "system",
                    "ok": False, "errors": [], "notes": [], "description": "", "icon": "🤖",
                    "model": None, "computer": "", "subagents": None, "a2a": False,
                    "internal": False, "parent": "",
                    "shadowed": any(f["name"] == name for f in found)}
            problem = name_problem(name)
            if problem:
                item["errors"].append(problem)
            else:
                try:
                    definition = load(file, name)
                    item.update(ok=True, display_name=definition["keys"].get("name") or name,
                                description=definition["keys"]["description"],
                                icon=definition["keys"].get("icon", "🤖"),
                                model=definition["keys"].get("model"),
                                computer=definition["keys"].get("computer") or "",
                                subagents=definition["keys"].get("subagents"),
                                a2a=bool(definition["keys"].get("a2a")),
                                internal=bool(definition["keys"].get("internal")),
                                parent=definition["keys"].get("parent") or "",
                                notes=definition["notes"])
                except AgentError as e:
                    item["errors"].append(str(e))
            found.append(item)
            if len(found) >= MAX_AGENTS:
                return found
    return found


def available(cwd: str, system_dir: str | None = None, db=None) -> list[dict]:
    """该工作目录可用的 agent（项目优先，只列加载成功的；`internal: true`
    不进这份清单——它只出现在 Agent 设置页和按名字的解析里，ADR 0148）：委派段与
    「找不到 agent」的报错列这份。给了 db 时含远程 A2A Agent（被项目/系统同名
    遮住的不列）。"""
    if db is None and system_dir is not None and not isinstance(system_dir, (str, os.PathLike)):
        db, system_dir = system_dir, None
    local = list_agents(cwd, system_dir)
    out = [a for a in local if a["ok"] and not a.get("internal")]
    if db is not None:
        taken = {str(a["name"]).lower() for a in local}
        try:
            from . import remote_agent
            rows = remote_agent.list_remote(db)
        except Exception:
            rows = []
        for row in rows:
            if str(row["name"]).lower() in taken:
                continue
            out.append(remote_agent.list_item(row))
    return out


PARENT_NOTE_PREFIX = "parent: "


def resolve_tree(items: list[dict]) -> list[dict]:
    """已核过的 `parent` 与树先序（纯函数，ADR 0148 补充二）。

    - 每个 item 的 `parent` 换成已核过的值：指向不存在、指向自己、成环的置空
      （按一级显示）并往 `notes` 里加一条 `parent: ...` 提示；成环时环上每个都
      回到一级，挂在环上的仍留在原处（它的 parent 指向环上节点，仍然有效）。
    - 同名遮盖按生效者算：被遮盖项不参与树结构（parent 置空、不加提示），
      各项对 parent 是否存在的判断只看生效（非 shadowed）的名字。
    - 顺序为树的先序：项目一级在前、系统一级在后，同级按名字；子级跟在父级后
      并递归；被遮盖项保留在列表末尾（供设置页收问题，不重复）。"""
    copies: list[dict] = []
    for raw in items:
        item = dict(raw)
        item["errors"] = list(raw.get("errors") or [])
        item["notes"] = list(raw.get("notes") or [])
        item["parent"] = str(raw.get("parent") or "").strip()
        copies.append(item)
    effective: dict[str, dict] = {}
    shadowed: list[dict] = []
    for item in copies:
        name = str(item.get("name") or "")
        if item.get("shadowed") or not name or name in effective:
            item["parent"] = ""
            shadowed.append(item)
        else:
            effective[name] = item
    for name, item in effective.items():
        if (item.get("source") or "") == "remote" or item.get("kind") == "remote":
            item["parent"] = ""  # 远程 A2A 永远是一级叶子（与前端一致）
            continue
        parent = item["parent"]
        if not parent:
            continue
        if parent == name:
            item["parent"] = ""
            item["notes"].append(PARENT_NOTE_PREFIX + "不能指向自己，按一级显示")
        elif parent not in effective:
            item["parent"] = ""
            item["notes"].append(PARENT_NOTE_PREFIX + f"上级 <{parent}> 不存在，按一级显示")
        elif (effective[parent].get("source") or "") == "remote" \
                or effective[parent].get("kind") == "remote":
            # 本地 Agent 不挂到远程 A2A 名下（前端对远程父级不建立层级）。
            item["parent"] = ""
    state: dict[str, int] = {}
    for start in list(effective):
        if state.get(start) == 2:
            continue
        path: list[str] = []
        seen: dict[str, int] = {}
        cur = start
        while cur and cur in effective and state.get(cur) != 2 and cur not in seen:
            seen[cur] = len(path)
            path.append(cur)
            cur = effective[cur]["parent"]
        if cur and cur in seen:
            cycle = path[seen[cur]:]
            label = " → ".join(cycle + [cycle[0]])
            for name in cycle:
                effective[name]["parent"] = ""
                effective[name]["notes"].append(PARENT_NOTE_PREFIX + f"成环（{label}），按一级显示")
        for name in path:
            state[name] = 2
    children: dict[str, list[dict]] = {name: [] for name in effective}
    roots: list[dict] = []
    for name, item in effective.items():
        parent = item["parent"]
        if parent and parent in effective:
            children[parent].append(item)
        else:
            roots.append(item)
    def _root_rank(it: dict) -> int:
        source = it.get("source") or ""
        if source == "project":
            return 0
        if source == "remote" or it.get("kind") == "remote":
            return 2
        return 1

    roots.sort(key=lambda it: (_root_rank(it), it.get("name") or ""))
    ordered: list[dict] = []

    def visit(item: dict) -> None:
        ordered.append(item)
        for kid in sorted(children.get(str(item.get("name") or ""), []), key=lambda it: it.get("name") or ""):
            visit(kid)

    for root in roots:
        visit(root)
    ordered.extend(shadowed)
    return ordered


def tree(cwd: str | None = None, system_dir: str | None = None) -> list[dict]:
    """该位置的 agent 清单，带已核过的 `parent` 与树先序（见 resolve_tree）。"""
    return resolve_tree(list_agents(cwd, system_dir))


def check_selection(name, cwd: str, db=None) -> str:
    """设置页选中项的校验：空＝通用 agent；否则名字合规、文件存在且内容有效。
    有问题抛 AgentError，调用方（面板接口）翻成 400；这里不替人改选别的 agent。
    给了 db 时，文件找不到再查远程 A2A Agent（ADR 0149）。"""
    name = str(name or "").strip()
    if not name:
        return ""
    problem = name_problem(name)
    if problem:
        raise AgentError(f"agent <{name}> 不合规：{problem}")
    path = find(cwd, name)
    if path is None:
        if db is not None:
            try:
                row = db.get_remote_agent(name)
            except Exception:
                row = None
            if row is not None:
                return name
        names = [a["name"] for a in available(cwd, db=db)]
        hint = f"；可用的 agent：{', '.join(names)}" if names else "（该目录与系统目录都没有可用的 agent）"
        raise AgentError(f"找不到 agent <{name}>：工作目录到仓库根的 .agents/agents 与系统目录都查过了{hint}")
    load(path, name)  # 有误的文件不能在设置页被选中
    return name


def model_fields(db, name: str, cwd: str) -> dict | None:
    """agent 定义的``model``转成会话的 {model_id, auto_order}（与面板切换
    会话 agent 同一语义）：pin 指向可用模型才钉死，auto 存排序模式，
    ``auto: random``保持每轮重抽；没定义 model 或 pin 失效返回 None，
    由调用方的位置系统配置决定（说明，不是失败，ADR 0116 §7）。"""
    if not name:
        return None
    path = find(cwd, name)
    if path is None:
        return None
    try:
        model = load(path, name)["keys"].get("model")
    except AgentError:
        return None
    if not model:
        return None
    if "pin" in model:
        label = model["pin"].strip()
        row = db.one("SELECT m.id, m.enabled, p.enabled AS provider_enabled FROM models m "
                     "JOIN providers p ON p.id = m.provider_id "
                     "WHERE p.name || '/' || m.model = ?", (label,))
        if row is None or not row["enabled"] or not row["provider_enabled"]:
            return None
        return {"model_id": int(row["id"]), "auto_order": None}
    order = str(model["auto"]).strip()
    if order in ("random", "low", "high", "usage", "delivery", "speed"):
        return {"model_id": None, "auto_order": order}
    return None


# -- 各位置的系统配置（ADR 0116 第 2 节） ----------------------------------------

_CHAT_SWITCHES = {
    "project_mcp": "default_session_mcp",
    "skills": "default_session_skills",
    "system": "default_session_system",
    "schedules": "default_session_schedules",
    "tasks": "default_session_tasks",
    "subagents": "default_session_tasks",  # 通用 agent 的委派开关就是任务工具开关
    "bash_bg": "default_session_bash_bg",
    "modify_exec": "default_session_modify_exec",
    "project_instructions": "default_session_project_instructions",
    "system_instructions": "default_session_system_instructions",
    "vision": "default_session_vision",
    "image_gen": "default_session_image_gen",
    "video_gen": "default_session_video_gen",
    "memory": "default_session_memory",
}
# 接入会话的开关键（integrations.SWITCH_KEYS 同源）
_INTEGRATION_SWITCHES = ("modify_exec", "bash_bg", "memory", "schedules", "tasks",
                         "system_instructions", "system_mcp", "system")


def _bool(s: dict, key: str) -> bool:
    return bool(s.get(key, DEFAULT_SETTINGS.get(key)))


def _int(s: dict, key: str) -> int:
    try:
        return max(0, int(s.get(key, DEFAULT_SETTINGS.get(key)) or 0))
    except (TypeError, ValueError):
        return max(0, int(DEFAULT_SETTINGS.get(key) or 0))


def _fraction(s: dict, key: str) -> float:
    try:
        value = float(s.get(key, DEFAULT_SETTINGS.get(key)))
    except (TypeError, ValueError):
        value = float(DEFAULT_SETTINGS.get(key) or 0)
    return min(COMPACTION_THRESHOLD_MAX, max(COMPACTION_THRESHOLD_MIN, value))


def system_config(slot: str, settings: dict) -> dict:
    """一个位置的系统配置：agent 没定义的 key 走这里。settings 是
    agent.load_settings 的快照，缺的键用 DEFAULT_SETTINGS 兜底。"""
    s = settings or {}
    if slot == "chat":
        switches = {key: bool(s.get(sk, DEFAULT_SETTINGS.get(sk))) for key, sk in _CHAT_SWITCHES.items()}
        return {"page": SLOT_PAGES[slot], "switches": switches, "computer": "",
                "model": {"sort": str(s.get("model_sort_chat", DEFAULT_SETTINGS["model_sort_chat"]))},
                "max_steps": _int(s, "max_steps_chat"), "timeout_s": _int(s, "chat_timeout_s"),
                "compaction_threshold": _fraction(s, "compaction_threshold_chat")}
    if slot == "integration":
        saved = s.get("integration_switches")
        saved = saved if isinstance(saved, dict) else {}
        switches = {key: saved.get(key) is not False for key in _INTEGRATION_SWITCHES}
        switches["subagents"] = switches["tasks"]
        # ADR 0058：接入不收图片，也不加载项目配置
        switches.update(vision=False, project_mcp=False, skills=False, project_instructions=False,
                        image_gen=False, video_gen=False)
        pin = _int(s, "integration_model_id")
        model = {"pin": pin} if pin > 0 else {"sort": str(s.get("integration_model_sort", DEFAULT_SETTINGS["integration_model_sort"]))}
        return {"page": SLOT_PAGES[slot], "switches": switches, "model": model, "computer": "",
                "max_steps": _int(s, "integration_max_steps"), "timeout_s": _int(s, "integration_timeout_s"),
                "compaction_threshold": _fraction(s, "integration_compaction_threshold")}
    if slot == "assistant":
        switches = {key: bool(s.get(sk, DEFAULT_SETTINGS.get(sk))) for key, sk in _CHAT_SWITCHES.items()}
        switches["schedules"] = False  # 位置硬限制：值守没有定时任务工具
        pin = _int(s, "assistant_model_id")
        model = {"pin": pin} if pin > 0 else {"sort": str(s.get("assistant_model_sort", DEFAULT_SETTINGS["assistant_model_sort"]))}
        return {"page": SLOT_PAGES[slot], "switches": switches, "model": model, "computer": "",
                "max_steps": ASSISTANT_MAX_STEPS, "timeout_s": 0,
                "compaction_threshold": ASSISTANT_COMPACTION_THRESHOLD}
    if slot == A2A_SLOT:
        # 自定义 A2A 会话（spec §3.5）：沿用对话设置的限额与开关，但项目配置、
        # 说明文件、技能、图片、定时任务与记忆/任务工具默认全关。可执行的本地
        # 工具（modify_exec/bash_bg）与生成开关按对话设置走；YAML 可明写其它项。
        switches = {key: bool(s.get(sk, DEFAULT_SETTINGS.get(sk))) for key, sk in _CHAT_SWITCHES.items()}
        switches.update(project_mcp=False, system_mcp=False, skills=False, system=False,
                        project_instructions=False, system_instructions=False,
                        vision=False, schedules=False, memory=False, subagents=False, tasks=False)
        return {"page": SLOT_PAGES[slot], "switches": switches,
                "model": {"sort": str(s.get("model_sort_chat", DEFAULT_SETTINGS["model_sort_chat"]))},
                "computer": "",
                "max_steps": _int(s, "max_steps_chat"), "timeout_s": _int(s, "chat_timeout_s"),
                "compaction_threshold": _fraction(s, "compaction_threshold_chat")}
    raise ValueError(f"未知位置 {slot!r}（可选：{'/'.join(SLOTS)}）")


# -- 提示词合成 -----------------------------------------------------------------

def split_template(template: str) -> tuple[str, str]:
    """系统模板从第一行 ``<environment>`` 处切成（前段＝角色＋``<rules>``，
    后段＝环境、模式段、工具纪律、委派段）。模板缺该行时前段是整份模板，
    后段取默认模板的后段。"""
    lines = template.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.strip() == "<environment>":
            return "".join(lines[:i]), "".join(lines[i:])
    return template, split_template(DEFAULT_SYSTEM_PROMPT)[1]


def swap_head(template: str, head: str) -> str:
    """把 agent 定义的「角色 + ``<rules>``」整段装进模板：前段整个换掉，后段
    原样保留（缺 ``<environment>`` 的模板用默认模板的后段）。``{cwd}``
    ``{date}`` ``{os}`` ``{session_id}`` 等占位符留在模板里，由
    agent.render_system_prompt 逐轮填。"""
    tail = split_template(template)[1]
    if not tail:
        return head
    return head.rstrip() + "\n\n" + tail


def prompt_head(definition: dict) -> str:
    """agent 定义的提示词前段；没定义 ``prompt`` 返回空串（2026-12-12 起只有
    ``prompt`` 一个 key，``prompt_file`` 已不再支持）。"""
    return definition["keys"].get("prompt", "")


def scenario_limits() -> list[dict]:
    """场景钳制表，给界面打标识用：[{key, scenarios, reason}]。"""
    return [{"key": key, "scenarios": list(slots), "reason": SCENARIO_CLAMP_REASONS[key]}
            for key, slots in SCENARIO_CLAMPS.items()]


def _skill_body(path: str, name: str) -> str:
    """SKILL.md 去 front matter 后的正文；超过 MAX_SKILL_CHARS 抛 AgentError
    （文件判有误）。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            body = f.read(MAX_SKILL_CHARS + 1)
    except OSError as e:
        raise AgentError(f"agent 列的 Skill <{name}> 读不了（{path}）：{e}") from e
    if len(body) > MAX_SKILL_CHARS:
        raise AgentError(f"agent 列的 Skill <{name}> 的 SKILL.md 超过 {MAX_SKILL_CHARS} 字（{path}）")
    if body.lstrip().startswith("---"):  # front matter：名字与说明已在别处，正文从结束行后开始
        m = re.search(r"^(---|\.\.\.)[ \t]*$", body.lstrip()[3:], re.M)
        if m:
            body = body.lstrip()[3 + m.end():]
    return body.strip()


def skills_section(cwd: str, names: list[str], system_off=(), system_dir: str | None = None) -> tuple[str, list[dict]]:
    """agent 定义的 ``skills`` 名单 →（``<agent_skills>`` 段全文，各 Skill 状态）。
    按名单顺序：先在工作目录到仓库根的 .agents/skills、.claude/skills 找，
    找不到再找系统 Skill（被 system_off 关掉的跳过，项目同名保留）；找不到
    只记状态不失败。单文件超过 MAX_SKILL_CHARS 或合计超过 MAX_SKILLS_CHARS
    抛 AgentError（文件判有误）。"""
    by_name = {s["name"]: s for s in skills.discover(cwd, system=True, system_dir=system_dir, system_off=None)}
    off = set(system_off or ())
    blocks, statuses, total = [], [], 0
    for name in names:
        skill = by_name.get(name)
        if skill is None:
            statuses.append({"name": name, "source": None, "path": "", "chars": 0, "ok": False, "reason": "找不到"})
            continue
        if skill.get("system") and name in off:
            statuses.append({"name": name, "source": "system", "path": skill["path"], "chars": 0,
                             "ok": False, "reason": "被系统关掉"})
            continue
        body = _skill_body(skill["path"], name)
        total += len(body)
        if total > MAX_SKILLS_CHARS:
            raise AgentError(f"agent 列的 Skill 合计超过 {MAX_SKILLS_CHARS} 字（加到 <{name}> 时超限）")
        blocks.append(f'<skill name="{name}">\n{body}\n\nBase directory of this skill: '
                      f'{os.path.dirname(skill["path"])}\n'
                      "Relative paths in the instructions above start from this directory.\n</skill>")
        statuses.append({"name": name, "source": "system" if skill.get("system") else "project",
                         "path": skill["path"], "chars": len(body), "ok": True, "reason": ""})
    if not blocks:
        return "", statuses
    section = ("<agent_skills>\n"
               "The agent's configuration lists these skills by name; their instructions follow in full, "
               "so there is no load_skill tool here. Use each block's base directory for the relative "
               "paths its instructions mention.\n\n" + "\n\n".join(blocks) + "\n</agent_skills>")
    return section, statuses


def mcp_servers(cwd: str, names: list[str], known=(), disabled=()) -> list[dict]:
    """agent 定义的 ``mcp`` 名单 → 各服务器的解析状态：先找 cwd 所在仓库的
    .mcp.json（项目同名优先，规则同工具装配），其次系统服务器（停用的跳过）。
    找不到或停用只记状态，不让一轮失败。"""
    project = project_mcp.load(cwd)
    known, disabled = list(known or ()), set(disabled or ())
    out = []
    for name in names:
        if name in project:
            out.append({"name": name, "source": "project", "ok": True, "reason": ""})
        elif name in disabled:
            out.append({"name": name, "source": "system", "ok": False, "reason": "被系统停用"})
        elif name in known:
            out.append({"name": name, "source": "system", "ok": True, "reason": ""})
        else:
            out.append({"name": name, "source": None, "ok": False, "reason": "找不到"})
    return out


# -- 一轮装配 -------------------------------------------------------------------

def assemble(slot: str, definition: dict, cwd: str, settings: dict, *, system_dir: str | None = None,
             system_prompt: str | None = None, system_mcp=(), system_mcp_disabled=(),
             image_gen_ready: bool = False, video_gen_ready: bool = False, outbound: bool = False,
             skills_dir: str | None = None) -> dict:
    """一轮的完整装配：该位置的系统配置 + agent 定义了的 key 逐项覆盖（空列表
    也算定义了）+ 系统上限收口 + 位置硬限制收口。definition 是 parse 过的定义
    （resolve 先 find + load）；settings 是 load_settings 的快照；
    ``system_prompt`` 缺省用默认模板；``system_mcp`` / ``system_mcp_disabled``
    是系统 MCP 服务器的名单与停用名单；``image_gen_ready`` / ``video_gen_ready``
    由调用方按 generation.service_available 算好传入；``outbound`` 是值守外发
    白名单非空且接入开着（send_message 的条件，ADR 0073）。产出见模块 docstring：
    keys 逐项 {value, source, active, note?}，switches / model / max_steps /
    timeout_s / compaction_threshold / prompt / agent_skills 是接线用的平铺值，
    warnings 是「有提示」（不失败）。"""
    if slot not in ALL_SLOTS:
        raise ValueError(f"未知位置 {slot!r}（可选：{'/'.join(SLOTS)}）")
    keys = definition["keys"]
    syscfg = system_config(slot, settings)
    warnings: list[str] = []
    out: dict = {"name": definition["name"],
                 "display_name": definition["keys"].get("name") or definition["name"],
                 "path": definition["path"], "slot": slot,
                 "page": syscfg["page"], "keys": {}, "switches": {}, "model": None,
                 "max_steps": 0, "timeout_s": 0, "compaction_threshold": 0.0,
                 "prompt": "", "prompt_head": "", "prompt_swapped": False,
                 "computer": keys.get("computer", ""),
                 "agent_skills": "", "skill_files": [], "mcp": [],
                 "tools_allow": [], "tools_deny": [], "warnings": warnings,
                 "notes": list(definition["notes"])}
    here = {os.path.abspath(d) for d in project_dirs(cwd)}
    out["source"] = "project" if os.path.abspath(os.path.dirname(definition["path"])) in here else "system"

    def put(key: str, value, source: str, active: bool = True, note: str | None = None) -> None:
        entry = {"value": value, "source": source, "active": active}
        if note:
            entry["note"] = note
        out["keys"][key] = entry

    switches = dict(syscfg["switches"])  # 与 keys 一趟同步填：定义了就覆盖
    for key in BOOL_KEYS:
        if key in keys:
            put(key, keys[key], "agent")
            switches[key] = keys[key]
        else:
            put(key, switches.get(key), "system")  # 没定义：走该位置的系统配置
    for key in LIST_KEYS:
        if key in keys:
            put(key, keys[key], "agent")
        elif key in ("tools_allow", "tools_deny"):
            put(key, [], "system", note="不过滤")  # 没定义：工具名单原样
        else:  # skills / mcp 没定义：走系统配置的对应开关，不是空名单
            put(key, None, "system", note=f"走系统配置：{syscfg['page']}")
    if "computer" in keys:
        put("computer", keys["computer"], "agent")
    else:
        put("computer", "", "system", note="走系统配置：本机（不绑定电脑）")
    put("description", keys["description"], "agent")
    put("icon", keys.get("icon", "🤖"), "agent", note=None if "icon" in keys else "默认值")
    # parent 只影响显示：详情里的这一行照原样给出写下的值（ADR 0148 补充二）。
    if "parent" in keys:
        put("parent", keys["parent"], "agent")
    else:
        put("parent", "", "system", note="走系统配置：无上级")
    if keys.get("model") is not None:
        put("model", keys["model"], "agent")
    else:
        put("model", syscfg["model"], "system")
    for key, default in (("max_steps", syscfg["max_steps"]), ("timeout_s", syscfg["timeout_s"]),
                         ("compaction_threshold", syscfg["compaction_threshold"])):
        if key in keys:
            put(key, keys[key], "agent")
        else:
            put(key, default, "system")
    out["model"] = keys.get("model", syscfg["model"])
    out["max_steps"] = keys.get("max_steps", syscfg["max_steps"])
    out["timeout_s"] = keys.get("timeout_s", syscfg["timeout_s"])
    out["compaction_threshold"] = keys.get("compaction_threshold", syscfg["compaction_threshold"])

    # 场景钳制：定义是统一的，有些 key 在这个场景用不上（ADR 0116 第 2 节）。
    # 定义了也不生效的项标出来（设置页划掉）并警告，不失败。
    for key, slots in SCENARIO_CLAMPS.items():
        if slot not in slots:
            continue
        if key == "computer":
            out["computer"] = ""
            entry = out["keys"].get("computer")
            if entry and entry["source"] == "agent" and entry["value"]:
                entry["active"] = False
                warnings.append(f"computer 定义了但{SLOT_NAMES[slot]}场景不适用"
                                f"（{SCENARIO_CLAMP_REASONS[key]}），已钳制为不生效")
            continue
        switches[key] = False
        entry = out["keys"].get(key)
        if entry and entry["source"] == "agent" and entry["value"]:
            entry["active"] = False
            warnings.append(f"{key} 定义了但{SLOT_NAMES[slot]}场景不适用"
                            f"（{SCENARIO_CLAMP_REASONS[key]}），已钳制为关闭")
    if slot == A2A_SLOT:
        # 固定关（spec §3.5）：YAML 写了也钳制为关（项目 MCP/Skills/说明文件、
        # 图片、定时任务）。YAML 明写的其它开关（如 memory/subagents）已生效。
        for key in A2A_FIXED_OFF:
            switches[key] = False
            entry = out["keys"].get(key)
            if entry and entry["source"] == "agent" and entry["value"]:
                entry["active"] = False
                warnings.append(f"{key} 定义了但 A2A 场景不适用"
                                f"（{A2A_CLAMP_REASONS[key]}），已钳制为关闭")
    switches["tasks"] = switches["subagents"]  # 委派能力只由 subagents 决定（ADR 0116）
    switches["skills_full"] = "skills" in keys and slot != A2A_SLOT  # 定义了 skills：全文进提示词，没有 load_skill
    switches["skill_tool"] = not switches["skills_full"]
    switches["send_message"] = bool(outbound) if slot == "assistant" else False
    out["switches"] = switches

    # 系统上限收口：没配地址的生成服务，任何 agent 都拿不到；agent 自己定义
    # 了的才有「有提示」（系统配置本来就开着的，和通用 agent 一样只是不装工具）。
    for key, ready, label in (("image_gen", image_gen_ready, "图片"), ("video_gen", video_gen_ready, "视频")):
        if switches.get(key) and not ready:
            switches[key] = False
            out["keys"][key]["note"] = "生成服务未配置地址"
            if key in keys:
                warnings.append(f"生成{label}服务未配置地址，{key} 拿不到生成工具")

    # 系统 Skill 上限收口：system_skills_off 关掉的，任何 agent 都拿不到。
    off = settings.get("system_skills_off")
    off = off if isinstance(off, list) else []
    if "skills" in keys:
        if slot == A2A_SLOT:
            entry = out["keys"].get("skills")
            if entry:
                entry["active"] = False
            warnings.append("skills 定义了但 A2A 场景不适用（A2A 会话不加载项目技能），已忽略")
        else:
            section, statuses = skills_section(cwd, keys["skills"], system_off=off, system_dir=skills_dir)
            out["agent_skills"], out["skill_files"] = section, statuses
            warnings += [f"Skill <{s['name']}> {s['reason']}" for s in statuses if not s["ok"]]

    # 系统 MCP 上限收口：停用的系统服务器跳过（项目的不受约束）。
    if "mcp" in keys:
        statuses = mcp_servers(cwd, keys["mcp"], known=system_mcp, disabled=system_mcp_disabled)
        out["mcp"] = statuses
        warnings += [f"MCP 服务器 <{s['name']}> {s['reason']}" for s in statuses if not s["ok"]]
        # agent 定义了 mcp 且列了能解析的项目服务器：这一轮允许读该仓库的
        # .mcp.json（ADR 0035 的 keyed 例外；没列项目服务器就不开，不会替
        # agent 启动它没点名的命令）。
        if slot != A2A_SLOT and any(s["ok"] and s["source"] == "project" for s in statuses):
            switches["project_mcp"] = True

    out["tools_allow"] = keys.get("tools_allow", [])
    out["tools_deny"] = keys.get("tools_deny", [])

    template = system_prompt if system_prompt is not None else DEFAULT_SYSTEM_PROMPT
    if "prompt" in keys:
        head = prompt_head(definition)
        out["prompt_head"] = head
        out["prompt_swapped"] = True
        out["prompt"] = swap_head(template, head)
        put("prompt", head, "agent")
    else:
        out["prompt"] = template
        put("prompt", None, "system", note="走系统配置：提示词设置里的模板段")
    return out


def resolve(slot: str, name: str, cwd: str, settings: dict, *, system_dir: str | None = None,
            system_prompt: str | None = None, system_mcp=(), system_mcp_disabled=(),
            image_gen_ready: bool = False, video_gen_ready: bool = False, outbound: bool = False,
            skills_dir: str | None = None) -> dict:
    """给一个位置、agent 名、工作目录 → 一轮的完整装配参数（见 assemble）。
    agent 找不到、名字不合规或文件有误抛 AgentError；「找不到」的报错里列出
    该目录下可用的 agent（委派整批拒收用同一条消息）。"""
    if slot not in ALL_SLOTS:
        raise ValueError(f"未知位置 {slot!r}（可选：{'/'.join(SLOTS)}）")
    problem = name_problem(name)
    if problem:
        raise AgentError(f"agent <{name}> 不合规：{problem}")
    path = find_system(name, system_dir) if slot == A2A_SLOT else find(cwd, name, system_dir)
    if path is None:
        names = [a["name"] for a in available(cwd, system_dir)]
        hint = f"；可用的 agent：{', '.join(names)}" if names else "（该目录与系统目录都没有可用的 agent）"
        raise AgentError(f"找不到 agent <{name}>：工作目录到仓库根的 .agents/agents 与系统目录都查过了{hint}")
    return assemble(slot, load(path, name), cwd, settings, system_dir=system_dir,
                    system_prompt=system_prompt, system_mcp=system_mcp,
                    system_mcp_disabled=system_mcp_disabled, image_gen_ready=image_gen_ready,
                    video_gen_ready=video_gen_ready, outbound=outbound, skills_dir=skills_dir)


def filter_tools(names, allow=(), deny=()) -> list[str]:
    """装配出的工具名单按 agent 的 tools_allow / tools_deny 收口（支持 ``*``
    通配）：allow 定义了只留匹配的，deny 再去掉匹配的；都没定义原样返回。"""
    out = list(names)
    allow, deny = list(allow or ()), list(deny or ())
    if allow:
        out = [n for n in out if any(fnmatch.fnmatchcase(n, pattern) for pattern in allow)]
    if deny:
        out = [n for n in out if not any(fnmatch.fnmatchcase(n, pattern) for pattern in deny)]
    return out
