"""Memory (ADR 0054): the one memory DB with its entries, the three memory tools,
the memory switch, the prompt sections and the panel API."""

import random

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent, system_prompt
from mrouteagent.app import State, create_app
from mrouteagent.memory import (FOLDER_MAX, Memory, MemoryInputError, TOOL_NAMES,
                            expand_cjk_words, format_entry, memory_tools, split_query_words)
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager
from mrouteagent.tools.base import ToolContext, ToolError


@pytest.fixture
def mem(tmp_path):
    m = Memory(str(tmp_path / "data.db"))
    yield m
    m.close()


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


def ctx(cwd, session_id=None):
    return ToolContext(cwd=cwd, settings={}, task={"session_id": session_id} if session_id else {})


# -- the memory DB (notes table removed) ------------------------------------------------
def test_only_the_memory_db_is_created(tmp_path, mem):
    assert mem.memory_path == tmp_path / "memory.db" and mem.memory_path.exists()
    info = mem.info()
    assert set(info) == {"memory_db"} and info["memory_db"]["bytes"] > 0
    # the notes table is gone; only memories and its indexes exist
    tables = {r[0] for r in mem._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "memories" in tables and "notes" not in tables
    assert "memories_fts" in tables and "memories_kw" in tables


# -- the memory entries ----------------------------------------------------------------
def test_create_update_delete_keep_the_writing_session(mem):
    e = mem.create("用户习惯用 uv 管理 Python 依赖", "uv 包管理 依赖管理 python", "mrouteagent", "sess_a")
    assert (e["folder_name"], e["session_id"]) == ("mrouteagent", "sess_a")
    later = mem.update(e["id"], content="用户用 uv，不用 pip")
    assert later["content"] == "用户用 uv，不用 pip" and later["keywords"] == e["keywords"]
    assert later["session_id"] == "sess_a"  # the session that wrote it stays
    assert later["updated_at"] >= e["updated_at"]
    assert mem.update(e["id"], folder_name="")["folder_name"] is None  # "" makes it general
    # a full path, an easy slip, still files the entry under its folder
    assert mem.update(e["id"], folder_name="D:\\work\\mrouteagent\\")["folder_name"] == "mrouteagent"
    assert mem.update(e["id"], folder_name="/home/me/mrouteagent")["folder_name"] == "mrouteagent"
    assert mem.delete([e["id"], 999]) == [e["id"]]
    assert mem.get(e["id"]) is None


def test_entry_limits(mem):
    with pytest.raises(MemoryInputError, match="content"):
        mem.create("  ", "keywords here")
    with pytest.raises(MemoryInputError, match="keywords"):
        mem.create("fact", "   ")
    with pytest.raises(MemoryInputError, match="2000"):
        mem.create("字" * 2001, "keywords here")
    with pytest.raises(MemoryInputError, match="200"):
        mem.create("fact", "k" * 201)
    assert mem.create("字" * 2000, "k" * 200)["id"]
    with pytest.raises(MemoryInputError, match="No memory entry"):
        mem.update(12345, content="x")
    with pytest.raises(MemoryInputError, match="Nothing to change"):
        mem.update(1)


def test_long_words_search_content_and_keywords_by_trigram(mem):
    mem.create("提示词缓存在系统提示词变化时失效", "提示词缓存 prompt cache 缓存失效")
    total, items = mem.search("词缓存")  # a substring of three characters matches
    assert total == 1 and items[0]["content"].startswith("提示词缓存")
    assert mem.search("系统提示")[0] == 1  # in the content alone
    assert mem.search("CACHE")[0] == 1  # case-insensitive


def test_short_words_search_the_keywords_only(mem):
    zh = mem.create("提示词缓存在系统提示词变化时失效", "提示词缓存 prompt cache 缓存失效")
    en = mem.create("said again, see the email", "AI助手 UI-kit user_id 100%")
    found = lambda q: [i["id"] for i in mem.search(q)[1]]
    # any length: two characters and one, as a substring of the keywords
    assert found("缓存") == [zh["id"]] and found("存") == [zh["id"]]
    # in the content alone a short word finds nothing
    assert found("系统") == [] and found("统") == []
    # letters and digits match as a whole word, ignoring case: AI is in AI助手 and not in said
    assert found("AI") == found("ai") == found("UI") == found("id") == [en["id"]]
    assert found("il") == [] and found("us") == []
    assert mem.create("only in content: AI", "other words")["id"] not in found("AI")
    # LIKE's own wildcards are plain characters here
    assert found("%") == [en["id"]] and found("_") == [en["id"]]


def test_the_whole_word_index_follows_updates_and_deletes(mem):
    e = mem.create("note", "nw words")
    assert mem.search("nw")[0] == 1
    mem.update(e["id"], keywords="moved on")
    assert mem.search("nw")[0] == 0
    mem.update(e["id"], keywords="nw back")
    assert mem.search("nw")[0] == 1
    mem.delete([e["id"]])
    assert mem.search("nw")[0] == 0


def test_an_existing_database_gets_the_whole_word_index(tmp_path):
    """A database from before the index upgrades in place: its entries become
    searchable by short words once the service restarts."""
    m = Memory(str(tmp_path / "data.db"))
    e = m.create("legacy note", "nw legacy")
    conn = m._conn
    conn.executescript("""
        DROP TRIGGER IF EXISTS memories_ai;
        DROP TRIGGER IF EXISTS memories_ad;
        DROP TRIGGER IF EXISTS memories_au;
        DROP TABLE IF EXISTS memories_kw;
        CREATE TRIGGER memories_ai AFTER INSERT ON memories BEGIN
          INSERT INTO memories_fts(rowid, content, keywords) VALUES (new.id, new.content, new.keywords);
        END;
    """)  # the old trigger bodies: memories_fts only, no whole-word index
    conn.execute("INSERT INTO memories(content, keywords, created_at, updated_at) "
                 "VALUES('another', 'unrelated', 1, 2)")
    conn.close()
    m.close()
    again = Memory(str(tmp_path / "data.db"))
    assert [i["id"] for i in again.search("nw")[1]] == [e["id"]]
    assert again.search("moved")[0] == 0  # the other entry is indexed too
    again.close()


def test_search_words_are_alternatives_ranked_by_bm25(mem):
    a = mem.create("部署到 Mac 用 launchd", "部署 deploy macOS launchd")
    b = mem.create("Windows 上用计划任务启动服务", "Windows 计划任务 startup")
    c = mem.create("顺带提一句 deploy 这个词", "unrelated words")
    total, items = mem.search("deploy Windows")
    assert total == 3  # any word may match
    ids = [i["id"] for i in items]
    assert set(ids) == {a["id"], b["id"], c["id"]}
    # keywords weigh double: a match in the keywords ranks above one in the content alone
    assert ids.index(a["id"]) < ids.index(c["id"])


def test_entries_hitting_more_words_come_first(mem):
    both = mem.create("记忆和数据库", "记忆 数据库")
    heavy = mem.create("数据库 数据库 数据库", "数据库 数据库存储")
    short_only = mem.create("部署说明", "部署")
    long_only = mem.create("deploy notes", "deploy")
    newer_short = mem.create("另一条记忆", "记忆")
    found = lambda q: [i["id"] for i in mem.search(q)[1]]
    # two words hit beat one, however well the one matches
    assert found("记忆 数据库")[0] == both["id"]
    # one word each: a scored (trigram) hit before a short-word hit, which has no bm25 score
    assert found("部署 deploy") == [long_only["id"], short_only["id"]]
    # short words only: the same hits, newest first
    assert found("记忆") == [newer_short["id"], both["id"]]
    assert mem.search("记忆 数据库")[0] == 3 and heavy["id"] in found("记忆 数据库")


def test_search_without_query_filters_newest_first(mem):
    one = mem.create("first fact", "alpha keyword", "proj", "s1")
    two = mem.create("second fact", "beta keyword", "proj", "s2")
    three = mem.create("general fact", "gamma keyword", None, "s1")
    assert [i["id"] for i in mem.search()[1]] == [three["id"], two["id"], one["id"]]
    assert [i["id"] for i in mem.search(folder_name="proj")[1]] == [two["id"], one["id"]]
    assert [i["id"] for i in mem.search(folder_name="PROJ")[1]] == [two["id"], one["id"]]  # case aside
    assert [i["id"] for i in mem.search(session_id="s1")[1]] == [three["id"], one["id"]]
    total, page = mem.search(limit=1, offset=1)
    assert total == 3 and [i["id"] for i in page] == [two["id"]]
    mem.create("fourth fact", "delta keyword", "Proj")
    assert mem.folder_names() == ["proj"]  # once, case aside
    # quotes and operators in a word are searched as text, never FTS syntax
    assert mem.search('"alpha') == (0, [])
    assert mem.search("alpha AND NOT")[0] == 1


# -- the tools ---------------------------------------------------------------------------
def test_the_tool_names_and_schemas(mem):
    tools = {t.name: t for t in memory_tools(mem)}
    assert TOOL_NAMES == ("memory_search", "write_memory", "memory_delete", "write_guidance")
    assert set(tools) == set(TOOL_NAMES)
    assert set(tools["write_memory"].parameters["properties"]) == {"id", "content", "keywords", "folder_name"}
    # a new entry needs content + keywords; an update only needs an id (partial fields)
    assert tools["write_memory"].parameters["anyOf"] == [
        {"required": ["content", "keywords"]}, {"required": ["id"]},
    ]
    assert set(tools["write_guidance"].parameters["properties"]) == {"text"}
    for t in tools.values():  # the tool descriptions name only these tools
        assert "execute_sql" not in t.description


async def test_write_memory_creates_or_updates_partially(mem):
    tool = next(t for t in memory_tools(mem) if t.name == "write_memory")
    assert await tool.handler({"content": "fact", "keywords": "kw one", "folder_name": "mrouteagent"},
                              ctx("/w/mrouteagent", "s_x")) == "Created memory entry #1."
    e = mem.get(1)
    assert (e["session_id"], e["folder_name"]) == ("s_x", "mrouteagent")
    assert await tool.handler({"id": 1, "keywords": "kw two"}, ctx("/w/mrouteagent", "s_x")) \
        == "Updated memory entry #1."
    e = mem.get(1)
    assert e["keywords"] == "kw two" and e["content"] == "fact" and e["session_id"] == "s_x"  # partial
    assert await tool.handler({"id": 1, "folder_name": ""}, ctx("/w/mrouteagent", "s_x")) == "Updated memory entry #1."
    assert mem.get(1)["folder_name"] is None  # "" makes it general
    with pytest.raises(ToolError, match="content must not be empty"):
        await tool.handler({"keywords": "kw"}, ctx("/w/mrouteagent", "s_x"))
    with pytest.raises(ToolError, match="No memory entry"):
        await tool.handler({"id": 99, "content": "x"}, ctx("/w/mrouteagent", "s_x"))
    with pytest.raises(ToolError, match="Nothing to change"):
        await tool.handler({"id": 1}, ctx("/w/mrouteagent", "s_x"))


async def test_write_memory_still_requires_keywords_on_create(mem):
    # glm-5.3-flash sent only content + folder_name 34 times across two turns and
    # failed each time; keywords stay mandatory — no deriving them from content.
    tool = next(t for t in memory_tools(mem) if t.name == "write_memory")
    with pytest.raises(ToolError, match="keywords must not be empty"):
        await tool.handler({"content": "用户用 uv 管理依赖，不用 pip", "folder_name": "repo"},
                           ctx("/w/repo", "s_x"))
    assert mem.get(1) is None


def test_format_entry(mem):
    e = mem.create("the body", "keywords here", "mrouteagent", "sess")
    text = format_entry(e)
    assert text.startswith(f"#{e['id']} · folder: mrouteagent · session: sess · updated: ")
    assert text.endswith("\nkeywords: keywords here\nthe body")
    assert "(general)" in format_entry({**e, "folder_name": None})


# -- the switch, the tools and the prompt --------------------------------------------------
async def test_memory_tools_follow_the_switches(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = manager(db, fake)
    await tm.start()
    chat = tm.create_session(str(tmp_path))
    await tm.wait(tm.send(chat, "hi"), 5)
    await tm.wait(tm.submit("a task", str(tmp_path)), 5)
    names = lambda r: [t["function"]["name"] for t in r["tools"]]
    tools = list(TOOL_NAMES)
    for request, sid in zip(fake.requests, [chat, None]):
        assert all(n in names(request) for n in tools)  # on by default, for chats and tasks
        prompt = request["messages"][0]["content"]
        assert "<memory>" in prompt and prompt.index("<memory>") < prompt.index("</environment>")
        if sid:  # next to the working directory (ADR 0054)
            assert f"Working directory: {tmp_path}\nSession ID: {sid}\n" in prompt
    # each off: neither the tools nor the section
    db.set_setting("task_memory", False)
    tm.agent.db.execute("UPDATE sessions SET options = json_set(options, '$.memory', json('false')) WHERE id = ?", (chat,))
    db.mark_prompt_snapshot_stale(chat)  # the API marks the snapshot when switches are saved (ADR 0110)
    await tm.wait(tm.send(chat, "again"), 5)
    await tm.wait(tm.submit("another task", str(tmp_path)), 5)
    for request in fake.requests[2:]:
        assert not set(tools) & set(names(request)) and "<memory>" not in request["messages"][0]["content"]
        assert "Session ID: " in request["messages"][0]["content"]  # an environment fact, switch or not
    await tm.stop()


async def test_a_turn_uses_write_memory_to_create_and_update(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "write_memory", "arguments": {
            "content": "这个仓库的测试用 pytest -q 跑", "keywords": "pytest 测试命令 test py", "folder_name": "repo"}}]),
        sse(tool_calls=[{"name": "write_memory", "arguments": {"id": 1, "keywords": "pytest 测试命令 -q"}}]),
        sse(tool_calls=[{"name": "memory_search", "arguments": {"query": "pytest"}}]),
        sse("done"),
    ]})
    tm = manager(db, fake)
    await tm.start()
    chat = tm.create_session(str(tmp_path))
    done = await tm.wait(tm.send(chat, "remember it"), 5)
    assert done["status"] == "succeeded"
    entry = tm.agent.memory.search("pytest")[1][0]
    assert (entry["session_id"], entry["folder_name"]) == (chat, "repo")
    assert entry["keywords"] == "pytest 测试命令 -q" and "pytest -q 跑" in entry["content"]  # partial update
    results = [m["content"] for m in fake.requests[-1]["messages"] if m["role"] == "tool"]
    assert results[0] == "Created memory entry #1."
    assert results[1] == "Updated memory entry #1."
    assert results[2].startswith("1 entry match") and "pytest -q" in results[2]  # py: a short keyword, found
    await tm.stop()


