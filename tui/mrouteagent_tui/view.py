"""The pure display model: trace events in, render actions out.

No widgets here, so the mapping of a session's tasks and events is testable
without a terminal. The app renders what these classes produce.
"""

from __future__ import annotations

import datetime
import json
import time

from .client import _hm, fmt_ms, fmt_tokens


class SessionView:
    """Maps a session's tasks and trace events onto display blocks.

    Blocks are dicts:
      user      {task_id, text, images}  images: [{id, width, height, missing}]
      assistant {task_id, model, text}   one per model call that said something
      tool      {task_id, name, output, duration_ms, is_error, images}
      system    {text}                   failover, escalation, errors
      compaction {text, summary}         a divider row with the summary in its body

    `apply` returns render actions for the app:
      ("add", block) ("insert", index, block) ("delta", task_id, text)
      ("clear_delta", task_id) ("stats",)
    """

    def __init__(self):
        self.session: dict | None = None
        self.tasks: dict[str, dict] = {}  # task_id -> {"instruction", "status", "images"}
        self.blocks: list[dict] = []
        self.last_event_id = 0
        self._buffers: dict[str, str] = {}  # task_id -> streaming text, between deltas and llm_call
        self._inputs: dict[str, str] = {}  # tool_call id -> arguments, waiting for its result
        # status-bar state
        self.model: str | None = None
        self.rounds = 0
        self.tool_calls = 0
        self.context_tokens = 0
        self.context_window = 0
        self.running_task: str | None = None  # queued or running turn, if any
        self.activity_count = 0  # what hangs on the session and is alive (ADR 0034)

    # -- session content ----------------------------------------------------
    def preload(self, tasks: list[dict]) -> None:
        """Know the turns without showing them: instructions of every task in
        the session, so the user block can appear when its first event does."""
        for t in tasks:
            self.tasks[t["id"]] = {"instruction": turn_text(t), "status": t.get("status") or "",
                                   "images": attachment_list(t.get("attachments"))}

    def add_user(self, task_id: str, text: str, images: list[dict] | None = None) -> list:
        """The user's instruction of a turn, placed before that turn's events,
        with the images the message carried.

        Idempotent, because two callers race for it: the send's own call, and
        the event handler fetching the instruction when the queued event beats
        the send's response back. Only one block is ever created; an empty one
        (the instruction fetch had failed) is filled in when the text arrives.
        """
        known = self.tasks.get(task_id) or {}
        images = list(images or known.get("images") or [])
        self.tasks[task_id] = {"instruction": text or known.get("instruction", ""), "status": known.get("status", ""),
                               "images": images}
        index = next((i for i, b in enumerate(self.blocks)
                      if b.get("kind") == "user" and b.get("task_id") == task_id), None)
        if index is not None:
            block = self.blocks[index]
            changed = False
            if text and not block["text"]:
                block["text"], changed = text, True
            if images and not block.get("images"):
                block["images"], changed = images, True
            return [("update", index, block)] if changed else []
        block = {"kind": "user", "task_id": task_id, "text": text, "images": images}
        index = next((i for i, b in enumerate(self.blocks) if b.get("task_id") == task_id), len(self.blocks))
        self.blocks.insert(index, block)
        return [("insert", index, block)]

    def ensure_user(self, task_id: str) -> list:
        """For a preloaded task whose first event just arrived: show its
        instruction now, exactly once, ahead of its events."""
        known = self.tasks.get(task_id) or {}
        if not known.get("instruction"):
            return []
        return self.add_user(task_id, known["instruction"], known.get("images"))

    def apply(self, event: dict) -> list:
        """One live event. Stored events already seen are ignored, so a
        reconnect that replays the backlog is harmless."""
        eid = event.get("id")
        if eid is not None:
            if eid <= self.last_event_id:
                return []
            self.last_event_id = eid
        return self._absorb(event)

    def _absorb(self, ev: dict) -> list:
        type_, d, tid = ev["type"], ev.get("data") or {}, ev["task_id"]
        self.tasks.setdefault(tid, {"instruction": "", "status": "", "images": []})

        if type_ == "delta":
            if d.get("kind") == "content":
                text = (self._buffers.get(tid) or "") + (d.get("text") or "")
                self._buffers[tid] = text
                return [("delta", tid, text)]
            if d.get("kind") == "reset":  # a failed call's partial output is dropped
                self._buffers[tid] = ""
                return [("clear_delta", tid)]
            return []  # reasoning stays in the panel

        if type_ == "model_selected":
            self.model = d.get("model")
            return [("stats",)]

        if type_ == "llm_call":
            self._buffers.pop(tid, None)
            self.rounds += 1
            self.tool_calls += len(d.get("tool_calls") or [])
            self.model = d.get("model")
            self.context_tokens = d.get("context_tokens") or self.context_tokens
            self.context_window = d.get("context_window") or self.context_window
            content, calls = d.get("content") or "", d.get("tool_calls") or []
            for tc in calls:  # remember the arguments; the results carry only the call id
                if tc.get("id"):
                    self._inputs[tc["id"]] = tc.get("arguments") or ""
            out = [("clear_delta", tid), ("stats",)]
            # A tool-only call has nothing to say; the tool results below tell the story.
            if content.strip() or not calls:
                block = {"kind": "assistant", "task_id": tid, "model": self.model, "text": content}
                self.blocks.append(block)
                out.insert(0, ("add", block))
            return out

        if type_ == "tool_result":
            block = {
                "kind": "tool", "task_id": tid, "name": d.get("name") or "?",
                "input": self._inputs.get(d.get("id")),
                "output": d.get("output") or "", "duration_ms": d.get("duration_ms"),
                "is_error": bool(d.get("is_error")), "images": list(d.get("images") or []),
            }
            self.blocks.append(block)
            return [("add", block)]

        if type_ == "model_unavailable":
            # The session's default model was skipped this turn: cooldown or disabled.
            word = "冷却中" if d.get("reason") == "cooldown" else "已停用"
            until = d.get("cooldown_until")
            extra = f"（到 {_hm(until)}）" if word == "冷却中" and until else ""
            return self.note(f"会话默认模型 {d.get('model')} {word}{extra}，本轮按常规档位挑选")

        if type_ == "model_failed":
            until = d.get("cooldown_until")
            note = f"，冷却到 {_hm(until)}" if until else ""
            return self.note(f"模型调用失败：{d.get('model')}{note}")

        if type_ == "retry":
            self.model = d.get("model")
            return [*self.note(f"第 {d.get('attempt')}/{d.get('max')} 次重试：{d.get('model')}"), ("stats",)]

        if type_ == "failover":
            self.model = d.get("to")
            return [*self.note(f"轮换：改用 {d.get('to')}"), ("stats",)]

        if type_ == "escalation":
            self.model = d.get("to")
            self.context_window = d.get("to_window") or self.context_window
            used = fmt_tokens(d.get("context_tokens"))
            return [*self.note(f"上下文接近上限（{used}），扩容到 {d.get('to')}"), ("stats",)]

        if type_ == "compaction":
            self.model = d.get("model")
            self.context_tokens = d.get("after_tokens") or self.context_tokens
            before, after = fmt_tokens(d.get("before_tokens")), fmt_tokens(d.get("after_tokens"))
            why = "已按要求把对话历史" if d.get("manual") else "上下文几乎满，处理过程已"
            block = {
                "kind": "compaction",
                "text": f"{why}压缩为进展摘要（{before} → {after}）",
                "summary": d.get("summary") or "",
            }
            self.blocks.append(block)
            return [("add", block), ("stats",)]

        if type_ == "skills_attached":
            names = " ".join("/" + (x.get("name") or "?") for x in d.get("skills") or [])
            return self.note(f"已随这条消息加载技能：{names}")

        if type_ == "step_limit":  # before mrouteagent ADR 0103
            return self.note(f"已达 {d.get('limit')} 步上限，要求模型直接给出结论")

        if type_ == "over_limit":
            what = f"{d.get('limit')} 步上限" if d.get("kind") == "steps" else f"{d.get('limit')} 秒时限"
            return self.note(f"已超限（{what}），要求模型停止任务、直接给出结论")

        if type_ == "status":
            status = d.get("status") or ""
            self.tasks[tid]["status"] = status
            # The turn in progress, or the next one: a message that waits
            # behind it, or cuts in on it (ADR 0036), does not take its place.
            unfinished = [t for t, known in self.tasks.items() if known["status"] in ("queued", "running")]
            self.running_task = next((t for t in unfinished if self.tasks[t]["status"] == "running"),
                                     unfinished[0] if unfinished else None)
            out: list = []
            if status in ("failed", "over_limit", "timeout") and d.get("error"):
                word = "失败" if status == "failed" else "超限"
                out += self.note(f"{word}：{d['error']}")
            elif status == "cancelled":
                out += self.note("已取消")
            return [*out, ("stats",)]

        return []  # an event type this TUI does not render

    def note(self, text: str) -> list:
        """A gray system line in the transcript, e.g. a command reply or a notice."""
        block = {"kind": "system", "text": text}
        self.blocks.append(block)
        return [("add", block)]

    @property
    def agent(self) -> str:
        """The conversation's agent (spec 0116): '' is the main agent."""
        return str((self.session or {}).get("agent") or "")

    @agent.setter
    def agent(self, name: str) -> None:
        if self.session is None:
            self.session = {}
        self.session["agent"] = str(name or "")

    @property
    def vision(self) -> bool:
        """The session's image switch (ADR 0053), as last read or set."""
        return bool(((self.session or {}).get("options") or {}).get("vision"))

    @vision.setter
    def vision(self, on: bool) -> None:
        if self.session is None:
            self.session = {}
        self.session.setdefault("options", {})["vision"] = bool(on)

    @property
    def memory(self) -> bool:
        """The session's memory switch (ADR 0054), as last read or set: on
        unless the session says off."""
        return ((self.session or {}).get("options") or {}).get("memory") is not False

    @memory.setter
    def memory(self, on: bool) -> None:
        if self.session is None:
            self.session = {}
        self.session.setdefault("options", {})["memory"] = bool(on)

    def status_text(self, connected: bool) -> str:
        bits: list[str] = []
        # The agent comes before the model: the model may silently follow the
        # agent, so it is the agent that explains what the model is doing.
        bits.append(f"Agent {self.agent or '通用 agent'}")
        if self.model:
            bits.append(f"模型 {self.model}")
        if self.context_window:
            pct = 100.0 * self.context_tokens / self.context_window
            bits.append(f"上下文 {fmt_tokens(self.context_tokens)}/{fmt_tokens(self.context_window)}（{pct:.0f}%）")
        if self.rounds:
            bits.append(f"第 {self.rounds} 轮")
        if not connected:
            bits.append("连接断开，重连中…")
        elif self.running_task:
            status = (self.tasks.get(self.running_task) or {}).get("status")
            bits.append("排队中…" if status == "queued" else "运行中…")
        else:
            bits.append("空闲")
        bits.append("图片 开" if self.vision else "图片 关")
        bits.append("记忆 开" if self.memory else "记忆 关")
        if self.activity_count:
            bits.append(f"后台活动 {self.activity_count}")
        return " · ".join(bits)


