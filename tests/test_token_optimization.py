"""Tests for token-saving optimizations:
1. Batched observation masking (soft_trim_messages & _loop integration)
2. Cache-preserving prefix compaction & dedicated summary_model_id
3. Per-model cache_strategy (openai_key / anthropic / auto / off) & instruction snapshot stability
4. Deferred downstream MCP tool schema loading (load_mcp_tools)
5. Sentinel zero-token precheck probe (precheck_cmd)
"""

from __future__ import annotations

import json
import random
import sys
import time
from types import SimpleNamespace

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import assistant, llm
from mrouteagent.agent import Agent, soft_trim_messages
from mrouteagent.app import State, create_app
from mrouteagent.defaults import DEFAULT_SYSTEM_PROMPT
from mrouteagent.scheduler import Scheduler
from mrouteagent.tools.base import ToolContext


SUMMARY = (
    "## Goal\nFinish task.\n\n## Decisions\nnone\n\n## Progress\nDone step 1.\n\n"
    "## Blockers\nnone\n\n## Evidence\nchecked.\n\n## Files\na.py\n\n## To do\nWrap up."
)


def make_agent(db, fake: FakeLLM, downstream=None):
    return Agent(db, Scheduler(db, random.Random(0)), downstream, fake.client())


async def run_task(agent: Agent, cwd, instruction="do the work", mode="task", session_id="s1"):
    if agent.db.get_session(session_id) is None:
        source = "chat" if mode == "chat" else "mcp"
        agent.db.insert_session(session_id, str(cwd), source)
    agent.db.insert_task("t1", instruction, str(cwd), "", session_id, mode)
    events = []
    result = await agent.run(agent.db.get_task("t1"), lambda t, d: events.append((t, d)))
    return result, events


# -- 1. Observation Masking (Soft Trimming) ----------------------------------

def test_soft_trim_messages_folds_old_large_and_stale_reads():
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "start"}]
    # Create 9 tool call/result pairs: indices 0..2 are before the last 6 tool results.
    pairs = [
        ("c0", "read", {"path": "src/a.py"}, "line\n" * 150),  # 750 chars -> stale read (re-read at c7)
        ("c1", "bash", {"command": "pytest -vv"}, "x" * 3000 + "\nFull output: /tmp/run.log]"),  # oversized
        ("c2", "read", {"path": "src/small.py"}, "tiny"),  # small & not stale -> kept
        ("c3", "read", {"path": "src/b.py"}, "b" * 3000),  # recent (within last 6) -> kept
        ("c4", "read", {"path": "src/c.py"}, "c" * 3000),
        ("c5", "read", {"path": "src/d.py"}, "d" * 3000),
        ("c6", "read", {"path": "src/e.py"}, "e" * 3000),
        ("c7", "read", {"path": "src/a.py"}, "updated a"),
        ("c8", "read", {"path": "src/f.py"}, "f" * 3000),
    ]
    for cid, name, args, out in pairs:
        messages.append({
            "role": "assistant", "content": "",
            "tool_calls": [{"id": cid, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}],
        })
        messages.append({"role": "tool", "tool_call_id": cid, "content": out})

    original_c0 = messages[3]["content"]
    trimmed, count = soft_trim_messages(messages, keep_recent_tools=6)
    assert count == 2
    # Original list was not mutated
    assert messages[3]["content"] == original_c0
    tool_by_id = {m["tool_call_id"]: m["content"] for m in trimmed if m["role"] == "tool"}
    assert tool_by_id["c0"].startswith("[Trimmed stale read(src/a.py):")
    assert tool_by_id["c1"].startswith("[Trimmed bash(pytest -vv):")
    assert "/tmp/run.log" in tool_by_id["c1"]
    assert tool_by_id["c2"] == "tiny"
    # Last 6 tool results stay intact
    for cid in ("c3", "c4", "c5", "c6", "c7", "c8"):
        assert not tool_by_id[cid].startswith("[Trimmed ")