def test_the_memory_section_covers_entries(db, tmp_path):
    prompt = system_prompt(db, "chat", str(tmp_path), ["read", "write_memory", "memory_search"], {},
                           "handoff-session")
    assert "write_memory" in prompt
    assert "A new entry needs `content` and `keywords`" in prompt  # keywords are mandatory
    assert "handoff session id" not in prompt


def test_the_delegation_section_talks_about_the_prompt(db, tmp_path):
    prompt = system_prompt(db, "chat", str(tmp_path),
                           ["read", "write_memory", "memory_search", "mcp__mrouteagent__submit_tasks"], {},
                           "parent-session")
    assert "independent agent" in prompt  # the delegation text still exists
    assert "handoff session id" not in prompt


def test_the_prompts_no_longer_name_the_shared_db_or_the_split_tools(db, tmp_path):
    prompts = [
        system_prompt(db, "chat", str(tmp_path), ["read", "write_memory", "memory_search",
                                                  "mcp__mrouteagent__submit_tasks"], {}, "parent"),
        system_prompt(db, "task", str(tmp_path), ["read", "write_memory", "memory_search"], {}, "task-session"),
    ]
    for prompt in prompts:
        for old in ("shared_sql", "ctx_<folder>", "memory_create", "memory_update", "shared.db",
                    "handoff session id"):
            assert old not in prompt


