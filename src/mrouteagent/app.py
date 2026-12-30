"""Wires everything into one ASGI app: MCP at /mcp, the panel API at /api,
the panel itself at /."""

from __future__ import annotations

import mimetypes
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Match, Mount, Route
from starlette.staticfiles import StaticFiles

from . import a2a, asr, llm, prices, shared
from .agent import Agent
from .api import build_api
from .tasks import team_timeline_listener
from .auth import computer_only, extract_token, has_computer
from .assistant import AssistantManager
from .db import Database, default_data_dir
from .magpie import MagpieCosts
from .downstream import DownstreamManager
from .integrations import Integrations
from .mcp_server import McpFace
from .project_mcp import ProjectMcpManager
from .scheduler import Scheduler
from .schedules import ScheduleManager
from .tasks import TaskManager
from .terminal import TerminalHub
from .tools import bgshell
from .tools.shell import parse_probe_programs, probe_versions

STATIC = Path(__file__).parent / "static"

# Windows takes MIME types from the registry, where .js is often text/plain;
# browsers refuse to run a module script served that way and the panel stays blank.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

NO_PANEL = """<!doctype html><meta charset="utf-8"><title>mrouteagent</title>
<body style="font-family:sans-serif;max-width:40rem;margin:4rem auto;line-height:1.6">
<h1>mrouteagent</h1>
<p>The service is running, but the panel has not been built.</p>
<p>From a source checkout run <code>cd frontend &amp;&amp; npm install &amp;&amp; npm run build</code>,
then reload this page. The MCP endpoint at <code>/mcp</code> works without it.</p>"""


class State:
    def __init__(self, db_path: str | Path | None = None):
        # 本进程启动随机标识，供 /shared/-/ping 与对外地址验证使用（ADR 0145）。
        self.ping_id = secrets.token_hex(16)
        self.db = Database(db_path or default_data_dir() / "data.db")
        prices.fill_existing(self.db)  # once: models without a price get the default table's (ADR 0105)
        prices.record_rate(self.db)  # today's dollar rate, when the table's changed (ADR 0105)
        self.db.fit_retention()  # an older install's retention brought within 7-365 days (ADR 0106)
        self.scheduler = Scheduler(self.db)
        self.downstream = DownstreamManager(self.db)
        self.project_mcp = ProjectMcpManager()
        # One shared client for every model call (agent.py hands it to llm.chat).
        # Keepalive connections are not pooled: the panel host's proxy switches
        # its exit node from time to time, which kills the tunnels behind pooled
        # connections, and a call that picks one of the corpses fails until the
        # five-second keepalive expiry drops them. Every call opens its tunnel
        # through the exit that is current now instead.
        self.http = llm.make_http_client()
        self._http_reset_at = 0.0
        self.agent = Agent(self.db, self.scheduler, self.downstream, self.http, self.project_mcp,
                           http_owner=self)
        # 语音输入的本机识别器（ADR 0060）：模型下载由 `mrouteagent serve` 在启动时触发，测试里不下载。
        self.asr = asr.Engine(str(self.db.path))
        self.tasks = TaskManager(self.db, self.agent)
        # 群时间线回流（ADR 0121，票 03）：成员会话的轮次到终态时，把最终回复
        # 或错误写回它所属的群；普通对话会话的轮次不写（team_id 为空）。
        self.tasks.listeners.append(team_timeline_listener(self.db, self.tasks))
        # A run_then shell's result goes through the ordinary send path, like a
        # scheduled task's prompt does (ADR 0117).
        bgshell.deliver = self.tasks.send
        self.schedules = ScheduleManager(self.db, self.tasks)
        self.integrations = Integrations(self.db, self.tasks)
        # The resident sentinel (ADR 0073): its loop starts and stops with the service.
        self.assistant = AssistantManager(self.db, self.tasks, self.integrations, self.scheduler)
        self.agent.assistant = self.assistant  # the toolset assembles send_message from it
        self.mcp = McpFace(self.db, self.tasks)
        # The web terminal's one shared shell (ADR 0062); started when someone opens the page.
        self.terminal = TerminalHub()
        # The costs Magpie's request log tells for the calls it served (ADR 0105).
        self.magpie = MagpieCosts(self.db, self.http)
        # A2A 阻塞等待上限与停机唤醒（spec §3.3）。
        self.a2a_wait_max_s = a2a.A2A_WAIT_MAX_S
        self.a2a_stop_event = threading.Event()

    async def start(self) -> None:
        await self.downstream.start()
        await self.tasks.start()
        await self.schedules.start()
        await self.assistant.start()
        await self.magpie.start()
        await self.probe_runtime()

    def reset_http(self) -> None:
        """Replace the shared HTTP client with a fresh one (agent.py asks for
        this when a call ended in httpx.PoolTimeout).

        The shared client's pool can wedge for good: pool entries that are
        neither idle nor closed never leave it, so every acquire waits out the
        pool timeout and every model call fails with httpx.PoolTimeout while
        the process holds no connection at all (seen after the proxy's exit
        switches killed tunnels in bulk). Dropping the client and building a
        new one clears it: calls still in flight keep their own references and
        finish or fail on the old pool, the next call starts on the fresh one.
        Rate limited to one rebuild a minute, so a storm of failures cannot
        turn into a storm of rebuilds."""
        now = time.monotonic()
        if now - self._http_reset_at < 60:
            return
        self._http_reset_at = now
        self.http = llm.make_http_client()
        self.agent.http = self.http
        self.magpie.http = self.http

    async def probe_runtime(self) -> None:
        """Run the configured programs' version flag once, so the system prompt's
        Runtime line lists them without the model having to run --version."""
        await probe_versions(parse_probe_programs(self.db.get_setting("probe_programs")))

    async def stop(self) -> None:
        self.a2a_stop_event.set()
        await self.terminal.close()
        await self.magpie.stop()
        await self.assistant.stop()
        await self.tasks.stop()
        await self.schedules.stop()
        await self.downstream.stop()
        await self.http.aclose()
        self.agent.memory.close()
        self.db.close()


