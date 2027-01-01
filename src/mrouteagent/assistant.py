"""值守（ADR 0073）：预设提示词驱动的常驻值守智能体。

一个全局的值守角色：一份预设提示词、一个专属长活会话。四种唤醒——外部系统经 webhook
发来的值守指令与值守事件（ADR 0104）、值守页的面板消息、空闲心跳——全部落进 TaskManager
的普通轮次（send 或 hold/release），值守不自带任何执行循环。轮不到的攒进内存里的未处理队列，
一次放一轮进会话，满了按值守优先级淘汰；
总开关关着时它是一个完全不存在的角色：webhook 拒收、面板输入禁用、心跳不跑、告警不发。

执行出口是 TaskManager（tasks.py），外发出口是接入事件流（integrations.py）经 messenger
订阅取走；本服务自己从不外呼。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict, deque
from datetime import datetime, timedelta
from pathlib import Path

from . import agents
from .db import FINAL_STATUSES, Database
from .defaults import (ASSISTANT_COMPACTION_THRESHOLD, ASSISTANT_IDLE_MODE, ASSISTANT_INPUT_MODE,
                       ASSISTANT_INSPECTION_CONTENT)
from .integrations import IntegrationError
from .scheduler import Scheduler
from .tools.base import Tool, ToolError

log = logging.getLogger(__name__)

ASSISTANT_CALLER = "assistant"
HEARTBEAT_PREFIX = "（空闲心跳："
CHECK_EVERY_S = 3  # the patrol loop's polling period, like the schedule fire loop
MIN_DEBOUNCE_S = 0  # 0 turns the debounce off: the event's turn starts at once
DEDUP_MAX = 512
TEXT_MAX = 100_000
PROMPT_MAX = 100_000
# How many idle-inspection contents the list may hold (ADR 0104).
INSPECTION_ITEMS_MAX = 20
# Per-item patrol defaults and lower bound (ADR 0140).
DEFAULT_INSPECTION_INTERVAL_S = 1800
MIN_INSPECTION_INTERVAL_S = 60
EXTRA_MAX = 16 * 1024
NAME_MAX = 200
MODEL_SORTS = ("random", *Scheduler.SORT_ORDERS)

# The two kinds of webhook input (ADR 0104): an instruction asks the sentinel to
# do something; an event reports something that happened. Each carries a
# priority, an int, 0 when left out; a bigger one goes first and is dropped last.
INSTRUCTION, EVENT = "instruction", "event"
WEBHOOK_INPUTS = (INSTRUCTION, EVENT)
PRIORITY_MIN, PRIORITY_MAX = -(2 ** 31), 2 ** 31 - 1
# How many of each kind the pending queue holds: a setting, kept within this range.
QUEUE_CAP_MIN, QUEUE_CAP_MAX = 1, 5000
KINDS = {
    INSTRUCTION: {"word": "值守指令", "tag": "instruction", "open": "<webhook-instructions>",
                  "close": "</webhook-instructions>", "source": "（输入任务来源：Webhook 指令）",
                  "text_max": TEXT_MAX, "extra_max": EXTRA_MAX,
                  "cap_key": "assistant_instruction_max", "cap_default": 50},
    # all the waiting events go to the model as one turn: each is kept short so
    # that a full queue still fits a context window
    EVENT: {"word": "值守事件", "tag": "event", "open": "<webhook-events>",
            "close": "</webhook-events>", "source": "（输入任务来源：Webhook 事件）",
            "text_max": 2000, "extra_max": 2 * 1024,
            "cap_key": "assistant_event_max", "cap_default": 100},
}


class AssistantError(Exception):
    """A request the assistant API refuses: an HTTP status and why."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def enabled(db: Database) -> bool:
    return bool(db.get_setting("assistant_enabled"))


def data_dir(db: Database) -> Path:
    return Path(db.path).parent if db.path != ":memory:" else Path.cwd()


def root(db: Database) -> Path:
    """Where the assistant session works: <data dir>/assistant, fixed (ADR 0073)."""
    return data_dir(db) / "assistant"


def _hhmm(value) -> tuple[int, int] | None:
    """'HH:MM' as (hour, minute), or None when blank or malformed."""
    if isinstance(value, bool):
        return None
    parts = str(value or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def _in_range(start, end, now: float) -> bool:
    """Whether `now` falls in one item's daily HH:MM range (ADR 0141). Either
    bound blank covers the whole day; start past end spans midnight and belongs
    to the day it starts on."""
    if start is None or end is None:
        return True
    t = datetime.fromtimestamp(now)
    minute = t.hour * 60 + t.minute
    s, e = start[0] * 60 + start[1], end[0] * 60 + end[1]
    if s <= e:
        return s <= minute <= e
    return True if minute <= e else minute >= s


def _item_in_window(item: dict, now: float) -> bool:
    """One enabled inspection item's own weekdays AND daily HH:MM range
    (ADR 0141): a midnight-spanning range belongs to the day it starts on."""
    t = datetime.fromtimestamp(now)
    day = t.isoweekday()
    start, end = _hhmm(item.get("start")), _hhmm(item.get("end"))
    if start is not None and end is not None and start[0] * 60 + start[1] > end[0] * 60 + end[1]:
        if t.hour * 60 + t.minute <= end[0] * 60 + end[1]:
            day = (t - timedelta(days=1)).isoweekday()
    return day in item["days"] and _in_range(start, end, now)


def _days(value) -> set[int]:
    """ISO day numbers (1 = Monday … 7 = Sunday); the empty result means every
    day. Anything but a list of numbers is ignored."""
    if not isinstance(value, list):
        return set()
    days = set()
    for item in value:
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= 7:
            days.add(n)
    return days


def inspection_window(db: Database, now: float | None = None) -> bool:
    """One window for webhook instructions/events AND page messages (ADR 0141):
    `now` falls in the weekdays AND daily HH:MM range of at least one enabled
    inspection item, regardless of `interval_s` due times. With no enabled
    item (ADR 0108 allows an empty/all-off list), every day is open so inputs
    are never deadlocked."""
    items = [e for e in inspection_items(db) if e["enabled"]]
    if not items:
        return True
    ts = now if now is not None else time.time()
    return any(_item_in_window(e, ts) for e in items)


def allowlist(db: Database) -> list[dict]:
    """The outbound allowlist as stored: [{source, conversation, alert}]."""
    entries = db.get_setting("assistant_outbound")
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("source") and e.get("conversation")]


def in_allowlist(db: Database, source: str, conversation: str) -> dict | None:
    return next((e for e in allowlist(db)
                 if e.get("source") == source and e.get("conversation") == conversation), None)


