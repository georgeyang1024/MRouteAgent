"""The cost of the calls made through Magpie, read from Magpie's own request log (ADR 0105).

A provider named Magpie is Magpie's gateway (https://github.com/yetone/magpie).
The gateway does not put a price on its replies; its request log does:
`GET /v1/magpie/usage/requests` read as changes (`cursor=start`, then the
`next_cursor` it answers) lists every request it served, each with `cost` in
US dollars and, under `original_ids.client_response_id`, the completion id it
answered its client with. mrouteagent logs that id with every call
(`model_usage.response_id`), so a call is matched to its row exactly.

A row with a cost is kept in `provider_costs` in dollars, as Magpie tells it,
when it matches a call we logged or is recent enough to still be matched (the
log may come a moment before our own record of the call); statistics join the
two when they read, turning dollars into yuan at the rate of the call's day.
The service's six-hourly cleanup drops the rows no call matches once they are
a day old, and with the usage the rest (`Database.sweep_costs`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from urllib.parse import urlsplit

import httpx

from .prices import is_magpie

log = logging.getLogger(__name__)

CURSORS = "magpie_cursors"  # setting: {provider id: {"base": ..., "cursor": ...}}
SYNC_EVERY_S = 300.0
FIRST_SYNC_S = 20.0
PAGE = 500
MAX_PAGES = 200  # one sync reads at most this many pages; the cursor carries on next time
RECENT_S = 86400  # a row this new is kept unmatched: our record of its call may still come


def root(base_url: str) -> str:
    """Magpie's routes live at the root of its address, not under /v1."""
    parts = urlsplit((base_url or "").strip())
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def _key(provider: dict) -> str:
    if provider.get("api_key"):
        return provider["api_key"]
    env = provider.get("api_key_env")
    return os.environ.get(env, "") if env else ""


def _ts(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def store(db, rows: list[dict], deleted: list[dict]) -> int:
    """Keep the dollar costs of a page of Magpie's log, in one transaction:
    the rows of calls we logged, and the recent ones whose call may still be
    logged; an older row of someone else's call is not kept. Returns how many
    rows were kept."""
    recent = time.time() - RECENT_S
    found = []
    for row in rows or []:
        rid = str((row.get("original_ids") or {}).get("client_response_id") or "")
        cost = row.get("cost")
        if row.get("id") and rid and isinstance(cost, (int, float)) and not isinstance(cost, bool):
            found.append((str(row["id"]), rid, float(cost), _ts(row.get("t"))))
    ours = set()
    for i in range(0, len(found), 500):
        part = [f[1] for f in found[i:i + 500]]
        ours |= {r["response_id"] for r in db.all(
            f"SELECT response_id FROM model_usage WHERE response_id IN ({','.join('?' * len(part))})", part)}
    keep = [f for f in found if f[1] in ours or f[3] >= recent]
    db.executemany("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES(?, ?, ?, ?) "
                   "ON CONFLICT(id) DO UPDATE SET response_id = excluded.response_id, cost_usd = excluded.cost_usd, "
                   "ts = excluded.ts", keep)
    db.executemany("DELETE FROM provider_costs WHERE id = ?",
                   [(str(gone["id"]),) for gone in deleted or [] if gone.get("id")])
    return len(keep)


async def sync(db, http: httpx.AsyncClient) -> int:
    """Read what every Magpie provider's log has added since the last read.
    Returns how many rows were kept; a provider that cannot be reached is
    skipped and read again next time from where it stopped."""
    cursors = db.get_setting(CURSORS) or {}
    if not isinstance(cursors, dict):
        cursors = {}
    kept = 0
    for p in db.all("SELECT id, name, base_url, api_key, api_key_env FROM providers"):
        if not is_magpie(p["name"]):
            continue
        base = root(p["base_url"])
        if not base:
            continue
        saved = cursors.get(str(p["id"])) or {}
        cursor = saved.get("cursor") if saved.get("base") == base else None
        cursor = cursor or "start"
        headers = {"Authorization": f"Bearer {_key(p)}"} if _key(p) else {}
        try:
            for _ in range(MAX_PAGES):
                r = await http.get(base + "/v1/magpie/usage/requests", params={"cursor": cursor, "limit": PAGE},
                                   headers=headers, timeout=30)
                if r.status_code in (400, 410) and cursor != "start":
                    cursor = "start"  # the cursor can't be resumed: read the ledger again
                    continue
                r.raise_for_status()
                data = r.json()
                kept += store(db, data.get("rows") or [], data.get("deleted") or [])
                cursor = data.get("next_cursor") or cursor
                cursors[str(p["id"])] = {"base": base, "cursor": cursor}
                db.set_setting(CURSORS, cursors)
                if not data.get("has_more"):
                    break
        except (httpx.HTTPError, ValueError) as e:
            log.info("Magpie usage of %s not read: %s", p["name"], e)
    return kept


class MagpieCosts:
    """The loop that keeps Magpie's costs read: soon after start, then every
    few minutes, while any provider is a Magpie one."""

    def __init__(self, db, http: httpx.AsyncClient):
        self.db = db
        self.http = http
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    def wanted(self) -> bool:
        return any(is_magpie(r["name"]) for r in self.db.all("SELECT name FROM providers"))

    async def sync_now(self) -> int:
        if not self.wanted():
            return 0
        async with self._lock:
            return await sync(self.db, self.http)

    async def _loop(self) -> None:
        await asyncio.sleep(FIRST_SYNC_S)
        while True:
            try:
                await self.sync_now()
            except Exception:
                log.exception("reading Magpie's usage failed")
            await asyncio.sleep(SYNC_EVERY_S)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="magpie-costs")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
