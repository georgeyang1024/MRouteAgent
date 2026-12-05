"""The TUI's pure parts: SSE parsing, formatting, the token
cache, and the event-to-block mapping. No terminal and no server needed."""

import asyncio
import json
import os

import httpx
import pytest

from mrouteagent_tui.client import (Busy, Service, _err, fmt_tokens, load_token_file,
                                      parse_sse_line, pick_resume_session,
                                      save_token_file, token_file)
from mrouteagent_tui.view import SessionView, turn_text


def ev(id_, task_id, type_, data):
    return {"id": id_, "task_id": task_id, "ts": 0, "type": type_, "data": data}


def kinds(view):
    return [b["kind"] for b in view.blocks]


def texts(view, kind):
    return [b["text"] for b in view.blocks if b["kind"] == kind]


# -- SSE parsing --------------------------------------------------------------

def test_parse_sse_line():
    assert parse_sse_line('data: {"a": 1}') == {"a": 1}
    assert parse_sse_line(": keepalive") is None
    assert parse_sse_line("data: [DONE]") is None
    assert parse_sse_line("") is None
    assert parse_sse_line("data: not json") is None


# -- small helpers --------------------------------------------------------------

def test_fmt_tokens():
    assert fmt_tokens(999) == "999"
    assert fmt_tokens(12_345) == "12.3k"
    assert fmt_tokens(1_000_000) == "1.0M"


def test_pick_resume_session():
    items = [{"cwd": "/a", "id": "s1"}, {"cwd": "/b", "id": "s2"}, {"cwd": "/a", "id": "s3"}]
    assert pick_resume_session(items, "/a")["id"] == "s1"  # newest first wins
    assert pick_resume_session(items, "/zzz") is None


def test_token_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    assert load_token_file() == ""
    save_token_file("nat_abc")
    assert load_token_file() == "nat_abc"
    assert (token_file().stat().st_mode & 0o777) == 0o600