def alert_channels(db: Database) -> list[dict]:
    return [e for e in allowlist(db) if e.get("alert")]


def _clamp(value, lo: int, hi: int | None, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    if hi is not None:
        return min(hi, max(lo, n))
    return max(lo, n)


def _model_choice(db: Database, model_id: int, sort: str) -> dict:
    """The session fields for the current model setting (ADR 0073, 0080):
    pinned, or an automatic order - "random" included, which draws afresh
    every turn (ADR 0033); it is not drawn once and pinned as a chat's is."""
    if model_id > 0 and db.get_model(model_id) is not None:
        return {"model_id": model_id, "auto_order": None}  # pinned
    return {"model_id": None, "auto_order": sort}


def update_settings(db: Database, body: dict) -> None:
    """Validate and save the assistant_* settings the panel sends (ADR 0073)."""
    if not isinstance(body, dict):
        raise AssistantError(400, "the body must be a JSON object")
    allowed = {"assistant_enabled", "assistant_idle_mode", "assistant_input_mode", "assistant_inspection_items",
               "assistant_debounce_s", "assistant_instruction_max", "assistant_event_max",
               "assistant_outbound", "assistant_model_id", "assistant_model_sort", "assistant_agent"}
    unknown = next((key for key in body if key not in allowed), None)
    if unknown is not None:
        if unknown in ("assistant_patrol_s", "assistant_active_days",
                       "assistant_active_start", "assistant_active_end"):
            raise AssistantError(400, f"{unknown} is gone: set days, start, end and interval_s on each inspection item instead")
        raise AssistantError(400, f"unknown assistant setting: {unknown}")
    group = ("assistant_idle_mode", "assistant_input_mode", "assistant_inspection_items")
    if any(key in body for key in group) and not all(key in body for key in group):
        raise AssistantError(400, "assistant_idle_mode, assistant_input_mode and assistant_inspection_items must be saved together")
    validated = {}
    if "assistant_inspection_items" in body:
        validated["assistant_inspection_items"] = _inspection_items(body["assistant_inspection_items"])
    for key in group[:2]:
        if key not in body:
            continue
        text = str(body[key] or "").strip()
        if not text:
            raise AssistantError(400, f"{key} must not be empty")
        if len(text) > PROMPT_MAX:
            raise AssistantError(400, f"{key} is longer than {PROMPT_MAX} characters")
        if (not text.startswith("<mode>") or not text.endswith("</mode>")
                or text.count("<mode>") != 1 or text.count("</mode>") != 1
                or not text[6:-7].strip()):
            raise AssistantError(400, f"{key} must be a complete <mode>...</mode> block")
        validated[key] = text
    for key, value in body.items():
        if key == "assistant_enabled":
            db.set_setting(key, bool(value))
        elif key in validated:
            db.set_setting(key, validated[key])
        elif key == "assistant_debounce_s":
            db.set_setting(key, _clamp(value, MIN_DEBOUNCE_S, None, 60))
        elif key in ("assistant_instruction_max", "assistant_event_max"):
            kind = KINDS[INSTRUCTION if key == "assistant_instruction_max" else EVENT]
            db.set_setting(key, _clamp(value, QUEUE_CAP_MIN, QUEUE_CAP_MAX, kind["cap_default"]))
        elif key == "assistant_outbound":
            if not isinstance(value, list):
                raise AssistantError(400, "assistant_outbound must be a list")
            entries = []
            for e in value:
                if not isinstance(e, dict):
                    raise AssistantError(400, "every assistant_outbound entry must be an object")
                source = str(e.get("source") or "").strip()
                conversation = str(e.get("conversation") or "").strip()[:NAME_MAX]
                if not source or not conversation:
                    raise AssistantError(400, "every assistant_outbound entry needs source and conversation")
                entries.append({"source": source, "conversation": conversation, "alert": bool(e.get("alert"))})
            db.set_setting(key, entries)
        elif key == "assistant_model_id":
            try:
                model_id = int(value)
            except (TypeError, ValueError):
                raise AssistantError(400, "assistant_model_id must be a number")
            if model_id < 0 or (model_id > 0 and db.get_model(model_id) is None):
                raise AssistantError(400, "assistant_model_id must be 0 or an existing model id")
            db.set_setting(key, model_id)
        elif key == "assistant_model_sort":
            if value not in MODEL_SORTS:
                raise AssistantError(400, f"assistant_model_sort must be one of: {', '.join(MODEL_SORTS)}")
            db.set_setting(key, value)
        elif key == "assistant_agent":
            try:
                db.set_setting(key, agents.check_selection(value, str(root(db)), db=db))
            except agents.AgentError as e:
                raise AssistantError(400, str(e)) from e
        else:
            raise AssistantError(400, f"unknown assistant setting: {key}")


def _check_days(value, message: str) -> list[int]:
    """Weekdays of one inspection item: a list of ISO numbers 1–7, empty =
    every day, deduplicated and sorted (ADR 0140)."""
    if not isinstance(value, list):
        raise AssistantError(400, message)
    days = set()
    for item in value:
        if isinstance(item, bool):
            raise AssistantError(400, message)
        try:
            n = int(item)
        except (TypeError, ValueError):
            raise AssistantError(400, message)
        if not 1 <= n <= 7:
            raise AssistantError(400, message)
        days.add(n)
    return sorted(days)


def _check_interval_s(value, message: str) -> int:
    """Seconds between runs of one inspection item, at least 60 (ADR 0140)."""
    if isinstance(value, bool):
        raise AssistantError(400, message)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise AssistantError(400, message)
    if n < MIN_INSPECTION_INTERVAL_S:
        raise AssistantError(400, message)
    return n


def _check_hhmm(value, message: str) -> str:
    """One item's daily bound: '' (blank = all day) or 'HH:MM' (ADR 0141)."""
    text = str(value or "").strip()
    if text and _hhmm(text) is None:
        raise AssistantError(400, message)
    return text


def _inspection_items(value) -> list[dict]:
    """The panel's idle-inspection list, checked as one (ADR 0104, 0108, 0140,
    0141): 0 to INSPECTION_ITEMS_MAX items of
    {text, enabled, days, start, end, interval_s}, every text non-empty after
    trimming (only the ends are trimmed, as for the mode paragraphs, ADR 0084),
    an item switched off included: it is kept for later. `days` must hold at
    least one ISO weekday 1–7 (an empty list is rejected: the boss requires a
    chosen weekday; ADR 0141). Old callers sending {text, enabled} or missing
    timing get days=[1..7], blank bounds and interval_s=1800. Every item off,
    or no item at all, is allowed — that is idle inspection off; the sentinel
    still takes instructions, events and page messages. Items are numbered
    from 1 in the errors, the way the panel shows them."""
    if not isinstance(value, list):
        raise AssistantError(400, "assistant_inspection_items must be a list of {text, enabled, days, start, end, interval_s}")
    if len(value) > INSPECTION_ITEMS_MAX:
        raise AssistantError(400, f"assistant_inspection_items holds at most {INSPECTION_ITEMS_MAX} items")
    items = []
    for n, item in enumerate(value, 1):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str) \
                or not isinstance(item.get("enabled", True), bool):
            raise AssistantError(400,
                                 f"assistant_inspection_items item {n} must be {{text: string, enabled: boolean, days: list, start: string, end: string, interval_s: number}}")
        text = item["text"].strip()
        if not text:
            raise AssistantError(400, f"assistant_inspection_items item {n} must not be empty")
        if len(text) > PROMPT_MAX:
            raise AssistantError(400, f"assistant_inspection_items item {n} is longer than {PROMPT_MAX} characters")
        days = _check_days(item.get("days", list(range(1, 8))),
                           f"assistant_inspection_items item {n} days must be a list of numbers 1–7")
        if not days:
            raise AssistantError(400, f"assistant_inspection_items item {n} days must pick at least one weekday")
        start = _check_hhmm(item.get("start", ""),
                            f"assistant_inspection_items item {n} start must be '' or 'HH:MM'")
        end = _check_hhmm(item.get("end", ""),
                          f"assistant_inspection_items item {n} end must be '' or 'HH:MM'")
        interval_s = _check_interval_s(item.get("interval_s", DEFAULT_INSPECTION_INTERVAL_S),
                                       f"assistant_inspection_items item {n} interval_s must be a number >= {MIN_INSPECTION_INTERVAL_S}")
        items.append({"text": text, "enabled": item.get("enabled", True),
                      "days": days, "start": start, "end": end, "interval_s": interval_s})
    return items


