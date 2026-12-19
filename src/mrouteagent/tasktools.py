"""The task tools: submit_tasks, wait, status, cancel, generate_conclusion, send_message.

One definition serves two callers. The MCP endpoint offers the six tools to
outside agents, and a top-level turn of this service gets the very same tools
for its own model, under the names an outside agent sees after connecting this
service as an MCP server: `mcp__mrouteagent__submit_tasks`,
`mcp__mrouteagent__wait`, … (ADR 0010). They are dispatched in-process, not
over the network, so a call keeps what only the service knows: the turn that
makes it and its working directory. A delegated task gets these tools when
its agent has `subagents: true` (ADR 0116): with the switch off there is no
delegation, with it on delegation may continue, with no limit on levels.

`submit_tasks` takes a whole batch: tasks without `dependsOn` start at once
and run in parallel, the others start when the tasks they name have succeeded.
It returns the task ids immediately; `wait`, `status`, `cancel`,
`generate_conclusion` and `send_message` work on ids.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
from typing import Any

from . import SERVER_NAME
from .agents import AgentError, available, find, load, resolve, system_agents_dir
from .db import FINAL_STATUSES, Database
from .defaults import DEFAULT_SETTINGS, DEFAULT_TOOL_DESCRIPTIONS, TOOL_PARAM_DESCRIPTIONS, WAIT_TIMEOUT_NOTE
from .downstream import tool_name
from .tools.base import Tool, ToolContext, ToolError
from .tools.shell import local_cwd, resolve_wait_timeout, wait_timeout_note

MAX_TASKS = 20  # per submit_tasks call
DESCRIPTIONS_KEY = "task_tool_descriptions"  # the setting that holds descriptions edited in the panel


def tool_settings(db: Database) -> dict:
    """The settings that govern tool timeouts, shared by the call and its description."""
    return {k: db.get_setting(k) for k in DEFAULT_SETTINGS}


def tool_descriptions(db: Database) -> dict[str, str]:
    saved = db.get_setting(DESCRIPTIONS_KEY) or {}
    note = wait_timeout_note(tool_settings(db))
    return {name: (saved.get(name) or text).replace(WAIT_TIMEOUT_NOTE, note)
            for name, text in DEFAULT_TOOL_DESCRIPTIONS.items()}


def agents_note(cwd: str | None) -> str:
    """The agents a task's `agent` can name, as text for the submit_tasks
    description: the project agents under `cwd` first, then the system ones;
    without a cwd only the system agents are known. Empty when there is none —
    a task that leaves `agent` out then simply runs under the main agent."""
    try:
        found = available(cwd or ".", system_agents_dir())
    except Exception:
        return ""
    if cwd is None:
        found = [a for a in found if a["system"]]
    lines = []
    for a in found:
        label = a["name"]
        display = a.get("display_name") or ""
        if display and display != label:
            label = f"{label}（{display}）"
        lines.append(f"- {label}: {a['description']}" if a.get("description") else f"- {label}")
    if not lines:
        return ""
    return ("\n\nOptional agents for a task's `agent` parameter; leave `agent` out to run the task "
            "with the General agent:\n" + "\n".join(lines))


def advertised_descriptions(db: Database, cwd: str | None = None) -> dict[str, str]:
    """The descriptions the tools are advertised with: the panel's text plus the
    agents submit_tasks can name. The panel edits the plain text only, so the
    list never gets saved into the setting."""
    out = tool_descriptions(db)
    note = agents_note(cwd)
    if note:
        out["submit_tasks"] += note
    return out


def _param(name: str, type_: str = "string", key: str | None = None) -> dict:
    return {"type": type_, "description": TOOL_PARAM_DESCRIPTIONS[key or name]}


_IDS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "description": TOOL_PARAM_DESCRIPTIONS["ids"]}

INPUT_SCHEMAS = {
    "submit_tasks": {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array", "minItems": 1, "maxItems": MAX_TASKS,
                "description": TOOL_PARAM_DESCRIPTIONS["tasks"],
                "items": {
                    "type": "object",
                    "properties": {
                        "prompt": _param("prompt"),
                        "description": _param("description"),
                        "dependsOn": {"type": "array", "items": {"type": "integer", "minimum": 0},
                                      "description": TOOL_PARAM_DESCRIPTIONS["dependsOn"]},
                        "agent": {"type": "string", "description": TOOL_PARAM_DESCRIPTIONS["agent"]},
                    },
                    "required": ["prompt"],
                },
            },
            "cwd": _param("cwd"),
        },
        "required": ["tasks"],
    },
    "wait": {
        "type": "object",
        "properties": {"ids": _IDS, "timeout_s": _param("timeout_s", "number")},
        "required": ["ids"],
    },
    "status": {"type": "object", "properties": {"ids": _IDS}, "required": ["ids"]},
    "cancel": {"type": "object", "properties": {"ids": _IDS}, "required": ["ids"]},
    "generate_conclusion": {"type": "object", "properties": {"ids": _IDS}, "required": ["ids"]},
    "send_message": {
        "type": "object",
        "properties": {"id": _param("id"), "message": _param("message")},
        "required": ["id", "message"],
    },
}


def input_schemas(db: Database) -> dict:
    """The advertised schemas, with the wait cap taken from the current settings."""
    schemas = copy.deepcopy(INPUT_SCHEMAS)
    schemas["wait"]["properties"]["timeout_s"]["description"] = wait_timeout_note(tool_settings(db))
    return schemas


class BadArguments(Exception):
    """Arguments the caller has to fix; the message goes back as the tool error."""


class TaskMessageError(Exception):
    """An appended message cannot be sent to this task (ADR 0126); the message
    goes back as the tool error."""


def _list(value: Any, name: str) -> list:
    """Models sometimes send an array as a JSON string, or one item bare."""
    if isinstance(value, str) and value.strip().startswith("["):
        try:
            value = json.loads(value)
        except ValueError:
            raise BadArguments(f"`{name}` must be an array.") from None
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_tasks(raw: Any) -> list[dict]:
    """Validate the `tasks` array. Returns one dict per task: prompt,
    description, agent (optional string), and depends_on (indexes).
    A legacy timeout_s is ignored: limits come from the AgentTask settings,
    not from the submission."""
    items = _list(raw, "tasks")
    if not items:
        raise BadArguments("`tasks` must be a non-empty array of tasks.")
    if len(items) > MAX_TASKS:
        raise BadArguments(f"At most {MAX_TASKS} tasks per call, got {len(items)}. Send the rest in another call.")
    specs = []
    for i, item in enumerate(items):
        if isinstance(item, str):
            item = {"prompt": item}
        if not isinstance(item, dict):
            raise BadArguments(f"tasks[{i}] must be an object with a `prompt`.")
        prompt = str(item.get("prompt") or "").strip()
        if not prompt:
            raise BadArguments(f"tasks[{i}].prompt must not be empty.")
        agent = item.get("agent")
        if agent is not None and not isinstance(agent, str):
            raise BadArguments(f"tasks[{i}].agent must be a string.")
        depends = []
        for d in _list(item.get("dependsOn", item.get("depends_on")), f"tasks[{i}].dependsOn"):
            if isinstance(d, bool) or not isinstance(d, (int, float, str)) or not str(d).strip().lstrip("-").isdigit():
                raise BadArguments(f"tasks[{i}].dependsOn must list indexes of tasks in this array, got {d!r}.")
            d = int(d)
            if not 0 <= d < len(items):
                raise BadArguments(f"tasks[{i}].dependsOn names index {d}, but this array has indexes 0 to {len(items) - 1}.")
            if d == i:
                raise BadArguments(f"tasks[{i}] cannot depend on itself.")
            if d not in depends:
                depends.append(d)
        spec = {"prompt": prompt, "description": str(item.get("description") or "").strip(),
                "depends_on": depends}
        if agent is not None:
            spec["agent"] = agent
        specs.append(spec)
    # A cycle would leave its tasks waiting for each other forever.
    left = {i: set(s["depends_on"]) for i, s in enumerate(specs)}
    while left:
        ready = [i for i, deps in left.items() if not deps & left.keys()]
        if not ready:
            raise BadArguments(f"`dependsOn` forms a cycle among tasks {sorted(left)}; no task of a cycle could ever start.")
        for i in ready:
            del left[i]
    return specs


def _waiting_for(task: dict) -> str:
    deps = json.loads(task.get("depends_on") or "[]")
    return ", ".join(d["id"] for d in deps)


def render_task(task_id: str, task: dict | None) -> str:
    """What the caller sees of one task: status, then the result or the failure
    reason. Model, rounds, timing and token usage stay in the panel."""
    if task is None:
        return f"### {task_id}\nstatus: not found (unknown id, or the task has expired)"
    status = task["status"]
    lines = [f"### {task_id}", f"status: {status}"]
    if status == "queued":
        if task.get("queue_position"):
            lines.append(f"queue_position: {task['queue_position']}")
        elif _waiting_for(task):
            lines.append(f"waiting_for: {_waiting_for(task)}")
    if task.get("queued_messages"):
        lines.append(f"queued_messages: {task['queued_messages']}")
    text = "\n".join(lines)
    if task.get("dropped_messages"):
        text += f"\n\ndropped unread messages: {task['dropped_messages']}"
    if task.get("result"):
        # A generated conclusion is stored in the result without changing the
        # task's status, so `wait` and `status` hand it back alongside the
        # original state; an over_limit task's result is the conclusion it wrote
        # (ADR 0103).
        text += "\n\n" + task["result"]
    if status in FINAL_STATUSES and task.get("error"):
        text += "\n\n" + task["error"]
    if task.get("conclusion_error"):
        text += "\n\n" + task["conclusion_error"]
    return text


def render_tasks(ids: list[str], tasks: list[dict | None]) -> str:
    unfinished = [i for i, t in zip(ids, tasks) if t is not None and t["status"] not in FINAL_STATUSES]
    head = f"{len(ids) - len(unfinished)} of {len(ids)} tasks finished."
    if unfinished:
        head += f" Still unfinished: {json.dumps(unfinished)}. Call `wait` with these ids to get their results."
    return "\n\n".join([head, *(render_task(i, t) for i, t in zip(ids, tasks))])


def check_batch_agent(cwd: str, agent_name: str, system_dir: str | None = None) -> None:
    """Validate one batch item's `agent` against the task's working directory
    (ADR 0116): not found, a bad name, or a broken YAML file all raise
    AgentError whose message lists the available agents, so the whole batch is
    refused instead of silently falling back to the main agent."""
    path = find(cwd, agent_name, system_dir)
    if path is None:
        avail = [a["name"] for a in available(cwd, system_dir)]
        hint = f"；可用的 agent：{', '.join(avail)}" if avail else "（该目录与系统目录都没有可用的 agent）"
        raise AgentError(f"找不到 agent <{agent_name}>：工作目录到仓库根的 .agents/agents 与系统目录都查过了{hint}")
    load(path, agent_name)  # a broken file must refuse the batch too


class TaskTools:
    """Carries out a task tool call for either caller. `manager` is the TaskManager."""

    def __init__(self, db: Database, manager: Any):
        self.db = db
        self.manager = manager

    async def call(self, name: str, args: dict, *, caller: str = "", cwd: str | None = None,
                   parent: dict | None = None, settings: dict | None = None) -> tuple[str, bool]:
        """Returns (text, is_error). `cwd` is the directory used when the call
        names none; `parent` is the task row of the turn that makes the call,
        absent for a caller on the MCP endpoint."""
        try:
            if name == "submit_tasks":
                return await self._execute(args, caller, cwd, parent, settings), False
            if name == "send_message":
                return self._send_message(args, caller, parent), False
            if name not in INPUT_SCHEMAS:
                return f"Unknown tool: {name}", True
            ids = [str(i).strip() for i in _list(args.get("ids"), "ids") if str(i).strip()]
            if not ids:
                raise BadArguments("`ids` must be a non-empty array of task ids.")
            ids = list(dict.fromkeys(ids))
            if name == "status":
                tasks = [self.manager.get(i) for i in ids]
            elif name == "cancel":
                tasks = [self.manager.cancel(i) for i in ids]
                for t in tasks:
                    if t and t["status"] == "cancelling":
                        t["status"] = "cancelled"  # the runner is being torn down; it ends as cancelled
            elif name == "generate_conclusion":
                for receipt in ids:
                    current = self.manager.get(receipt)
                    if current is None or current["status"] in ("cancelled", "failed"):
                        continue
                    if current["status"] == "over_limit" and not current.get("result"):
                        continue  # over its limit without a conclusion (ADR 0103)
                    if current["status"] in ("queued", "running", "cancelling"):
                        raise BadArguments(
                            f"Task {receipt} is still {current['status']}; call `cancel` first, then generate a conclusion.")
                    raise BadArguments(
                        f"Task {receipt} is {current['status']} and already has a result; no conclusion is generated.")
                # Each receipt is de-duplicated by the manager; different
                # receipts can be generated in parallel.
                tasks = await asyncio.gather(*(self.manager.generate_conclusion(i) for i in ids))
            else:
                try:
                    timeout = resolve_wait_timeout(args.get("timeout_s"), settings)
                except ToolError as e:
                    raise BadArguments(str(e)) from None
                tasks = await self.manager.wait_all(ids, timeout, parent["id"] if parent else None)
            return render_tasks(ids, tasks), all(t is None for t in tasks)
        except (BadArguments, TaskMessageError) as e:
            return str(e), True

    def _send_message(self, args: dict, caller: str, parent: dict | None) -> str:
        receipt = args.get("id")
        if not isinstance(receipt, str) or not receipt.strip():
            raise BadArguments("`id` must be a non-empty AgentTask id.")
        message = args.get("message")
        if not isinstance(message, str) or not message.strip():
            raise BadArguments("`message` must be non-empty text.")
        receipt = receipt.strip()
        _, outcome = self.manager.send_message(receipt, message.strip(), sender=caller, parent=parent)
        if outcome == "queued":
            return (f"Message queued for {receipt}: it will be delivered when the task starts. "
                    "Call `wait` with this same id to collect its result.")
        if outcome == "running":
            return (f"Message queued for {receipt}: it will be delivered after the current step finishes. "
                    "Call `wait` with this same id to collect its result.")
        return (f"Task {receipt} was reopened with this message: it continues from its previous context. "
                "Call `wait` with this same id to collect its new result.")

    async def _execute(self, args: dict, caller: str, default_cwd: str | None,
                       parent: dict | None, settings: dict | None) -> str:
        specs = parse_tasks(args.get("tasks"))
        cwd = str(args.get("cwd") or "").strip() or default_cwd
        if not cwd:
            raise BadArguments("`cwd` is required: the absolute path of your current working directory.")
        cwd = local_cwd(cwd)
        if not os.path.isabs(cwd) or not os.path.isdir(cwd):
            raise BadArguments(f"cwd must be an absolute path of an existing directory on this machine, got: {cwd!r}")

        # Validate agent names: resolve each agent against the task's working directory (cwd).
        # If any agent is not found, invalid, or its file is broken, reject the
        # entire batch with the available agents list (ADR 0116: no silent
        # fallback to the main agent).
        system_dir = system_agents_dir()
        for i, spec in enumerate(specs):
            agent_name = spec.get("agent")
            if agent_name is not None:
                agent_name = agent_name.strip()
                if agent_name == "":
                    # Empty string means main agent, no validation needed
                    spec["agent"] = ""
                    continue
                try:
                    check_batch_agent(cwd, agent_name, system_dir)
                except AgentError as e:
                    raise BadArguments(str(e)) from e
                spec["agent"] = agent_name

        ids = self.manager.execute_batch(specs, cwd, caller, parent)
        lines = []
        for i, (task_id, spec) in enumerate(zip(ids, specs)):
            state = "started" if not spec["depends_on"] else \
                "starts after " + ", ".join(f"[{d}]" for d in spec["depends_on"])
            lines.append(f"[{i}] {task_id}  {state}")
        return (
            f"Started {len(ids)} task{'s' if len(ids) != 1 else ''} in the background; "
            f"independent ones run in parallel.\n\n" + "\n".join(lines) +
            f"\n\nids: {json.dumps(ids)}\n"
            f"Call `wait` once with all of these ids to collect the results."
        )


def model_tool_name(name: str) -> str:
    """The name a model of this service sees for a task tool: mcp__<server>__<tool>,
    the same rule as for downstream servers and the name an agent that connected
    this service as an MCP server calls it by (ADR 0010)."""
    return tool_name(SERVER_NAME, name)


def task_tools(db: Database, cwd: str | None = None) -> list[Tool]:
    """The six tools for the model of a top-level turn, under their mcp__<server>__<tool> names."""
    descriptions = advertised_descriptions(db, cwd)
    schemas = input_schemas(db)

    def make(name: str) -> Tool:
        async def handler(args: dict, ctx: ToolContext) -> str:
            if ctx.manager is None:
                raise ToolError("Background tasks are not available in this context.")
            text, is_error = await ctx.manager.tools.call(
                name, args, caller=ctx.task.get("caller") or "", cwd=ctx.cwd, parent=ctx.task,
                settings=ctx.settings)
            if is_error:
                raise ToolError(text)
            return text
        return Tool(name=model_tool_name(name), description=descriptions[name],
                    parameters=schemas[name], handler=handler)

    return [make(name) for name in INPUT_SCHEMAS]
