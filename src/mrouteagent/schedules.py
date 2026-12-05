"""Scheduled tasks: prompts that fire into a chat session on a clock.

A scheduled task belongs to one conversation. When it comes due, the service
sends a message into that session through the ordinary path (TaskManager.send),
so it queues behind a turn in progress, can be withdrawn while queued, and runs
with the session's own model choice — a scheduled prompt is just the next turn
of the conversation, not a separate executor. A one-shot task is removed after
it fires; a recurring one (cron expression or fixed interval) is rescheduled
from now, so time the service spent down costs one catch-up run at most.

Creation is three built-in tools the conversation's model calls when a person
asks in natural language ("every day at 9, remind me to drink"): create, list,
delete. The session's `schedules` switch hides them. The panel manages the
same rows over the API.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime, timedelta

from .db import Database
from .tools.base import Tool, ToolError

log = logging.getLogger(__name__)

MAX_PER_SESSION = 10
MIN_INTERVAL_S = 60
# 定时任务送出的消息在任务表 `caller` 列里的来源名；它不是人在说话，不算沟通（ADR 0063）。
SCHEDULE_CALLER = "schedule"
CHECK_EVERY_S = 3  # the fire loop's polling period; a due task is at most this late
ID_PREFIX = "sch_"

KINDS = ("cron", "once", "interval")


class ScheduleLimit(Exception):
    """The session already holds the maximum number of scheduled tasks."""


# -- cron ------------------------------------------------------------------
# A standard 5-field expression (minute hour day-of-month month day-of-week),
# evaluated in the local timezone. Supports lists, ranges and steps; both `dow`
# 7 and 0 mean Sunday, and when both day fields are restricted either match
# fires, as in Vixie cron.

def _cron_field(field: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in field.split(","):
        step = 1
        body = part
        if "/" in part:
            body, step_s = part.split("/", 1)
            try:
                step = int(step_s)
            except ValueError:
                raise ValueError(f"cron 步长不是数字: {part}")
            if step < 1:
                raise ValueError(f"cron 步长太小: {part}")
        if body == "*":
            start, end = lo, hi
        elif "-" in body:
            try:
                start, end = (int(x) for x in body.split("-", 1))
            except ValueError:
                raise ValueError(f"cron 范围不是数字: {part}")
        else:
            try:
                start = int(body)
            except ValueError:
                raise ValueError(f"cron 字段不是数字: {part}")
            end = hi if "/" in part else start  # `5/10` means 5 to the top, every 10
        if not lo <= start <= hi or not lo <= end <= hi or start > end:
            raise ValueError(f"cron 字段超出范围: {part}")
        out.update(range(start, end + 1, step))
    return out


def _day_matches(dt: datetime, doms: set[int], dows: set[int], dom_star: bool, dow_star: bool) -> bool:
    if dom_star and dow_star:
        return True
    dom = dt.day
    dow = (dt.weekday() + 1) % 7  # Python counts Monday 0; cron counts Sunday 0
    if dom_star:
        return dow in dows
    if dow_star:
        return dom in doms
    return dom in doms or dow in dows


def cron_next(expr: str, after: float | None = None) -> float:
    """The next time (epoch seconds, local time) this cron expression fires."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("cron 表达式需要 5 个字段：分 时 日 月 周")
    mins = _cron_field(fields[0], 0, 59)
    hours = _cron_field(fields[1], 0, 23)
    doms = _cron_field(fields[2], 1, 31)
    months = _cron_field(fields[3], 1, 12)
    # cron counts Sunday 0 with 7 as an alias; parse 0..7 and fold 7 into 0.
    dows = {0 if v == 7 else v for v in _cron_field(fields[4], 0, 7)} if fields[4] != "*" else set(range(7))
    dom_star, dow_star = fields[2] == "*", fields[4] == "*"

    dt = datetime.fromtimestamp(after if after is not None else time.time())
    dt = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60):  # a year of minutes; then the row can never fire
        if dt.month not in months:
            year, month = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
            dt = datetime(year, month, 1)
            continue
        if not _day_matches(dt, doms, dows, dom_star, dow_star):
            dt = (dt + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if dt.hour not in hours:
            dt = (dt + timedelta(hours=1)).replace(minute=0)
            continue
        if dt.minute not in mins:
            dt += timedelta(minutes=1)
            continue
        return dt.timestamp()
    raise ValueError("cron 表达式在一年内都不会触发")


def parse_at(value: str | int | float) -> float:
    """A one-shot trigger time: epoch seconds, or `YYYY-MM-DD HH:MM` (local)."""
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        ts = float(value)
    else:
        try:
            ts = datetime.fromisoformat(str(value).strip().replace(" ", "T")).timestamp()
        except ValueError:
            raise ValueError(f"时间看不懂: {value}（用 YYYY-MM-DD HH:MM）")
    if ts <= time.time():
        raise ValueError("时间已经过了")
    return ts


# -- next run ---------------------------------------------------------------

def next_run(kind: str, cron: str = "", at: float | None = None, interval_s: int | None = None,
             after: float | None = None, previous: float | None = None) -> float:
    """When a schedule of this shape fires next. `previous` is when an interval
    task was due last: the interval stays anchored to its creation, not to when
    it last actually ran."""
    now = after if after is not None else time.time()
    if kind == "cron":
        return cron_next(cron, now)
    if kind == "once":
        if at is None:
            raise ValueError("一次性任务需要时间 at")
        return at
    if kind == "interval":
        if not interval_s or interval_s < MIN_INTERVAL_S:
            raise ValueError(f"间隔最小 {MIN_INTERVAL_S} 秒")
        base = previous if previous and previous > now else now
        return base + interval_s
    raise ValueError(f"unknown kind: {kind}")


# -- storage ---------------------------------------------------------------

def create_schedule(db: Database, session_id: str, prompt: str, kind: str, cron: str = "",
                    at: str | float | None = None, interval_s: int | None = None,
                    enabled: bool = True) -> dict:
    """Validate and store one scheduled task; raises ValueError or ScheduleLimit."""
    session = db.get_session(session_id)
    if session is None or session["deleted_at"]:
        raise ValueError("会话不存在或已删除")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("缺少要执行的内容 prompt")
    if kind not in KINDS:
        raise ValueError(f"kind 只能是 {'/'.join(KINDS)}")
    at_ts: float | None = None
    if kind == "cron":
        cron_next(cron)  # validate now: a row that can never fire would sit forever
    elif kind == "once":
        at_ts = parse_at(at if at is not None else "")
    n = db.one("SELECT COUNT(*) AS n FROM schedules WHERE session_id = ?", (session_id,))["n"]
    if n >= MAX_PER_SESSION:
        raise ScheduleLimit(f"本会话已有 {MAX_PER_SESSION} 个定时任务，达到上限，请先删除一些")
    sched_id = ID_PREFIX + secrets.token_hex(4)
    due = next_run(kind, cron, at_ts, interval_s)
    db.execute(
        "INSERT INTO schedules(id, session_id, prompt, kind, cron, at, interval_s, enabled, next_run, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (sched_id, session_id, prompt, kind, cron if kind == "cron" else "",
         at_ts if kind == "once" else None, interval_s if kind == "interval" else None,
         1 if enabled else 0, due, time.time()),
    )
    _changed(session_id)
    return get_schedule(db, sched_id)