def inspection_items(db: Database) -> list[dict]:
    """The saved idle-inspection contents, in order (ADR 0104, 0140, 0141). A
    list saved empty stays empty: nothing to patrol with (ADR 0108). Until the
    list is first saved, the single text of before (ADR 0084) — or the default
    — is its one item, switched on unless the idle-inspection switch of before
    was saved off (`fold_heartbeat_switch` folds that in at start). Items
    stored before per-item timing existed get the migrated defaults by
    `migrate_inspection_timing` at start; the reader also fills them in for
    databases not yet run through it."""
    daily = {"days": list(range(1, 8)), "start": "", "end": "",
             "interval_s": DEFAULT_INSPECTION_INTERVAL_S}
    saved = db.get_setting("assistant_inspection_items")
    if isinstance(saved, list):
        items = []
        for e in saved:
            if not isinstance(e, dict):
                continue
            text = str(e.get("text") or "").strip()
            if not text:
                continue
            days = sorted(_days(e.get("days", daily["days"]))) or daily["days"]
            start = str(e.get("start") or "").strip()
            end = str(e.get("end") or "").strip()
            items.append({"text": text, "enabled": e.get("enabled") is not False,
                          "days": days,
                          "start": start if _hhmm(start) is not None else "",
                          "end": end if _hhmm(end) is not None else "",
                          "interval_s": _clamp(e.get("interval_s", daily["interval_s"]),
                                               MIN_INSPECTION_INTERVAL_S, None, daily["interval_s"])})
        # `has_setting` tells a list saved empty from one never saved: the
        # built-in default of the key is [] too
        if items or db.has_setting("assistant_inspection_items"):
            return items
    legacy = str(db.get_setting("assistant_inspection_content") or "").strip()
    return [{"text": legacy or ASSISTANT_INSPECTION_CONTENT,
             "enabled": db.get_setting("assistant_heartbeat", True) is not False, **daily}]


def migrate_inspection_timing(db: Database) -> None:
    """Copy the retired system-level weekday mask, daily bounds and patrol
    interval onto every saved inspection item (ADR 0140, 0141), then delete the
    old keys. Empty days becomes every day ([1..7]) because an item must always
    pick at least one weekday. This runs at start, before
    `fold_heartbeat_switch`, so the folded legacy single item gets the same
    timing."""
    days = sorted(_days(db.get_setting("assistant_active_days"))) or list(range(1, 8))
    start = str(db.get_setting("assistant_active_start") or "").strip()
    end = str(db.get_setting("assistant_active_end") or "").strip()
    start = start if _hhmm(start) is not None else ""
    end = end if _hhmm(end) is not None else ""
    interval_s = _clamp(db.get_setting("assistant_patrol_s"),
                        MIN_INSPECTION_INTERVAL_S, None, DEFAULT_INSPECTION_INTERVAL_S)
    items = inspection_items(db)
    db.set_setting("assistant_inspection_items",
                   [{**e, "days": days, "start": start, "end": end, "interval_s": interval_s} for e in items])
    for key in ("assistant_active_days", "assistant_patrol_s",
                "assistant_active_start", "assistant_active_end"):
        if db.has_setting(key):
            db.delete_setting(key)


def patrolling(db: Database) -> bool:
    """Whether idle inspection is on (ADR 0104): it is, while at least one
    inspection content is switched on. There is no switch of its own. With
    every content off, or none kept at all (ADR 0108), only the patrol stops."""
    return any(item["enabled"] for item in inspection_items(db))


def fold_heartbeat_switch(db: Database) -> None:
    """The idle-inspection switch is gone (ADR 0104): a saved "off" becomes
    every inspection content switched off, so nothing starts patrolling after
    the upgrade; a saved "on" changes nothing. The old key is then removed."""
    if not db.has_setting("assistant_heartbeat"):
        return
    if db.get_setting("assistant_heartbeat") is False:
        db.set_setting("assistant_inspection_items",
                       [{**item, "enabled": False} for item in inspection_items(db)])
    db.delete_setting("assistant_heartbeat")


def drop_queue_max(db: Database) -> None:
    """The one pending-queue limit became one per webhook kind (ADR 0104). The
    old value is not carried over: the two start from their defaults."""
    if db.has_setting("assistant_queue_max"):
        db.delete_setting("assistant_queue_max")


def queue_cap(db: Database, kind: str) -> int:
    """How many instructions, or events, the pending queue holds (ADR 0104)."""
    spec = KINDS[kind]
    return _clamp(db.get_setting(spec["cap_key"]), QUEUE_CAP_MIN, QUEUE_CAP_MAX, spec["cap_default"])


