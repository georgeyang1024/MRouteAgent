"""Model prices and the estimated bill (ADR 0105): the built-in default price
table, the per-day price records, and the cost in /api/stats."""
import json
import re
import sqlite3
import time
from datetime import datetime

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import magpie, prices
from mrouteagent.app import State, create_app
from mrouteagent.db import Database


def noon(day: str) -> float:
    return datetime.fromisoformat(day + "T12:00:00").timestamp()


def test_the_default_table_is_well_formed():
    data = prices.table()
    assert data["currency"] == "CNY" and data["usd_cny"] > 0 and data["checked"]
    assert data["rules"]
    for rule in data["rules"]:
        re.compile(rule["pattern"])
        assert rule["input"] >= 0 and rule["output"] >= 0, rule
        assert rule["cache"] is None or rule["cache"] >= 0, rule
        assert rule["source"], rule


@pytest.mark.parametrize("model, expected", [
    ("gpt-6.1-sol", (13.4, 67.0, 0.67)),
    ("gpt-6.2-sol", (13.4, 67.0, 0.67)),
    ("gpt-6-astra", (67.0, 335.0, 6.7)),
    ("gpt-6.2-astra", (53.6, 268.0, 2.68)),
    ("gpt-6-luna", (0.67, 3.35, 0.067)),
    ("gpt-5.6-luna", (1.34, 8.04, 0.134)),
    ("claude-haiku-5-5", (0.67, 3.35, 0.067)),
    ("deepseek-v4.1-flash", (2, 8, 0.04)),
    ("qwen3.8-flash-next", (0.8, 2.7, 0.1)),
    ("z-ai/glm-5.3-flash", (0.8, 2.8, 0.23)),
    ("glm-5.3", (8, 28, 2)),
    ("xiaomi/mimo-v2.6-flash", (0.938, 1.876, 0.01876)),
    ("doubao-seed-2-1-pro", (6, 30, None)),
    # new since the 2026-12-02 check
    ("gpt-6.3-astra", (53.6, 268.0, 2.68)),
    ("claude-mythos-5-2", (53.6, 268.0, 1.34)),
    ("gemini-4-carbon", (26.8, 134.0, 1.34)),
    ("gemini-4-neon", (20.1, 100.5, 1.005)),
    ("gemini-4-hydrogen", (10.05, 50.25, 0.5025)),
    ("gemini-3.6-flash", (5.025, 25.125, 0.5025)),
    ("grok-4.5", (13.4, 40.2, 2.01)),
    ("MiniMax-M4-Highspeed", (10.72, 41.54, 0.67)),
    ("MiniMax-M4", (5.36, 20.77, 0.335)),
    ("qwen4-max", (10, 30, 0.5)),
    ("qwen4-35b-a3b", (0.402, 2.412, 0.0201)),
    ("glm-5.4", (8, 28, 2)),
    ("amazon/ergo-1.0", (6.7, 20.1, 0.201)),
    ("muse-ember-1.1", (0.469, 2.345, 0.0134)),
    ("muse-wonder", (26.8, 134.0, 1.34)),
    ("perplexity/hydra-1-flash", (1.005, 3.35, 0.201)),
    ("mistral-5-flash", (1.407, 4.02, 0.1675)),
    ("mistral-5-nano", (0.7035, 2.01, 0.08375)),
    # free and local models cost nothing
    ("Qwen3.8-27B-GGUF", (0, 0, 0)),
    ("beam-free", (0, 0, 0)),
    ("hy4-flash-free", (0, 0, 0)),
    ("Inkling 2 Small Free", (0, 0, 0)),
    ("google/gemma-4-31b-it:free", (0, 0, 0)),
    # no rule: no price
    ("glm-5.3-flashx", None),
    ("gemini-2.5-flash-lite", None),
    ("freedom-7b", None),
    ("mystery-model", None),
])
def test_the_default_table_matches_model_ids(model, expected):
    found = prices.guess(model)
    if expected is None:
        assert found is None
    else:
        assert (found["input"], found["output"], found["cache"]) == pytest.approx(expected) and found["source"]