def test_the_memory_section_tells_the_model_to_record_stated_preferences(db, tmp_path):
    prompt = system_prompt(db, "chat", str(tmp_path), ["read", "memory_search"], {}, "pref-session")
    assert "these six situations" in prompt
    assert "the user stated a preference outright" in prompt
    assert "never a preference inferred from one request" in prompt
    assert "a user corrected the AI" in prompt and "a member corrected" not in prompt


def test_an_old_template_gets_the_memory_and_session_variables(db, tmp_path):
    db.set_setting("system_prompt", "Rules.\n\n{mode}\n\n<environment>\nWorking directory: {cwd}\n{scratch}\n"
                                    "{vision}\n</environment>\n")
    prompt = system_prompt(db, "chat", "/w", ["read", "memory_search"], {}, "sess_x")
    assert "<memory>" in prompt and prompt.index("</memory>") < prompt.index("</environment>")
    assert "Working directory: /w\nSession ID: sess_x\n" in prompt  # inserted next to the working directory
    without = system_prompt(db, "chat", "/w", ["read"], {}, "sess_x")
    assert "<memory>" not in without and "{memory}" not in without and "Session ID: sess_x" in without
    db.set_setting("mode_prompt_memory", "<memory>custom {session_id}</memory>")
    assert "<memory>custom sess_x</memory>" in system_prompt(db, "chat", "/w", ["memory_search"], {}, "sess_x")


