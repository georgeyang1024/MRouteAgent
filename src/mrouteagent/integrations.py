"""Integrations (ADR 0057): an outside program, such as the DingTalk bot, hands
the messages of one of its conversations to mrouteagent with an access token, and
reads the replies back from a numbered event stream.

mrouteagent knows nothing of the outside system. A conversation is a source name
plus the key the outside program gave it; it maps to one current session at a
time. The session is an ordinary conversation (source 'chat') marked with the
two ext_ columns: every chat-turn behaviour applies, while the panel keeps it
out of the chat list and only shows it, read-only, on the integration page.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from . import agents, skills
from .db import FINAL_STATUSES, Database

log = logging.getLogger(__name__)

SOURCE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
CONVERSATION_MAX = 200
NAME_MAX = 200
TEXT_MAX = 200_000
EXTRA_MAX = 16 * 1024
EVENT_KEEP_DAYS = 7


def event_keep_days(db) -> float:
    """How long integration events are kept: EVENT_KEEP_DAYS, cut to the data
    retention when that is shorter (ADR 0106)."""
    return min(float(EVENT_KEEP_DAYS), db.retention_days())
PROGRESS_EVERY_S = 15.0
PURGE_EVERY_S = 3600.0
KINDS = ("group", "direct")

# The switches the integration settings carry, in the order of the new-chat
# dialog (ADR 0058): the chat's, without the image switch (images are not taken
# in, ADR 0057) and without the three project ones, which stay off.
SWITCH_KEYS = ("modify_exec", "bash_bg", "memory", "schedules", "tasks", "system_instructions",
               "system_mcp", "system")
# Off in every integration session (ADR 0058): its working directory holds no
# project, so nothing of one is looked for there.
ALWAYS_OFF = ("vision", "project_instructions", "project_mcp", "skills")

CALLER_PREFIX = "integration:"


class IntegrationError(Exception):
    """A request the integration API refuses: an HTTP status and why."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def segment(text: str) -> str:
    """One directory name from an outside name or key: letters and digits of
    any script, '-', '_' and '.' are kept, everything else becomes '_'."""
    out = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(text))
    out = out.strip(". ")[:80].strip(". ")
    return out or "_"


def enabled(db: Database) -> bool:
    """API 接入现算：是否有令牌勾着 api（ADR 0145）。"""
    from .access import api_enabled
    return api_enabled(db)


def data_dir(db: Database) -> Path:
    return Path(db.path).parent if db.path != ":memory:" else Path.cwd()


def root(db: Database) -> Path:
    """Where the integration sessions work: <data dir>/integrations, fixed (ADR 0058)."""
    return data_dir(db) / "integrations"


def switches(db: Database) -> dict:
    saved = db.get_setting("integration_switches")
    saved = saved if isinstance(saved, dict) else {}
    return {key: saved.get(key) is not False for key in SWITCH_KEYS}


def session_fields(db: Database) -> dict:
    """The columns every integration session takes from the integration
    settings: its switches, step and time limits, compaction threshold
    (ADR 0059), and the pinned model or the auto order. The project switches
    are off and the working directory is
    never scanned: the skill list is the system's alone, read afresh here, and
    there are no project MCP servers (ADR 0058)."""
    out: dict[str, Any] = dict(switches(db))
    out.update({key: False for key in ALWAYS_OFF})
    out["_skills"] = skills.system_only(skills.system_off(db))
    out["_project_mcp"] = {}
    out["max_steps"] = max(0, int(db.get_setting("integration_max_steps") or 0))
    out["timeout_s"] = max(0, int(db.get_setting("integration_timeout_s") or 0))
    out["compaction_threshold"] = float(db.get_setting("integration_compaction_threshold"))
    fields: dict[str, Any] = {"options": json.dumps(out, ensure_ascii=False),
                              # 选中的 agent 记在会话上：Agent.run 据此按接入位置装配每一轮
                              "agent": str(db.get_setting("integration_agent") or "")}
    # 远程 A2A Agent 会话不改 model_id/auto_order（spec 0149 §4）。
    from . import remote_agent
    if fields["agent"] and remote_agent.resolve_remote(db, str(root(db)), fields["agent"]) is not None:
        return fields
    # agent 定义了 model 时它说了算；没定义（或 pin 失效）继续走接入设置的模型选择
    chosen = agents.model_fields(db, fields["agent"], str(root(db)))
    if chosen is not None:
        fields.update(chosen)
        return fields
    model_id = int(db.get_setting("integration_model_id") or 0)
    if model_id > 0 and db.get_model(model_id) is not None:
        fields.update(model_id=model_id, auto_order=None)
    else:
        fields.update(model_id=None, auto_order=str(db.get_setting("integration_model_sort") or "high"))
    return fields