def test_cost_bills_the_cache_hits_at_their_own_price():
    # 600k missed input at ¥2, 400k cached at ¥0.04, 500k output at ¥8
    assert prices.cost((2, 8, 0.04), 1_000_000, 500_000, 400_000) == pytest.approx(5.216)
    # no cache price: the cached input goes at the input price
    assert prices.cost((2, 8, None), 1_000_000, 500_000, 400_000) == pytest.approx(6.0)
    # more cached than input is clamped
    assert prices.cost((2, 8, 0.04), 100, 0, 500) == pytest.approx(100 * 0.04 / 1e6)


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.pid = c.post("/api/providers", json={"name": "cpa", "base_url": "http://x/v1", "api_key": "k"}).json()["id"]
        yield c


def model_body(client, **more):
    return {"provider_id": client.pid, "model": "deepseek-v4.1-flash", "context_window": 100000, **more}


def price_rows(client):
    return [dict(r) for r in client.state.db.all("SELECT model, day, input, output, cache FROM model_prices ORDER BY model, day")]


def test_a_model_keeps_its_price_and_today_records_it(client):
    today = prices.today()
    mid = client.post("/api/models", json=model_body(client, price_input=2, price_output=8, price_cache=0.04)).json()["id"]
    row = next(m for m in client.get("/api/models").json() if m["id"] == mid)
    assert (row["price_input"], row["price_output"], row["price_cache"]) == (2, 8, 0.04)
    assert price_rows(client) == [{"model": "cpa/deepseek-v4.1-flash", "day": today, "input": 2, "output": 8, "cache": 0.04}]
    # changed again the same day: the last price of the day counts
    assert client.put(f"/api/models/{mid}", json=model_body(client, price_input=1, price_output=4)).status_code == 200
    assert price_rows(client) == [{"model": "cpa/deepseek-v4.1-flash", "day": today, "input": 1, "output": 4, "cache": None}]
    # saved unchanged: nothing new
    client.put(f"/api/models/{mid}", json=model_body(client, price_input=1, price_output=4))
    assert len(price_rows(client)) == 1
    # cleared: not billed from today
    client.put(f"/api/models/{mid}", json=model_body(client))
    assert price_rows(client) == [{"model": "cpa/deepseek-v4.1-flash", "day": today, "input": None, "output": None, "cache": None}]


def test_a_model_without_a_price_records_nothing(client):
    client.post("/api/models", json=model_body(client, model="mystery"))
    assert price_rows(client) == []


@pytest.mark.parametrize("bad, said", [
    ({"price_input": -1, "price_output": 1}, "0 or more"),
    ({"price_input": 1}, "both be set"),
    ({"price_output": 1}, "both be set"),
    ({"price_cache": 0.1}, "needs price_input"),
])
def test_prices_are_checked(client, bad, said):
    r = client.post("/api/models", json=model_body(client, **bad))
    assert r.status_code == 400 and said in r.json()["detail"]


def test_the_dialog_asks_the_default_table(client):
    got = client.get("/api/models/price-guess?model=deepseek-v4.1-flash").json()
    assert (got["input"], got["output"], got["cache"]) == (2, 8, 0.04) and got["source"]
    assert client.get("/api/models/price-guess?model=mystery").json() == {}


def test_a_renamed_provider_moves_the_price_to_the_new_label(client):
    client.post("/api/models", json=model_body(client, price_input=2, price_output=8))
    client.put(f"/api/providers/{client.pid}", json={"name": "relay", "base_url": "http://x/v1", "api_key": ""})
    assert {r["model"] for r in price_rows(client)} == {"cpa/deepseek-v4.1-flash", "relay/deepseek-v4.1-flash"}