# Told the session id whenever its scheduled tasks change (activity.py sets
# it, ADR 0034); it must not raise.
on_change = None


def _changed(session_id: str | None) -> None:
    if on_change is not None and session_id:
        on_change(session_id)


def get_schedule(db: Database, schedule_id: str) -> dict | None:
    return db.one("SELECT * FROM schedules WHERE id = ?", (schedule_id,))


def list_schedules(db: Database, session_id: str) -> list[dict]:
    return db.all("SELECT * FROM schedules WHERE session_id = ? ORDER BY created_at", (session_id,))


def set_schedule(db: Database, schedule_id: str, enabled: bool | None = None,
                 prompt: str | None = None) -> dict | None:
    fields: dict = {}
    if enabled is not None:
        fields["enabled"] = 1 if enabled else 0
        row = get_schedule(db, schedule_id)
        if row and enabled and row["enabled"]:
            fields["next_run"] = next_run(row["kind"], row["cron"], row["at"], row["interval_s"])
    if prompt is not None and prompt.strip():
        fields["prompt"] = prompt.strip()
    if fields:
        db.execute(f"UPDATE schedules SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                   (*fields.values(), schedule_id))
    row = get_schedule(db, schedule_id)
    if row and fields:
        _changed(row["session_id"])
    return row


def delete_schedule(db: Database, schedule_id: str) -> bool:
    row = get_schedule(db, schedule_id)
    gone = db.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,)).rowcount > 0
    if gone and row:
        _changed(row["session_id"])
    return gone


# -- the fire loop ----------------------------------------------------------

def describe(row: dict) -> str:
    """A human line about when this row fires, for tool output and the panel."""
    if row["kind"] == "cron":
        return f"cron {row['cron']}"
    if row["kind"] == "once":
        return datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M")
    return f"每 {row['interval_s']} 秒"


def fire_due(db: Database, send) -> list[str]:
    """Fire every due schedule into its session; returns the fired ids.

    `send` is TaskManager.send. A row whose session is gone is dropped. A
    recurring row is rescheduled from now, so a downtime of many periods
    costs one catch-up run, not one per period."""
    now = time.time()
    fired: list[str] = []
    for row in db.all("SELECT * FROM schedules WHERE enabled = 1 AND next_run <= ? ORDER BY next_run", (now,)):
        session = db.get_session(row["session_id"])
        if session is None or session["deleted_at"]:
            delete_schedule(db, row["id"])
            continue
        try:
            send(row["session_id"], f"[定时任务 {row['id']}]\n{row['prompt']}", caller=SCHEDULE_CALLER)
        except Exception:
            continue
        fired.append(row["id"])
        if row["kind"] == "once":
            delete_schedule(db, row["id"])
            continue
        due = next_run(row["kind"], row["cron"], row["at"], row["interval_s"], now, row["next_run"])
        db.execute("UPDATE schedules SET next_run = ?, last_fired_at = ? WHERE id = ?",
                   (due, now, row["id"]))
        _changed(row["session_id"])
    return fired