def webhook_input(kind: str, body) -> dict:
    """A webhook request's instruction or event, checked (ADR 0073, 0104):
    the text (cut to the kind's length), message_id, source_name, extra and
    priority. An event's text and extra are kept short: all the waiting events
    go to the model in one turn."""
    spec = KINDS[kind]
    if not isinstance(body, dict):
        raise AssistantError(400, "the body must be a JSON object")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise AssistantError(400, "text is required")
    message_id = body.get("message_id")
    extra = body.get("extra")
    if extra is not None:
        if not isinstance(extra, dict):
            raise AssistantError(400, "extra must be a JSON object")
        if len(json.dumps(extra, ensure_ascii=False).encode()) > spec["extra_max"]:
            raise AssistantError(400, f"extra is larger than {spec['extra_max'] // 1024} KB")
    priority = body.get("priority")
    if priority is None:
        priority = 0
    if isinstance(priority, bool) or not isinstance(priority, int) or not PRIORITY_MIN <= priority <= PRIORITY_MAX:
        raise AssistantError(400, f"priority must be an integer from {PRIORITY_MIN} to {PRIORITY_MAX}")
    return {
        "text": text.strip()[:spec["text_max"]],
        "message_id": str(message_id).strip()[:NAME_MAX] if isinstance(message_id, str) else "",
        "source_name": str(body.get("source_name") or "").strip()[:40],
        "extra": extra or None,
        "priority": priority,
    }


def webhook_block(kind: str, item: dict) -> str:
    """One instruction or event as the model reads it inside its turn."""
    tag = KINDS[kind]["tag"]
    lines = [f'<{tag} source_name="{_escape(item["source_name"] or "外部系统")}" priority="{item["priority"]}">']
    if item.get("extra"):
        lines.append(json.dumps(item["extra"], ensure_ascii=False))
    lines.append(item["text"])
    lines.append(f"</{tag}>")
    return "\n".join(lines)


def turn_order(kind: str, items: list[dict]) -> list[dict]:
    """The order inside one turn (ADR 0104): instructions by priority, highest
    first, then as they came; events as they came."""
    if kind == INSTRUCTION:
        return sorted(items, key=lambda e: (-e["priority"], e["id"]))
    return sorted(items, key=lambda e: e["id"])


def webhook_turn(kind: str, items: list[dict]) -> str:
    """The user message of a turn of instructions, or of events: its source
    mark, then each one in turn order inside the kind's wrapper."""
    spec = KINDS[kind]
    blocks = "\n".join(e["block"] for e in turn_order(kind, items))
    return f"{spec['source']}\n\n{spec['open']}\n{blocks}\n{spec['close']}"


def prompt_section(db: Database, trigger: str = "input_task", saved: str | None = None) -> str:
    """Select the mode paragraph snapshot saved when this assistant turn started."""
    if saved is not None:
        return saved
    key = "assistant_idle_mode" if trigger == "idle_inspection" else "assistant_input_mode"
    default = ASSISTANT_IDLE_MODE if trigger == "idle_inspection" else ASSISTANT_INPUT_MODE
    return str(db.get_setting(key) or default)