async def test_loop_soft_trims_to_avoid_llm_compaction(db, tmp_path):
    """When context crosses soft_trim_threshold with old bulky tool results,
    the loop folds them at zero LLM cost and avoids an LLM compaction."""
    big_file = tmp_path / "big.txt"
    big_file.write_text("alpha beta gamma delta\n" * 600, encoding="utf-8")  # ~13.8KB (~3500 tokens)
    small_file = tmp_path / "small.txt"
    small_file.write_text("ok\n", encoding="utf-8")

    # Window 12_000: soft_trim at 55% (6600), compaction at 85% (10200).
    add_model(db, "m", context_window=12_000)
    db.set_setting("soft_trim_threshold", 0.55)

    # Read big.txt twice early, then 6 small reads so the two big reads age past the recent-6 window.
    script = [
        sse(tool_calls=[{"name": "read", "arguments": {"path": "big.txt"}}],
            usage={"prompt_tokens": 2000, "completion_tokens": 50}),
        sse(tool_calls=[{"name": "read", "arguments": {"path": "big.txt"}}],
            usage={"prompt_tokens": 5500, "completion_tokens": 50}),
    ]
    for _ in range(6):
        script.append(sse(tool_calls=[{"name": "read", "arguments": {"path": "small.txt"}}],
                          usage={"prompt_tokens": 9000, "completion_tokens": 50}))
    script.append(sse("all done"))

    fake = FakeLLM({"m": script})
    result, events = await run_task(make_agent(db, fake), tmp_path)
    assert result == "all done"
    event_types = [t for t, _ in events]
    assert "soft_trim" in event_types
    assert "compaction" not in event_types
    trim_data = next(d for t, d in events if t == "soft_trim")
    assert trim_data["trimmed_count"] >= 2
    assert trim_data["after_tokens"] < trim_data["before_tokens"]
    # Final request actually sent trimmed placeholders to the LLM
    final_tools = [m["content"] for m in fake.requests[-1]["messages"] if m["role"] == "tool"]
    assert any(c.startswith("[Trimmed ") for c in final_tools)


# -- 2. Cache-Preserving Compaction & Dedicated Summary Model ----------------

async def test_prefix_compaction_preserves_cache_prefix(db, tmp_path):
    """With enough headroom in the context window, compaction appends the
    summary prompt to the live prefix (keeping system prompt + tools intact)."""
    add_model(db, "main", context_window=40_000)
    db.set_setting("compaction_threshold_chat", 0.5)
    db.set_setting("compaction_cache_reuse", True)
    db.set_setting("soft_trim_threshold", 0.0)

    fake = FakeLLM({"main": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo hi"}}],
            usage={"prompt_tokens": 21_000, "completion_tokens": 200}),
        sse(SUMMARY, usage={"prompt_tokens": 21_500, "completion_tokens": 120,
                            "prompt_tokens_details": {"cached_tokens": 20_000}}),
        sse("finished"),
    ]})
    result, events = await run_task(make_agent(db, fake), tmp_path, mode="chat")
    assert result == "finished"
    comp = [d for t, d in events if t == "compaction"]
    assert len(comp) == 1 and comp[0].get("cache_reused") is True
    # Request 1 (compaction) kept the exact system prompt & tools from request 0
    r0, r1 = fake.requests[0], fake.requests[1]
    assert r1["messages"][0] == r0["messages"][0]
    assert r1["tools"] == r0["tools"]
    assert "## Goal" in r1["messages"][-1]["content"]


async def test_prefix_compaction_falls_back_on_http_400_without_cooldown(db, tmp_path):
    """If prefix compaction gets HTTP 400 (e.g. provider context limit), it falls
    back cleanly to the truncated <work_log> request without cooling the model."""
    mid = add_model(db, "main", context_window=40_000)
    db.set_setting("compaction_threshold_chat", 0.5)
    db.set_setting("compaction_cache_reuse", True)
    db.set_setting("soft_trim_threshold", 0.0)

    fake = FakeLLM({"main": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo hi"}}],
            usage={"prompt_tokens": 21_000, "completion_tokens": 200}),
        httpx.Response(400, text="context too long"),
        sse(SUMMARY),
        sse("finished"),
    ]})
    result, events = await run_task(make_agent(db, fake), tmp_path, mode="chat")
    assert result == "finished"
    assert db.get_model(mid)["cooldown_until"] <= time.time()
    comp = [d for t, d in events if t == "compaction"]
    assert len(comp) == 1 and not comp[0].get("cache_reused")
    # Request 2 was the standalone <work_log> fallback (no tools)
    assert "tools" not in fake.requests[2]
    assert fake.requests[2]["messages"][0]["content"].startswith("You write progress summaries")