class ScheduleManager:
    """Owns the fire loop; the app starts and stops it with the service."""

    def __init__(self, db: Database, manager):
        self.db = db
        self.manager = manager  # the TaskManager, for send()
        self._runner = None

    async def start(self) -> None:
        self._runner = asyncio.create_task(self._loop(), name="schedules")

    async def stop(self) -> None:
        if self._runner:
            self._runner.cancel()
            try:
                await self._runner
            except asyncio.CancelledError:
                pass
            self._runner = None

    async def _loop(self) -> None:
        while True:
            try:
                fire_due(self.db, self.manager.send)
            except Exception:
                log.exception("schedule fire failed")
            await asyncio.sleep(CHECK_EVERY_S)


# -- the model's tools -------------------------------------------------------

def schedule_tools(db: Database) -> list[Tool]:
    """`schedule_create`, `schedule_list`, `schedule_delete`: how a chat turn
    registers scheduled tasks when a person asks in natural language. They act
    on the turn's own session."""

    async def _create(args: dict, ctx) -> str:
        try:
            row = create_schedule(db, ctx.task["session_id"], args.get("prompt") or "",
                                  args.get("kind") or "cron", args.get("cron") or "",
                                  args.get("at"), args.get("interval_s"))
        except ScheduleLimit as e:
            raise ToolError(str(e))
        except ValueError as e:
            raise ToolError(str(e))
        when = datetime.fromtimestamp(row["next_run"]).strftime("%Y-%m-%d %H:%M")
        # The prompt is not echoed back: the model just wrote it (schedule_list shows it).
        return f"已创建定时任务 {row['id']}（{describe(row)}），下次触发 {when}。"

    async def _list(args: dict, ctx) -> str:
        rows = list_schedules(db, ctx.task["session_id"])
        if not rows:
            return "本会话还没有定时任务。"
        lines = []
        for r in rows:
            state = "开" if r["enabled"] else "停"
            next_s = datetime.fromtimestamp(r["next_run"]).strftime("%Y-%m-%d %H:%M") if r["enabled"] else "-"
            lines.append(f"{r['id']} [{state}] {describe(r)} 下次 {next_s}\n  {r['prompt']}")
        return f"共 {len(rows)} 个（上限 {MAX_PER_SESSION} 个）：\n" + "\n".join(lines)

    async def _delete(args: dict, ctx) -> str:
        if not delete_schedule(db, args.get("id") or ""):
            raise ToolError(f"找不到定时任务 {args.get('id')}（用 schedule_list 先看一眼 id）")
        return "已删除。"

    return [
        Tool(
            "schedule_create",
            "Schedule a prompt to be sent into this conversation later, when a person asks for it in "
            "natural language (\"每天上午9点提醒我喝水\", \"45分钟后检查测试跑完没有\"). The prompt runs as "
            "this conversation's next turn at the scheduled time. Kind is one of: 'cron' (a standard "
            "5-field cron expression in local time, e.g. '0 9 * * 1-5' for 9am on weekdays), 'once' "
            "(one-shot at a given time, ISO 'YYYY-MM-DD HH:MM' or epoch seconds), 'interval' (every "
            f"interval_s seconds, minimum {MIN_INTERVAL_S}). A session holds at most {MAX_PER_SESSION}.",
            {"type": "object", "properties": {
                "prompt": {"type": "string", "description": "The message to send into the conversation when it fires."},
                "kind": {"type": "string", "enum": list(KINDS), "description": "How it repeats."},
                "cron": {"type": "string", "description": "For kind=cron: 'minute hour day month weekday', e.g. '0 9 * * 1-5'."},
                "at": {"type": "string", "description": "For kind=once: 'YYYY-MM-DD HH:MM' (local time) or epoch seconds."},
                "interval_s": {"type": "integer", "description": f"For kind=interval: seconds between runs, at least {MIN_INTERVAL_S}."},
            }, "required": ["prompt", "kind"]},
            _create,
        ),
        Tool(
            "schedule_list",
            "List this conversation's scheduled tasks: id, schedule, next run and prompt.",
            {"type": "object", "properties": {}},
            _list,
        ),
        Tool(
            "schedule_delete",
            "Delete one of this conversation's scheduled tasks by id (from schedule_list).",
            {"type": "object", "properties": {
                "id": {"type": "string", "description": "The schedule id, like sch_1a2b3c4d."},
            }, "required": ["id"]},
            _delete,
        ),
    ]
