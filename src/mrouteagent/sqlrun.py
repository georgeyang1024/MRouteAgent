"""Running a model's SQL on an open SQLite connection and showing the results
as text: what shared_sql (ADR 0054) and execute_sql (ADR 0055) have in common.
How the connection is opened — which file, which authorizer, which journal
mode — is the caller's business."""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any

TIMEOUT_S = 30.0  # one call
MAX_ROWS = 200  # rows shown per statement
MAX_CHARS = 30_000  # characters of one call's result
BUSY_TIMEOUT_S = 5.0  # waiting for another writer's lock


class SqlError(ValueError):
    """SQL that was not run, or a statement that failed; the message says why
    and what of the call was kept."""


_COMMENTS = re.compile(r"--[^\n]*|/\*.*?(\*/|$)", re.S)
# Statements that control transactions, and those that cannot run inside one
# (VACUUM, DETACH): SQL with any of them runs as written, not in one transaction.
_OWN_TRANSACTION = {"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE", "VACUUM", "DETACH"}


def _first_word(statement: str) -> str:
    m = re.match(r"\s*([A-Za-z]+)", _COMMENTS.sub(" ", statement))
    return m.group(1).upper() if m else ""


def split_statements(sql: str) -> list[str]:
    """The statements of `sql`, in order, each with its semicolon. SQLite's own
    parser decides where one ends (`complete_statement` knows about strings,
    comments and trigger bodies); text after the last semicolon counts as one
    more statement. Pieces that are only comments or blank are dropped."""
    out: list[str] = []
    buf = ""
    for ch in sql:
        buf += ch
        if ch == ";" and sqlite3.complete_statement(buf):
            out.append(buf)
            buf = ""
    out.append(buf)
    return [s.strip() for s in out if _COMMENTS.sub("", s).strip(" \t\r\n;")]


def _cell(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes>"
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")


def _statement_result(cur: sqlite3.Cursor, max_rows: int) -> str:
    if cur.description:
        columns = [d[0] for d in cur.description]
        rows = cur.fetchmany(max_rows)
        shown = len(rows)
        total = shown
        if shown == max_rows:
            while True:  # the true count, without keeping the rows
                more = len(cur.fetchmany(1000))
                if not more:
                    break
                total += more
        lines = [" | ".join(columns)] + [" | ".join(_cell(v) for v in row) for row in rows]
        head = f"{total} row{'s' if total != 1 else ''}"
        if total > shown:
            head += f" (showing the first {shown}; add LIMIT/OFFSET or a narrower WHERE to see the rest)"
        return head + "\n" + "\n".join(lines)
    if cur.rowcount is not None and cur.rowcount >= 0:
        return f"OK, {cur.rowcount} row{'s' if cur.rowcount != 1 else ''} affected"
    return "OK"


def run(conn: sqlite3.Connection, sql: str, params: Any = None, *, timeout_s: float = TIMEOUT_S,
        max_rows: int = MAX_ROWS, max_chars: int = MAX_CHARS, denied: str = "") -> str:
    """Run `sql` on `conn` (opened with isolation_level=None; the caller closes
    it) and return the results as text: per statement, the rows (header line
    first, cells joined by " | ") or the rows affected. The whole call is one
    transaction that an error rolls back, unless the SQL controls transactions
    itself (BEGIN, COMMIT, SAVEPOINT …) or has a statement that cannot run
    inside one (VACUUM, DETACH): then each statement runs as written. A call that runs past
    `timeout_s` is interrupted and rolled back. `denied` explains a statement
    the connection's authorizer refused. Raises SqlError with the reason when
    nothing could be run or a statement failed."""
    statements = split_statements(sql or "")
    if not statements:
        raise SqlError("No SQL statement given.")
    if params is not None and not isinstance(params, (list, dict)):
        raise SqlError("params must be an array (for ? placeholders) or an object (for :name placeholders).")
    if params not in (None, [], {}) and len(statements) > 1:
        raise SqlError(f"params can only be used with a single statement; this SQL has {len(statements)}.")
    own = any(_first_word(s) in _OWN_TRANSACTION for s in statements)
    deadline = time.monotonic() + timeout_s
    timed_out = [False]

    def progress() -> int:
        if time.monotonic() > deadline:
            timed_out[0] = True
            return 1
        return 0

    def failed(where: str, e: sqlite3.Error) -> SqlError:
        rolled = conn.in_transaction
        if rolled:
            conn.execute("ROLLBACK")
        if timed_out[0]:
            reason = f"stopped after {timeout_s:g} seconds"
        elif denied and ("not authorized" in str(e) or "authorization denied" in str(e)):
            reason = f"{e}: {denied}"
        else:
            reason = str(e)
        if not own:
            tail = " Nothing was changed: the whole call was rolled back."
        elif rolled:
            tail = " The open transaction was rolled back; statements committed before it stay."
        else:
            tail = " Statements before it that ran outside a transaction stay."
        return SqlError(f"{where} failed: {reason}.{tail}")

    conn.set_progress_handler(progress, 10_000)
    results: list[str] = []
    try:
        if not own:
            conn.execute("BEGIN")
    except sqlite3.Error as e:
        raise failed("Starting the transaction", e) from None
    for i, statement in enumerate(statements, 1):
        try:
            cur = conn.execute(statement, params if params not in (None, [], {}) else ())
            results.append(_statement_result(cur, max_rows))
        except sqlite3.Error as e:
            where = f"Statement {i} of {len(statements)}" if len(statements) > 1 else "The statement"
            raise failed(where, e) from None
    if conn.in_transaction:
        try:
            conn.execute("COMMIT")
        except sqlite3.Error as e:
            raise failed("Committing", e) from None
    if len(statements) == 1:
        text = results[0]
    else:
        text = "\n\n".join(f"[{i}] {r}" for i, r in enumerate(results, 1))
    if len(text) > max_chars:
        cut = text.rfind("\n", 0, max_chars)
        text = text[: cut if cut > 0 else max_chars] + (
            f"\n[output cut at {max_chars} characters; select fewer columns or rows to see the rest]")
    return text