def test_service_remember_token(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    svc = Service("http://x", token="nat_x", token_source="arg")
    svc._remember_token()
    assert load_token_file() == "nat_x"
    svc._remember_token()  # second write sees the cache matching, harmless


def test_busy_mapping_and_401_message():
    transport = httpx.MockTransport(lambda request: httpx.Response(409, json={"detail": "busy"}))

    async def check():
        svc = Service("http://x", client=httpx.AsyncClient(transport=transport))
        with pytest.raises(Busy):
            await svc.send("s1", "hi")

    asyncio.run(check())
    request = httpx.Request("POST", "http://x/api/sessions/s1/messages")
    response = httpx.Response(401, request=request)
    message = _err(httpx.HTTPStatusError("", request=request, response=response))
    assert "访问令牌" in message


# -- SessionView: event stream to blocks ----------------------------------------

def test_view_happy_turn_with_tools():
    v = SessionView()
    v.preload([{"id": "t1", "instruction": "看看这个目录", "status": "succeeded", "created_at": 1}])
    events = [
        ev(1, "t1", "status", {"status": "queued"}),
        ev(2, "t1", "status", {"status": "running"}),
        ev(3, "t1", "model_selected", {"model": "p/m", "tier": 1}),
        ev(4, "t1", "llm_call", {"model": "p/m", "content": "", "tool_calls": [{"id": "c1", "name": "read", "arguments": "{\"path\": \"x.txt\"}"}]}),
        ev(5, "t1", "tool_result", {"id": "c1", "name": "read", "output": "1 file", "is_error": False, "duration_ms": 12}),
        ev(6, "t1", "llm_call", {"model": "p/m", "content": "目录里有一个文件。", "tool_calls": []}),
        ev(7, "t1", "status", {"status": "succeeded"}),
    ]
    for e in events:
        v.ensure_user(e["task_id"])
        v.apply(e)
    assert kinds(v) == ["user", "tool", "assistant"]
    assert texts(v, "user") == ["看看这个目录"]
    assert texts(v, "assistant") == ["目录里有一个文件。"]
    tool = v.blocks[1]
    assert tool["name"] == "read"
    assert tool["input"] == '{"path": "x.txt"}'  # the arguments travelled with the llm_call
    assert tool["output"] == "1 file"
    assert v.model == "p/m" and v.rounds == 2 and v.tool_calls == 1
    assert v.running_task is None  # the final status cleared it


def test_view_failover_drops_the_partial_stream():
    v = SessionView()
    v.add_user("t1", "继续")
    for action in v.apply(ev(1, "t1", "delta", {"kind": "content", "text": "半句"})):
        pass
    assert v._buffers["t1"] == "半句"
    v.apply(ev(2, "t1", "delta", {"kind": "reset", "text": ""}))
    assert v._buffers["t1"] == ""
    v.apply(ev(3, "t1", "model_failed", {"model": "p/a", "cooldown_until": 0}))
    v.apply(ev(4, "t1", "failover", {"from": "p/a", "to": "p/b"}))
    v.apply(ev(5, "t1", "llm_call", {"model": "p/b", "content": "完整回复", "tool_calls": []}))
    assert kinds(v) == ["user", "system", "system", "assistant"]
    assert "模型调用失败：p/a" in texts(v, "system")[0]
    assert "轮换：改用 p/b" in texts(v, "system")[1]
    assert v.model == "p/b"
    assert "半句" not in texts(v, "assistant")[0]


def test_view_failure_timeout_cancel():
    v = SessionView()
    v.preload([{"id": "t1", "instruction": "做", "status": "failed", "created_at": 1}])
    v.ensure_user("t1")
    v.apply(ev(1, "t1", "status", {"status": "failed", "error": "所有模型都失败了"}))
    assert "失败：所有模型都失败了" in texts(v, "system")[0]

    v2 = SessionView()
    v2.add_user("t2", "")
    v2.apply(ev(1, "t2", "status", {"status": "cancelled"}))
    assert texts(v2, "system") == ["已取消"]


def test_view_escalation_compaction_step_limit():
    v = SessionView()
    v.add_user("t1", "")
    actions = []
    actions += v.apply(ev(1, "t1", "escalation", {"from": "p/a", "to": "p/b", "context_tokens": 200_000,
                                                  "from_window": 200_000, "to_window": 1_000_000}))
    actions += v.apply(ev(2, "t1", "compaction", {"model": "p/b", "before_tokens": 850_000, "after_tokens": 8_000,
                                                  "summary": "…"}))
    actions += v.apply(ev(3, "t1", "step_limit", {"limit": 60}))
    assert kinds(v) == ["user", "system", "compaction", "system"]
    assert "扩容到 p/b" in texts(v, "system")[0]
    compaction = v.blocks[2]
    assert "压缩为进展摘要" in compaction["text"]
    assert compaction["summary"] == "…"
    assert "60 步上限" in texts(v, "system")[1]
    assert v.model == "p/b" and v.context_window == 1_000_000 and v.context_tokens == 8_000


def test_view_manual_compaction_turn():
    assert turn_text({"mode": "compact", "instruction": "keep the plan"}) == "/compact keep the plan"
    assert turn_text({"mode": "compact", "instruction": ""}) == "/compact"
    assert turn_text({"mode": "chat", "instruction": "hello"}) == "hello"
    v = SessionView()
    v.preload([{"id": "t1", "mode": "compact", "instruction": "", "status": "succeeded"}])
    actions = v.ensure_user("t1")  # the turn shows as the command that asked for it
    actions += v.apply(ev(1, "t1", "compaction", {"model": "p/a", "before_tokens": 90_000, "after_tokens": 6_000,
                                                  "summary": "…", "manual": True}))
    assert kinds(v) == ["user", "compaction"] and v.blocks[0]["text"] == "/compact"
    assert "已按要求" in texts(v, "compaction")[0] and v.context_tokens == 6_000


def test_view_session_default_model_unavailable():
    v = SessionView()
    v.add_user("t1", "")
    v.apply(ev(1, "t1", "model_unavailable", {"model": "p/d", "reason": "cooldown", "cooldown_until": 0}))
    assert "会话默认模型 p/d 冷却中" in texts(v, "system")[0]
    assert "常规档位" in texts(v, "system")[0]


def test_view_ignores_replayed_events():
    v = SessionView()
    v.add_user("t1", "hi")
    v.apply(ev(1, "t1", "status", {"status": "running"}))
    v.apply(ev(2, "t1", "llm_call", {"model": "p/m", "content": "好", "tool_calls": []}))
    assert len(v.blocks) == 2
    for stored in (ev(1, "t1", "status", {"status": "running"}),
                   ev(2, "t1", "llm_call", {"model": "p/m", "content": "好", "tool_calls": []})):
        v.apply(stored)  # a reconnect replays them; nothing new may appear
    assert len(v.blocks) == 2


def test_view_user_block_lands_before_the_turns_events():
    v = SessionView()
    v.apply(ev(1, "t9", "llm_call", {"model": "p/m", "content": "先到的回复", "tool_calls": []}))
    v.add_user("t9", "后到的指令")  # the instruction was fetched while the turn ran
    assert kinds(v) == ["user", "assistant"]


def test_view_add_user_does_not_duplicate_a_send():
    """The queued event beats the send's response back: the event handler's
    fetch adds the user block first, then the send's own add_user must not
    add a second one."""
    v = SessionView()
    v.apply(ev(1, "t1", "status", {"status": "queued"}))
    first = v.add_user("t1", "同一条消息")
    assert first[0][0] == "insert"
    again = v.add_user("t1", "同一条消息")  # the send returns after the fetch won
    assert again == []
    assert kinds(v).count("user") == 1
    assert texts(v, "user") == ["同一条消息"]

    # and the other order: the send's block first, the fetch second
    v2 = SessionView()
    v2.add_user("t2", "先到")
    v2.apply(ev(1, "t2", "status", {"status": "queued"}))  # the handler sees a known task
    assert v2.ensure_user("t2") == []
    assert kinds(v2).count("user") == 1


def test_view_keeps_the_turn_in_progress_when_another_message_arrives():
    """A message that waits behind the running turn, or cuts in on it
    (ADR 0036), is not the turn Escape stops."""
    v = SessionView()
    v.add_user("t1", "先发的")
    v.apply(ev(1, "t1", "status", {"status": "queued"}))
    v.apply(ev(2, "t1", "status", {"status": "running"}))
    v.add_user("t2", "插话")
    v.apply(ev(3, "t2", "status", {"status": "queued"}))
    assert v.running_task == "t1"
    v.apply(ev(4, "t1", "status", {"status": "cancelled"}))  # the turn it cut in on ends
    assert v.running_task == "t2"
    v.apply(ev(5, "t2", "status", {"status": "running"}))
    v.apply(ev(6, "t2", "status", {"status": "succeeded"}))
    assert v.running_task is None


def test_service_interject_asks_to_cut_in():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"task_id": "t1", "waiting": False})

    async def check():
        svc = Service("http://x", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        return await svc.interject("s1", "hi")

    assert asyncio.run(check()) == {"task_id": "t1", "waiting": False}
    assert seen == {"text": "hi", "caller": "tui", "interrupt": True}


def test_view_add_user_fills_an_empty_block():
    v = SessionView()
    v.add_user("t1", "")  # the instruction fetch had failed
    actions = v.add_user("t1", "真正的指令")
    assert actions[0][0] == "update"
    assert kinds(v) == ["user"]
    assert texts(v, "user") == ["真正的指令"]


def test_view_status_text():
    v = SessionView()
    assert "空闲" in v.status_text(True)
    v.add_user("t1", "")
    v.apply(ev(1, "t1", "status", {"status": "queued"}))
    assert "排队中" in v.status_text(True)
    v.apply(ev(2, "t1", "status", {"status": "running"}))
    assert "运行中" in v.status_text(True)
    assert "重连" in v.status_text(False)
    v.model, v.context_tokens, v.context_window = "p/m", 100, 1000
    assert "p/m" in v.status_text(True) and "10%" in v.status_text(True)


# -- clipboard ---------------------------------------------------------------------
def test_clipboard_uses_clip_exe_under_wsl_with_utf16(monkeypatch):
    from mrouteagent_tui import clipboard
    ran = {}
    monkeypatch.setattr(clipboard, "in_wsl", lambda: True)
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: "/fake/clip.exe" if name == "clip.exe" else None)

    def run(command, input, **kw):
        ran["command"], ran["input"] = command, input
        return type("Done", (), {"returncode": 0})()
    monkeypatch.setattr(clipboard.subprocess, "run", run)
    assert clipboard.native_copy("结论 ok")
    assert ran["command"] == ["/fake/clip.exe"] and ran["input"].decode("utf-16-le") == "结论 ok"