async def test_dedicated_summary_model_for_compaction_and_one_shot(db, tmp_path):
    """summary_model_id handles compaction without switching the main turn onto
    the cheap model, and is also preferred by one_shot (generate_conclusion)."""
    add_model(db, "smart", tier=1, context_window=10_000)
    cheap_id = add_model(db, "cheap", tier=9, context_window=32_000)
    db.set_setting("summary_model_id", cheap_id)
    db.set_setting("soft_trim_threshold", 0.0)

    fake = FakeLLM({
        "smart": [
            sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo hi"}}],
                usage={"prompt_tokens": 8600, "completion_tokens": 200}),
            sse("final from smart"),
        ],
        "cheap": [
            sse(SUMMARY),
            sse("## 结论\nok\n## 证据\nnone\n## 未完成部分\nnone"),
        ],
    })
    agent = make_agent(db, fake)
    result, events = await run_task(agent, tmp_path, mode="chat")
    assert result == "final from smart"
    assert [r["model"] for r in fake.requests] == ["smart", "cheap", "smart"]
    comp = [d for t, d in events if t == "compaction"]
    assert len(comp) == 1 and comp[0]["model"] == "fake/cheap"

    # one_shot (generate_conclusion) also picks summary_model_id
    out = await agent.one_shot({"id": "t1"}, lambda _t, _d: None, "summarize",
                               start_label="fake/smart", deadline_s=10)
    assert "## 结论" in out
    assert fake.requests[-1]["model"] == "cheap"


# -- 3. Prompt Cache Strategy & Instruction Snapshot Stability ---------------

def test_resolve_cache_strategy_modes():
    assert llm.resolve_cache_strategy({"base_url": "https://api.openai.com/v1", "model": "gpt-5"}) == "openai_key"
    assert llm.resolve_cache_strategy({"base_url": "https://api.anthropic.com/v1", "model": "claude-sonnet"}) == "anthropic"
    assert llm.resolve_cache_strategy({"base_url": "https://openrouter.ai/api/v1", "model": "anthropic/claude-3.7"}) == "anthropic"
    assert llm.resolve_cache_strategy({"base_url": "https://openrouter.ai/api/v1", "model": "openai/gpt-4o"}) == "off"
    assert llm.resolve_cache_strategy({"base_url": "http://127.0.0.1:8000/v1", "model": "qwen"}) == "off"
    assert llm.resolve_cache_strategy({"base_url": "http://127.0.0.1:8000/v1", "model": "x", "cache_strategy": "anthropic"}) == "anthropic"
    assert llm.resolve_cache_strategy({"base_url": "https://api.openai.com/v1", "model": "gpt-5", "cache_strategy": "off"}) == "off"


