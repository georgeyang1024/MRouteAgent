"""execute_sql (ADR 0055): SQL on a SQLite file named by path, run like
shared_sql, nothing refused, the file never created nor its journal mode
changed, and the tool one of the common modify-and-execute tools."""

from __future__ import annotations

import random
import sqlite3

import pytest

from conftest import FakeLLM, add_model, sse
from mrouteagent.agent import Agent
from mrouteagent.defaults import DEFAULT_SYSTEM_PROMPT
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager
from mrouteagent.tools import MODIFY_EXEC_TOOLS, ToolContext, ToolError, builtin_tools
from mrouteagent.tools.sqlite import database_uri, execute_sql


def make_db(path, sql="CREATE TABLE t(a INTEGER NOT NULL, b TEXT); INSERT INTO t VALUES (1, 'one'), (2, 'two')"):
    conn = sqlite3.connect(str(path))
    conn.executescript(sql)
    conn.close()
    return path


def ctx(cwd) -> ToolContext:
    return ToolContext(cwd=str(cwd), settings={})


def test_the_uri_keeps_names_and_windows_paths_intact():
    assert database_uri("/data/a b/x#1?%.db") == "file:///data/a%20b/x%231%3F%25.db?mode=rw"
    assert database_uri("C:\\Users\\me\\x.db") == "file:///C:/Users/me/x.db?mode=rw"
    assert database_uri("\\\\server\\share\\x.db") == "file:////server/share/x.db?mode=rw"


async def test_runs_like_shared_sql_and_names_the_file(tmp_path):
    make_db(tmp_path / "app.db")
    out = await execute_sql({"path": "app.db", "sql": "SELECT b FROM t ORDER BY a; UPDATE t SET b = 'x' WHERE a = 2"},
                            ctx(tmp_path))
    assert out == f"Database: {tmp_path / 'app.db'}\n[1] 2 rows\nb\none\ntwo\n\n[2] OK, 1 row affected"
    assert (await execute_sql({"path": str(tmp_path / "app.db"), "sql": "SELECT a FROM t WHERE b = ?",
                               "params": ["x"]}, ctx("/"))).endswith("1 row\na\n2")
    assert (await execute_sql({"path": "app.db", "sql": "SELECT a FROM t WHERE b = :b", "params": {"b": "one"}},
                              ctx(tmp_path))).endswith("1 row\na\n1")
    with pytest.raises(ToolError, match="single statement"):
        await execute_sql({"path": "app.db", "sql": "SELECT 1; SELECT 2", "params": [1]}, ctx(tmp_path))


async def test_one_call_is_one_transaction(tmp_path):
    make_db(tmp_path / "app.db")
    with pytest.raises(ToolError, match=r"Statement 2 of 2 failed: NOT NULL.*rolled back"):
        await execute_sql({"path": "app.db", "sql": "DELETE FROM t; INSERT INTO t VALUES (NULL, 'z')"}, ctx(tmp_path))
    assert (await execute_sql({"path": "app.db", "sql": "SELECT COUNT(*) AS n FROM t"}, ctx(tmp_path))).endswith("n\n2")


async def test_a_missing_file_is_never_created(tmp_path):
    with pytest.raises(ToolError, match="File not found: .*nope.db"):
        await execute_sql({"path": "nope.db", "sql": "CREATE TABLE x(a)"}, ctx(tmp_path))
    assert not (tmp_path / "nope.db").exists()
    with pytest.raises(ToolError, match="is a directory"):
        await execute_sql({"path": ".", "sql": "SELECT 1"}, ctx(tmp_path))
    for bad in ("", "  ", ":memory:", None):
        with pytest.raises(ToolError):
            await execute_sql({"path": bad, "sql": "SELECT 1"}, ctx(tmp_path))
    with pytest.raises(ToolError, match="sql is required"):
        await execute_sql({"path": "nope.db", "sql": " "}, ctx(tmp_path))


async def test_sqlites_own_error_for_a_file_that_is_no_database(tmp_path):
    (tmp_path / "notes.txt").write_text("not a database at all, just some text " * 40)
    with pytest.raises(ToolError, match="file is not a database"):
        await execute_sql({"path": "notes.txt", "sql": "SELECT * FROM sqlite_master"}, ctx(tmp_path))
    assert (tmp_path / "notes.txt").read_text().startswith("not a database")


async def test_nothing_is_refused(tmp_path):
    make_db(tmp_path / "app.db")
    make_db(tmp_path / "other.db", "CREATE TABLE o(v); INSERT INTO o VALUES ('there')")
    out = await execute_sql({"path": "app.db", "sql": f"ATTACH '{tmp_path / 'other.db'}' AS other; "
                                                      "SELECT v FROM other.o; DETACH other"}, ctx(tmp_path))
    assert "[2] 1 row\nv\nthere" in out
    await execute_sql({"path": "app.db", "sql": f"VACUUM INTO '{tmp_path / 'copy.db'}'"}, ctx(tmp_path))
    assert (tmp_path / "copy.db").exists()
    # the service's own files open like any other (nothing in the prompt forbids them either)
    make_db(tmp_path / "memory.db", "CREATE TABLE memories(id INTEGER PRIMARY KEY)")
    assert (await execute_sql({"path": "memory.db", "sql": "SELECT COUNT(*) AS n FROM memories"},
                              ctx(tmp_path))).endswith("n\n0")


async def test_the_file_keeps_its_journal_mode(tmp_path):
    make_db(tmp_path / "app.db")
    await execute_sql({"path": "app.db", "sql": "INSERT INTO t VALUES (3, 'three')"}, ctx(tmp_path))
    conn = sqlite3.connect(str(tmp_path / "app.db"))
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    conn.close()
    assert not (tmp_path / "app.db-wal").exists()


async def test_odd_file_names(tmp_path):
    name = "数据 #1%.db"
    make_db(tmp_path / name)
    assert (await execute_sql({"path": name, "sql": "SELECT COUNT(*) AS n FROM t"}, ctx(tmp_path))).endswith("n\n2")


def test_it_is_a_common_modify_and_execute_tool():
    assert "execute_sql" in MODIFY_EXEC_TOOLS and "execute_sql" in [t.name for t in builtin_tools({})]
    assert "\n- Query or change a SQLite database file with execute_sql.\n" in DEFAULT_SYSTEM_PROMPT


async def test_the_tool_follows_the_modify_exec_switch_not_memory(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("ok")]})
    tm = TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))
    await tm.start()
    names = lambda r: [t["function"]["name"] for t in r["tools"]]
    chat = tm.create_session(str(tmp_path))
    set_option = lambda key, on: tm.agent.db.execute(
        f"UPDATE sessions SET options = json_set(options, '$.{key}', json(?)) WHERE id = ?",
        ("true" if on else "false", chat))
    # on by default; the memory switch off leaves it
    db.set_setting("task_memory", False)
    set_option("memory", False)
    await tm.wait(tm.send(chat, "hi"), 5)
    await tm.wait(tm.submit("a task", str(tmp_path)), 5)
    for request in fake.requests:
        assert "execute_sql" in names(request) and "shared_sql" not in names(request)
    # modify-and-execute off takes it away with write and edit
    db.set_setting("task_modify_exec", False)
    set_option("modify_exec", False)
    await tm.wait(tm.send(chat, "again"), 5)
    await tm.wait(tm.submit("another task", str(tmp_path)), 5)
    for request in fake.requests[2:]:
        assert not {"execute_sql", "write", "edit"} & set(names(request)) and "read" in names(request)
    await tm.stop()
