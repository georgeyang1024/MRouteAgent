"""A session's activity (ADR 0034): what hangs on a conversation and goes on
without anyone watching — its scheduled tasks, its background shells, and
the AgentTasks its turns have started and that are not over yet.

Two things live here. `snapshot` is the one list the panel and the TUI show.
`changed` tells whoever watches a session that the list is different now:
the TaskManager turns it into an unstored `activity` event on the session's
stream, so clients re-read the snapshot instead of polling.
"""

from __future__ import annotations

import json
from typing import Callable

from . import schedules as sched
from .tools import bgshell

FINAL_STATUSES = ("succeeded", "failed", "over_limit", "cancelled")

_listener: Callable[[str], None] | None = None


def set_listener(fn: Callable[[str], None] | None) -> None:
    """Who is told about changes: the TaskManager's publisher, or None."""
    global _listener
    _listener = fn


def changed(session_id: str | None) -> None:
    """The activity of this session is different now. Never raises: a
    notification must not break the thing that changed."""
    if not session_id or _listener is None:
        return
    try:
        _listener(session_id)
    except Exception:
        pass


# Scheduled tasks and background shells report their own changes through here.
sched.on_change = changed
bgshell.on_change = changed


def _schedule_item(row: dict) -> dict:
    return {
        "type": "schedule", "id": row["id"], "title": row["prompt"],
        "status": "active" if row["enabled"] else "disabled",
        "alive": bool(row["enabled"]), "created_at": row["created_at"],
        "kind": row["kind"], "cron": row["cron"], "at": row["at"], "interval_s": row["interval_s"],
        "next_run": row["next_run"] if row["enabled"] else None, "last_fired_at": row["last_fired_at"],
    }


def _shell_item(info: dict) -> dict:
    return {
        "type": "shell", "id": info["id"], "title": info["command"],
        "status": info["status"], "alive": info["status"] == "running",
        "created_at": info["started_at"], "ended_at": info["ended_at"],
        "returncode": info["returncode"], "shell": info["shell"],
    }


def _task_items(db, manager, session_id: str) -> list[dict]:
    """The unfinished AgentTasks this session's turns started. The link
    outlives the turn that started them while they run, so a task left running
    after its turn answered still shows here until it ends."""
    items: list[dict] = []
    if manager is None:
        return items
    for parent, children in list(manager._children.items()):
        if manager._session(parent) != session_id:
            continue
        for receipt in list(children):
            task = db.get_task(receipt)
            if task is None or task["status"] in FINAL_STATUSES:
                continue
            own = db.get_session(task["session_id"]) if task.get("session_id") else None
            items.append({
                "type": "task", "id": receipt,
                "title": (own or {}).get("title") or task["instruction"][:200],
                "instruction": task["instruction"][:2000],
                "status": task["status"], "alive": True,
                "created_at": task["created_at"], "started_at": task.get("started_at"),
                "models": json.loads(task.get("models") or "[]"), "task_session_id": task.get("session_id"),
            })
    return items


def snapshot(db, manager, session_id: str) -> dict:
    """Everything of the session in one list, newest first. Scheduled tasks
    that were switched off and shells that have ended are in it with their
    state, so a client can keep showing a row that ended while it was on
    screen; `count` is the number that are alive."""
    items = [_schedule_item(r) for r in sched.list_schedules(db, session_id)]
    items += [_shell_item(i) for i in bgshell.list_session(session_id)]
    items += _task_items(db, manager, session_id)
    items.sort(key=lambda i: i.get("created_at") or 0, reverse=True)
    return {"items": items, "count": sum(1 for i in items if i["alive"])}
