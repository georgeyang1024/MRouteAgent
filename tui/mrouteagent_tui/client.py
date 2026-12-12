"""The panel API from the TUI's point of view: HTTP, SSE and the access token.

The service is local by design, so its clients ignore the shell's proxy
variables (trust_env=False): an ALL_PROXY with a scheme httpx does not
understand must not break the client, and 127.0.0.1 never needs a proxy.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

DEFAULT_PORT = 8730  # keep in step with the server's default

# "timeout" is the name before mrouteagent ADR 0103, kept for an older service.
FINAL_STATUSES = ("succeeded", "failed", "over_limit", "timeout", "cancelled")


# -- small formatting helpers -------------------------------------------------

def fmt_tokens(n: int | None) -> str:
    if not n:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1000:
        return f"{n / 1000:.1f}k"
    return str(n)


def fmt_ms(ms: Any) -> str:
    try:
        ms = float(ms)
    except (TypeError, ValueError):
        return ""
    return f"{ms:.0f}ms" if ms < 1000 else f"{ms / 1000:.1f}s"


def _hm(ts: float) -> str:
    """A unix timestamp as HH:MM, for the cooldown note."""
    return datetime.datetime.fromtimestamp(ts).strftime("%H:%M")


def model_label(m: dict) -> str:
    return f"{m.get('provider_name')}/{m.get('model')}"


def _err(e: Exception) -> str:
    """A short, human message for a failed request."""
    if isinstance(e, httpx.HTTPStatusError):
        if e.response.status_code == 401:
            return "缺少有效的访问令牌：在面板 设置 → 访问令牌 创建，然后 mrouteagent-tui --token <令牌>"
        try:
            detail = e.response.json().get("detail", "")
        except Exception:
            detail = e.response.text[:200]
        return f"HTTP {e.response.status_code}" + (f"：{detail}" if detail else "")
    return f"{e.__class__.__name__}"


# -- SSE ----------------------------------------------------------------------

def parse_sse_line(line: str) -> dict | None:
    """One `data: ...` line of the panel's SSE stream, or None to skip.

    Comments (`: keepalive`) and `[DONE]` are not events; a malformed line is
    skipped rather than fatal: the next stored event repairs the view.
    """
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        return json.loads(payload)
    except ValueError:
        return None


# -- the access token ---------------------------------------------------------

def token_file() -> Path:
    """The token file: `token` in the data directory, the one file every
    client of the service on this machine reads (the desktop window too).
    Written on the first run with --token, or by hand."""
    home = os.environ.get("MROUTEAGENT_HOME") or str(Path.home() / ".mrouteagent")
    return Path(home) / "token"


def load_token_file() -> str:
    try:
        return token_file().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_token_file(value: str) -> None:
    path = token_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)  # the token opens write access to the service
    except OSError:
        pass  # no cache is worse than a failed cache only in convenience


class Busy(Exception):
    """The session's previous turn has not finished (HTTP 409)."""


