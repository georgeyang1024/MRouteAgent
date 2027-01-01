from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from . import DEFAULT_PORT, SERVER_NAME, __version__
from .auth import write_token_file
from .seed import marker_path, seed_once

HOST = "127.0.0.1"  # local only by default: the service runs commands for whoever can reach it
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
ANY_ADDRESS = {"0.0.0.0", "::"}


def serve_host(arg: str | None) -> str:
    """The address to listen on: --host, else MROUTEAGENT_HOST, else this machine only (ADR 0044)."""
    return (arg or os.environ.get("MROUTEAGENT_HOST") or HOST).strip()


def serve_allowed_origins() -> tuple[str, ...]:
    """Browser origins explicitly trusted through a reverse proxy: the exact
    pages named in MROUTEAGENT_ALLOWED_ORIGINS, none by default (ADR 0044)."""
    from .api import parse_allowed_origins
    return parse_allowed_origins(os.environ.get("MROUTEAGENT_ALLOWED_ORIGINS"))


def serve_server(data_dir: str | Path | None = None, host: str = HOST, port: int = DEFAULT_PORT):
    """serve 的全部启动步骤装进一个还没启动的 uvicorn.Server 返回：给桌面版
    第⑤步自带服务在自己的进程里跑（ADR 0065 修订）。步骤与命令行的 serve 相同
    （令牌文件、种子、识别模型），只是不占命令行、不往 stdout 打印：桌面进程
    的 stdout 可能根本没有（打包成窗口程序时是 None），令牌写进令牌文件就够
    桌面窗口和 TUI 自动登录了。uvicorn 的日志追加进 serve.log，与第③④步拉起的
    服务一致，失败页才拿得到日志尾部。"""
    import uvicorn

    from .app import State, create_app
    from .db import default_data_dir

    data = Path(data_dir) if data_dir else default_data_dir()
    data.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(data / "serve.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.close(fd)  # uvicorn 的 FileHandler 只写不建：新建时照第③④步给权限 600
    except OSError:
        pass
    state = State(data / "data.db")
    if state.db.new_default_token:
        try:
            write_token_file(data, state.db.new_default_token)
        except OSError:
            pass  # 写不成时没有终端可打印，下次启动再试
    try:
        seed_once(state.db)
    except Exception:  # noqa: BLE001 - seeding is a convenience, not a step
        pass
    try:
        state.asr.start_download()
    except Exception:  # noqa: BLE001 - 语音模型不在不挡服务启动
        pass
    app = create_app(state, host=host, allowed_origins=())
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=5,
                            log_config={
                                "version": 1,
                                "disable_existing_loggers": False,
                                "formatters": {"default": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
                                "handlers": {"file": {"class": "logging.FileHandler", "formatter": "default",
                                                      "filename": str(data / "serve.log"), "encoding": "utf-8"}},
                                "loggers": {"uvicorn": {"handlers": ["file"], "level": "WARNING", "propagate": False}},
                            })
    return uvicorn.Server(config)


def print_seed(seeded: dict) -> None:
    """What the home copy took: nothing at all when it ran before or when the
    home had nothing, one block for the two parts it filled in."""
    if seeded.get("skipped") or (not seeded["skills"] and not seeded["mcp"]):
        return
    print(
        f"  copied from the home config: {len(seeded['skills'])} skills "
        f"({', '.join(seeded['skills']) or 'none'}), "
        f"{len(seeded['mcp'])} MCP servers ({', '.join(seeded['mcp']) or 'none'})",
        flush=True,
    )
    print(f"  from: {', '.join(seeded['homes']) or 'nothing found'}  "
          f"(both are managed in the panel from now on; delete {marker_path()} to copy again)", flush=True)


def announce_new_token(data_dir: Path, value: str, lead: str, show_value: bool) -> None:
    """把服务新建的 `default` 令牌写进令牌文件，再告诉人在哪（ADR 0065）。

    show_value 为假时（服务的输出不是终端，比如桌面窗口拉起服务、输出写进
    serve.log）只说文件在哪，令牌原文不进日志。文件写不成时只能打印原文，
    否则这个令牌就没人拿得到了。"""
    try:
        path = write_token_file(data_dir, value)
    except OSError as e:
        print(f"{lead}: {value}", flush=True)
        print(f"  could not write it into the token file: {e}", flush=True)
        return
    if show_value:
        print(f"{lead}: {value}", flush=True)
        print(f"  written to {path}, where the desktop window and the terminal chat read it", flush=True)
    else:
        print(f"{lead}: written to {path}", flush=True)


def _session_says(data_dir: str | None = None) -> None:
    """Read-only dump of human messages, one `source<TAB>time<TAB>text` line each
    (ADR 0148). Excludes scheduled tasks, callbacks, sentinel/webhook/inspection
    turns, compactions and AgentTask prompts/appended messages."""
    import json
    import sqlite3
    import datetime

    from .db import default_data_dir

    base = Path(data_dir) if data_dir else (os.environ.get("MROUTEAGENT_DATA_DIR") and Path(os.environ["MROUTEAGENT_DATA_DIR"])) or default_data_dir()
    path = base / "data.db"
    if not path.is_file():
        print(f"no database at {path}", file=sys.stderr)
        return
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT id, source, caller, options, created_at FROM sessions").fetchall()
        by_id = {r["id"]: r for r in rows}
        tasks = conn.execute("SELECT id, session_id, instruction, caller, mode, status, meta, created_at "
                             "FROM tasks ORDER BY created_at, rowid").fetchall()
    finally:
        conn.close()
    for t in tasks:
        mode = t["mode"] or "task"
        if mode != "chat":
            continue  # 压缩与智能体任务的任务书/追加消息都不打印
        session = by_id.get(t["session_id"])
        if session is None:
            continue
        try:
            meta = json.loads(t["meta"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        src = session["source"]
        s_caller = session["caller"] or ""
        caller = t["caller"] or ""
        if src == "computer":
            continue
        # 定时任务、exec_run_then 回送与值守自身触点都不是人在说话。
        if caller in ("schedule", "delivery", "assistant"):
            continue
        if s_caller == "assistant":
            # 值守常驻会话：只有值守页面输入（caller=panel + trigger=input_task）
            # 算 sentinel_page；webhook、巡检与其它触发都排除。
            if caller == "panel" and meta.get("trigger") == "input_task":
                origin = "sentinel_page"
            else:
                continue
        elif src == "team":
            origin = "panel" if meta.get("via") == "panel" else "api"
        elif src != "chat":
            origin = f"integration:{src}"
        elif caller.startswith("integration:"):
            origin = f"integration:{caller.split(':', 1)[1]}"
        elif meta.get("via") == "panel":
            origin = "panel"
        elif caller == "tui":
            origin = "tui"
        else:
            origin = "api"
        when = datetime.datetime.fromtimestamp(t["created_at"] or 0).strftime("%Y-%m-%d %H:%M:%S")
        print(f"{origin}\t{when}\t{t['instruction']}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog=SERVER_NAME, description="A local agent that runs natural-language tasks asynchronously, over MCP or chat.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="run the MCP server and the panel")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to listen on (default {DEFAULT_PORT})")
    serve.add_argument("--data-dir", help="where the database lives (default ~/.mrouteagent)")
    serve.add_argument("--host", default=None,
                       help=f"address to listen on (default {HOST}, or MROUTEAGENT_HOST); "
                            "anything else lets other machines reach the service")
    # A2A 与主服务同端口（ADR 0144 §5）：留参数只为明确报错，不再开第二监听。
    serve.add_argument("--a2a-port", type=int, default=None, help=argparse.SUPPRESS)
    serve.add_argument("--a2a-host", default=None, help=argparse.SUPPRESS)
    says = sub.add_parser("session-says", help="print what people said in conversations (read-only; ADR 0148)")
    says.add_argument("--data-dir", help="where the database lives (default MROUTEAGENT_DATA_DIR or ~/.mrouteagent)")
    token = sub.add_parser("token", help="access tokens for MCP and the write methods of the panel API")
    token.add_argument("--data-dir", help="where the database lives (default ~/.mrouteagent)")
    token.add_argument("--reset", action="store_true",
                       help="delete every token and print a new one, in case all of them are lost")
    tui = sub.add_parser("tui", help="chat in the terminal (needs the service to be running)")
    tui.add_argument("directory", nargs="?", default=None, help="the session's working directory (default: here)")
    tui.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port the service listens on (default {DEFAULT_PORT})")
    tui.add_argument("--url", default=None, help="service base URL (default http://127.0.0.1:PORT)")
    tui.add_argument("--token", default=None, help="access token for writes (cached after the first use)")
    tui.add_argument("--continue", dest="resume", action="store_true",
                     help="continue the most recent chat session of this directory instead of starting one")
    speech = sub.add_parser("asr", help="the speech model for voice input (ADR 0060)")
    speech.add_argument("action", choices=["download", "status"],
                        help="download: fetch and verify the model now; status: show where it stands")
    speech.add_argument("--data-dir", help="where the database lives (default ~/.mrouteagent)")
    # mrouteagent import model：从外部 agent 的配置导入供应商和模型（ADR 0072）；import 是命令组，以后可加别的子命令。
    importing = sub.add_parser("import", help="copy config from elsewhere into this service (ADR 0072)")
    what = importing.add_subparsers(dest="what")
    model = what.add_parser(
        "model", help="import providers and models from an external agent's config (pi, Codex, Claude Code, "
                      "Qwen Code, opencode, dsh, magpie)")
    model.add_argument("--list", action="store_true", help="only list what was found, write nothing")
    model.add_argument("--agent", help="the agent to import from: pi, codex, claude-code, qwen-code, opencode, "
                                       "dsh, magpie, or id@home when it is configured in more than one home")
    model.add_argument("--model", action="append", metavar="ID",
                       help="a model to import (repeatable); imported even when its provider failed the probe")
    model.add_argument("--all", action="store_true", help="import every importable model of the agent")
    model.add_argument("--include-failed", action="store_true",
                       help="with --all, also import the models whose provider failed the probe")
    model.add_argument("--yes", action="store_true", help="do not ask, do not confirm")
    model.add_argument("--data-dir", help="where the database lives (default ~/.mrouteagent)")
    args = parser.parse_args(argv)

    if args.command == "import":
        if args.what != "model":
            importing.print_help()
            raise SystemExit(2)
        from .db import default_data_dir
        from .modelimport.cli import run_import_model
        raise SystemExit(run_import_model(args, Path(args.data_dir) if args.data_dir else default_data_dir()))

    if args.command == "asr":
        raise SystemExit(run_asr(args.action, Path(args.data_dir) if args.data_dir else None))
    if args.command == "tui":
        # The terminal chat is its own package (tui/); the server only aliases it.
        try:
            from mrouteagent_tui.main import run_tui
        except ImportError:
            print("The terminal chat is not installed: pip install mrouteagent-tui")
            print("(from this repository: pip install -e ./tui)")
            raise SystemExit(2)
        base_url = args.url or f"http://127.0.0.1:{args.port}"
        raise SystemExit(run_tui(args.directory, base_url, resume=args.resume, token=args.token))
    if args.command == "token":
        from .db import Database, default_data_dir

        data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
        db = Database(data_dir / "data.db")
        if args.reset:
            db.execute("DELETE FROM tokens")
            created = db.create_token("default", admin=True)  # administrator, with the terminal (ADR 0061)
            # 人在终端里执行的命令：照旧打印原文，同时写进令牌文件（ADR 0065）
            announce_new_token(data_dir, created["token"], "new access token (the old ones no longer work)",
                               show_value=True)
        else:
            if db.new_default_token:  # 对新数据目录执行列表：打开库时刚建了 default，交给人和令牌文件
                announce_new_token(data_dir, db.new_default_token, "the first access token", show_value=True)
            for t in db.list_tokens():
                used = time.strftime("%Y-%m-%d %H:%M", time.localtime(t["last_used_at"])) if t["last_used_at"] else "never"
                flags = ",".join(k for k in ("admin", "api", "panel", "terminal") if t.get(k)) or "-"
                print(f"{t['id']}\t{t['name']}\t{t['prefix']}…\t{flags}\tlast used {used}")
            print("token values are only shown when they are created; use --reset to start over")
        db.close()
        return
    if args.command == "session-says":
        _session_says(args.data_dir)
        return
    if args.command != "serve":
        parser.print_help()
        return

    if args.a2a_port is not None or args.a2a_host is not None:
        parser.error("A2A 与面板、MCP 在同一个端口；请用 --port/--host，不再支持 --a2a-port/--a2a-host")
    for old_env in ("MROUTEAGENT_A2A_PORT", "MROUTEAGENT_A2A_HOST"):
        if os.environ.get(old_env):
            logging.warning("%s 已失效：A2A 与主服务同端口，用 --port/--host 与反向代理路径放行", old_env)

    import uvicorn

    from .app import State, create_app
    from .db import default_data_dir

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    host = serve_host(args.host)
    origins = serve_allowed_origins()
    shown = "<this machine's IP>" if host in ANY_ADDRESS else host
    print(f"{SERVER_NAME} {__version__}")
    print(f"  panel: http://{shown}:{args.port}/")
    print(f"  MCP:   http://{shown}:{args.port}/mcp")
    print(f"  data:  {data_dir}", flush=True)
    if host not in LOOPBACK:
        print(f"  listening on {host}: whoever can reach it can read every session; writes and MCP "
              "still need an access token. Open the panel by IP address, not by host name.", flush=True)
    if origins:
        print(f"  pages additionally allowed to use the API: {', '.join(origins)}", flush=True)
    state = State(data_dir / "data.db")
    if state.db.new_default_token:
        # 写进令牌文件，桌面窗口和 TUI 接着就能自动登录；输出不是终端时原文不进日志（ADR 0065）
        announce_new_token(data_dir, state.db.new_default_token,
                           "  the first access token (use it for MCP and API writes, manage tokens in the panel)",
                           show_value=sys.stdout.isatty())
    if state.db.promoted_admin:
        print(f"  access token \"{state.db.promoted_admin}\" is now the administrator: only administrator "
              "tokens manage the tokens and who may use the terminal (ADR 0061)", flush=True)
    # The first start of an install copies the skills and MCP servers the user's
    # home already has into the system config (seed.py); it never runs twice, and
    # a home full of someone else's files must not keep the service from starting.
    # The server rows land now, so this start connects them; the slow part runs on
    # a thread and reports itself when it is through.
    try:
        seeded = seed_once(state.db, on_done=print_seed)
        if seeded.get("running"):
            print("  copying the home's skills into the system config in the background …", flush=True)
    except Exception as e:  # noqa: BLE001 - seeding is a convenience, not a step
        print(f"  the home config was not copied: {type(e).__name__}: {e}", flush=True)
    # 语音输入的识别模型（ADR 0060）：不在就后台下载，不挡服务启动。
    if state.asr.start_download():
        print(f"  downloading the speech model for voice input into {state.asr.dir} in the background …",
              flush=True)
    app = create_app(state, host=host, allowed_origins=origins)
    # Open SSE streams have no natural end; do not let them block shutdown forever.
    uvicorn.run(app, host=host, port=args.port, log_level="warning", timeout_graceful_shutdown=5)


def run_asr(action: str, data_dir: Path | None) -> int:
    """`mrouteagent asr download|status`：提前下载并校验识别模型，或查看它的状态（ADR 0060）。"""
    from . import asr
    from .db import default_data_dir

    engine = asr.Engine(str((data_dir or default_data_dir()) / "data.db"))
    if action == "status":
        state = engine.status()
        print(f"speech model: {state['state']} ({engine.dir})")
        if not state["runtime"]:
            print(f"  the runtime is missing: {asr.INSTALL_HINT}")
        return 0 if state["state"] == "ready" and state["runtime"] else 1
    if engine.model_ready():
        print(f"the speech model is already in {engine.dir}")
        return 0
    shown = {"pct": -1}

    def progress(source: str, done: int, total: int) -> None:
        pct = done * 100 // total if total else 0
        if pct != shown["pct"]:
            shown["pct"] = pct
            print(f"\r  {source}: {done // (1024 * 1024)} MB{f' / {total // (1024 * 1024)} MB' if total else ''}",
                  end="", flush=True)

    print(f"downloading the speech model into {engine.dir}")
    try:
        engine.download(on_progress=progress)
    except asr.AsrError as e:
        print(f"\n{e}")
        return 1
    print("\ndone: the model is verified and ready")
    return 0


if __name__ == "__main__":
    main()