def turn_meta(db: Database, trigger: str) -> dict:
    key = "assistant_idle_mode" if trigger == "idle_inspection" else "assistant_input_mode"
    default = ASSISTANT_IDLE_MODE if trigger == "idle_inspection" else ASSISTANT_INPUT_MODE
    return {"trigger": trigger, "mode": str(db.get_setting(key) or default)}


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class AssistantManager:
    """Owns the patrol loop, the pending queue and the debounce holds; the app
    starts and stops it with the service."""

    def __init__(self, db: Database, tasks, integrations, scheduler):
        self.db = db
        migrate_inspection_timing(db)
        fold_heartbeat_switch(db)
        drop_queue_max(db)
        self.tasks = tasks  # the TaskManager, for send/hold/release/cancel
        self.integrations = integrations
        self.scheduler = scheduler
        # What waits to get into the session (ADR 0073, 0104): {"id", "kind":
        # instruction | event | panel | inspection, "text", "block", "priority",
        # "at" (wall clock), "mono" (arrival, monotonic), and for an instruction
        # "group" and "group_at" (its debounce group). In memory only: lost
        # with a restart.
        self.queue: deque = deque()
        self._queue_seq = 0  # the id of every queued or held item, in arrival order; the dialog cancels by it (ADR 0079)
        self._group: tuple[int, float] | None = None  # the newest instruction group: (id, opened at, monotonic)
        # held receipt -> {"deadline": release time (monotonic), "items": the instructions in it}
        self._held: dict[str, dict] = {}
        # per webhook kind: message_id -> turn receipt (None while it waits in the queue)
        self._seen: dict[str, OrderedDict[str, str | None]] = {k: OrderedDict() for k in WEBHOOK_INPUTS}
        # an overflow episode (ADR 0104): its first drop alerted at once, the later ones counted here
        self._dropping = False
        self._dropped = {k: 0 for k in WEBHOOK_INPUTS}
        # Per-item due times (monotonic), keyed by the item's 1-based position
        # in the inspection list (ADR 0140). Each starts its interval on init;
        # only its own terminal turn resets it, so a busy webhook cannot starve
        # a long-interval inspection. In memory only: a restart resets every due.
        self._item_due: dict[int, float] = self._reset_item_dues()
        self._last_heartbeat_summary = ""
        self._runner: asyncio.Task | None = None
        tasks.listeners.append(self.on_trace)

    def _reset_item_dues(self, now: float | None = None) -> dict[int, float]:
        """Start (or restart) each item's interval from `now` (ADR 0140)."""
        ts = now if now is not None else time.monotonic()
        return {n: ts + item["interval_s"]
                for n, item in enumerate(inspection_items(self.db), 1) if item["enabled"]}

    def _sync_item_dues(self) -> None:
        """Keep the per-item timer map aligned with the saved list after a
        settings save: removed or disabled items lose their timer, added or
        enabled items start a fresh interval, unchanged ones keep counting."""
        items = inspection_items(self.db)
        now = time.monotonic()
        enabled = {n: item["interval_s"] for n, item in enumerate(items, 1) if item["enabled"]}
        self._item_due = {n: (self._item_due[n] if n in self._item_due and self._item_due[n] - now <= interval_s
                              else now + interval_s)
                          for n, interval_s in enabled.items()}

    # -- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        self._item_due = self._reset_item_dues()  # a restart recomputes every patrol interval
        self._runner = asyncio.create_task(self._loop(), name="assistant")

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
                await asyncio.sleep(CHECK_EVERY_S)
                self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("assistant tick failed")

    def tick(self) -> None:
        """The periodic check: with the switch off, drop everything; drain the
        pending queue (input units only inside the on-duty window, inspection
        units regardless of it); then enqueue every inspection item that came
        due (ADR 0140)."""
        if not enabled(self.db):
            if self.queue or self._held:
                self.discard_all()
            return
        # The pending queue lets one turn into the session at a time (ADR 0104):
        # the next leaves it only when no sentinel turn is running or waiting,
        # so what still waits stays in the queue dialog, not in the turn list.
        # Inspection units are not gated by an input window (ADR 0140).
        if self.queue and not self._busy():
            self._drain_one()
        # 空闲判定：未处理队列为空，且值守会话无运行中/排队中的轮次（ADR 0092，0140）
        # the cheap checks first: most ticks end at the timer, reading nothing more
        if not self.queue and not self._busy() and patrolling(self.db):
            self._heartbeat()

    def discard_all(self) -> None:
        """The switch went off: nothing may survive (ADR 0073)."""
        for receipt in list(self._held):
            try:
                self.tasks.cancel(receipt)
            except Exception:
                log.exception("could not cancel the held turn %s", receipt)
        self._held.clear()
        self.queue.clear()
        self._group = None
        self._dropping = False
        self._dropped = {k: 0 for k in WEBHOOK_INPUTS}
        self.tasks.publish_queue_changed()

    # -- the session ---------------------------------------------------------
    def session_id(self) -> str | None:
        sid = str(self.db.get_setting("assistant_session_id") or "")
        if sid:
            row = self.db.get_session(sid)
            if row and not row["deleted_at"]:
                return sid
        return None

    def ensure_session(self) -> str:
        """The resident conversation, created on first use (ADR 0073): the
        panel's chat defaults, with the sentinel's exceptions — no alarm clocks,
        a keener compaction threshold — and its own model pick."""
        sid = self.session_id()
        if sid:
            self._reconcile_model_choice(sid)  # the next turn follows the setting (ADR 0080)
            return sid
        cwd = root(self.db)
        try:
            cwd.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise AssistantError(500, f"cannot create the working directory {cwd}: {e}") from e
        sid = self.tasks.create_session(str(cwd), source="chat", title="值守", caller=ASSISTANT_CALLER)
        switches = json.loads(self.db.get_session(sid)["options"])
        switches["schedules"] = False  # the sentinel gets no recursive alarm clocks
        switches["max_steps"] = 90
        switches["timeout_s"] = 0
        switches["compaction_threshold"] = ASSISTANT_COMPACTION_THRESHOLD
        fields: dict = {"options": json.dumps(switches, ensure_ascii=False),
                        # 值守选的 agent 记在常驻会话上：Agent.run 按值守位置与固定目录装配每轮
                        "agent": str(self.db.get_setting("assistant_agent") or "")}
        fields.update(self._saved_model_choice())
        self.db.update_session(sid, **fields)
        self.db.set_setting("assistant_session_id", sid)
        return sid

    def _is_remote_agent(self, name: str) -> bool:
        if not name:
            return False
        from . import remote_agent
        return remote_agent.resolve_remote(self.db, str(root(self.db)), name) is not None

    def _saved_model_choice(self) -> dict:
        # agent 定义了 model 就每轮对齐到它（ADR 0116 §6）；没定义或 pin 失效时
        # 才用值守设置的选择，和 ADR 0080 一样。远程 A2A Agent 没有本机模型，
        # 选它时不修改会话的 model_id/auto_order（spec 0149 §4）。
        name = str(self.db.get_setting("assistant_agent") or "")
        if self._is_remote_agent(name):
            return {}
        chosen = agents.model_fields(self.db, name, str(root(self.db)))
        if chosen is not None:
            return chosen
        return _model_choice(self.db, int(self.db.get_setting("assistant_model_id") or 0),
                             str(self.db.get_setting("assistant_model_sort") or "random"))

    def _reconcile_model_choice(self, sid: str) -> None:
        """Align the resident session's model with the setting before a turn
        (ADR 0080): the row may have drifted from the setting (the session
        dialog's own pin, a save that failed midway, a deleted model, a model
        an older version drew once for "random"), and the setting — not the
        stale row — is what the sentinel page speaks with. A remote agent
        leaves the model fields untouched (spec 0149 §4)."""
        row = self.db.get_session(sid)
        if row is None:
            return
        name = str(self.db.get_setting("assistant_agent") or "")
        remote = self._is_remote_agent(name)
        want = {} if remote else self._saved_model_choice()
        updates: dict = {}
        if (row.get("agent") or "") != name:
            updates["agent"] = name
        if not remote and (row["model_id"] != want["model_id"] or row["auto_order"] != want["auto_order"]):
            updates.update(want)
        if updates:
            self.db.update_session(sid, **updates)
            # 来源变了：下一轮重新合成提示词快照，而不是沿用通用 agent 的版本
            self.db.mark_prompt_snapshot_stale(sid)

    def apply_settings(self, body: dict) -> None:
        """Save the panel settings. A changed model choice is also written onto
        the resident session at once, so its next turn follows it."""
        update_settings(self.db, body)
        if "assistant_inspection_items" in body:
            self._sync_item_dues()
        sid = self.session_id()
        if sid:
            self._reconcile_model_choice(sid)

    # -- the triggers ----------------------------------------------------------
    def receive_webhook(self, body: dict) -> dict:
        """An instruction, from the webhook address (ADR 0073, 0104)."""
        return self._receive(INSTRUCTION, body)

    def receive_event(self, body: dict) -> dict:
        """An event, from the events address (ADR 0104)."""
        return self._receive(EVENT, body)

    def _receive(self, kind: str, body: dict) -> dict:
        """An instruction, while the sentinel is idle inside the window, starts
        a held turn and gets its receipt; one within the debounce window of a
        held turn joins it. Anything else waits in the pending queue without a
        receipt - an event always does - and is dropped when the queue of its
        kind is full and it has the lowest priority. Every reply also carries
        `in_window`, judged once at arrival, even for a duplicate (ADR 0111)."""
        if not enabled(self.db):
            raise AssistantError(404, "sentinel is off: switch it on in the sentinel settings")
        item = webhook_input(kind, body)
        in_window = inspection_window(self.db)
        seen = self._seen[kind]
        if item["message_id"] and item["message_id"] in seen:
            receipt = seen[item["message_id"]]
            return {"duplicate": True, "task_id": receipt,
                    "waiting": bool(receipt) and self.tasks.is_waiting(receipt),
                    "in_window": in_window}
        if kind == INSTRUCTION and in_window:
            receipt = self._join_held(item) or (self._hold(item) if self._idle() else None)
            if receipt:
                self._remember(kind, item["message_id"], receipt)
                return {"task_id": receipt, "waiting": self.tasks.is_waiting(receipt),
                        "in_window": in_window}
        if not self._enqueue_input(kind, item):
            return {"dropped": True, "in_window": in_window}
        self._remember(kind, item["message_id"], None)
        return {"pending": True, "in_window": in_window}

    def receive_panel_message(self, text: str) -> dict:
        """A page message waits in the pending queue while a turn runs or the
        on-duty window is closed."""
        if self.running_task_ids() or not inspection_window(self.db):
            self._enqueue_pending("panel", text)
            return {"queued": True}
        receipt = self.tasks.send(self.ensure_session(), "（输入任务来源：值守页面）\n\n" + text,
                                  caller="panel", meta=turn_meta(self.db, "input_task"))
        return {"task_id": receipt, "waiting": self.tasks.is_waiting(receipt)}

    def _idle(self) -> bool:
        """Free to take an instruction as a turn of its own (ADR 0104): no turn
        running or waiting, and no instruction or event waiting in the queue -
        those go first by priority."""
        return not self._busy() and not any(e["kind"] in WEBHOOK_INPUTS for e in self.queue)

    def _debounce(self) -> int:
        return _clamp(self.db.get_setting("assistant_debounce_s"), MIN_DEBOUNCE_S, None, 60)

    def _join_held(self, item: dict) -> str | None:
        """The debounce (ADR 0073): the newest held turn still queued and inside
        its window takes the instruction; its text is written again in turn order."""
        now = time.monotonic()
        for receipt in reversed(list(self._held)):
            hold = self._held[receipt]
            task = self.db.get_task(receipt)
            if task is not None and task["status"] == "queued" and now <= hold["deadline"]:
                hold["items"].append(self._numbered(INSTRUCTION, item))
                self.db.update_task(receipt, instruction=webhook_turn(INSTRUCTION, hold["items"]))
                return receipt
        return None

    def _hold(self, item: dict) -> str:
        """A held turn (ADR 0073): a real queued row, so the response carries
        its receipt; it starts when the debounce window passes."""
        items = [self._numbered(INSTRUCTION, item)]
        receipt = self.tasks.hold(self.ensure_session(), webhook_turn(INSTRUCTION, items),
                                  caller=ASSISTANT_CALLER, meta=turn_meta(self.db, "input_task"))
        debounce = self._debounce()
        if debounce > 0:
            self._held[receipt] = {"deadline": time.monotonic() + debounce, "items": items}
            asyncio.get_running_loop().create_task(self._release_later(receipt, debounce))
        else:
            self.tasks.release(receipt)
        return receipt

    async def _release_later(self, receipt: str, delay: float) -> None:
        await asyncio.sleep(delay)
        self._held.pop(receipt, None)
        task = self.db.get_task(receipt)
        if task is not None and task["status"] == "queued":
            self.tasks.release(receipt)

    def _remember(self, kind: str, message_id: str, receipt: str | None) -> None:
        if not message_id:
            return
        seen = self._seen[kind]
        seen.pop(message_id, None)
        seen[message_id] = receipt
        while len(seen) > DEDUP_MAX:
            seen.popitem(last=False)

    def _numbered(self, kind: str, item: dict) -> dict:
        """An instruction or event with its arrival id and the block the model reads."""
        self._queue_seq += 1
        return {"id": self._queue_seq, "kind": kind, "text": item["text"], "block": webhook_block(kind, item),
                "priority": item["priority"], "at": time.time(), "mono": time.monotonic()}

    def _queue_append(self, kind: str, text: str, block: str) -> None:
        self._queue_seq += 1
        self.queue.append({"id": self._queue_seq, "kind": kind, "text": text, "block": block, "priority": 0,
                           "at": time.time(), "mono": time.monotonic()})

    def _enqueue_pending(self, kind: str, text: str) -> None:
        """A page message waits. It takes no place under the limits and is never dropped."""
        self._queue_append(kind, text, text)
        self.tasks.publish_queue_changed()

    def _enqueue_input(self, kind: str, item: dict) -> bool:
        """An instruction or event waits (ADR 0104). An instruction joins the
        newest instruction group while that group's debounce window is open,
        else opens a group. When more of its kind wait than the limit, the one
        with the lowest priority goes, the earliest of equals. False when that
        is the newcomer itself."""
        entry = self._numbered(kind, item)
        if kind == INSTRUCTION:
            if self._group is None or entry["mono"] - self._group[1] > self._debounce():
                self._group = (entry["id"], entry["mono"])
            entry["group"], entry["group_at"] = self._group
        self.queue.append(entry)
        same = [e for e in self.queue if e["kind"] == kind]
        cap = queue_cap(self.db, kind)
        kept = True
        while len(same) > cap:
            victim = min(same, key=lambda e: (e["priority"], e["id"]))
            same.remove(victim)
            self.queue.remove(victim)
            self._note_drop(kind, victim, cap)
            kept = kept and victim is not entry
        self.tasks.publish_queue_changed()
        return kept

    def _note_drop(self, kind: str, victim: dict, cap: int) -> None:
        """The first drop of an overflow alerts at once; the later ones are
        counted and told together when the queue next lets a turn out (ADR 0104)."""
        if self._dropping:
            self._dropped[kind] += 1
            return
        self._dropping = True
        word = KINDS[kind]["word"]
        excerpt = victim["text"].splitlines()[0][:60] if victim["text"] else ""
        self._alert(f"值守的未处理队列已满（{word}最多 {cap} 条），淘汰了一条优先级 {victim['priority']} 的{word}："
                    f"{excerpt}。这次积压里再淘汰的，等队列开始处理时一起告知。")

    def _report_drops(self) -> None:
        if not self._dropping:
            return
        counts = [f"{KINDS[k]['word']} {n} 条" for k, n in self._dropped.items() if n]
        if counts:
            self._alert("值守的未处理队列积压期间又淘汰了" + "、".join(counts) + "。")
        self._dropping = False
        self._dropped = {k: 0 for k in WEBHOOK_INPUTS}

    def _units(self) -> list[dict]:
        """The turns waiting in the queue, in the order they will go (ADR 0104):
        page messages first, one each; then the instruction groups and the
        batch of events, the highest priority inside first, the earlier first
        item among equals; the inspection contents last, one each. A unit is
        ripe once its debounce window has passed since its first item came."""
        now, debounce = time.monotonic(), self._debounce()
        panel = [{"kind": "panel", "items": [e], "ripe": True} for e in self.queue if e["kind"] == "panel"]
        groups: dict[int, list[dict]] = {}
        for e in self.queue:
            if e["kind"] == INSTRUCTION:
                groups.setdefault(e["group"], []).append(e)
        inputs = [{"kind": INSTRUCTION, "items": turn_order(INSTRUCTION, g),
                   "ripe": now - g[0]["group_at"] >= debounce} for g in groups.values()]
        events = [e for e in self.queue if e["kind"] == EVENT]
        if events:
            inputs.append({"kind": EVENT, "items": events, "ripe": now - min(e["mono"] for e in events) >= debounce})
        inputs.sort(key=lambda u: (-max(e["priority"] for e in u["items"]), min(e["id"] for e in u["items"])))
        inspections = [{"kind": "inspection", "items": [e], "ripe": True} for e in self.queue if e["kind"] == "inspection"]
        return panel + inputs + inspections

    def queue_items(self) -> list[dict]:
        """The pending queue for the sentinel tab's queue dialog (ADR 0078,
        0104), in the order it will be let out; the items of one turn are
        together and share `turn`."""
        out = []
        for unit in self._units():
            turn = f"{unit['kind']}:{unit['items'][0]['id']}"
            for e in unit["items"]:
                out.append({"id": e["id"], "kind": e["kind"], "text": e["text"], "at": e.get("at", 0),
                            "priority": e["priority"] if e["kind"] in WEBHOOK_INPUTS else None,
                            "turn": turn, "turn_size": len(unit["items"])})
        return out

    def cancel_queued(self, item_id: int) -> bool:
        """Remove one pending item by id — the queue dialog's cancel button
        (ADR 0079). False when the queue moved on meanwhile: it let the item
        out, the overflow dropped it, or it was already cancelled."""
        for e in self.queue:
            if e["id"] == item_id:
                self.queue.remove(e)
                self.tasks.publish_queue_changed()
                return True
        return False

    def _drain_one(self) -> None:
        """Let the next turn out of the pending queue (ADR 0073, 0104, 0140):
        the first ripe unit in queue order whose input kind is allowed through
        its window. An instruction or event still in its debounce window holds
        back the inspection contents behind it: patrolling is for when there is
        nothing else to do. Inspection units never wait on an input window."""
        units = self._units()
        input_open = inspection_window(self.db)
        allowed = lambda u: (u["kind"] == "inspection" or (u["kind"] != "inspection" and input_open))
        unit = next((u for u in units if u["ripe"] and u["kind"] != "inspection" and allowed(u)), None)
        if unit is None:
            if any(u["kind"] != "inspection" and allowed(u) and not u["ripe"] for u in units):
                return
            unit = next((u for u in units if u["kind"] == "inspection" and u["ripe"]), None)
            if unit is None:
                return
        for e in unit["items"]:
            self.queue.remove(e)
        self.tasks.publish_queue_changed()
        self._report_drops()
        session_id = self.ensure_session()
        head = unit["items"][0]
        if unit["kind"] == "panel":
            self.tasks.send(session_id, "（输入任务来源：值守页面）\n\n" + head["text"], caller="panel",
                            meta=turn_meta(self.db, "input_task"))
        elif unit["kind"] in WEBHOOK_INPUTS:
            self.tasks.send(session_id, webhook_turn(unit["kind"], unit["items"]), caller=ASSISTANT_CALLER,
                            meta=turn_meta(self.db, "input_task"))
        else:
            meta = turn_meta(self.db, "idle_inspection")
            meta["inspection_index"] = head.get("inspection_index")
            self.tasks.send(session_id, head["text"], caller=ASSISTANT_CALLER, meta=meta)

    def _heartbeat(self) -> None:
        """Enqueue every enabled inspection content whose own interval is due
        (ADR 0140): each has its own weekdays AND interval, so a closed weekday
        keeps its due time until a picked day arrives. A content already waiting
        in the pending queue is not queued again (at most one pending turn per
        item); the pending queue lets them into the session one at a time in
        list order, and only that item's terminal turn restarts its interval."""
        now = time.monotonic()
        ts = time.time()
        queued = {e.get("inspection_index") for e in self.queue if e["kind"] == "inspection"}
        any_due = False
        for n, item in enumerate(inspection_items(self.db), 1):
            if not item["enabled"]:
                continue
            due = now if n not in self._item_due else self._item_due[n]
            if due > now:
                continue
            if not _item_in_window(item, ts):
                self._item_due[n] = due  # keep due through closed weekdays/hours
                continue
            self._item_due[n] = now + item["interval_s"]
            if n in queued:
                continue
            self._queue_append("inspection", item["text"], item["text"])
            self.queue[-1]["inspection_index"] = n
            queued.add(n)
            any_due = True
        if any_due:
            self.tasks.publish_queue_changed()
        if self.queue:
            self._drain_one()

    # -- alerts and the heartbeat summary ---------------------------------------
    def _alert(self, text: str, task_id: str = "") -> None:
        """A system-level notice to every alert channel, written straight to the
        event streams — never through a turn of the possibly-broken agent (ADR 0073)."""
        if not enabled(self.db):
            return
        for entry in alert_channels(self.db):
            try:
                self.integrations.record_notice(str(entry["source"]), str(entry["conversation"]), text,
                                                task_id=task_id)
            except Exception as e:
                log.warning("assistant alert to %s/%s failed: %s", entry["source"], entry["conversation"], e)

    def on_trace(self, receipt: str, type_: str, data: dict) -> None:
        """The task manager's listener: final statuses of the assistant
        session's turns feed the failure alerts and the heartbeat summary.
        Also updates the idle-since timestamp when a sentinel turn reaches
        a terminal state (ADR 0092)."""
        if type_ != "status" or data.get("status") not in FINAL_STATUSES:
            return
        task = self.db.get_task(receipt)
        session = self.db.get_session(task["session_id"]) if task and task["session_id"] else None
        if session is None or session["caller"] != ASSISTANT_CALLER:
            return
        status = data.get("status")
        # 失败的、超限却没写出结论的才告警；带结论的超限照常交了回答（ADR 0103）
        if status == "failed" or (status == "over_limit" and not (task.get("result") or "").strip()):
            error = (task.get("error") or status or "").strip().splitlines()
            word = "超限" if status == "over_limit" else "失败"
            self._alert(f"值守的一轮{word}：{error[0][:200] if error else status}", task_id=receipt)
        meta = task.get("meta") or ""
        try:
            parsed = json.loads(meta)
        except (TypeError, ValueError):
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        # 只有该巡检条目自己那一轮进入终态（成功、失败、超限、取消），才重置该条计时（ADR 0140）
        if parsed.get("trigger") == "idle_inspection":
            index = parsed.get("inspection_index")
            items = inspection_items(self.db)
            if isinstance(index, int) and 1 <= index <= len(items) and items[index - 1]["enabled"]:
                self._item_due[index] = time.monotonic() + items[index - 1]["interval_s"]
            self._last_heartbeat_summary = self._summarize(task)

    def _summarize(self, task: dict) -> str:
        status = task.get("status")
        result = (task.get("result") or "").strip()
        if status not in ("succeeded", "cancelled") and not (status == "over_limit" and result):
            error = (task.get("error") or "").strip().splitlines()
            word = "超限" if status == "over_limit" else "失败"
            return f"{word}：" + (error[0][:100] if error else str(status))
        if not result:
            return "（无输出）"
        line = result.splitlines()[0].strip()[:120]
        return f"超限：{line}" if status == "over_limit" else line

    # -- the panel's view --------------------------------------------------------
    def view(self) -> dict:
        """The settings section's data and a look at the runtime (ADR 0073)."""
        entries = allowlist(self.db)
        return {
            "enabled": enabled(self.db),
            "idle_mode": str(self.db.get_setting("assistant_idle_mode") or ASSISTANT_IDLE_MODE),
            "idle_mode_template": ASSISTANT_IDLE_MODE,
            "input_mode": str(self.db.get_setting("assistant_input_mode") or ASSISTANT_INPUT_MODE),
            "input_mode_template": ASSISTANT_INPUT_MODE,
            "inspection_items": inspection_items(self.db),
            "inspection_template": ASSISTANT_INSPECTION_CONTENT,
            "debounce_s": _clamp(self.db.get_setting("assistant_debounce_s"), MIN_DEBOUNCE_S, None, 60),
            "instruction_max": queue_cap(self.db, INSTRUCTION),
            "event_max": queue_cap(self.db, EVENT),
            "outbound": entries,
            "agent": str(self.db.get_setting("assistant_agent") or ""),
            "agent_cwd": str(root(self.db)),
            "model_id": int(self.db.get_setting("assistant_model_id") or 0),
            "model_sort": str(self.db.get_setting("assistant_model_sort") or "random"),
            "session_id": self.session_id(),
            "queue_length": len(self.queue),
            "next_patrol_at": self.next_patrol_at(),
            "running_task_ids": self.running_task_ids(),
            "in_window": inspection_window(self.db),
            "webhook_path": "/api/assistants/webhook",
            "events_path": "/api/assistants/events",
        }

    def next_patrol_at(self) -> float | None:
        """When the next idle patrol falls due, for the panel (ADR 0141): the
        earliest time any enabled item is due inside its own weekdays AND daily
        HH:MM range, stepping at most a week ahead to the next opening. None
        while the sentinel is off or every item is switched off. A pending
        queue still runs first, so this is the earliest time."""
        if not enabled(self.db) or not patrolling(self.db):
            return None
        now = time.time()
        mono = time.monotonic()
        soonest = None
        for n, item in enumerate(inspection_items(self.db), 1):
            due = now + max(0.0, self._item_due.get(n, mono) - mono)
            candidate = self._next_item_open(item, due)
            soonest = candidate if soonest is None else min(soonest, candidate)
        return soonest

    @staticmethod
    def _next_item_open(item: dict, earliest: float) -> float:
        """First moment >= `earliest` inside an item's weekdays AND HH:MM range,
        stepping at most a week ahead (ADR 0141)."""
        start, end = _hhmm(item.get("start")), _hhmm(item.get("end"))
        for ahead in range(8):
            day_dt = datetime.fromtimestamp(earliest + ahead * 86400)
            # The window opening on this calendar day (or midnight when bounds blank)
            open_dt = day_dt.replace(
                hour=start[0] if start else 0,
                minute=start[1] if start else 0, second=0, microsecond=0)
            for candidate in (max(earliest, open_dt.timestamp()),):
                if _item_in_window(item, candidate):
                    return candidate
            # A midnight-spanning range may already be open at `earliest`
            if _item_in_window(item, earliest) and earliest < open_dt.timestamp():
                return earliest
        return earliest + 7 * 86400

    def running_task_ids(self) -> list[str]:
        sid = self.session_id()
        if not sid:
            return []
        return [row["id"] for row in self.db.all(
            "SELECT id FROM tasks WHERE session_id = ? AND status = 'running' ORDER BY rowid",
            (sid,))]

    def _busy(self) -> bool:
        """Whether a turn of the sentinel session is running or waiting to run."""
        sid = self.session_id()
        return bool(sid) and self.db.one(
            "SELECT 1 FROM tasks WHERE session_id = ? AND status IN ('running', 'queued') LIMIT 1", (sid,)) is not None

    def stop_current(self) -> int:
        """Cancel the currently running turn of the resident session."""
        ids = self.running_task_ids()
        for receipt in ids:
            self.tasks.cancel(receipt)
        return len(ids)

    # -- the model's outbound tool -----------------------------------------------
    def has_outbound(self) -> bool:
        from .access import api_enabled
        return bool(allowlist(self.db)) and api_enabled(self.db)

    def outbound_tool(self) -> Tool:
        return send_message_tool(self.db, self.integrations, self)