def shown_message(source_name: str, place: str, sender: str, text: str) -> str:
    """The message as the model reads it: a line saying who wrote where, then the text."""
    return f"[{source_name}·{place}] {sender}：\n{text}"


def _text(value: Any, limit: int, what: str, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise IntegrationError(400, f"{what} must be a string")
    value = value.strip()
    if required and not value:
        raise IntegrationError(400, f"{what} is required")
    if len(value) > limit:
        raise IntegrationError(400, f"{what} is longer than {limit} characters")
    return value


def _source(value: Any) -> str:
    if not isinstance(value, str) or not SOURCE_RE.match(value):
        raise IntegrationError(400, "source must be 1-32 characters of a-z, 0-9, '_' or '-'")
    return value


def _extra(value: Any) -> str | None:
    """The extra fields as stored JSON, or None when none were given."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise IntegrationError(400, "extra must be a JSON object")
    text = json.dumps(value, ensure_ascii=False)
    if len(text.encode()) > EXTRA_MAX:
        raise IntegrationError(400, f"extra is larger than {EXTRA_MAX // 1024} KB")
    return text


class Integrations:
    def __init__(self, db: Database, tasks: Any):
        self.db = db
        self.tasks = tasks
        self._watchers: dict[str, set[asyncio.Event]] = {}
        self._turns: dict[str, dict | None] = {}  # receipt -> what its events carry, None for other turns
        self._progress: dict[str, dict] = {}  # running receipt -> counters
        self._purged_at = 0.0
        tasks.listeners.append(self.on_trace)

    # -- conversations ---------------------------------------------------------
    def _conversation(self, source: str, conversation: str) -> dict | None:
        return self.db.one("SELECT * FROM integration_conversations WHERE source = ? AND conversation = ?",
                           (source, conversation))

    def _current(self, conv: dict | None) -> dict | None:
        """The conversation's current session, if it still lives."""
        if not conv or not conv["session_id"]:
            return None
        session = self.db.get_session(conv["session_id"])
        return session if session and not session["deleted_at"] else None

    def _cwd(self, source: str, conversation: str, kind: str, sender_id: str) -> str:
        """A group works in <root>/<source>/<conversation>, a direct chat in
        <root>/<source>/<sender id>/<conversation>: the sender's id, not the
        name, which can change and repeat."""
        if kind == "group":
            path = root(self.db) / segment(source) / segment(conversation)
        else:
            path = root(self.db) / segment(source) / segment(sender_id or "_") / segment(conversation)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise IntegrationError(500, f"cannot create the working directory {path}: {e}") from e
        return str(path)

    def _new_session(self, conv: dict) -> str:
        fields = session_fields(self.db)
        # With its options given, the session is not scanned for project skills or MCP config.
        session_id = self.tasks.create_session(conv["cwd"], source="chat", title=conv["name"][:200],
                                               caller=CALLER_PREFIX + conv["source"], options=fields.pop("options"))
        self.db.update_session(session_id, ext_source=conv["source"], ext_conversation=conv["conversation"],
                               **fields)
        self.db.execute("UPDATE integration_conversations SET session_id = ?, updated_at = ? "
                        "WHERE source = ? AND conversation = ?",
                        (session_id, time.time(), conv["source"], conv["conversation"]))
        return session_id

    def sync_sessions(self) -> int:
        """Write the integration settings onto every integration session, so
        the next turn of each runs under them. Returns how many were updated."""
        fields = session_fields(self.db)
        cols = ", ".join(f"{k} = ?" for k in fields)
        # updated_at is left alone: a settings change is not activity of the conversation
        n = self.db.execute(f"UPDATE sessions SET {cols} WHERE ext_source != ''", tuple(fields.values())).rowcount
        # The switches changed the prompt: the stored snapshots refresh at once
        # on the next turn (ADR 0110).
        self.db.execute("UPDATE system_prompt_snapshots SET stale = 1 "
                        "WHERE session_id IN (SELECT id FROM sessions WHERE ext_source != '')")
        return n

    def _sync_agent(self, session: dict) -> None:
        """把设置里选中的 agent（和它定义的模型）带到这一轮：设置页已经在保存时
        同步过全部会话，这里再兜住直接改设置的调用方与 agent 文件的改动。改了
        配置来源就让提示词快照失效，下一轮重新合成（ADR 0110/0116）。"""
        fields = session_fields(self.db)
        want = {key: fields[key] for key in ("agent", "model_id", "auto_order") if key in fields}
        if all(session.get(key) == want[key] for key in want):
            return
        self.db.update_session(session["id"], **want)
        self.db.mark_prompt_snapshot_stale(session["id"])

    def forget_session(self, session_id: str) -> None:
        """A deleted session is no conversation's current one any more."""
        self.db.execute("UPDATE integration_conversations SET session_id = NULL, updated_at = ? "
                        "WHERE session_id = ?", (time.time(), session_id))

    # -- the five operations ---------------------------------------------------
    def receive(self, body: dict) -> dict:
        source = _source(body.get("source"))
        conversation = _text(body.get("conversation"), CONVERSATION_MAX, "conversation", required=True)
        kind = body.get("kind") or "direct"
        if kind not in KINDS:
            raise IntegrationError(400, "kind must be 'group' or 'direct'")
        text = _text(body.get("text"), TEXT_MAX, "text", required=True)
        message_id = _text(body.get("message_id"), NAME_MAX, "message_id")
        source_name = _text(body.get("source_name"), 40, "source_name") or source
        name = _text(body.get("conversation_name"), NAME_MAX, "conversation_name")
        sender = body.get("sender") or {}
        if not isinstance(sender, dict):
            raise IntegrationError(400, "sender must be an object with id and name")
        sender_id = _text(sender.get("id"), NAME_MAX, "sender.id")
        sender_name = _text(sender.get("name"), NAME_MAX, "sender.name") or sender_id
        extra = _extra(body.get("extra"))

        if message_id:
            seen = self.db.one("SELECT task_id, session_id FROM integration_turns WHERE source = ? AND message_id = ?",
                               (source, message_id))
            if seen:
                return {"session_id": seen["session_id"], "task_id": seen["task_id"], "duplicate": True,
                        "waiting": self.tasks.is_waiting(seen["task_id"])}

        now = time.time()
        conv = self._conversation(source, conversation)
        if conv is None:
            cwd = self._cwd(source, conversation, kind, sender_id or sender_name)
            self.db.execute(
                "INSERT INTO integration_conversations(source, conversation, name, source_name, kind, cwd, extra, "
                "created_at, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (source, conversation, name, source_name, kind, cwd, extra or "{}", now, now))
        else:
            if not conv["cwd"]:
                conv["cwd"] = self._cwd(source, conversation, kind, sender_id or sender_name)
            self.db.execute(
                "UPDATE integration_conversations SET name = ?, source_name = ?, kind = ?, cwd = ?, "
                "extra = COALESCE(?, extra), updated_at = ? WHERE source = ? AND conversation = ?",
                (name or conv["name"], source_name, kind, conv["cwd"], extra, now, source, conversation))
        conv = self._conversation(source, conversation)
        Path(conv["cwd"]).mkdir(parents=True, exist_ok=True)  # removed by hand since: made again
        session = self._current(conv)
        if session is not None:
            self._sync_agent(session)
            session = self.db.get_session(session["id"])
        session_id = session["id"] if session else self._new_session(conv)

        place = name if kind == "group" and name else ("单聊" if kind == "direct" else "群聊")
        shown = shown_message(source_name, place, sender_name, text)

        def record(receipt: str) -> None:
            self.db.execute(
                "INSERT INTO integration_turns(task_id, session_id, source, conversation, mode, message_id, "
                "sender_id, sender_name, extra, created_at) VALUES(?, ?, ?, ?, 'chat', ?, ?, ?, ?, ?)",
                (receipt, session_id, source, conversation, message_id, sender_id, sender_name,
                 extra or conv["extra"] or "{}", now))

        task_id = self.tasks.send(session_id, shown, caller=CALLER_PREFIX + source, on_created=record)
        return {"session_id": session_id, "task_id": task_id, "duplicate": False,
                "waiting": self.tasks.is_waiting(task_id)}

    def _known(self, body: dict) -> tuple[str, str, dict | None]:
        source = _source(body.get("source"))
        conversation = _text(body.get("conversation"), CONVERSATION_MAX, "conversation", required=True)
        return source, conversation, self._conversation(source, conversation)

    def new(self, body: dict) -> dict:
        source, conversation, conv = self._known(body)
        previous = self._current(conv)
        if conv is not None:
            self.db.execute("UPDATE integration_conversations SET session_id = NULL, updated_at = ? "
                            "WHERE source = ? AND conversation = ?", (time.time(), source, conversation))
        return {"ok": True, "previous_session_id": previous["id"] if previous else None}

    def stop(self, body: dict) -> dict:
        _, _, conv = self._known(body)
        session = self._current(conv)
        if session is None:
            return {"cancelled": 0}
        rows = self.db.all("SELECT id FROM tasks WHERE session_id = ? AND status IN ('queued', 'running') "
                           "ORDER BY rowid DESC", (session["id"],))
        # The waiting ones first, so none of them starts when the running one ends.
        for row in rows:
            self.tasks.cancel(row["id"])
        return {"cancelled": len(rows)}

    def compact(self, body: dict) -> dict:
        source, conversation, conv = self._known(body)
        instructions = _text(body.get("instructions"), TEXT_MAX, "instructions")
        message_id = _text(body.get("message_id"), NAME_MAX, "message_id")
        extra = _extra(body.get("extra"))
        session = self._current(conv)
        if session is None:
            raise IntegrationError(409, "nothing to compact: this conversation has no current session")
        if json.loads(session["messages"] or "[]") == [] and not self.db.one(
                "SELECT 1 AS x FROM tasks WHERE session_id = ? AND status IN ('queued', 'running') LIMIT 1",
                (session["id"],)):
            raise IntegrationError(409, "nothing to compact: this session has no history yet")
        if extra is not None:
            self.db.execute("UPDATE integration_conversations SET extra = ?, updated_at = ? "
                            "WHERE source = ? AND conversation = ?", (extra, time.time(), source, conversation))

        def record(receipt: str) -> None:
            self.db.execute(
                "INSERT INTO integration_turns(task_id, session_id, source, conversation, mode, message_id, "
                "extra, created_at) VALUES(?, ?, ?, ?, 'compact', ?, ?, ?)",
                (receipt, session["id"], source, conversation, message_id, extra or conv["extra"] or "{}",
                 time.time()))

        task_id = self.tasks.compact(session["id"], instructions, caller=CALLER_PREFIX + source,
                                     on_created=record)
        return {"session_id": session["id"], "task_id": task_id, "waiting": self.tasks.is_waiting(task_id)}

    def status(self, source: str, conversation: str) -> dict:
        source = _source(source)
        conversation = _text(conversation, CONVERSATION_MAX, "conversation", required=True)
        session = self._current(self._conversation(source, conversation))
        if session is None:
            return {"session_id": None, "title": None, "cwd": None, "created_at": None, "turns": 0,
                    "running": None, "queued": 0, "last": None, "model": None, "context": None}
        sid = session["id"]
        running = self.db.one("SELECT id, mode, started_at, rounds, tool_calls FROM tasks "
                              "WHERE session_id = ? AND status = 'running' ORDER BY rowid LIMIT 1", (sid,))
        live = self._progress.get(running["id"]) if running else None
        last = self.db.one("SELECT id, status, finished_at FROM tasks WHERE session_id = ? AND status IN "
                           f"({', '.join('?' * len(FINAL_STATUSES))}) ORDER BY finished_at DESC LIMIT 1",
                           (sid, *FINAL_STATUSES))
        context = self.db.one("SELECT context_tokens, context_window FROM tasks WHERE session_id = ? AND "
                              "context_tokens > 0 AND context_window > 0 ORDER BY created_at DESC LIMIT 1", (sid,))
        model_id = session["model_id"] or session["last_model_id"]
        model = self.db.get_model(int(model_id)) if model_id else None
        return {
            "session_id": sid,
            "title": session["title"],
            "cwd": session["cwd"],
            "created_at": session["created_at"],
            "turns": self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE session_id = ?", (sid,))["n"],
            "running": {"task_id": running["id"], "mode": running["mode"], "started_at": running["started_at"],
                        "rounds": live["rounds"] if live else running["rounds"],
                        "tool_calls": live["tool_calls"] if live else running["tool_calls"]} if running else None,
            "queued": self.db.one("SELECT COUNT(*) AS n FROM tasks WHERE session_id = ? AND status = 'queued'",
                                  (sid,))["n"],
            "last": {"task_id": last["id"], "status": last["status"], "finished_at": last["finished_at"]}
            if last else None,
            "model": (model.get("label") or model["model"]) if model else None,
            "context": {"tokens": context["context_tokens"], "window": context["context_window"]} if context else None,
        }

    # -- the panel's list ------------------------------------------------------
    def list_sessions(self, limit: int = 50, offset: int = 0) -> dict:
        where = "s.deleted_at IS NULL AND s.ext_source != ''"
        total = self.db.one(f"SELECT COUNT(*) AS n FROM sessions s WHERE {where}")["n"]
        rows = self.db.all(
            "SELECT s.id, s.title, s.ext_source AS source, s.ext_conversation AS conversation, "
            "s.created_at, s.updated_at, c.name, c.source_name, c.kind, "
            "(c.session_id IS NOT NULL AND c.session_id = s.id) AS current, "
            "(SELECT it.sender_name FROM integration_turns it WHERE it.session_id = s.id AND it.mode = 'chat' "
            " ORDER BY it.created_at DESC LIMIT 1) AS last_sender, "
            "(SELECT MAX(it.created_at) FROM integration_turns it WHERE it.session_id = s.id AND it.mode = 'chat') "
            " AS last_message_at, "
            "COALESCE((SELECT status FROM tasks t WHERE t.session_id = s.id AND t.status IN ('queued', 'running') "
            " ORDER BY t.rowid LIMIT 1), "
            " (SELECT status FROM tasks t WHERE t.session_id = s.id ORDER BY created_at DESC LIMIT 1)) AS status "
            "FROM sessions s LEFT JOIN integration_conversations c "
            " ON c.source = s.ext_source AND c.conversation = s.ext_conversation "
            f"WHERE {where} ORDER BY COALESCE(last_message_at, s.created_at) DESC, s.id DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 200)), max(0, int(offset))),
        )
        for row in rows:
            row["current"] = bool(row["current"])
            row["source_name"] = row["source_name"] or row["source"]
        return {"total": total, "items": rows}

    # -- events ----------------------------------------------------------------
    def _turn(self, receipt: str) -> dict | None:
        """What the events of a turn carry, or None when it is not a turn of an integration session."""
        if receipt in self._turns:
            return self._turns[receipt]
        info = None
        task = self.db.get_task(receipt)
        session = self.db.get_session(task["session_id"]) if task and task["session_id"] else None
        if session and session["ext_source"]:
            row = self.db.one("SELECT message_id, extra FROM integration_turns WHERE task_id = ?", (receipt,))
            if row is not None:
                trigger = "message"
            elif task["caller"] == "schedule":
                trigger = "schedule"
            else:
                trigger = "other"
            info = {"source": session["ext_source"], "conversation": session["ext_conversation"],
                    "session_id": session["id"], "task_id": receipt, "mode": task["mode"], "trigger": trigger,
                    "message_id": row["message_id"] if row else "", "extra": row["extra"] if row else None}
        self._turns[receipt] = info
        return info

    def _extra_of(self, info: dict) -> dict:
        text = info["extra"]
        if text is None:
            conv = self._conversation(info["source"], info["conversation"])
            text = conv["extra"] if conv else "{}"
        try:
            value = json.loads(text or "{}")
        except ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    def on_trace(self, receipt: str, type_: str, data: dict) -> None:
        """The task manager's listener: turns of integration sessions become
        turn_started, progress and turn_finished events."""
        if type_ not in ("status", "llm_call", "tool_result"):
            return
        info = self._turn(receipt)
        if info is None:
            if type_ == "status" and data.get("status") in FINAL_STATUSES:
                self._turns.pop(receipt, None)
            return
        base = {"mode": info["mode"], "trigger": info["trigger"], "message_id": info["message_id"],
                "extra": self._extra_of(info)}
        if type_ == "status":
            status = data.get("status")
            if status == "running":
                self._progress[receipt] = {"rounds": 0, "tool_calls": 0, "started": time.monotonic(),
                                           "reported": time.monotonic()}
                self._record(info, "turn_started", base)
            elif status in FINAL_STATUSES:
                self._progress.pop(receipt, None)
                self._turns.pop(receipt, None)
                task = self.db.get_task(receipt) or {}
                self._record(info, "turn_finished", {**base, "status": status, "result": task.get("result"),
                                                     "error": task.get("error") or data.get("error")})
            return
        counters = self._progress.get(receipt)
        if counters is None:
            return
        counters["rounds" if type_ == "llm_call" else "tool_calls"] += 1
        now = time.monotonic()
        if now - counters["reported"] >= PROGRESS_EVERY_S:
            counters["reported"] = now
            self._record(info, "progress", {**base, "rounds": counters["rounds"], "tool_calls": counters["tool_calls"],
                                            "elapsed_s": round(now - counters["started"], 1)})

    def _record(self, info: dict, type_: str, data: dict) -> None:
        ts = time.time()
        cur = self.db.execute(
            "INSERT INTO integration_events(ts, source, conversation, session_id, task_id, type, data) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (ts, info["source"], info["conversation"], info["session_id"], info["task_id"], type_,
             json.dumps(data, ensure_ascii=False)))
        for watcher in self._watchers.get(info["source"], ()):
            watcher.set()
        if ts - self._purged_at >= PURGE_EVERY_S:
            self._purged_at = ts
            self.purge()
        return cur.lastrowid

    def record_notice(self, source: str, conversation: str, text: str, task_id: str = "",
                      trigger: str = "assistant") -> int:
        """The assistant's outbound (ADR 0073): a `notice` event written straight
        to one integration conversation's stream. The connected subscriber
        delivers it — the service itself never calls out. `task_id` names the
        assistant turn that sent it, when there is one; `trigger` says who wrote
        it (the panel's own notices pass 'panel', ADR 0095)."""
        if not enabled(self.db):
            raise IntegrationError(409, "the integrations are off: the notice has nowhere to go")
        source = _source(source)
        conversation = _text(conversation, CONVERSATION_MAX, "conversation", required=True)
        text = _text(text, TEXT_MAX, "text", required=True)
        conv = self._conversation(source, conversation)
        if conv is None:
            raise IntegrationError(404, "no such integration conversation")
        extra = None
        if conv["extra"]:
            try:
                value = json.loads(conv["extra"])
                extra = value if isinstance(value, dict) else None
            except ValueError:
                extra = None
        current = self._current(conv)
        return self._record({"source": source, "conversation": conversation,
                             "session_id": current["id"] if current else None,
                             "task_id": task_id or None},
                            "notice", {"text": text, "extra": extra, "trigger": trigger})

    # -- 面板对某个接入会话的操作（ADR 0095） -----------------------------------
    def panel_source(self, session_id: str) -> tuple[str, str] | None:
        """该会话所属的接入来源与对话标识；不是接入会话（或会话不存在）时为 None。
        当前映射优先，旧会话（current 为 false）退回 integration_turns 里最近一条。"""
        session = self.db.get_session(session_id)
        if session is None or not session.get("ext_source"):
            return None
        source, conversation = session["ext_source"], session["ext_conversation"]
        conv = self._conversation(source, conversation)
        if conv is not None and conv["session_id"] == session_id:
            return source, conversation
        row = self.db.one("SELECT source, conversation FROM integration_turns WHERE session_id = ? "
                          "ORDER BY created_at DESC, rowid DESC LIMIT 1", (session_id,))
        return (row["source"], row["conversation"]) if row else (source, conversation)

    def panel_cancel(self, session_id: str, which: str, token_name: str) -> dict:
        """面板详情弹窗里的两个操作（ADR 0095）：which 为 'stop' 时取消该会话正在运行的
        一轮，为 'queued' 时取消该会话全部排队轮次（接入方发来、上一轮未结束还在排队的消息）。
        取消语义与 stop() 相同，按 session_id 直接定位，旧会话同样有效；取消数大于 0 时
        往这段对话写一条 notice，正文只带操作令牌的名字（不带前缀、哈希或 id）。"""
        rows = self.db.all(
            "SELECT id FROM tasks WHERE session_id = ? AND status = ? ORDER BY rowid DESC",
            (session_id, "running" if which == "stop" else "queued"))
        # 先取消排队的，再取消正在运行的：与 stop() 同样的顺序
        if which == "stop":
            rows = list(reversed(rows))
        for row in rows:
            self.tasks.cancel(row["id"])
        count = len(rows)
        if count:
            pair = self.panel_source(session_id)
            if pair is not None:
                name = (token_name or "面板").strip() or "面板"
                text = (f"{name} 在面板停止了本会话当前回复" if which == "stop"
                        else f"{name} 在面板取消了 {count} 条排队消息")
                try:
                    self.record_notice(pair[0], pair[1], text, trigger="panel")
                except IntegrationError as e:
                    log.warning("面板通知写不进 %s/%s：%s", pair[0], pair[1], e)
        return {"cancelled": count}

    def purge(self) -> int:
        """The events kept for the outside programs: 7 days, or the data
        retention when that is shorter (ADR 0106)."""
        return self.db.purge_integration_events(event_keep_days(self.db))

    def latest_event_id(self) -> int:
        """The newest event id of any source, 0 when there is none: where a
        subscriber that wants only what happens from now on starts."""
        return int(self.db.one("SELECT COALESCE(MAX(id), 0) AS n FROM integration_events")["n"])

    def events_after(self, source: str, after: int, limit: int = 500) -> list[dict]:
        rows = self.db.all(
            "SELECT id, ts, source, conversation, session_id, task_id, type, data FROM integration_events "
            "WHERE source = ? AND id > ? ORDER BY id LIMIT ?", (source, int(after), int(limit)))
        for row in rows:
            row["data"] = json.loads(row["data"])
        return rows

    def watch(self, source: str) -> asyncio.Event:
        """A flag set whenever an event of this source is recorded; the stream
        clears it and reads the new events from the database."""
        event = asyncio.Event()
        self._watchers.setdefault(source, set()).add(event)
        return event

    def unwatch(self, source: str, event: asyncio.Event) -> None:
        watchers = self._watchers.get(source)
        if watchers:
            watchers.discard(event)
            if not watchers:
                del self._watchers[source]
