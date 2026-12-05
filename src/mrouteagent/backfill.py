"""One-shot, repeatable cached-token backfill from retained llm_call events.

The command opens the real database read-only unless ``--write`` is supplied.
It deliberately updates only ``cached_tokens``; prompt/output statistics and
raw event JSON are left untouched.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from .agent import cached_tokens
from .db import default_data_dir


def _connect(path: Path, write: bool) -> sqlite3.Connection:
    if write:
        conn = sqlite3.connect(path)
    else:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def backfill(path: str | Path | None = None, *, write: bool = False,
             sample_size: int = 5) -> dict[str, Any]:
    """Report (and, with ``write``, apply) the event-derived cached tokens.

    A task's value is always recomputed from all its valid ``llm_call`` events.
    Usage rows are paired with those calls in task/event order.  Tasks with no
    usage rows are still repaired, but are counted separately because their
    call-level history predates the usage ledger.
    """
    db_path = Path(path) if path is not None else default_data_dir() / "data.db"
    conn = _connect(db_path, write)
    try:
        tasks = conn.execute("SELECT id, cached_tokens FROM tasks ORDER BY rowid").fetchall()
        calls_by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in conn.execute(
                "SELECT id, task_id, data FROM events WHERE type = 'llm_call' ORDER BY id"):
            try:
                data = json.loads(row["data"])
                usage = data.get("usage") if isinstance(data, dict) else None
                value = cached_tokens(usage if isinstance(usage, dict) else None)
            except (TypeError, ValueError, json.JSONDecodeError):
                value = 0
            calls_by_task[row["task_id"]].append(
                {"event_id": row["id"], "cached_tokens": value})

        usage_by_task: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for row in conn.execute(
                "SELECT id, task_id, cached_tokens FROM model_usage "
                "WHERE task_id IS NOT NULL ORDER BY task_id, id"):
            usage_by_task[row["task_id"]].append(row)

        task_changes = []
        usage_changes = []
        unmatched_tasks = []
        for task in tasks:
            calls = calls_by_task.get(task["id"], [])
            total = sum(c["cached_tokens"] for c in calls)
            if int(task["cached_tokens"] or 0) != total:
                task_changes.append({
                    "task_id": task["id"], "old": int(task["cached_tokens"] or 0),
                    "event_values": [c["cached_tokens"] for c in calls], "new": total,
                })
            rows = usage_by_task.get(task["id"], [])
            # A missing or partial usage ledger is an early-task mismatch: the
            # task total can still be reconstructed, while only calls that have
            # a corresponding ledger row may update model_usage.
            ledger_matches = bool(calls) and len(rows) == len(calls)
            if calls and not ledger_matches:
                unmatched_tasks.append(task["id"])
            # Never partially rewrite a mismatched early ledger: its task total
            # is safe to reconstruct, but its call rows are not safely pairable.
            if ledger_matches:
                for row, call in zip(rows, calls):
                    if int(row["cached_tokens"] or 0) != call["cached_tokens"]:
                        usage_changes.append({
                            "usage_id": row["id"], "task_id": task["id"],
                            "event_id": call["event_id"], "old": int(row["cached_tokens"] or 0),
                            "event_value": call["cached_tokens"],
                        })

        report = {
            "db": str(db_path), "write": write,
            "task_rows": len(task_changes), "usage_rows": len(usage_changes),
            "unmatched_tasks": len(unmatched_tasks),
            "task_sample": task_changes[:max(0, sample_size)],
            "usage_sample": usage_changes[:max(0, sample_size)],
        }
        if write:
            try:
                conn.execute("BEGIN")
                conn.executemany(
                    "UPDATE model_usage SET cached_tokens = ? WHERE id = ?",
                    [(r["event_value"], r["usage_id"]) for r in usage_changes])
                conn.executemany(
                    "UPDATE tasks SET cached_tokens = ? WHERE id = ?",
                    [(r["new"], r["task_id"]) for r in task_changes])
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        return report
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill cached prompt tokens from llm_call events")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite database (default: ~/.mrouteagent/data.db)")
    parser.add_argument("--write", action="store_true",
                        help="apply the report; without this flag the database is read-only")
    parser.add_argument("--sample", type=int, default=5, help="number of sample rows to print")
    args = parser.parse_args(argv)
    report = backfill(args.db, write=args.write, sample_size=args.sample)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