def test_each_day_is_billed_at_its_own_price(db):
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES"
               "('fake/m', '2026-11-10', 1, 2, 0.5), ('fake/m', '2026-11-20', 10, 20, NULL)")
    million = 1_000_000
    for day in ("2026-11-01", "2026-11-10", "2026-11-15", "2026-11-20"):
        db.log_model_usage(noon(day), None, None, "fake/m", million, million, cached_tokens=million // 2)
    db.log_model_usage(noon("2026-11-15"), None, None, "fake/free", million, million)  # never priced
    costs = {r["date"]: r["cost"] for r in db.stats(("date",))}
    # before the first price: billed at the earliest one; 0.5M missed at 1 + 0.5M cached at 0.5 + 1M out at 2
    assert costs["2026-11-01"] == pytest.approx(2.75)
    assert costs["2026-11-10"] == pytest.approx(2.75)
    assert costs["2026-11-15"] == pytest.approx(2.75)  # the price of 11-10 still holds; fake/free adds nothing
    assert costs["2026-11-20"] == pytest.approx(30.0)  # no cache price: cached input at the input price
    by_model = {r["model"]: r["cost"] for r in db.stats(("model",))}
    assert by_model == {"fake/m": pytest.approx(38.25), "fake/free": None}


def test_a_cleared_price_stops_the_bill_from_that_day(db):
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES"
               "('fake/m', '2026-11-10', 1, 1, NULL), ('fake/m', '2026-11-12', NULL, NULL, NULL)")
    db.log_model_usage(noon("2026-11-11"), None, None, "fake/m", 1_000_000, 0)
    db.log_model_usage(noon("2026-11-13"), None, None, "fake/m", 1_000_000, 0)
    assert {r["date"]: r["cost"] for r in db.stats(("date",))} == {"2026-11-11": pytest.approx(1.0), "2026-11-13": None}


def test_old_tasks_folded_in_are_billed_too(db):
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('fake/m', '2026-11-10', 1, 2, NULL)")
    db.execute("INSERT INTO tasks(id, instruction, cwd, status, created_at, models, rounds, "
               "prompt_tokens, completion_tokens) VALUES('rcpt_old', 'old', '/x', 'succeeded', ?, ?, 1, 1000000, 1000000)",
               (noon("2026-11-10"), '["fake/m"]'))
    assert db.stats(("date",))[0]["cost"] == pytest.approx(3.0)


def test_the_stats_total_carries_the_cost(client):
    db = client.state.db
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('cpa/m', '2026-11-10', 1, 2, NULL)")
    db.log_model_usage(noon("2026-11-10"), None, None, "cpa/m", 1_000_000, 1_000_000)
    db.log_model_usage(noon("2026-11-11"), None, None, "cpa/m", 1_000_000, 0)
    stats = client.get("/api/stats").json()
    assert stats["total"]["cost"] == pytest.approx(4.0)
    assert [r["cost"] for r in stats["by_date"]] == [pytest.approx(3.0), pytest.approx(1.0)]
    assert client.get("/api/stats?start=1999-01-01&end=1999-01-02").json()["total"]["cost"] is None


def test_models_without_a_price_get_the_default_once(tmp_path):
    db = Database(tmp_path / "data.db")
    try:
        flash = add_model(db, "deepseek-v4.1-flash")
        mystery = add_model(db, "mystery")
        assert prices.fill_existing(db) == 1
        got = db.one("SELECT price_input, price_output, price_cache FROM models WHERE id = ?", (flash,))
        assert (got["price_input"], got["price_output"], got["price_cache"]) == (2, 8, 0.04)
        assert db.one("SELECT price_input FROM models WHERE id = ?", (mystery,))["price_input"] is None
        assert db.one("SELECT COUNT(*) AS n FROM model_prices WHERE model = 'fake/deepseek-v4.1-flash'")["n"] == 1
        # a price the user cleared later stays cleared
        db.execute("UPDATE models SET price_input = NULL, price_output = NULL, price_cache = NULL WHERE id = ?", (flash,))
        assert prices.fill_existing(db) == 0
        assert db.one("SELECT price_input FROM models WHERE id = ?", (flash,))["price_input"] is None
    finally:
        db.close()