async def test_llm_chat_applies_openai_key_and_anthropic_breakpoints():
    fake = FakeLLM({"claude": [sse("ok")], "gpt": [sse("ok")]})
    msgs = [
        {"role": "system", "content": "sys prompt"},
        {"role": "user", "content": "hello"},
    ]
    tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]

    await llm.chat(
        {"id": 1, "base_url": "http://fake/v1", "model": "claude", "cache_strategy": "anthropic"},
        msgs, tools, client=fake.client(), session_id="sess_123",
    )
    req_anth = fake.requests[0]
    assert "prompt_cache_key" not in req_anth
    assert req_anth["messages"][0]["content"] == [
        {"type": "text", "text": "sys prompt", "cache_control": {"type": "ephemeral"}}
    ]
    assert req_anth["messages"][1]["content"] == [
        {"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}}
    ]
    assert req_anth["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    # Original input was not mutated
    assert isinstance(msgs[0]["content"], str) and "cache_control" not in tools[0]

    await llm.chat(
        {"id": 2, "base_url": "http://fake/v1", "model": "gpt", "cache_strategy": "openai_key"},
        msgs, tools, client=fake.client(), session_id="sess_456",
    )
    req_oai = fake.requests[1]
    assert req_oai["prompt_cache_key"] == "sess_456"
    assert isinstance(req_oai["messages"][0]["content"], str)


def test_date_placed_at_end_of_environment_and_instructions_cached_per_started_session(db, tmp_path):
    assert DEFAULT_SYSTEM_PROMPT.index("{vision}") < DEFAULT_SYSTEM_PROMPT.index("Date: {date}")
    assert DEFAULT_SYSTEM_PROMPT.index("Date: {date}") < DEFAULT_SYSTEM_PROMPT.index("</environment>")

    (tmp_path / ".git").mkdir()
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("RULE V1", encoding="utf-8")

    db.insert_session("s_ins", str(tmp_path), "chat")
    agent = Agent(db, Scheduler(db, random.Random(0)))
    try:
        session = db.get_session("s_ins")
        p1 = agent.session_system_prompt(session, "chat", str(tmp_path), ["read"], {})
        assert "RULE V1" in p1
        # Mark session as started (has history) -> modifying AGENTS.md must not break warm cache
        db.update_session("s_ins", messages=json.dumps([{"role": "user", "content": "hi"}]))
        agents_md.write_text("RULE V2", encoding="utf-8")
        session = db.get_session("s_ins")
        p2 = agent.session_system_prompt(session, "chat", str(tmp_path), ["read"], {})
        assert "RULE V1" in p2 and "RULE V2" not in p2
        # Refreshing on compaction picks up V2
        agent.refresh_session_prompt(session, "chat", ["read"])
        p3 = agent.session_system_prompt(session, "chat", str(tmp_path), ["read"], {})
        assert "RULE V2" in p3
    finally:
        agent.memory.close()


# -- 4. Deferred Downstream MCP Tool Loading ---------------------------------

class _FakeDownstream:
    def __init__(self, count: int):
        self.calls: list[tuple[str, dict]] = []
        self._tools = []
        for i in range(count):
            srv = "alpha" if i < count // 2 else "beta"
            orig = f"op_{i}"
            name = f"mcp__{srv}__{orig}"
            schema = {
                "type": "function",
                "function": {
                    "name": name,
                    "description": f"Operation {i} on server {srv}.",
                    "parameters": {"type": "object", "properties": {"x": {"type": "string"}}},
                },
            }
            self._tools.append((name, schema, SimpleNamespace(name=srv), orig))

    def tools(self):
        return list(self._tools)

    async def call(self, conn, original, args):
        self.calls.append((f"{conn.name}.{original}", args))
        return f"ran {conn.name}.{original}({args})", False


async def test_deferred_mcp_tools_load_on_demand_and_persist(db, tmp_path):
    add_model(db, "m", context_window=64_000)
    db.set_setting("mcp_defer_threshold", 4)
    downstream = _FakeDownstream(10)

    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "load_mcp_tools", "arguments": {"names": ["mcp__alpha__op_1"]}}]),
        sse(tool_calls=[{"name": "mcp__alpha__op_1", "arguments": {"x": "42"}}]),
        sse("done using mcp"),
    ]})
    agent = make_agent(db, fake, downstream=downstream)
    result, _ = await run_task(agent, tmp_path, mode="chat", session_id="s_mcp")
    assert result == "done using mcp"

    # Step 1: none of the 10 MCP tools were eagerly sent; load_mcp_tools and catalog were sent
    step1_tools = [t["function"]["name"] for t in fake.requests[0]["tools"]]
    assert "load_mcp_tools" in step1_tools
    assert not any(n.startswith("mcp__alpha__") or n.startswith("mcp__beta__") for n in step1_tools)
    assert "<mcp_tools_available>" in fake.requests[0]["messages"][0]["content"]
    assert "mcp__alpha__op_1" in fake.requests[0]["messages"][0]["content"]

    # Step 2: mcp__alpha__op_1 schema is now loaded and callable
    step2_tools = [t["function"]["name"] for t in fake.requests[1]["tools"]]
    assert "mcp__alpha__op_1" in step2_tools
    assert "mcp__beta__op_9" not in step2_tools
    assert downstream.calls == [("alpha.op_1", {"x": "42"})]

    # Persisted in session options for follow-up turns
    opts = json.loads(db.get_session("s_mcp")["options"])
    assert opts["_loaded_mcp_tools"] == ["mcp__alpha__op_1"]