# -- the panel API -----------------------------------------------------------------------
@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_api_memory_entries(client, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work), "title": "talk"}).json()["id"]
    assert client.get(f"/api/sessions/{sid}").json()["options"]["memory"] is True  # on by default
    client.state.agent.memory.create("written in a chat", "chat keyword", "work", sid)

    made = client.post("/api/memory/entries", json={"content": "面板新建", "keywords": "面板新建 panel", "folder_name": ""})
    assert made.status_code == 200
    e = made.json()
    assert e["session_id"] is None and e["folder_name"] is None and e["session_exists"] is False

    got = client.get("/api/memory/entries").json()
    assert got["total"] == 2 and got["folder_names"] == ["work"]
    chat_entry = next(i for i in got["items"] if i["session_id"] == sid)
    assert chat_entry["session_exists"] and chat_entry["session_title"] == "talk"
    assert chat_entry["session_source"] == "chat" and chat_entry["task_id"] is None
    assert client.get("/api/memory/entries", params={"q": "面板"}).json()["total"] == 1  # a short word, in the keywords
    assert client.get("/api/memory/entries", params={"q": "panel"}).json()["total"] == 1
    assert client.get("/api/memory/entries", params={"folder_name": "work"}).json()["total"] == 1

    changed = client.put(f"/api/memory/entries/{e['id']}", json={"content": "改过", "keywords": "改过的 edited"}).json()
    assert changed["content"] == "改过" and changed["keywords"] == "改过的 edited"
    assert client.put("/api/memory/entries/999", json={"content": "x"}).status_code == 404
    assert client.post("/api/memory/entries", json={"content": "x", "keywords": ""}).status_code == 400

    # a deleted session keeps its entries, which say so
    client.delete(f"/api/sessions/{sid}")
    gone = next(i for i in client.get("/api/memory/entries").json()["items"] if i["session_id"] == sid)
    assert gone["session_exists"] is False

    assert client.post("/api/memory/entries/delete", json={"ids": [e["id"], 777]}).json() == {"deleted": 1}
    info = client.get("/api/memory/info").json()
    assert set(info) == {"memory_db"} and info["memory_db"]["bytes"] > 0