class McpSwitch:
    """Guards the MCP endpoint. It can be turned off from the panel, and it
    always requires an access token. The panel API keeps its own token check,
    in the local_origin_only middleware."""

    def __init__(self, app, state: State):
        self.app = app
        self.state = state  # the test client and the CLI reach the state through here

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            row = self.state.db.find_token(extract_token(headers))
            if row is None:
                response = JSONResponse({"error": "missing or invalid access token"}, status_code=401,
                                        headers={"WWW-Authenticate": "Bearer"})
                await response(scope, receive, send)
                return
            self.state.db.touch_token(row["id"])
            if not self.state.db.get_setting("mcp_enabled"):
                response = JSONResponse({"error": "The MCP service is turned off in the panel."}, status_code=503)
                await response(scope, receive, send)
                return
        if scope["type"] == "http":
            scope["mrouteagent_state"] = self.state
        await self.app(scope, receive, send)


class ComputerGate:
    """Outermost guard for the computer transport (ADR 0130 §2): every
    /api/computer/* method (GET included) needs a token with the computer bit,
    browser Origins are refused outright, and a computer-only token may not
    touch any other API, /mcp or the panel login check."""

    def __init__(self, app, state: State):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
            path = scope.get("path") or ""
            is_computer = path == "/api/computer" or path.startswith("/api/computer/")
            if is_computer:
                # /api/computer/* is its own entrance: panel middleware must
                # not apply its `panel` check here (ADR 0130).
                scope["mrouteagent_api_entry"] = True
                if "origin" in headers:
                    resp = JSONResponse({"detail": "cross-origin requests are not allowed", "code": "forbidden"}, status_code=403)
                    await resp(scope, receive, send)
                    return
                row = self.state.db.find_token(extract_token(headers))
                if row is None:
                    resp = JSONResponse({"detail": "missing or invalid access token", "code": "unauthorized"},
                                        status_code=401, headers={"WWW-Authenticate": "Bearer"})
                    await resp(scope, receive, send)
                    return
                if not has_computer(row):
                    resp = JSONResponse({"detail": "this access token is not allowed to use the computer endpoints",
                                         "code": "forbidden"}, status_code=403)
                    await resp(scope, receive, send)
                    return
                self.state.db.touch_token(row["id"])
            else:
                token = extract_token(headers)
                if token:
                    row = self.state.db.find_token(token)
                    if row is not None and computer_only(row):
                        resp = JSONResponse({"detail": "computer-only tokens may only call /api/computer/*",
                                             "code": "forbidden"}, status_code=403)
                        await resp(scope, receive, send)
                        return
        await self.app(scope, receive, send)


def create_app(state: State | None = None, host: str = "127.0.0.1", allowed_origins=()):
    state = state or State()

    async def index(request):
        page = STATIC / "index.html"
        if page.exists():
            # The hashed asset names change on every build: the browser must
            # revalidate this page each time, or a cached copy would point at
            # an asset that no longer exists and the panel would stay blank.
            return FileResponse(page, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(NO_PANEL)

    routes = [*a2a.build_a2a_routes(state), Mount("/shared", app=shared.make_shared_app(state)),
              Mount("/api", app=build_api(state, allowed_origins)), Route("/", index)]
    if (STATIC / "assets").is_dir():
        routes.append(Mount("/assets", app=StaticFiles(directory=STATIC / "assets")))

    app = state.mcp.server.streamable_http_app(
        streamable_http_path="/mcp", host=host, custom_starlette_routes=routes
    )
    mcp_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app_):
        async with mcp_lifespan(app_):
            await state.start()
            try:
                yield
            finally:
                await state.stop()

    app.router.lifespan_context = lifespan
    return ComputerGate(McpSwitch(app, state), state)