# -- images (ADR 0053) -------------------------------------------------------------

def attachment_list(raw) -> list[dict]:
    """A task's images as a list of {id, width, height, missing}. The session
    detail gives them so; a task fetched alone has only the stored id list
    (a JSON string), which yields ids without a size."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            return []
    if not isinstance(raw, list):
        return []
    return [item if isinstance(item, dict) else {"id": str(item)} for item in raw]


def image_line(n: int, image: dict) -> str:
    """One image of a user message: its position in the message and its size."""
    if image.get("missing"):
        return f"[图片 #{n} 已不存在]"
    width, height = image.get("width") or 0, image.get("height") or 0
    return f"[图片 #{n} {width}×{height}]" if width and height else f"[图片 #{n}]"


def user_display(block: dict) -> str:
    """What a user block shows: the text, then a line per image."""
    lines = [image_line(n, image) for n, image in enumerate(block.get("images") or [], 1)]
    return "\n".join([block.get("text") or "", *lines]) if lines else block.get("text") or ""


def tool_images_text(images: list[dict]) -> str:
    """What a tool call says about the images it returned, or ''."""
    if not images:
        return ""
    return f"返回 {len(images)} 张图片"


def tool_image_lines(images: list[dict]) -> str:
    """The returned images, one per line, by id as the model refers to them."""
    return "\n".join(f"[图片 #{i.get('id')} {i.get('width') or '?'}×{i.get('height') or '?'}]" for i in images)


def tool_title(block: dict) -> str:
    """The collapsed line of a tool call: name, time, images returned, failure."""
    title = f"{block['name']} · {fmt_ms(block.get('duration_ms'))}"
    if block.get("images"):
        title += f" · {tool_images_text(block['images'])}"
    if block.get("is_error"):
        title += " ✗"
    return title


def turn_text(task: dict) -> str:
    """What a turn shows as the user's side: the message, or the command of a
    compaction turn (its instruction is what the user added for the summary)."""
    text = task.get("instruction") or ""
    return f"/compact {text}".strip() if task.get("mode") == "compact" else text


# -- /mcp ----------------------------------------------------------------------------
MCP_STATES = {"connecting": "连接中", "connected": "已连接", "error": "出错", "rejected": "已拒绝", "disabled": "已停用"}


def _server_target(server: dict) -> str:
    config = server.get("config") or {}
    if config.get("type") == "http":
        return f"http {config.get('url', '')}"
    return " ".join([str(config.get("command", "")), *map(str, config.get("args") or [])]).strip()


def _one_line(text: str, width: int = 90) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= width else line[: width - 1] + "…"


# -- activity (ADR 0034) ------------------------------------------------------

ACTIVITY_KINDS = {"schedule": "定时", "shell": "shell", "task": "智能体"}
_TASK_STATUS = {"queued": "排队中", "running": "运行中", "succeeded": "成功", "failed": "失败",
                "over_limit": "超限", "timeout": "超限", "cancelled": "已取消"}


def _clock(ts) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M") if ts else "—"


def _span(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def activity_listed(items: list[dict]) -> list[dict]:
    """What `/activity` lists: the items that are alive, and scheduled tasks
    that were switched off (they can only be cancelled from here)."""
    return [i for i in items if i.get("alive") or (i["type"] == "schedule" and i.get("status") == "disabled")]


def schedule_rule(item: dict) -> str:
    if item.get("kind") == "cron":
        return f"cron {item.get('cron')}"
    if item.get("kind") == "once":
        return f"一次性 {_clock(item.get('at'))}"
    return f"每 {item.get('interval_s')} 秒"


def activity_status(item: dict) -> str:
    status = item.get("status")
    if item["type"] == "schedule":
        return {"active": "等待触发", "disabled": "已停用"}.get(status, "已取消")
    if item["type"] == "shell":
        if status == "running":
            return "运行中"
        return f"已退出（{item.get('returncode')}）" if status == "exited" else "已取消"
    return _TASK_STATUS.get(status, status or "")


def _one_line(text: str, width: int = 70) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def agent_model_text(model) -> str:
    """The model of an agent in /agent's list, or '' when it follows the system."""
    if not model:
        return ""
    if isinstance(model, str):
        return f"模型 {model}"
    if model.get("pin"):
        return f"模型 {model['pin']}"
    auto = model.get("auto")
    if auto == "random":
        return "模型 随机"
    return f"模型 自动：{auto}" if auto else ""