def test_a_hard_deleted_session_loses_its_entries_and_a_soft_deleted_one_keeps_them(client, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work), "title": "gone"}).json()["id"]
    sid2 = client.post("/api/sessions", json={"cwd": str(work), "title": "other"}).json()["id"]
    mem = client.state.agent.memory
    mem.create("a durable fact", "durable fact", "w", sid)
    other = mem.create("someone else's fact", "durable fact", "w", sid2)
    # soft delete into the recycle bin: the entries stay
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    entries = client.get("/api/memory/entries", params={"q": "durable"}).json()["items"]
    found = next(i for i in entries if i["session_id"] == sid)
    assert found["session_exists"] is False
    # hard delete from the bin: the entries remain but with session_exists=false
    assert client.delete(f"/api/trash/{sid}").status_code == 200
    items = client.get("/api/memory/entries", params={"q": "durable"}).json()["items"]
    # both entries still exist, but the purged session's entry shows session_exists=false
    assert len(items) == 2
    for item in items:
        if item["session_id"] == sid:
            assert item["session_exists"] is False
        else:
            assert item["session_exists"] is True


def test_api_task_entries_link_to_their_task(client, tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    tid = client.post("/api/tasks", json={"instruction": "do it", "cwd": str(work)}).json()["id"]
    sid = client.state.db.one("SELECT session_id FROM tasks WHERE id = ?", (tid,))["session_id"]
    client.state.agent.memory.create("from a task", "task keyword", None, sid)
    item = client.get("/api/memory/entries").json()["items"][0]
    assert item["session_source"] != "chat" and item["task_id"] == tid


def test_api_settings_and_session_switch(client, tmp_path):
    s = client.get("/api/settings").json()
    assert s["default_session_memory"] is True and s["task_memory"] is True and "memory" in s["mode_prompts"]
    client.put("/api/settings", json={"default_session_memory": False, "task_memory": False})
    s = client.get("/api/settings").json()
    assert s["default_session_memory"] is False and s["task_memory"] is False
    work = tmp_path / "w2"
    work.mkdir()
    assert client.get("/api/sessions/defaults").json()["memory"] is False
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    assert client.get(f"/api/sessions/{sid}").json()["options"]["memory"] is False
    client.put(f"/api/sessions/{sid}", json={"memory": True})
    assert client.get(f"/api/sessions/{sid}").json()["options"]["memory"] is True
    preview = client.get("/api/tasks/prompt-preview").json()  # task_memory is off now
    assert "<memory>" not in preview["system_prompt"]
    assert "{session_id}" in preview["variables"]  # an environment fact either way


# -- Two-stage CJK fallback and joint folder/general recall (ADR 0116) -------------------
def test_split_and_expand_cjk_words_preserve_ascii_and_balance_multi_word():
    # Stage 1 splits whitespace + Chinese full-width punctuation without breaking ASCII punctuation.
    assert split_query_words("127.0.0.1:8730 deploy") == ["127.0.0.1:8730", "deploy"]
    assert split_query_words("部署，代理；偏好") == ["部署", "代理", "偏好"]
    assert split_query_words("AI") == ["AI"]

    # Stage 2 does not expand short or pure-ASCII tokens.
    assert expand_cjk_words(["AI", "缓存", "词缓存", "deploy"]) == ["AI", "缓存", "词缓存", "deploy"]

    # Mixed CJK/ASCII tokens split on script boundaries.
    mixed = expand_cjk_words(["部署Docker代理"])
    assert mixed[0] == "部署Docker代理" and {"部署", "Docker", "代理"} <= set(mixed)

    # Multi-word queries preserve EVERY original token and distribute expansion budget fairly.
    multi = expand_cjk_words(["提示词缓存失效原因", "用户部署架构偏好"])
    assert multi[:2] == ["提示词缓存失效原因", "用户部署架构偏好"]
    assert any("部署" in w or "用户" in w for w in multi[2:])
    assert any("提示" in w or "缓存" in w for w in multi[2:])
    assert len(multi) <= 16


async def test_two_stage_cjk_fallback_preserves_exact_precision_and_rescues_zero_hits(mem):
    exact = mem.create("提示词缓存在系统提示词变化时失效", "提示词缓存 prompt cache")
    unrelated_cache = mem.create("Redis 缓存默认 TTL 设为 300 秒", "Redis 缓存 TTL")
    general = mem.create("服务部署偏好使用 Docker Compose 与反向代理", "部署 架构 偏好", folder_name=None)
    project = mem.create("该项目后端采用 FastAPI 架构与 SQLite", "架构 FastAPI", folder_name="MRouteAgent")
    other = mem.create("其他项目的无关记录", "架构 部署", folder_name="OtherRepo")

    # Stage 1 hit: exact 5-char Chinese query does NOT expand or pull in unrelated "Redis 缓存".
    total, items = mem.search("提示词缓存")
    assert total == 1 and [i["id"] for i in items] == [exact["id"]]
    assert unrelated_cache["id"] not in [i["id"] for i in items]

    # Stage 2 fallback (0 hits in Stage 1): unspaced Chinese and mixed CJK/ASCII queries are rescued.
    assert {i["id"] for i in mem.search("用户部署架构偏好")[1]} >= {general["id"], project["id"]}
    assert general["id"] in [i["id"] for i in mem.search("部署Docker代理")[1]]

    # Memory.search default (include_general=False) stays strict for the panel API.
    total_strict, items_strict = mem.search("部署架构", folder_name="MRouteAgent")
    assert total_strict == 1 and [i["id"] for i in items_strict] == [project["id"]]

    # Joint recall includes general entries and ranks exact folder ahead of general on equal relevance.
    total_joint, items_joint = mem.search("架构", folder_name="MRouteAgent", include_general=True)
    assert total_joint == 2 and [i["id"] for i in items_joint] == [project["id"], general["id"]]
    assert other["id"] not in [i["id"] for i in items_joint]

    # LLM memory_search tool uses joint recall and still converts invalid folder_name to ToolError.
    tool = next(t for t in memory_tools(mem) if t.name == "memory_search")
    joint_out = await tool.handler({"query": "用户部署架构偏好", "folder_name": "MRouteAgent"}, ctx("/w/MRouteAgent"))
    assert f"#{project['id']}" in joint_out and f"#{general['id']}" in joint_out and f"#{other['id']}" not in joint_out

    with pytest.raises(ToolError, match="folder_name"):
        await tool.handler({"query": "架构", "folder_name": "a" * (FOLDER_MAX + 1)}, ctx("/w/MRouteAgent"))