def test_clipboard_without_a_tool_reports_it(monkeypatch):
    from mrouteagent_tui import clipboard
    monkeypatch.setattr(clipboard, "in_wsl", lambda: False)
    monkeypatch.setattr(clipboard.sys, "platform", "linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert clipboard.clipboard_command() is None and clipboard.native_copy("x") is False


def test_clipboard_picks_the_desktop_tool(monkeypatch):
    from mrouteagent_tui import clipboard
    monkeypatch.setattr(clipboard, "in_wsl", lambda: False)
    monkeypatch.setattr(clipboard.sys, "platform", "linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None)
    assert clipboard.clipboard_command() == (["xclip", "-selection", "clipboard"], "utf-8")
    monkeypatch.setattr(clipboard.sys, "platform", "darwin")
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: "/usr/bin/pbcopy" if name == "pbcopy" else None)
    assert clipboard.clipboard_command() == (["pbcopy"], "utf-8")


# -- /mcp --------------------------------------------------------------------------
def test_mcp_overview_lists_the_services_own_configuration():
    from mrouteagent_tui.view import mcp_overview
    meta = {"name": "mrouteagent", "task_tools": [{"name": "submit_tasks", "model_name": "mcp__mrouteagent__submit_tasks"},
                                              {"name": "wait", "model_name": "mcp__mrouteagent__wait"}]}
    settings = {"mcp_enabled": True, "tool_descriptions": {"submit_tasks": "Run a batch\nof tasks."}}
    servers = [
        {"name": "docs", "state": "connected", "error": "", "config": {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
         "tools": [{"name": "search", "description": "Search the docs."}]},
        {"name": "broken", "state": "error", "error": "connection refused", "config": {"command": "npx", "args": ["-y", "x"]},
         "tools": []},
    ]
    listing = mcp_overview(meta, settings, servers, sub_agents=False)
    assert "0. mrouteagent（内置）· 对外：已开启 · 本对话子智能体：已关闭 · 2 个工具" in listing
    # without a conversation the switch is simply not shown
    assert "0. mrouteagent（内置）· 对外：已开启 · 2 个工具" in mcp_overview(meta, settings, servers)
    assert "1. docs · 已连接 · 1 个工具 · http http://127.0.0.1:9000/mcp" in listing
    assert "2. broken · 出错 · 0 个工具 · npx -y x · connection refused" in listing
    # one server, by name or by number
    assert "mcp__docs__search  Search the docs." in mcp_overview(meta, settings, servers, "docs")
    assert mcp_overview(meta, settings, servers, "1") == mcp_overview(meta, settings, servers, "DOCS")
    assert "错误：connection refused" in mcp_overview(meta, settings, servers, "2")
    own = mcp_overview(meta, settings, servers, "mrouteagent")
    assert "mcp__mrouteagent__submit_tasks  Run a batch of tasks." in own and own == mcp_overview(meta, settings, servers, "0")
    assert "可选：mrouteagent, docs, broken" in mcp_overview(meta, settings, servers, "nope")
    assert "没有配置下游 MCP 服务器" in mcp_overview(meta, settings, [])