def agent_overview(items: list[dict], current: str = "") -> str:
    """/agent's list: one line per available agent, '*' marking the current
    one (an empty `current` is the main agent). `/agent` does not collapse:
    children are indented under their parent; `internal` agents appear only
    under a valid parent, marked 「辅助」(ADR 0148)."""
    listed = []
    for item in items or []:
        name = str(item.get("name") or "")
        if not name or name == "main" or item.get("shadowed"):
            continue
        listed.append(item)
    by_name = {str(item.get("name")): item for item in listed}

    def parent_of(item: dict) -> str:
        parent = str(item.get("parent") or "")
        return parent if parent and parent != item.get("name") and parent in by_name else ""

    lines = ["Agent（* 为当前会话，下一轮生效；/agent <名字> 切换，/agent main 切回通用 agent）：",
             f"{'*' if not current else ' '} 通用 agent"]
    for item in listed:
        name = str(item.get("name"))
        parent = parent_of(item)
        if item.get("internal") and not parent:
            continue
        depth, seen, cur = 0, set(), item
        while True:
            up = parent_of(cur)
            if not up or up in seen:
                break
            seen.add(up)
            depth += 1
            cur = by_name[up]
        if item.get("ok") is False:
            bits = [(item.get("errors") or ["文件缺失或定义有误"])[0]]
        else:
            bits = [agent_model_text(item.get("model"))]
            if item.get("source") == "project":
                bits.append("项目 agent")
            if item.get("subagents"):
                bits.append("可委派")
            bits = [b for b in bits if b]
        if item.get("internal"):
            bits.append("辅助")
        lines.append(f"{'*' if name == current else ' '} {'  ' * depth}{name}"
                     + (f" · {'、'.join(bits)}" if bits else ""))
    return "\n".join(lines)