class Service:
    """The panel API from the TUI's point of view.

    Writes need an access token, sent as `Authorization: Bearer`. Where the
    token came from is remembered so a first successful write can cache it.
    """

    def __init__(self, base_url: str, token: str = "", token_source: str = "none",
                 client: httpx.AsyncClient | None = None):
        self.base = base_url.rstrip("/")
        self.token = token
        self.token_source = token_source
        self.http = client or httpx.AsyncClient(
            timeout=httpx.Timeout(10, read=60.0),  # SSE keepalive every 15s
            headers={"Authorization": f"Bearer {token}"} if token else {},
            trust_env=False,  # the service is local; proxies of the shell must not intercept it
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _json(self, method: str, path: str, **kw) -> Any:
        r = await self.http.request(method, self.base + path, **kw)
        r.raise_for_status()
        return r.json()

    async def meta(self) -> dict:
        return await self._json("GET", "/api/meta")

    async def create_session(self, cwd: str, title: str = "") -> dict:
        """A new conversation in `cwd`. When the system's chat settings say a
        new chat starts on a random model (ADR 0033), the service draws one and
        pins it; with nothing to draw from the session follows the system's
        automatic order instead, so the TUI still opens."""
        body = {"cwd": cwd, "title": title}
        session = None
        try:
            want_random = (await self.settings()).get("default_chat_choice") == "random"
        except httpx.HTTPError:
            want_random = False
        if want_random:
            try:
                session = await self._json("POST", "/api/sessions", json={**body, "random_model": True})
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 400:
                    raise
        if session is None:
            session = await self._json("POST", "/api/sessions", json=body)
        self._remember_token()
        return session

    async def sessions(self, source: str = "chat", limit: int = 200) -> dict:
        return await self._json("GET", "/api/sessions", params={"source": source, "limit": limit})

    async def session(self, session_id: str) -> dict:
        return await self._json("GET", f"/api/sessions/{session_id}")

    async def task(self, task_id: str) -> dict:
        return await self._json("GET", f"/api/tasks/{task_id}")

    async def models(self) -> list:
        return await self._json("GET", "/api/models")

    async def agents(self, cwd: str = "") -> dict:
        """The agents available in `cwd` (spec 0116): system plus project ones,
        each with its status, model and notes."""
        return await self._json("GET", "/api/agents", params={"cwd": cwd})

    async def set_agent(self, session_id: str, name: str) -> None:
        """The conversation's agent from the next turn on; '' is the main agent.
        The service also applies the agent's model silently (spec 0116)."""
        r = await self.http.put(f"{self.base}/api/sessions/{session_id}", json={"agent": name or ""})
        r.raise_for_status()
        self._remember_token()

    async def settings(self) -> dict:
        return await self._json("GET", "/api/settings")

    async def skills(self, session_id: str) -> list:
        """The skills found for the session's working directory."""
        return await self._json("GET", f"/api/sessions/{session_id}/skills")

    async def downstream(self) -> list:
        """The downstream MCP servers configured in the service, with their live state and tools."""
        return await self._json("GET", "/api/downstream")

    async def send(self, session_id: str, text: str, caller: str = "tui",
                   attachments: list[str] | None = None) -> str:
        body: dict = {"text": text, "caller": caller}
        if attachments:
            body["attachments"] = list(attachments)
        r = await self.http.post(f"{self.base}/api/sessions/{session_id}/messages", json=body)
        if r.status_code == 409:
            raise Busy(r.json().get("detail", "busy"))
        r.raise_for_status()
        self._remember_token()
        return r.json()["task_id"]

    async def interject(self, session_id: str, text: str, caller: str = "tui",
                        attachments: list[str] | None = None) -> dict:
        """Send a message that cuts in (ADR 0036): a turn in progress is
        stopped and this message starts at once. Returns {"task_id", "waiting"};
        `waiting` is true only behind a compaction, which is not interrupted.
        `attachments` are ids of uploaded images (ADR 0053)."""
        body: dict = {"text": text, "caller": caller, "interrupt": True}
        if attachments:
            body["attachments"] = list(attachments)
        r = await self.http.post(f"{self.base}/api/sessions/{session_id}/messages", json=body)
        r.raise_for_status()
        self._remember_token()
        return r.json()

    async def upload_image(self, data: bytes, filename: str, mime: str) -> dict:
        """Upload one image, already shrunk (ADR 0053). Returns
        {id, mime, width, height, bytes}; the id goes into a message's attachments."""
        r = await self.http.post(f"{self.base}/api/attachments", files={"file": (filename, data, mime)})
        r.raise_for_status()
        self._remember_token()
        return r.json()

    async def set_vision(self, session_id: str, on: bool) -> None:
        """The session's image switch (ADR 0053): whether images can be sent,
        tool images are kept and the model gets view_image."""
        r = await self.http.put(f"{self.base}/api/sessions/{session_id}", json={"vision": bool(on)})
        r.raise_for_status()
        self._remember_token()

    async def set_memory(self, session_id: str, on: bool) -> None:
        """The session's memory switch (ADR 0054): whether the model gets the
        memory tools and shared_sql, with the memory prompt section."""
        r = await self.http.put(f"{self.base}/api/sessions/{session_id}", json={"memory": bool(on)})
        r.raise_for_status()
        self._remember_token()

    async def compact(self, session_id: str, instructions: str = "", caller: str = "tui") -> str:
        """Ask for a compaction: a turn that replaces the history by a progress summary."""
        r = await self.http.post(
            f"{self.base}/api/sessions/{session_id}/compact", json={"instructions": instructions, "caller": caller}
        )
        if r.status_code == 409:
            raise Busy(r.json().get("detail", "nothing to compact"))
        r.raise_for_status()
        self._remember_token()
        return r.json()["task_id"]

    async def cancel(self, task_id: str) -> None:
        r = await self.http.post(f"{self.base}/api/tasks/{task_id}/cancel")
        r.raise_for_status()
        self._remember_token()

    # -- activity (ADR 0034) ---------------------------------------------------
    async def activity(self, session_id: str) -> dict:
        """What hangs on the session: scheduled tasks, background shells and the
        AgentTasks its turns started, as {"items": [...], "count": alive}."""
        return await self._json("GET", f"/api/sessions/{session_id}/activity")

    async def shell(self, session_id: str, bg_id: str) -> dict:
        """One background shell with the tail of its output (read-only)."""
        return await self._json("GET", f"/api/sessions/{session_id}/shells/{bg_id}")

    async def cancel_activity(self, session_id: str, item: dict) -> None:
        """Cancel one activity item: delete the scheduled task, kill the
        shell's process group, or cancel the AgentTask."""
        if item["type"] == "schedule":
            r = await self.http.delete(f"{self.base}/api/schedules/{item['id']}")
        elif item["type"] == "shell":
            r = await self.http.post(f"{self.base}/api/sessions/{session_id}/shells/{item['id']}/kill")
        else:
            r = await self.http.post(f"{self.base}/api/tasks/{item['id']}/cancel")
        r.raise_for_status()
        self._remember_token()

    async def set_session_model(self, session_id: str, body: dict) -> None:
        """The session's model choice, one of: {"model_id": id} pins the model,
        {"auto_order": "auto"|"low"|"high"|"usage"|"delivery"|"speed"} selects automatically,
        {"random_model": true} has the service draw one model and pin it (ADR 0033)."""
        r = await self.http.put(f"{self.base}/api/sessions/{session_id}", json=body)
        r.raise_for_status()
        self._remember_token()

    def _remember_token(self) -> None:
        """A token that arrived by --token or environment, proven by one
        successful write, is cached for the next run."""
        if self.token and self.token_source in ("arg", "env") and load_token_file() != self.token:
            save_token_file(self.token)
            self.token_source = "cache"

    async def stream(self, session_id: str, after: int = 0) -> AsyncIterator[dict]:
        """Yield trace events; lives until the connection drops."""
        async with self.http.stream(
            "GET", f"{self.base}/api/sessions/{session_id}/stream", params={"after": after}
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                ev = parse_sse_line(line)
                if ev:
                    yield ev


def pick_resume_session(items: list[dict], cwd: str) -> dict | None:
    """The most recent chat session of this directory, for --continue."""
    for s in items:  # already ordered by updated_at, newest first
        if s.get("cwd") == cwd:
            return s
    return None