# -- 5. Sentinel Zero-Token Precheck Probe -----------------------------------

def test_run_precheck_behaviors(tmp_path):
    # Silent exit 0 -> do not wake LLM
    wake, out = assistant.run_precheck(f"{sys.executable} -c 'pass'", tmp_path, 5)
    assert wake is False and out == ""

    # Exit 0 with output -> wake LLM with output attached
    wake, out = assistant.run_precheck(f"{sys.executable} -c 'print(\"alert: disk 95%\")'", tmp_path, 5)
    assert wake is True and 'exit_code="0"' in out and "alert: disk 95%" in out

    # Non-zero exit -> wake LLM even with empty output
    wake, out = assistant.run_precheck(f"{sys.executable} -c 'import sys; sys.exit(2)'", tmp_path, 5)
    assert wake is True and 'exit_code="2"' in out


def test_sentinel_precheck_skips_llm_on_silent_probe_and_wakes_on_output(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("handled alert")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as client:
        # Configure two inspection items: one silent (skip), one emitting output (wake)
        r = client.put("/api/assistant", json={
            "assistant_enabled": True,
            "assistant_patrol_s": 60,
            "assistant_active_start": "",
            "assistant_active_end": "",
            "assistant_idle_mode": "<mode>idle</mode>",
            "assistant_input_mode": "<mode>input</mode>",
            "assistant_inspection_items": [
                {"text": "silent check", "enabled": True,
                 "precheck_cmd": f"{sys.executable} -c 'pass'", "precheck_timeout_s": 10},
                {"text": "loud check", "enabled": True,
                 "precheck_cmd": f"{sys.executable} -c 'print(\"new error\")'", "precheck_timeout_s": 10},
            ],
        })
        assert r.status_code == 200, r.text
        # Trigger patrol immediately
        state.assistant._last_trigger = time.monotonic() - 120
        client.portal.call(state.assistant.tick)
        # Wait briefly for the single woken task to finish
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not fake.requests:
            time.sleep(0.05)
        assert len(fake.requests) == 1
        assert state.assistant._precheck_skipped == 1
        user_msg = fake.requests[0]["messages"][-1]["content"]
        assert "loud check" in user_msg and "new error" in user_msg
        assert "silent check" not in user_msg


# -- 6. API Settings & Model Cache Strategy Validation -----------------------

def test_api_token_optimization_settings_and_cache_strategy(tmp_path):
    state = State(tmp_path / "data.db")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as client:
        pid = client.post("/api/providers", json={"name": "p", "base_url": "http://fake/v1"}).json()["id"]
        bad = client.post("/api/models", json={
            "provider_id": pid, "model": "m1", "context_window": 32000, "cache_strategy": "invalid",
        })
        assert bad.status_code == 400
        mid = client.post("/api/models", json={
            "provider_id": pid, "model": "m1", "context_window": 32000, "cache_strategy": "anthropic",
        }).json()["id"]
        models = client.get("/api/models").json()
        assert models[0]["cache_strategy"] == "anthropic"

        r = client.put("/api/settings", json={
            "soft_trim_threshold": 0.6,
            "compaction_cache_reuse": False,
            "summary_model_id": mid,
            "mcp_defer_threshold": 8,
        })
        assert r.status_code == 200, r.text
        got = client.get("/api/settings").json()
        assert got["soft_trim_threshold"] == 0.6
        assert got["compaction_cache_reuse"] is False
        assert got["summary_model_id"] == mid
        assert got["mcp_defer_threshold"] == 8

        assert client.put("/api/settings", json={"soft_trim_threshold": 0.95}).status_code == 400
        assert client.put("/api/settings", json={"summary_model_id": 99999}).status_code == 400
        assert client.put("/api/settings", json={"mcp_defer_threshold": -1}).status_code == 400
