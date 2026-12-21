"""Usage statistics: every successful model call is logged, and the numbers are
added up by date and by model - tokens and model calls - over /api/stats."""
import json
import sqlite3
import time

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent.app import State, create_app
from mrouteagent.db import Database

NUMBERS = ("prompt_tokens", "completion_tokens", "total_tokens", "calls", "gen_ms", "timed_tokens",
           "delivery_ms", "exchanges", "cost", "cached_tokens")


def test_cached_token_columns_migrate_without_changing_old_rows(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', cwd TEXT NOT NULL,
          source TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
          updated_at REAL NOT NULL);
        CREATE TABLE tasks (id TEXT PRIMARY KEY, session_id TEXT, mode TEXT NOT NULL DEFAULT 'task',
          instruction TEXT NOT NULL, cwd TEXT NOT NULL, caller TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
          created_at REAL NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE model_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,
          task_id TEXT, session_id TEXT, model TEXT NOT NULL, prompt_tokens INTEGER NOT NULL DEFAULT 0,
          completion_tokens INTEGER NOT NULL DEFAULT 0, gen_ms REAL NOT NULL DEFAULT 0);
        INSERT INTO tasks(id, session_id, instruction, cwd, status, created_at, prompt_tokens, completion_tokens)
          VALUES ('old', 's_old', 'old', '/tmp', 'succeeded', 1, 12, 3);
        INSERT INTO model_usage(ts, task_id, model, prompt_tokens, completion_tokens)
          VALUES (1, 'old', 'fake/m', 12, 3);
    """)
    conn.commit()
    conn.close()

    migrated = Database(path)
    assert migrated.one("SELECT cached_tokens FROM tasks WHERE id = 'old'")["cached_tokens"] == 0
    assert migrated.one("SELECT cached_tokens FROM model_usage WHERE task_id = 'old'")["cached_tokens"] == 0
    assert migrated.get_task("old")["prompt_tokens"] == 12
    migrated.close()


def test_every_successful_call_is_logged(db):
    add_model(db, "m")
    db.log_model_usage(1794172800.0, "rcpt_1", "s_1", "fake/m", 300, 40)
    db.log_model_usage(1794172801.0, "rcpt_1", "s_1", "fake/m", 200, 60)
    rows = db.all("SELECT * FROM model_usage ORDER BY id")
    assert len(rows) == 2
    assert rows[0]["model"] == "fake/m" and rows[0]["prompt_tokens"] == 300
    assert rows[0]["task_id"] == "rcpt_1" and rows[0]["session_id"] == "s_1"


def test_stats_group_by_date_and_model(db):
    day = time.strftime("%Y-%m-%d")
    ts = time.time()
    db.log_model_usage(ts, "rcpt_1", None, "fake/m", 1000, 100, gen_ms=4000)
    db.log_model_usage(ts, "rcpt_1", None, "fake/m", 500, 50, gen_ms=1000)
    db.log_model_usage(ts, "rcpt_2", None, "fake/n", 700, 70)
    assert db.stats() == [
        {"date": day, "model": "fake/m", "prompt_tokens": 1500, "completion_tokens": 150,
         "total_tokens": 1650, "calls": 2, "gen_ms": 5000, "timed_tokens": 150, "delivery_ms": None,
         "exchanges": 0, "cost": None, "cached_tokens": 0},
        {"date": day, "model": "fake/n", "prompt_tokens": 700, "completion_tokens": 70,
         "total_tokens": 770, "calls": 1, "gen_ms": 0, "timed_tokens": 0, "delivery_ms": None,
         "exchanges": 0, "cost": None, "cached_tokens": 0},
    ]
    # each group on its own carries only its key and the numbers
    assert db.stats(("date",)) == [{"date": day, "prompt_tokens": 2200, "completion_tokens": 220,
                                    "total_tokens": 2420, "calls": 3, "gen_ms": 5000,
                                    "timed_tokens": 150, "delivery_ms": None, "exchanges": 0,
                                    "cost": None, "cached_tokens": 0}]
    assert [r["model"] for r in db.stats(("model",))] == ["fake/m", "fake/n"]
    assert all(set(r) == {*group, *NUMBERS} for group in [("date",), ("model",), ("date", "model")]
               for r in [db.stats(group)[0]])


def test_cached_input_tokens_are_aggregated_and_clamped(db):
    """ADR 0131: stats rows and totals carry cached_tokens; each call is
    clamped to its prompt, and folded old task rows are clamped too."""
    day = time.strftime("%Y-%m-%d")
    ts = time.time()
    db.log_model_usage(ts, "rcpt_1", None, "fake/m", 1000, 100, cached_tokens=400)
    db.log_model_usage(ts, "rcpt_2", None, "fake/m", 500, 50, cached_tokens=900)  # clamped to 500
    db.execute(
        "INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds, "
        "prompt_tokens, completion_tokens, cached_tokens) VALUES('rcpt_old', 'old', '/x', 'succeeded', ?, ?, 2, 300, 30, 120)",
        (ts, '["fake/m"]'),
    )
    row = db.stats(("model",))[0]
    assert row["prompt_tokens"] == 1800 and row["cached_tokens"] == 1020
    assert row["total_tokens"] == 1980  # prompt+completion stays unchanged
    by_date = db.stats(("date",))[0]
    assert by_date["cached_tokens"] == 1020
    assert db.stats()[0]["cached_tokens"] == 1020


def test_stats_filter_by_model_and_date_range(db):
    today = time.strftime("%Y-%m-%d")
    db.log_model_usage(time.time(), "rcpt_1", None, "fake/m", 100, 10)
    db.log_model_usage(time.time() - 86400 * 3, "rcpt_2", None, "fake/n", 400, 40)
    assert [r["model"] for r in db.stats(model="fake/m")] == ["fake/m"]
    assert [r["model"] for r in db.stats(start=today)] == ["fake/m"]  # from that day on
    assert [r["model"] for r in db.stats(end=today)] == ["fake/n", "fake/m"]  # that day counts whole
    assert [r["model"] for r in db.stats(end=time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)))] == ["fake/n"]
    assert db.stats(start="1999-01-01", end="1999-01-02") == []
    with pytest.raises(ValueError):
        db.stats(start="not a date")


def test_tasks_without_logged_calls_are_folded_in(db):
    """Tasks that predate per-call logging still count, through their totals."""
    today = time.strftime("%Y-%m-%d")
    db.execute(
        "INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds, "
        "prompt_tokens, completion_tokens) VALUES('rcpt_old', 'old', '/x', 'succeeded', ?, ?, 3, 900, 90)",
        (time.time(), '["fake/m"]'),
    )
    assert db.stats() == [{"date": today, "model": "fake/m", "prompt_tokens": 900,
                           "completion_tokens": 90, "total_tokens": 990, "calls": 3,
                           "gen_ms": 0, "timed_tokens": 0, "delivery_ms": None, "exchanges": 0,
                           "cost": None, "cached_tokens": 0}]


def test_speed_ignores_tokens_without_a_logged_time(db):
    """Tokens folded in from tasks that never logged a generation time must not
    count toward the average speed - they have no time to divide by, so counting
    them flatters the model."""
    day = time.strftime("%Y-%m-%d")
    ts = time.time()
    db.log_model_usage(ts, "rcpt_1", None, "fake/m", 100, 100, gen_ms=10000)  # 10 tok/s
    db.execute(
        "INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds, "
        "prompt_tokens, completion_tokens) VALUES('rcpt_old', 'old', '/x', 'succeeded', ?, ?, 1, 900, 1000)",
        (ts, '["fake/m"]'),
    )
    row = db.stats()[0]
    assert row["completion_tokens"] == 1100 and row["gen_ms"] == 10000
    assert row["timed_tokens"] == 100  # only the measured ones
    # the speed reads 10 tok/s, not 1100 tok/s over the same 10 seconds
    assert row["timed_tokens"] * 1000 / row["gen_ms"] == 10


def test_a_task_that_never_reached_a_model_is_not_usage(db):
    """Withdrawn and queued tasks have no tokens and no rounds: an empty column
    in the charts is not what a statistic is for."""
    db.execute("INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds) "
               "VALUES('rcpt_q', 'queued', '/x', 'queued', ?, '[]', 0)", (time.time(),))
    assert db.stats() == []


def test_one_task_that_used_two_models_splits_its_totals(db):
    db.execute(
        "INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds, "
        "prompt_tokens, completion_tokens, gen_ms) VALUES('rcpt_two', 'two', '/x', 'succeeded', ?, ?, 3, 1000, 51, 1001)",
        (time.time(), '["fake/a", "fake/b"]'),
    )
    rows = db.stats()
    assert [(r["model"], r["prompt_tokens"], r["completion_tokens"], r["calls"]) for r in rows] == [
        ("fake/a", 500, 26, 2), ("fake/b", 500, 25, 1)]
    assert sum(r["total_tokens"] for r in rows) == 1051  # nothing lost in the split
    assert sum(r["gen_ms"] for r in rows) == 1001  # the generation time splits the same way
    assert sum(r["timed_tokens"] for r in rows) == 51  # so do the timed tokens


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi there", usage={"prompt_tokens": 300, "completion_tokens": 40})]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_api_stats_after_a_chat_turn(client, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "hello"})
    for _ in range(100):
        if client.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "succeeded":
            break
        time.sleep(0.05)
    today = time.strftime("%Y-%m-%d")
    stats = client.get("/api/stats").json()
    # the fake answers instantly, so the generation time is only a small real number
    assert 0 <= stats["total"]["gen_ms"] < 1000
    # and its one call is timed, so its tokens all count toward the speed
    assert stats["total"]["timed_tokens"] == 40
    # 面板发的一条消息、一个模型答完：算一次沟通（ADR 0063）
    assert {k: v for k, v in stats["total"].items() if k not in ("gen_ms", "timed_tokens")} == {
        "prompt_tokens": 300, "completion_tokens": 40, "total_tokens": 340, "calls": 1, "exchanges": 1,
        "cost": None, "cached_tokens": 0}  # the fake model has no price
    assert [{k: v for k, v in r.items() if k not in ("gen_ms", "timed_tokens", "delivery_ms")}
            for r in stats["items"]] == [
        {"date": today, "model": "fake/m", "prompt_tokens": 300,
         "completion_tokens": 40, "total_tokens": 340, "calls": 1, "exchanges": 1, "cost": None,
         "cached_tokens": 0}]
    assert stats["items"][0]["gen_ms"] == stats["total"]["gen_ms"]
    # the turn answered directly, with no tool call: no delivery is recorded (ADR 0052)
    assert stats["items"][0]["delivery_ms"] is None
    assert [r["date"] for r in stats["by_date"]] == [today]
    assert [r["model"] for r in stats["by_model"]] == ["fake/m"]
    assert client.get("/api/usage").json() == stats  # the same data under the other name


def test_api_stats_filters(client):
    today = time.strftime("%Y-%m-%d")
    client.state.db.log_model_usage(time.time(), "rcpt_x", None, "other/m", 5, 1)
    client.state.db.log_model_usage(time.time() - 86400 * 2, "rcpt_y", None, "other/m", 5, 1)
    assert [r["model"] for r in client.get("/api/stats?model=other/m").json()["by_model"]] == ["other/m"]
    assert client.get("/api/stats").json()["total"]["calls"] == 2
    assert client.get(f"/api/stats/{today}").json()["total"]["calls"] == 1  # one day by path
    assert client.get(f"/api/usage/{today}?model=other/m").json()["total"]["calls"] == 1
    assert client.get("/api/stats/2020-01-01").json()["total"]["calls"] == 0
    assert client.get("/api/stats?start=1999-01-01&end=1999-01-02").json()["total"] == {
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0,
        "gen_ms": 0, "timed_tokens": 0, "exchanges": 0, "cost": None, "cached_tokens": 0}
    assert client.get("/api/stats?start=nonsense").status_code == 400


# -- delivery flow (ADR 0050, 0052) ---------------------------------------------

def test_delivery_averages_are_the_mean_turn_time(db):
    """The arithmetic mean of the delivered turns' wall-clock time, per model."""
    db.log_model_delivery(1794172800.0, "rcpt_1", "s_1", "fake/m", 1, 4000)
    db.log_model_delivery(1794172801.0, "rcpt_2", "s_1", "fake/m", 3, 10000)
    db.log_model_delivery(1794172802.0, "rcpt_3", "s_1", "fake/n", 5, 125470)
    assert db.model_delivery_averages() == {"fake/m": 7000.0, "fake/n": 125470.0}
    # the per-model table is driven by usage; give both models usage rows
    db.log_model_usage(1794172800.0, "rcpt_1", "s_1", "fake/m", 10, 10)
    db.log_model_usage(1794172802.0, "rcpt_3", "s_1", "fake/n", 10, 10)
    rows = db.stats(("model",))
    assert [(r["model"], r["delivery_ms"]) for r in rows] == [("fake/m", 7000.0), ("fake/n", 125470.0)]
    # by date as well: each day its own mean
    assert {(r["date"], r["model"]): r["delivery_ms"] for r in db.stats()} == {
        (db._date_str(1794172800.0), "fake/m"): 7000.0, (db._date_str(1794172802.0), "fake/n"): 125470.0}