def test_an_old_models_table_gets_the_price_columns(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE providers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, base_url TEXT NOT NULL,
          api_key TEXT NOT NULL DEFAULT '', api_key_env TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE models (id INTEGER PRIMARY KEY AUTOINCREMENT, provider_id INTEGER NOT NULL, model TEXT NOT NULL,
          tier INTEGER NOT NULL DEFAULT 1, context_window INTEGER NOT NULL, max_output_tokens INTEGER,
          enabled INTEGER NOT NULL DEFAULT 1, cooldown_until REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '');
        INSERT INTO providers(name, base_url) VALUES ('cpa', 'http://x/v1');
        INSERT INTO models(provider_id, model, context_window) VALUES (1, 'gpt-6.1-sol', 1000);
    """)
    conn.commit()
    conn.close()
    db = Database(path)
    try:
        assert db.one("SELECT price_input FROM models")["price_input"] is None
        prices.fill_existing(db)
        assert db.one("SELECT price_input FROM models")["price_input"] == pytest.approx(13.4)
    finally:
        db.close()


# -- Magpie bills its calls itself (ADR 0105) ----------------------------------

def test_a_magpie_model_takes_no_price(client):
    pid = client.post("/api/providers", json={"name": "Magpie", "base_url": "http://127.0.0.1:3425/v1",
                                              "api_key": "gk"}).json()["id"]
    mid = client.post("/api/models", json=model_body(client, provider_id=pid, price_input=2, price_output=8)).json()["id"]
    row = next(m for m in client.get("/api/models").json() if m["id"] == mid)
    assert row["price_input"] is None and price_rows(client) == []
    assert prices.apply_guess(client.state.db, mid) is False  # the default table is not asked either


def test_a_magpie_call_is_billed_at_magpies_cost_never_the_estimate(db):
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('Magpie/gpt-6.1-sol', '2026-11-01', 100, 100, NULL)")
    db.execute("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES('u_1', 'chatcmpl-1', 1.0, 0)")
    db.log_model_usage(noon("2026-11-10"), None, None, "Magpie/gpt-6.1-sol", 1000, 1000, response_id="chatcmpl-1")
    db.log_model_usage(noon("2026-11-10"), None, None, "Magpie/gpt-6.1-sol", 1000, 1000, response_id="chatcmpl-2")
    db.log_model_usage(noon("2026-11-11"), None, None, "Magpie/gpt-6.1-sol", 1000, 1000, response_id="chatcmpl-3")
    assert {r["date"]: r["cost"] for r in db.stats(("date",))} == {"2026-11-10": pytest.approx(6.7), "2026-11-11": None}


def magpie_db(tmp_path):
    db = Database(tmp_path / "data.db")
    db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('Magpie', 'http://magpie.test:3425/v1', 'gk')")
    db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('cpa', 'http://other.test/v1', 'k')")
    return db


def row(rid, cost, row_id):
    return {"id": row_id, "seq": 1, "t": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cost": cost,
            "origin": "gateway",
            "original_ids": {"client_response_id": rid} if rid else {}}


async def test_magpies_log_is_read_by_cursor(tmp_path):
    db = magpie_db(tmp_path)
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, dict(request.url.params), request.headers.get("authorization")))
        cursor = request.url.params["cursor"]
        if cursor == "start":
            return httpx.Response(200, json={"rows": [row("chatcmpl-1", 1.0, "u_1"), row("chatcmpl-x", None, "u_2"),
                                                      row("", 2.0, "u_3")],
                                             "deleted": [], "next_cursor": "c1", "has_more": True})
        if cursor == "c1":
            return httpx.Response(200, json={"rows": [row("chatcmpl-2", 0.5, "u_4")], "deleted": [],
                                             "next_cursor": "c2", "has_more": False})
        return httpx.Response(410, json={"error": "cursor_expired"})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert await magpie.sync(db, http) == 2  # a row with no cost or no completion id is not kept
            got = {r["id"]: (r["response_id"], r["cost_usd"]) for r in db.all("SELECT * FROM provider_costs")}
            assert got == {"u_1": ("chatcmpl-1", 1.0), "u_4": ("chatcmpl-2", 0.5)}  # kept in dollars
            assert asked[0] == ("/v1/magpie/usage/requests", {"cursor": "start", "limit": "500"}, "Bearer gk")
            assert all(path.startswith("/v1/magpie/") for path, _, _ in asked)  # the other provider is not asked
            assert db.get_setting(magpie.CURSORS) == {"1": {"base": "http://magpie.test:3425", "cursor": "c2"}}

            # the next read goes on from c2; a cursor it can't resume reads the ledger again
            asked.clear()
            await magpie.sync(db, http)
            assert [params["cursor"] for _, params, _ in asked] == ["c2", "start", "c1"]
    finally:
        db.close()


async def test_a_deleted_row_of_magpies_log_is_dropped(tmp_path):
    db = magpie_db(tmp_path)
    db.execute("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES('u_1', 'chatcmpl-1', 1, ?)", (time.time(),))

    def handler(request):
        return httpx.Response(200, json={"rows": [], "deleted": [{"id": "u_1", "seq": 2}], "next_cursor": "c9",
                                         "has_more": False})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await magpie.sync(db, http)
        assert db.all("SELECT * FROM provider_costs") == []
    finally:
        db.close()


async def test_an_unreachable_magpie_is_skipped(tmp_path):
    db = magpie_db(tmp_path)

    def handler(request):
        raise httpx.ConnectError("refused")

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert await magpie.sync(db, http) == 0
        assert not db.get_setting(magpie.CURSORS)
    finally:
        db.close()


def test_a_call_logs_the_completion_id(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi", usage={"prompt_tokens": 3, "completion_tokens": 1}, response_id="chatcmpl-abc")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    work = tmp_path / "work"
    work.mkdir()
    with TestClient(create_app(state), headers=headers) as c:
        sid = c.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
        c.post(f"/api/sessions/{sid}/messages", json={"text": "hello"})
        for _ in range(100):
            if c.get(f"/api/sessions/{sid}").json()["tasks"][0]["status"] == "succeeded":
                break
            time.sleep(0.05)
        assert [r["response_id"] for r in state.db.all("SELECT response_id FROM model_usage")] == ["chatcmpl-abc"]


# -- the currency (ADR 0105) ------------------------------------------------------

def test_amounts_follow_the_chosen_currency(client):
    assert client.get("/api/settings").json()["currency"] == "CNY"
    assert client.put("/api/settings", json={"currency": "EUR"}).status_code == 400
    assert client.put("/api/settings", json={"currency": "USD"}).status_code == 200
    # typed in dollars, stored in yuan
    mid = client.post("/api/models", json=model_body(client, price_input=2, price_output=10, price_cache=0.0028)).json()["id"]
    stored = client.state.db.one("SELECT price_input, price_output, price_cache FROM models WHERE id = ?", (mid,))
    assert (stored["price_input"], stored["price_output"]) == (pytest.approx(13.4), pytest.approx(67.0))
    shown = next(m for m in client.get("/api/models").json() if m["id"] == mid)
    assert (shown["price_input"], shown["price_output"], shown["price_cache"]) == (2, 10, 0.0028)
    # saved back as shown: the stored price is kept as it was, no new record
    before = price_rows(client)
    client.put(f"/api/models/{mid}", json=model_body(client, price_input=shown["price_input"],
                                                     price_output=shown["price_output"], price_cache=shown["price_cache"]))
    assert price_rows(client) == before
    guess = client.get("/api/models/price-guess?model=deepseek-v4.1-flash").json()
    assert guess["currency"] == "USD" and guess["input"] == pytest.approx(2 / 6.7, abs=1e-6)
    client.state.db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('cpa/m', '2026-11-10', 6.7, 0, NULL)")
    client.state.db.log_model_usage(noon("2026-11-10"), None, None, "cpa/m", 1_000_000, 0)
    stats = client.get("/api/stats?start=2026-11-10&end=2026-11-10").json()
    assert stats["currency"] == "USD" and stats["total"]["cost"] == pytest.approx(1.0)
    assert client.put("/api/settings", json={"currency": "CNY"}).status_code == 200
    assert client.get("/api/stats?start=2026-11-10&end=2026-11-10").json()["total"]["cost"] == pytest.approx(6.7)


# -- the dollar rate of each day (ADR 0105) -------------------------------------

def test_the_tables_rate_is_written_the_day_it_changes(db, monkeypatch):
    assert prices.record_rate(db) is True
    assert db.all("SELECT day, usd_cny FROM fx_rates") == [{"day": prices.today(), "usd_cny": 6.7}]
    assert prices.record_rate(db) is False  # unchanged: nothing new
    monkeypatch.setattr(prices, "usd_cny", lambda: 7.0)
    assert prices.record_rate(db) is True  # a release with a new rate: today's row says so
    assert db.all("SELECT day, usd_cny FROM fx_rates") == [{"day": prices.today(), "usd_cny": 7.0}]


def test_each_day_converts_at_its_own_rate(db):
    db.execute("INSERT INTO fx_rates(day, usd_cny) VALUES('2026-11-10', 7.0), ('2026-11-20', 6.5)")
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('cpa/m', '2026-11-01', 7, 0, NULL)")
    for day in ("2026-11-01", "2026-11-15", "2026-11-20"):
        db.log_model_usage(noon(day), None, None, "cpa/m", 1_000_000, 0)
    db.execute("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES('u_1', 'chatcmpl-1', 2, 0)")
    db.log_model_usage(noon("2026-11-20"), None, None, "Magpie/x", 10, 10, response_id="chatcmpl-1")
    usd = {r["date"]: r["cost"] for r in db.stats(("date",), currency="USD")}
    # ¥7 a day; before the first rate the earliest one (7.0) holds; Magpie's $2 stays $2
    assert usd == {"2026-11-01": pytest.approx(1.0), "2026-11-15": pytest.approx(1.0),
                   "2026-11-20": pytest.approx(7 / 6.5 + 2)}
    cny = {r["date"]: r["cost"] for r in db.stats(("date",))}
    assert cny == {"2026-11-01": pytest.approx(7), "2026-11-15": pytest.approx(7), "2026-11-20": pytest.approx(7 + 13)}


def test_one_pass_gives_what_each_grouping_gives(db):
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES('cpa/m', '2026-11-01', 1, 2, 0.1)")
    for i, day in enumerate(("2026-11-10", "2026-11-10", "2026-11-11")):
        db.log_model_usage(noon(day), f"rcpt_{i}", None, "cpa/m", 1000 * (i + 1), 100, gen_ms=500, cached_tokens=5000)
        db.log_model_usage(noon(day), f"rcpt_{i}", None, "cpa/n", 300, 30)
    views = db.stats_views()
    assert views["items"] == db.stats(("date", "model"))
    assert views["by_date"] == db.stats(("date",))
    assert views["by_model"] == db.stats(("model",))
    # cached beyond the prompt is clamped call by call, so the day's sum prices as its calls do
    m = next(r for r in views["by_model"] if r["model"] == "cpa/m")
    calls = [(1000, 100, 5000), (2000, 100, 5000), (3000, 100, 5000)]
    assert m["cost"] == pytest.approx(sum(prices.cost((1, 2, 0.1), *c) for c in calls))


# -- the cost data follows the usage in the six-hourly cleanup (ADR 0105) ------------

def old_row(rid, cost, row_id, days_ago):
    t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days_ago * 86400))
    return {**row(rid, cost, row_id), "t": t}


async def test_an_old_row_of_someone_elses_call_is_not_kept(tmp_path):
    db = magpie_db(tmp_path)
    db.log_model_usage(time.time() - 5 * 86400, None, None, "Magpie/x", 10, 10, response_id="chatcmpl-ours")

    def handler(request):
        return httpx.Response(200, json={"rows": [old_row("chatcmpl-ours", 1.0, "u_1", 5),
                                                  old_row("chatcmpl-theirs", 2.0, "u_2", 5),
                                                  row("chatcmpl-new", 3.0, "u_3")],
                                         "deleted": [], "next_cursor": "c1", "has_more": False})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            assert await magpie.sync(db, http) == 2
        assert {r["id"] for r in db.all("SELECT id FROM provider_costs")} == {"u_1", "u_3"}
    finally:
        db.close()


def test_the_cleanup_drops_the_cost_data_no_usage_needs(db):
    now = time.time()
    db.log_model_usage(noon("2026-11-10"), None, None, "Magpie/x", 10, 10, response_id="chatcmpl-kept")
    db.executemany("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES(?, ?, ?, ?)", [
        ("u_1", "chatcmpl-kept", 1, now - 30 * 86400),     # its call is still logged: kept
        ("u_2", "chatcmpl-gone", 1, now - 2 * 86400),      # no call, two days old: dropped
        ("u_3", "chatcmpl-coming", 1, now - 3600),         # no call yet, an hour old: kept
    ])
    db.execute("INSERT INTO model_prices(model, day, input, output, cache) VALUES "
               "('cpa/m', '2026-10-01', 1, 1, NULL), ('cpa/m', '2026-11-01', 2, 2, NULL), "
               "('cpa/m', '2026-11-15', 3, 3, NULL), ('cpa/n', '2026-09-01', 4, 4, NULL)")
    db.execute("INSERT INTO fx_rates(day, usd_cny) VALUES ('2026-10-01', 7.1), ('2026-11-01', 7.0), ('2026-11-20', 6.9)")
    assert db.sweep_costs() == 1 + 1 + 1
    assert {r["id"] for r in db.all("SELECT id FROM provider_costs")} == {"u_1", "u_3"}
    # the oldest usage is on 11-10: the price it goes by (11-01) and the later ones stay
    assert [(r["model"], r["day"]) for r in db.all("SELECT model, day FROM model_prices ORDER BY model, day")] == [
        ("cpa/m", "2026-11-01"), ("cpa/m", "2026-11-15"), ("cpa/n", "2026-09-01")]
    assert [r["day"] for r in db.all("SELECT day FROM fx_rates ORDER BY day")] == ["2026-11-01", "2026-11-20"]
    assert db.sweep_costs() == 0  # nothing more to drop


def test_the_six_hourly_pass_sweeps_the_cost_data(tmp_path):
    """The service's cleanup pass (its first one runs at start) includes the cost data."""
    state = State(tmp_path / "data.db")
    state.db.execute("INSERT INTO provider_costs(id, response_id, cost_usd, ts) VALUES('u_1', 'chatcmpl-gone', 1, ?)",
                     (time.time() - 2 * 86400,))
    with TestClient(create_app(state)):
        for _ in range(100):
            if not state.db.all("SELECT id FROM provider_costs"):
                break
            time.sleep(0.05)
        assert state.db.all("SELECT id FROM provider_costs") == []



@pytest.mark.parametrize("days, ok", [(6, False), (7, True), (30, True), (365, True), (366, False)])
def test_the_data_retention_is_7_to_365_days(client, days, ok):
    r = client.put("/api/settings", json={"retention_days": days})
    assert (r.status_code == 200) is ok
    if ok:
        assert client.get("/api/settings").json()["retention_days"] == days