def activity_overview(items: list[dict], now: float | None = None) -> str:
    """The numbered list `/activity` prints; the numbers are what
    `/activity <编号>` and `/activity cancel <编号>` take."""
    now = time.time() if now is None else now
    if not items:
        return "后台活动：这个对话背后没有正在进行的东西。"
    lines = [f"后台活动（{sum(1 for i in items if i.get('alive'))} 个进行中）："]
    for n, item in enumerate(items, 1):
        if item["type"] == "schedule":
            when = schedule_rule(item) + (f"，下次 {_clock(item.get('next_run'))}" if item.get("alive") else "")
        elif item["type"] == "shell":
            when = f"已运行 {_span((item.get('ended_at') or now) - (item.get('created_at') or now))}"
        elif item.get("started_at"):
            when = f"已运行 {_span(now - item['started_at'])}"
        else:
            when = f"提交于 {_clock(item.get('created_at'))}"
        lines.append(f"  {n}. [{ACTIVITY_KINDS[item['type']]}] {_one_line(item.get('title'))} · "
                     f"{activity_status(item)} · {when}")
    lines.append("/activity <编号> 看详情 · /activity cancel <编号> 取消")
    return "\n".join(lines)


def activity_detail(item: dict, peek: dict | None = None, now: float | None = None) -> str:
    """Everything about one item; for a shell, `peek` carries the tail of its output."""
    now = time.time() if now is None else now
    head = f"[{ACTIVITY_KINDS[item['type']]}] {item['id']} · {activity_status(item)}"
    if item["type"] == "schedule":
        return "\n".join([head, f"触发规则：{schedule_rule(item)}",
                          f"下次触发：{_clock(item.get('next_run'))} · 上次触发：{_clock(item.get('last_fired_at'))}",
                          "消息：", item.get("title") or ""])
    if item["type"] == "shell":
        info = {**item, **(peek or {})}
        ran = _span((info.get("ended_at") or now) - (info.get("started_at") or info.get("created_at") or now))
        lines = [f"[shell] {item['id']} · {activity_status(info)}",
                 f"开始于 {_clock(info.get('started_at') or info.get('created_at'))} · 已运行 {ran}",
                 "命令：", info.get("command") or item.get("title") or ""]
        if peek is not None:
            note = "（只显示末尾若干行" + (f"，全量：{peek['path']}" if peek.get("path") else "") + "）" \
                if peek.get("truncated") else ""
            lines += [f"输出{note}：", peek.get("output") or "（没有输出）"]
        return "\n".join(lines)
    # 模型显示口径（2026-12-27）：轮换 1 次（前后两个模型）只显示「开始 → 最终」，
    # 轮换 ≥2 次显示「开始模型 → 轮换 N 次 → 最终模型」，单个模型原样显示
    labels = [str(m) for m in (item.get("models") or []) if m]
    if not labels:
        models = "—"
    elif len(labels) == 1:
        models = labels[0]
    elif len(labels) == 2:
        models = f"{labels[0]} → {labels[-1]}"
    else:
        models = f"{labels[0]} → 轮换 {len(labels) - 1} 次 → {labels[-1]}"
    when = (f"已运行 {_span(now - item['started_at'])}" if item.get("started_at")
            else f"提交于 {_clock(item.get('created_at'))}")
    return "\n".join([head, f"模型：{models} · {when}", "指令：", item.get("instruction") or item.get("title") or ""])