def test_rows_from_the_call_count_days_carry_no_time_and_stay_out(db):
    """A row written under ADR 0050 has no time (ms = 0): it is in no average."""
    db.execute("INSERT INTO model_delivery(ts, task_id, session_id, model, tool_calls) "
               "VALUES(?, 'rcpt_old', 's_1', 'fake/m', 4)", (time.time(),))
    db.log_model_usage(time.time(), "rcpt_old", "s_1", "fake/m", 10, 10)
    assert db.model_delivery_averages() == {}
    assert db.stats(("model",))[0]["delivery_ms"] is None


def test_an_old_delivery_table_gets_the_time_column(tmp_path):
    """A database that has the delivery table from before ADR 0052 gains `ms`."""
    import sqlite3
    from mrouteagent.db import Database
    path = tmp_path / "old.db"
    Database(str(path)).close()
    conn = sqlite3.connect(path)
    conn.executescript("DROP TABLE model_delivery; CREATE TABLE model_delivery (id INTEGER PRIMARY KEY "
                       "AUTOINCREMENT, ts REAL NOT NULL, task_id TEXT, session_id TEXT, model TEXT NOT NULL, "
                       "tool_calls INTEGER NOT NULL DEFAULT 0);")
    conn.close()
    db = Database(str(path))
    db.log_model_delivery(time.time(), "rcpt_1", None, "fake/m", 2, 1500)
    assert db.model_delivery_averages() == {"fake/m": 1500.0}
    db.close()


def test_a_group_with_no_delivery_carries_none_not_zero(db):
    """An average over no delivered turns is not zero - the panel shows —."""
    db.log_model_usage(time.time(), "rcpt_1", None, "fake/m", 10, 10)
    assert db.stats(("model",))[0]["delivery_ms"] is None


def test_delivery_rows_go_with_their_session_out(db):
    db.insert_session("s_1", "/x", "chat", "chat")
    db.insert_task("rcpt_1", "hi", "/x", "test", "s_1", "chat")
    db.log_model_delivery(time.time(), "rcpt_1", "s_1", "fake/m", 2, 3000)
    db.purge_session("s_1")
    assert db.all("SELECT * FROM model_delivery") == []


def test_the_delivery_sweep_drops_the_orphan_rows(db):
    db.log_model_delivery(time.time(), "rcpt_gone", "s_x", "fake/m", 1, 3000)
    assert db.sweep_model_delivery(30) == 1
    db.insert_task("rcpt_here", "hi", "/x", "test")
    db.log_model_delivery(time.time(), "rcpt_here", None, "fake/m", 1, 3000)
    assert db.sweep_model_delivery(30) == 0
    assert [r["tool_calls"] for r in db.all("SELECT * FROM model_delivery")] == [1]