def send_message_tool(db: Database, integrations, manager) -> Tool:
    """`send_message`: the assistant's only way out to a person (ADR 0073). It
    writes a notice event for one allowlisted integration conversation; the
    subscriber (the messenger) delivers it. The service itself never calls out."""

    async def _send(args: dict, ctx) -> str:
        text = str(args.get("text") or "").strip()
        if not text:
            raise ToolError("send_message 的 text 不能为空")
        if len(text) > TEXT_MAX:
            raise ToolError(f"text 超过 {TEXT_MAX} 字符，请拆短或写进文件")
        task_id = ctx.task.get("id") or ""
        manager.tasks.publish_client_notice(task_id, text)
        targets = allowlist(db)
        from .access import api_enabled
        if targets and not api_enabled(db):
            return "已发送软件通知；接入未启用，主动发送目标未发送。"
        sent = 0
        for target in targets:
            try:
                integrations.record_notice(str(target["source"]), str(target["conversation"]), text, task_id=task_id)
                sent += 1
            except IntegrationError as e:
                # 这里的 integrations 是接入实例而不是模块，异常类必须从模块导入；
                # 否则目标写不进去时抛的是 AttributeError，模型拿不到可读的工具结果。
                raise ToolError(str(e))
        return f"已发送软件通知，并写入 {sent} 个主动发送目标。"

    return Tool(
        "send_message",
        "Send a software notification, and also send it to every configured outbound target. "
        "Only use when there is something genuinely worth reporting; never send routine chatter.",
        {"type": "object", "properties": {
            "text": {"type": "string", "description": "The notification text, in Markdown."},
        }, "required": ["text"]},
        _send,
    )