def mcp_overview(meta: dict, settings: dict, servers: list[dict], which: str = "",
                 sub_agents: bool | None = None) -> str:
    """What `/mcp` prints. The data is the service's own configuration (the
    panel's MCP service and downstream MCP pages), so every client sees the
    same servers. Without `which`: the built-in server and the downstream ones,
    one line each. With a name or a number: that server's tools. `sub_agents`
    is this conversation's sub-agents switch, which alone decides whether its
    model gets the task tools (None: not known)."""
    builtin = meta.get("name") or "mrouteagent"
    task_tools = meta.get("task_tools") or []
    on = lambda value: "已开启" if value else "已关闭"
    in_chat = "" if sub_agents is None else f" · 本对话子智能体：{on(sub_agents)}"
    if which:
        key = which.strip()
        if key.lower() in (builtin.lower(), "0"):
            lines = [f"{builtin}（内置）· {len(task_tools)} 个工具 · 对外：{on(settings.get('mcp_enabled'))}{in_chat}"]
            descriptions = settings.get("tool_descriptions") or {}
            for tool in task_tools:
                lines.append(f"  {tool.get('model_name') or tool['name']}  {_one_line(descriptions.get(tool['name'], ''))}")
            return "\n".join(lines)
        server = next((s for s in servers if s.get("name", "").lower() == key.lower()), None)
        if server is None and key.isdigit() and 1 <= int(key) <= len(servers):
            server = servers[int(key) - 1]
        if server is None:
            names = ", ".join([builtin, *(s.get("name", "?") for s in servers)])
            return f"没有名为 {which} 的 MCP 服务器。可选：{names}"
        state = MCP_STATES.get(server.get("state"), server.get("state") or "?")
        lines = [f"{server['name']} · {state} · {len(server.get('tools') or [])} 个工具 · {_server_target(server)}"]
        if server.get("error"):
            lines.append(f"  错误：{_one_line(server['error'], 200)}")
        for tool in server.get("tools") or []:
            lines.append(f"  mcp__{server['name']}__{tool['name']}  {_one_line(tool.get('description', ''))}")
        return "\n".join(lines)

    lines = ["MCP（服务里配置的同一份；在面板的「MCP 服务」和「下游 MCP」页修改）",
             f"  0. {builtin}（内置）· 对外：{on(settings.get('mcp_enabled'))}"
             f"{in_chat} · {len(task_tools)} 个工具"]
    for i, server in enumerate(servers, 1):
        state = MCP_STATES.get(server.get("state"), server.get("state") or "?")
        line = f"  {i}. {server.get('name', '?')} · {state} · {len(server.get('tools') or [])} 个工具 · {_server_target(server)}"
        if server.get("error"):
            line += f" · {_one_line(server['error'], 60)}"
        lines.append(line)
    if not servers:
        lines.append("  （没有配置下游 MCP 服务器）")
    lines.append("/mcp <名称或编号> 查看某个服务器的工具")
    return "\n".join(lines)
