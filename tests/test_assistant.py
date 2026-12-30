"""Assistant (ADR 0073): one resident sentinel with a preset prompt and its
own long-lived session; webhook events, panel messages and the idle heartbeat
all become ordinary TaskManager turns. The webhook is the trust boundary, the
pending queue absorbs out-of-window events, and the only way out to a person
is send_message over the outbound allowlist."""

import json
import random
import time
from datetime import datetime

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import assistant
from mrouteagent.app import State, create_app
from mrouteagent.db import Database
from mrouteagent.tasks import is_exchange
from mrouteagent.tools.base import ToolContext, ToolError

FINAL = ("succeeded", "failed", "over_limit", "cancelled")
CONV = "group-cidAB+/c=="
HEARTBEAT = assistant.HEARTBEAT_PREFIX


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    # 值守时间段放开成全天：出厂的 10:00–18:00 会让结果随运行时刻变化；要测窗外的用例自己 monkeypatch window。
    state.db.set_setting("assistant_inspection_items", [item("甲", interval_s=60)])
    model_id = add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hello from the sentinel")]})
    state.agent.http = fake.client()
    panel = {"Authorization": f"Bearer {state.db.new_default_token}"}
    hook = state.db.create_token("pusher", api=True)["token"]
    ext = state.db.create_token("bot", api=True)["token"]
    with TestClient(create_app(state), headers=panel) as c:
        c.state = state
        c.fake = fake
        c.model_id = model_id
        c.hook = {"Authorization": f"Bearer {hook}"}
        c.ext = {"Authorization": f"Bearer {ext}"}
        yield c


DEFAULT_ITEMS = [{"text": assistant.ASSISTANT_INSPECTION_CONTENT, "enabled": True,
                  "days": list(range(1, 8)), "start": "", "end": "", "interval_s": 1800}]


def before_items(client):
    """The saved default items at startup (migrated from the factory single text)."""
    return client.state.assistant.db and assistant.inspection_items(client.state.db)


def contents(items):
    """The settings group the inspection contents are saved with (ADR 0084, 0104, 0140)."""
    return {"assistant_idle_mode": assistant.ASSISTANT_IDLE_MODE, "assistant_input_mode": assistant.ASSISTANT_INPUT_MODE,
            "assistant_inspection_items": items}


def item(text, enabled=True, days=(), interval_s=1800, start="", end=""):
    """One inspection item with its own weekdays, hours and interval (ADR 0141)."""
    return {"text": text, "enabled": enabled, "days": list(days) or list(range(1, 8)),
            "start": start, "end": end, "interval_s": interval_s}


def backdate(manager, *indexes, seconds=3600):
    """Make those inspection items due on the next tick."""
    now = time.monotonic()
    for n in indexes:
        manager._item_due[n] = now - seconds


def switch_on(client, **more):
    r = client.put("/api/assistant", json={"assistant_enabled": True, **more})
    assert r.status_code == 200
    return r.json()


def hook_event(client, text, message_id=None, **more):
    """An instruction, to the webhook address (ADR 0104)."""
    body = {"text": text, **more}
    if message_id is not None:
        body["message_id"] = message_id
    return client.post("/api/assistants/webhook", json=body, headers=client.hook)


def post_event(client, text, message_id=None, **more):
    """An event, to the events address (ADR 0104)."""
    body = {"text": text, **more}
    if message_id is not None:
        body["message_id"] = message_id
    return client.post("/api/assistants/events", json=body, headers=client.hook)


def notices(client):
    return [e["data"]["text"] for e in client.state.integrations.events_after("dingtalk", 0) if e["type"] == "notice"]


def with_alerts(client, **more):
    """The sentinel on, with an integration conversation as its alert channel."""
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    wait_task(client, integration_message(client).json()["task_id"])
    switch_on(client, assistant_outbound=[{"source": "dingtalk", "conversation": CONV, "alert": True}], **more)


def integration_message(client, text="hi", message_id="m1", **more):
    body = {"source": "dingtalk", "source_name": "钉钉", "conversation": CONV,
            "conversation_name": "项目群", "kind": "group", "sender": {"id": "10001", "name": "张三"},
            "message_id": message_id, "text": text,
            "extra": {"reply_token": "rt-" + message_id}, **more}
    return client.post("/api/integrations/messages", json=body, headers=client.ext)


def wait_task(client, task_id, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        task = client.get(f"/api/tasks/{task_id}").json()
        if task["status"] in FINAL:
            return task
        time.sleep(0.05)
    raise AssertionError(f"task {task_id} did not finish")


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached")


def test_item_window_covers_weekdays_and_daily_hours_and_spans_midnight(tmp_path):
    """ADR 0141: each item's days AND HH:MM range; a start past end spans
    midnight and belongs to the day it starts on."""
    d = Database(tmp_path / "w.db")
    try:
        # 2026-11-20 is Friday, 2026-11-21 is Saturday, 2026-11-23 is Monday.
        ts = lambda day, h, m=0: datetime(2026, 11, day, h, m).timestamp()
        d.set_setting("assistant_inspection_items", [item("甲", days=[1, 2, 3, 4, 5], start="09:00", end="18:00")])
        assert assistant.inspection_window(d, ts(23, 9)) and assistant.inspection_window(d, ts(23, 18))
        assert assistant.inspection_window(d, ts(23, 10, 30))
        assert not assistant.inspection_window(d, ts(23, 20))
        assert not assistant.inspection_window(d, ts(21, 10))  # Saturday not in days
        d.set_setting("assistant_inspection_items", [item("夜班", days=[5], start="22:00", end="06:00")])
        assert assistant.inspection_window(d, ts(20, 23))
        assert assistant.inspection_window(d, ts(21, 3))  # Saturday 03:00 is still Friday's shift
        assert assistant.inspection_window(d, ts(21, 6))  # end bound included
        assert not assistant.inspection_window(d, ts(21, 22))  # Saturday night is not picked
        assert not assistant.inspection_window(d, ts(21, 12))
        # bad bounds are read as blank (all day)
        d.set_setting("assistant_inspection_items", [item("坏", days=[5], start="25:00", end="bad")])
        assert assistant.inspection_window(d, ts(20, 12)) and not assistant.inspection_window(d, ts(21, 12))
    finally:
        d.close()


def test_window_has_no_enabled_items_is_always_open(tmp_path):
    """ADR 0108 + 0141: no inspection items or all off means inputs are never deadlocked."""
    d = Database(tmp_path / "w.db")
    try:
        d.set_setting("assistant_inspection_items", [])
        assert assistant.inspection_window(d)
        d.set_setting("assistant_inspection_items", [item("关", enabled=False, days=[1], start="00:01", end="00:02")])
        assert assistant.inspection_window(d)
    finally:
        d.close()


def test_the_old_idle_inspection_switch_folds_into_the_contents(tmp_path):
    """The idle-inspection switch is gone (ADR 0104): saved off, every content
    is switched off at start; saved on, nothing changes; the key goes either way."""
    d = Database(tmp_path / "w.db")
    try:
        d.set_setting("assistant_heartbeat", False)
        d.set_setting("assistant_inspection_content", "旧内容")
        assert not assistant.patrolling(d)  # read as off even before the fold
        assistant.fold_heartbeat_switch(d)
        assert not d.has_setting("assistant_heartbeat")
        assert d.get_setting("assistant_inspection_items") == [item("旧内容", False)]
        assert not assistant.patrolling(d)

        d.set_setting("assistant_inspection_items", [item("甲"), item("乙", False)])
        d.set_setting("assistant_heartbeat", False)
        assistant.fold_heartbeat_switch(d)
        assert assistant.inspection_items(d) == [item("甲", False), item("乙", False)]

        d.set_setting("assistant_inspection_items", [item("甲")])
        d.set_setting("assistant_heartbeat", True)
        assistant.fold_heartbeat_switch(d)
        assert not d.has_setting("assistant_heartbeat")
        assert assistant.inspection_items(d) == [item("甲")] and assistant.patrolling(d)
        assistant.fold_heartbeat_switch(d)  # nothing left to fold
        assert assistant.inspection_items(d) == [item("甲")]
    finally:
        d.close()


def test_the_panel_shows_when_the_next_patrol_falls_due(client):
    off = [item("x", False)]
    assert switch_on(client, **contents(off))["next_patrol_at"] is None  # every content off: nothing patrols
    switch_on(client, **contents([item("甲", interval_s=1800), item("乙", interval_s=600)]))
    state = client.state
    now = time.monotonic()
    state.assistant._item_due[1] = now + 605
    state.assistant._item_due[2] = now + 600
    due = client.get("/api/assistant").json()["next_patrol_at"]
    assert 590 <= due - time.time() <= 610  # the earliest of the two
    backdate(state.assistant, 1, seconds=3600)  # item 1 now due immediately
    assert client.get("/api/assistant").json()["next_patrol_at"] <= time.time() + 1


def test_the_settings_are_validated_and_clamped(client):
    for body in ({"assistant_nonsense": 1}, {"assistant_active_start": "10:00"},
                 {"assistant_active_end": "18:00"},
                 {"assistant_active_days": "nope"}, {"assistant_active_days": [0]},
                 {"assistant_patrol_s": 1800},
                 {"assistant_model_sort": "fastest"}, {"assistant_model_id": 999},
                 {"assistant_model_id": -1}, {"assistant_outbound": [{"source": "dingtalk"}]},
                 {"assistant_outbound": "nope"}, {"assistant_queue_max": 10}):
        r = client.put("/api/assistant", json=body)
        assert r.status_code == 400
        if any(k in body for k in ("assistant_patrol_s", "assistant_active_days",
                                   "assistant_active_start", "assistant_active_end")):
            assert "days, start, end and interval_s" in r.json()["detail"]
    view = client.put("/api/assistant", json={
        "assistant_debounce_s": -5,
        "assistant_instruction_max": 0, "assistant_event_max": 9999, "assistant_model_id": client.model_id}).json()
    assert (view["debounce_s"], view["instruction_max"], view["event_max"]) == (0, 1, 5000)
    assert view["model_id"] == client.model_id and view["model_sort"] == "random"
    assert "patrol_s" not in view and "active_days" not in view


def test_off_by_default_nothing_answers(client):
    assert client.get("/api/meta").json()["assistant_enabled"] is False
    assert client.get("/api/assistant").json()["enabled"] is False  # readable while off
    assert client.post("/api/assistant/message", json={"text": "hi"}).status_code == 404
    assert client.post("/api/assistant/session").status_code == 404
    assert hook_event(client, "hi").status_code == 404  # even with a webhook-ticked token
    assert client.get("/api/assistants/webhook/tasks/rcpt_x", headers=client.hook).status_code == 404
    switch_on(client)
    assert client.post("/api/assistant/message", json={"text": "hi"}).json()["task_id"]
    assert client.post("/api/assistants/webhook", json={"text": "hi"}).status_code == 403  # the panel's token is not ticked
    assert client.post("/api/assistants/webhook", json={"text": "hi"},
                       headers={"Authorization": "Bearer nope"}).status_code == 401


def test_webhook_payload_validation(client):
    switch_on(client)
    assert client.post("/api/assistants/webhook", json={}, headers=client.hook).status_code == 400
    assert client.post("/api/assistants/webhook", json={"text": "  "}, headers=client.hook).status_code == 400
    assert client.post("/api/assistants/webhook", json={"text": "hi", "extra": []}, headers=client.hook).status_code == 400
    assert hook_event(client, "hi", extra={"build": 42}).status_code == 200
    # a priority is an int (ADR 0104): not a bool, a float or a string, and within 32 bits
    for bad in (True, 1.5, "1", 2 ** 31, -(2 ** 31) - 1):
        assert hook_event(client, "hi", priority=bad).status_code == 400
        assert post_event(client, "hi", priority=bad).status_code == 400
    assert hook_event(client, "hi", priority=2 ** 31 - 1).status_code == 200
    assert post_event(client, "hi", priority=-(2 ** 31)).status_code == 200
    # an event is kept short: all the waiting ones go to the model as one turn
    assert post_event(client, "hi", extra={"log": "x" * 3000}).status_code == 400
    assert hook_event(client, "hi", extra={"log": "x" * 3000}).status_code == 200
    assert post_event(client, "e" * 5000).json() == {"pending": True, "in_window": True}
    assert [len(e["text"]) for e in client.state.assistant.queue if e["kind"] == "event"][-1] == 2000


def test_webhook_instructions_debounce_into_one_turn(client):
    switch_on(client, assistant_debounce_s=2)
    one = hook_event(client, "build failed", message_id="e1", source_name="CI").json()
    assert set(one) == {"task_id", "waiting", "in_window"} and one["waiting"] is True
    assert one["in_window"] is True
    two = hook_event(client, "tests red", message_id="e2").json()
    assert two["task_id"] == one["task_id"]
    dup = hook_event(client, "build failed", message_id="e1").json()
    assert dup["duplicate"] is True and dup["task_id"] == one["task_id"]
    assert dup["in_window"] is True
    assert client.get(f"/api/tasks/{one['task_id']}").json()["status"] == "queued"  # held, not started
    three = hook_event(client, "deploy now", priority=5).json()
    assert three["task_id"] == one["task_id"]
    task = wait_task(client, one["task_id"])
    assert task["status"] == "succeeded"
    assert task["instruction"].count("<instruction ") == 3
    assert task["instruction"].startswith("（输入任务来源：Webhook 指令）\n\n<webhook-instructions>\n"
                                          '<instruction source_name="外部系统" priority="5">\ndeploy now\n</instruction>')
    assert task["instruction"].rstrip().endswith("</webhook-instructions>")
    # in the turn: the highest priority first, then as they came
    assert task["instruction"].index("deploy now") < task["instruction"].index("build failed") < task["instruction"].index("tests red")


def test_webhook_replies_report_the_window_at_arrival(client, monkeypatch):
    """ADR 0111: every reply carries the judgment made when the request arrived,
    including a duplicate whose first request arrived in a different window."""
    switch_on(client, assistant_debounce_s=0)
    receipt = hook_event(client, "fix it", message_id="w1").json()
    assert set(receipt) == {"task_id", "waiting", "in_window"} and receipt["in_window"] is True
    assert post_event(client, "build failed").json() == {"pending": True, "in_window": True}
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: False)
    dup = hook_event(client, "fix it", message_id="w1").json()
    assert dup["duplicate"] is True and dup["task_id"] == receipt["task_id"]
    assert dup["in_window"] is False
    assert hook_event(client, "outside", message_id="w2").json() == {"pending": True, "in_window": False}
    assert post_event(client, "outside event", message_id="w3").json() == {"pending": True, "in_window": False}
    monkeypatch.undo()
    again = hook_event(client, "fix it", message_id="w1").json()
    assert again["duplicate"] is True and again["in_window"] is True


def test_out_of_window_input_queues_and_drains_one_turn_at_a_time(client, monkeypatch):
    """Outside the window everything waits (ADR 0073); when it opens, the queue
    lets one turn out at a time (ADR 0104): the page message first, then the
    instruction and the events, the earlier first among equal priorities."""
    switch_on(client, assistant_debounce_s=0)
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: False)
    assert hook_event(client, "night build failed", message_id="e1", source_name="CI").json() == {"pending": True, "in_window": False}
    dup = hook_event(client, "night build failed", message_id="e1").json()
    assert dup["duplicate"] is True and dup["task_id"] is None and dup["in_window"] is False
    # the two addresses keep their own message ids
    assert post_event(client, "disk 91%", message_id="e1", source_name="监控").json() == {"pending": True, "in_window": False}
    assert client.post("/api/assistant/message", json={"text": "帮我看看"}).json() == {"queued": True}
    assert len(client.state.assistant.queue) == 3
    monkeypatch.undo()
    sid = client.get("/api/assistant").json()["session_id"] or client.portal.call(client.state.assistant.ensure_session)
    texts = lambda: [t["instruction"] for t in client.get(f"/api/sessions/{sid}").json()["tasks"]]
    for n in (1, 2, 3):
        client.portal.call(client.state.assistant.tick)
        wait_for(lambda: len(texts()) >= n)  # the background tick may have let it out already
        wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][-1]["id"])
    assert not client.state.assistant.queue
    panel, instruction, events = texts()
    assert panel == "（输入任务来源：值守页面）\n\n帮我看看"
    assert instruction == ("（输入任务来源：Webhook 指令）\n\n<webhook-instructions>\n"
                           '<instruction source_name="CI" priority="0">\nnight build failed\n</instruction>\n</webhook-instructions>')
    assert events == ("（输入任务来源：Webhook 事件）\n\n<webhook-events>\n"
                      '<event source_name="监控" priority="0">\ndisk 91%\n</event>\n</webhook-events>')


def test_a_full_queue_drops_the_lowest_priority_and_alerts_once_then_sums_up(client, monkeypatch):
    """Each kind has its own limit (ADR 0104): over it, the lowest priority
    goes, the earliest of equals, the newcomer too when it is the lowest. The
    first drop alerts at once; the rest are told together when the queue next
    lets a turn out. Page messages take no place and are never dropped."""
    with_alerts(client, assistant_instruction_max=2, assistant_event_max=1, assistant_debounce_s=0)
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: False)
    queued = lambda kind: [(e["text"], e["priority"]) for e in client.state.assistant.queue if e["kind"] == kind]
    assert hook_event(client, "a", priority=1).json() == {"pending": True, "in_window": False}
    assert hook_event(client, "b", priority=0).json() == {"pending": True, "in_window": False}
    assert hook_event(client, "c", priority=5).json() == {"pending": True, "in_window": False}  # b, the lowest, goes
    assert queued("instruction") == [("a", 1), ("c", 5)]
    assert len(notices(client)) == 1 and "队列已满" in notices(client)[0] and "优先级 0 的值守指令：b" in notices(client)[0]
    assert hook_event(client, "d", priority=0, message_id="m-d").json() == {"dropped": True, "in_window": False}  # the newcomer is the lowest
    assert hook_event(client, "d", priority=9, message_id="m-d").json() == {"pending": True, "in_window": False}  # a dropped one is not remembered
    assert queued("instruction") == [("c", 5), ("d", 9)]  # a went: of the lowest, the earliest
    assert post_event(client, "x").json() == {"pending": True, "in_window": False}
    assert post_event(client, "y").json() == {"pending": True, "in_window": False}  # equal priorities: the earlier one goes
    assert queued("event") == [("y", 0)]
    for i in range(3):
        assert client.post("/api/assistant/message", json={"text": f"msg {i}"}).json() == {"queued": True}
    assert len(notices(client)) == 1  # only the first drop alerted at once
    monkeypatch.undo()
    client.portal.call(client.state.assistant.tick)
    assert len(notices(client)) == 2
    assert notices(client)[1] == "值守的未处理队列积压期间又淘汰了值守指令 2 条、值守事件 1 条。"


def test_the_queue_dialog_lists_turns_in_the_order_they_will_go(client, monkeypatch):
    """ADR 0104: page messages first; then the instruction groups and the batch
    of events by the highest priority inside; the items of one turn together,
    instructions by priority, events as they came; the inspections last."""
    switch_on(client, assistant_debounce_s=60)
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: False)
    hook_event(client, "inst a", priority=0)
    post_event(client, "event x", priority=1)
    hook_event(client, "inst b", priority=3)
    post_event(client, "event y", priority=0)
    client.post("/api/assistant/message", json={"text": "page"})
    client.state.assistant._queue_append("inspection", "巡检", "巡检")
    items = client.get("/api/assistant/queue").json()["items"]
    assert [(e["kind"], e["text"], e["priority"]) for e in items] == [
        ("panel", "page", None),
        ("instruction", "inst b", 3), ("instruction", "inst a", 0),  # one group: within the debounce window
        ("event", "event x", 1), ("event", "event y", 0),
        ("inspection", "巡检", None)]
    assert items[1]["turn"] == items[2]["turn"] and items[1]["turn_size"] == 2
    assert items[3]["turn"] == items[4]["turn"] != items[1]["turn"]
    assert client.get("/api/assistant").json()["queue_length"] == 6


def test_instructions_group_by_the_debounce_window(client, monkeypatch):
    """Instructions waiting in the queue form one turn per debounce window, and
    a group waits until its window has passed (ADR 0104)."""
    switch_on(client, assistant_debounce_s=1)
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: False)
    hook_event(client, "one")
    hook_event(client, "two")
    time.sleep(1.1)
    hook_event(client, "three")
    turns = [e["turn"] for e in client.get("/api/assistant/queue").json()["items"]]
    assert turns[0] == turns[1] != turns[2]
    monkeypatch.undo()
    sid = client.portal.call(client.state.assistant.ensure_session)
    texts = lambda: [t["instruction"] for t in client.get(f"/api/sessions/{sid}").json()["tasks"]]
    client.portal.call(client.state.assistant.tick)
    wait_for(lambda: len(texts()) == 1)
    assert "one" in texts()[0] and "two" in texts()[0] and "three" not in texts()[0]


def test_an_event_waits_its_debounce_and_holds_off_instructions(client):
    """An event always waits in the queue, without a receipt, until the debounce
    window from the first one has passed; while it waits, the sentinel is not
    idle, so an instruction queues behind it by priority instead of starting a
    held turn (ADR 0104)."""
    switch_on(client, assistant_debounce_s=60)
    assert post_event(client, "build red").json() == {"pending": True, "in_window": True}
    assert hook_event(client, "fix it").json() == {"pending": True, "in_window": True}
    client.portal.call(client.state.assistant.tick)
    assert client.state.assistant._busy() is False  # nothing ripe yet: no turn
    assert [e["kind"] for e in client.state.assistant.queue] == ["event", "instruction"]


def test_the_old_queue_limit_is_dropped_without_carrying_it_over(tmp_path):
    d = Database(tmp_path / "q.db")
    try:
        d.set_setting("assistant_queue_max", 7)
        assistant.drop_queue_max(d)
        assert not d.has_setting("assistant_queue_max")
        assert (assistant.queue_cap(d, "instruction"), assistant.queue_cap(d, "event")) == (50, 100)
    finally:
        d.close()


def test_the_queue_dialog_cancels_one_pending_event(client, monkeypatch):
    switch_on(client, **contents([item("甲", start="00:01", end="00:02")]))
    assert client.post("/api/assistant/message", json={"text": "第一条"}).json() == {"queued": True}
    assert client.post("/api/assistant/message", json={"text": "第二条"}).json() == {"queued": True}
    items = client.get("/api/assistant/queue").json()["items"]
    assert [e["text"] for e in items] == ["第一条", "第二条"]  # oldest first, each with an id
    assert client.delete(f"/api/assistant/queue/{items[0]['id']}").json() == {"removed": True}
    rest = client.get("/api/assistant/queue").json()["items"]
    assert [e["text"] for e in rest] == ["第二条"]
    # the queue moved on (or the dialog was stale): nothing to remove, no error
    assert client.delete(f"/api/assistant/queue/{items[0]['id']}").json() == {"removed": False}


def test_the_heartbeat_patrols_when_idle_and_carries_the_last_summary(client):
    switch_on(client, **contents([item("甲", interval_s=60)]))
    state = client.state
    backdate(state.assistant, 1)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 1)
    first = wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][0]["id"])
    assert first["instruction"] == "甲"
    assert first["status"] == "succeeded"
    assert state.assistant._last_heartbeat_summary == "hello from the sentinel"
    backdate(state.assistant, 1)
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 2)
    second = wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][1]["id"])
    assert second["instruction"] == "甲"


def test_no_heartbeat_while_sentinel_turn_running_or_queued(client, monkeypatch):
    """Running or queued sentinel turns block the idle heartbeat (ADR 0092)."""
    switch_on(client, **contents([item("甲", interval_s=60)]))
    state = client.state
    # 用一次带工具调用的回复让这一轮真的停在运行中，否则默认脚本会立刻结束
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]
    out = client.post("/api/assistant/message", json={"text": "long running task"}).json()
    task_id = out["task_id"]
    wait_for(lambda: client.get(f"/api/tasks/{task_id}").json()["status"] in ("running", "queued"))
    backdate(state.assistant, 1)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    tasks_before = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    time.sleep(0.2)
    tasks_after = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    assert tasks_after == tasks_before, "heartbeat should not fire while a turn is running/queued"
    client.portal.call(state.tasks.cancel, task_id)
    wait_task(client, task_id)
    # backdate again to let one interval pass before ticking.
    client.fake.scripts["m"] = [sse("hello from the sentinel")]
    backdate(state.assistant, 1)
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) > tasks_after)
    heartbeat_task = wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][-1]["id"])
    assert heartbeat_task["instruction"] == "甲"


def test_interval_restarts_after_terminal_status(client):
    """An inspection item's interval restarts when that item's turn reaches a
    terminal state (ADR 0140); input tasks do not reset it."""
    switch_on(client, assistant_model_id=client.model_id, **contents([item("甲", interval_s=60)]))
    state = client.state
    out = client.post("/api/assistant/message", json={"text": "first task"}).json()
    first_task = wait_task(client, out["task_id"])
    sid = client.get("/api/assistant").json()["session_id"]
    assert first_task["status"] == "succeeded"
    client.portal.call(state.assistant.tick)
    tasks_after_first = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    time.sleep(0.1)
    tasks_after_tick = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    assert tasks_after_tick == tasks_after_first, "heartbeat should not fire immediately after success"
    view = client.get("/api/assistant").json()
    next_patrol = view["next_patrol_at"]
    assert next_patrol > time.time() + 50
    assert next_patrol < time.time() + 70
    # the same-model retries are spent and the turn fails; a network error is
    # retryable and does not cool the pinned model (ADR 0102 revision)
    client.fake.scripts["m"] = [httpx.ConnectError("refused")]
    out2 = client.post("/api/assistant/message", json={"text": "failing task"}).json()
    failed_task = wait_task(client, out2["task_id"])
    assert failed_task["status"] == "failed"
    client.portal.call(state.assistant.tick)
    tasks_after_fail = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    time.sleep(0.1)
    tasks_after_tick2 = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    assert tasks_after_tick2 == tasks_after_fail, "heartbeat should not fire immediately after failure"
    client.fake.scripts["m"] = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]
    out3 = client.post("/api/assistant/message", json={"text": "to be cancelled"}).json()
    wait_for(lambda: client.get(f"/api/tasks/{out3['task_id']}").json()["status"] in ("running", "queued"))
    client.portal.call(state.tasks.cancel, out3["task_id"])
    cancelled_task = wait_task(client, out3["task_id"])
    assert cancelled_task["status"] == "cancelled"
    client.portal.call(state.assistant.tick)
    tasks_after_cancel = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    time.sleep(0.1)
    tasks_after_tick3 = len(client.get(f"/api/sessions/{sid}").json()["tasks"])
    assert tasks_after_tick3 == tasks_after_cancel, "heartbeat should not fire immediately after cancellation"


def test_next_patrol_at_follows_per_item_due_times(client):
    """next_patrol_at is the earliest due time of the enabled items and is not
    reset by input tasks (ADR 0140)."""
    switch_on(client, **contents([item("甲", interval_s=60)]))
    state = client.state
    view = client.get("/api/assistant").json()
    next_patrol_start = view["next_patrol_at"]
    assert next_patrol_start is not None and 50 < next_patrol_start - time.time() < 70
    out = client.post("/api/assistant/message", json={"text": "test"}).json()
    view = client.get("/api/assistant").json()
    assert view["next_patrol_at"] is not None
    wait_task(client, out["task_id"])
    view_during = client.get("/api/assistant").json()["next_patrol_at"]
    assert view_during is not None
    wait_task(client, out["task_id"])
    view_after = client.get("/api/assistant").json()["next_patrol_at"]
    assert view_after >= view_during - 5
    backdate(state.assistant, 1, seconds=0)  # due now on a picked day
    view = client.get("/api/assistant").json()
    assert view["next_patrol_at"] <= time.time() + 1



def test_the_resident_session_is_created_once_and_hidden_from_the_chat_list(client, tmp_path):
    info = switch_on(client)
    assert info["session_id"] is None
    first = client.post("/api/assistant/session").json()
    assert first["cwd"] == str(tmp_path / "assistant")
    assert client.post("/api/assistant/session").json()["session_id"] == first["session_id"]
    session = client.get(f"/api/sessions/{first['session_id']}").json()
    options = session["options"]  # the API hands it over already parsed
    assert session["caller"] == "assistant"
    assert options["schedules"] is False and options["compaction_threshold"] == 0.2
    assert session["model_id"] is None and session["auto_order"] == "random"  # random draws afresh every turn
    assert first["session_id"] not in [s["id"] for s in client.get("/api/sessions").json()["items"]]
    assert client.get("/api/assistant").json()["session_id"] == first["session_id"]


def test_the_model_pick_follows_the_settings(client):
    switch_on(client, assistant_model_sort="low")
    sid = client.post("/api/assistant/session").json()["session_id"]
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["auto_order"] == "low" and session["model_id"] is None
    client.state.db.set_setting("assistant_session_id", "")  # forget it: the next use recreates
    switch_on(client, assistant_model_id=client.model_id)
    pinned = client.get(f"/api/sessions/{client.post('/api/assistant/session').json()['session_id']}").json()
    assert pinned["model_id"] == client.model_id and pinned["auto_order"] is None


def test_changing_the_model_after_the_session_exists_applies_to_later_turns(client):
    switch_on(client, assistant_model_sort="low", )
    sid = client.post("/api/assistant/session").json()["session_id"]
    before = client.get(f"/api/sessions/{sid}").json()
    assert before["auto_order"] == "low" and before["model_id"] is None

    switch_on(client, assistant_model_id=client.model_id)
    out = client.post("/api/assistant/message", json={"text": "巡检"}).json()
    assert wait_task(client, out["task_id"])["status"] == "succeeded"
    after = client.get(f"/api/sessions/{sid}").json()
    assert after["model_id"] == client.model_id and after["auto_order"] is None
    selected = client.state.db.all(
        "SELECT data FROM events WHERE task_id = ? AND type = 'model_selected'", (out["task_id"],))
    assert json.loads(selected[0]["data"]).get("pinned") is True

    assert client.put("/api/assistant", json={"assistant_model_id": 0,
                                                "assistant_model_sort": "high"}).status_code == 200
    switched = client.get(f"/api/sessions/{sid}").json()
    assert switched["model_id"] is None and switched["auto_order"] == "high"


def test_a_drifted_session_pin_is_realigned_to_the_setting(client):
    """The session dialog can pin the resident session to another model behind
    the setting's back (PUT /sessions/{sid}); the next message follows the
    assistant setting, not the stale pin (ADR 0080)."""
    other = add_model(client.state.db, "other")
    client.fake.scripts["other"] = [sse("hello from the other")]
    switch_on(client, assistant_model_id=client.model_id,
              )
    sid = client.post("/api/assistant/session").json()["session_id"]
    assert client.get(f"/api/sessions/{sid}").json()["model_id"] == client.model_id

    assert client.put(f"/api/sessions/{sid}", json={"model_id": other}).status_code == 200
    assert client.get(f"/api/sessions/{sid}").json()["model_id"] == other

    # no settings save in between: the message still speaks with the setting's model
    out = client.post("/api/assistant/message", json={"text": "巡检"}).json()
    assert wait_task(client, out["task_id"])["status"] == "succeeded"
    assert client.get(f"/api/sessions/{sid}").json()["model_id"] == client.model_id
    selected = client.state.db.all(
        "SELECT data FROM events WHERE task_id = ? AND type = 'model_selected'", (out["task_id"],))
    assert json.loads(selected[0]["data"]).get("pinned") is True
    assert client.fake.requests[-1]["model"] == "m"


def test_random_draws_afresh_every_turn(client):
    """The sentinel's random is an order, not a one-time pin (ADR 0033, 0080):
    the session keeps auto_order "random" and every turn draws again, never
    staying on the model of the turn before. A model an older version drew
    once and pinned is let go of at the next message."""
    spare = add_model(client.state.db, "spare")
    client.fake.scripts["spare"] = [sse("hello from the spare")]
    client.state.scheduler.rng = random.Random(7)
    switch_on(client, )  # 自动：随机
    sid = client.post("/api/assistant/session").json()["session_id"]
    row = client.get(f"/api/sessions/{sid}").json()
    assert row["model_id"] is None and row["auto_order"] == "random"
    client.state.db.update_session(sid, model_id=spare, auto_order=None)  # the old once-drawn pin
    used = []
    for i in range(12):
        out = client.post("/api/assistant/message", json={"text": f"第 {i} 条"}).json()
        assert wait_task(client, out["task_id"])["status"] == "succeeded"
        used.append(client.fake.requests[-1]["model"])
    assert set(used) == {"m", "spare"}
    row = client.get(f"/api/sessions/{sid}").json()
    assert row["model_id"] is None and row["auto_order"] == "random"


def test_the_preset_prompt_is_injected_into_the_system_prompt(client):
    switch_on(client, **{**contents(DEFAULT_ITEMS),
                        "assistant_input_mode": "<mode>你是值守哨兵。发现异常先自查，再决定是否发消息。</mode>"})
    sid = client.post("/api/assistant/session").json()["session_id"]
    assert "你是值守哨兵" in client.get(f"/api/sessions/{sid}/info").json()["system_prompt"]
    out = client.post("/api/assistant/message", json={"text": "巡检"}).json()
    assert wait_task(client, out["task_id"])["status"] == "succeeded"
    system = client.fake.requests[-1]["messages"][0]
    assert system["role"] == "system" and "你是值守哨兵" in system["content"]


def test_the_pusher_reads_its_own_turns_only(client):
    switch_on(client)
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    integration = integration_message(client).json()
    wait_task(client, integration["task_id"])
    out = client.post("/api/assistant/message", json={"text": "巡检"}).json()
    assert wait_task(client, out["task_id"])["status"] == "succeeded"
    body = client.get(f"/api/assistants/webhook/tasks/{out['task_id']}", headers=client.hook).json()
    assert body["status"] == "succeeded" and body["result"] == "hello from the sentinel"
    assert client.get(f"/api/assistants/webhook/tasks/{out['task_id']}").status_code == 403
    assert client.get("/api/assistants/webhook/tasks/rcpt_missing", headers=client.hook).status_code == 404
    # a turn of an integration session is nobody's to read here
    assert client.get(f"/api/assistants/webhook/tasks/{integration['task_id']}",
                      headers=client.hook).status_code == 404


def test_send_message_reaches_every_allowlisted_target(client):
    """send_message 只带正文，写给外发白名单里的每个目标（3ca21fd 起的设计，模型不再自选目标）。"""
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    out = integration_message(client).json()
    wait_task(client, out["task_id"])
    switch_on(client, assistant_outbound=[{"source": "dingtalk", "conversation": CONV}])
    state = client.state
    assert state.assistant.has_outbound() is True
    client.fake.scripts["m"] = [
        sse(tool_calls=[{"name": "send_message", "arguments": {"text": "巡检完成，一切正常"}}]),
        sse("已上报"),
    ]
    typed = client.post("/api/assistant/message", json={"text": "巡检并把结果发到群里"}).json()
    done = wait_task(client, typed["task_id"])
    assert done["status"] == "succeeded", done["error"]
    notices = [e for e in state.integrations.events_after("dingtalk", 0) if e["type"] == "notice"]
    assert len(notices) == 1
    assert notices[0]["data"]["text"] == "巡检完成，一切正常" and notices[0]["data"]["trigger"] == "assistant"
    assert notices[0]["task_id"] == typed["task_id"]
    assert notices[0]["data"]["extra"] == {"reply_token": "rt-m1"}  # the messenger's owns() check passes
    switch_on(client, assistant_outbound=[])
    assert state.assistant.has_outbound() is False  # the tool is not assembled any more


def test_send_message_reports_a_refused_target_as_a_tool_error(client, tmp_path):
    """白名单里的会话已不存在时，模型拿到的是可读的 ToolError，而不是 AttributeError。"""
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    switch_on(client)
    client.state.db.set_setting("assistant_outbound", [{"source": "dingtalk", "conversation": "dm-gone"}])
    tool = client.state.assistant.outbound_tool()
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"id": "rcpt_t"})
    with pytest.raises(ToolError, match="no such integration conversation"):
        client.portal.call(tool.handler, {"text": "巡检完成"}, ctx)


def test_assistant_wakes_are_not_exchanges():
    base = {"mode": "chat", "models": '["fake/m"]'}
    assert is_exchange({**base, "caller": "panel"}, "succeeded")
    assert not is_exchange({**base, "caller": "assistant"}, "succeeded")  # webhook and heartbeat wakes
    assert not is_exchange({**base, "caller": "assistant"}, "failed")
    assert not is_exchange({**base, "caller": "schedule"}, "succeeded")


def test_the_prompt_preview_shows_the_trigger_paragraph(client, tmp_path):
    """ADR 0083: the preview assembles a turn of the assistant session under
    the saved settings; the trigger picks the mode paragraph, which lives in
    the system prompt (ADR 0073). Readable while off: the settings page works
    before the switch does."""
    p = client.get("/api/assistant/prompt-preview?trigger=input").json()
    assert "{cwd}" in p["system_prompt"] and p["cwd"] == str(tmp_path / "assistant")
    assert p["user_blocks"][0]["text"].startswith("（输入任务来源：值守页面）\n\n{text}")
    assert p["user_blocks"][1]["text"].startswith(
        '（输入任务来源：Webhook 指令）\n\n<webhook-instructions>\n<instruction source_name="{source_name}" priority="{priority}">')
    assert p["user_blocks"][2]["text"].startswith(
        '（输入任务来源：Webhook 事件）\n\n<webhook-events>\n<event source_name="{source_name}" priority="{priority}">')
    assert {"{cwd}", "{text}", "{source_name}", "{priority}"} <= set(p["variables"]) and p["tokens"] > 0
    names = [tool["function"]["name"] if "function" in tool else tool["name"] for tool in json.loads(p["tools"])]
    assert "send_message" in names and "schedule_create" not in names  # no session yet: no alarm clocks
    assert "session_id" in p["system_prompt"]  # the memory section names it as a variable
    # the trigger picks the paragraph, and the two never mix
    switch_on(client, assistant_input_mode="<mode>输入段落XYZ</mode>",
              assistant_idle_mode="<mode>巡检段落ABC</mode>",
              assistant_inspection_items=DEFAULT_ITEMS)
    got = client.get("/api/assistant/prompt-preview?trigger=input").json()
    assert "输入段落XYZ" in got["system_prompt"] and "巡检段落ABC" not in got["system_prompt"]
    heart = client.get("/api/assistant/prompt-preview?trigger=heartbeat").json()
    assert "巡检段落ABC" in heart["system_prompt"] and "输入段落XYZ" not in heart["system_prompt"]
    assert len(heart["user_blocks"]) == 1
    assert heart["user_blocks"][0]["text"] == assistant.ASSISTANT_INSPECTION_CONTENT
    assert "{text}" not in heart["variables"]  # the heartbeat note is fixed text
    assert client.get("/api/assistant/prompt-preview?trigger=nope").status_code == 400


def test_assistant_mode_settings_are_validated_together(client):
    view = client.get("/api/assistant").json()
    for key in ("idle_mode", "input_mode", "inspection_items",
                "idle_mode_template", "input_mode_template", "inspection_template"):
        assert key in view
    assert view["idle_mode_template"] == assistant.ASSISTANT_IDLE_MODE
    assert view["input_mode_template"] == assistant.ASSISTANT_INPUT_MODE
    assert view["inspection_template"] == assistant.ASSISTANT_INSPECTION_CONTENT
    # startup migration already folded the default into the saved list
    assert view["inspection_items"] == before_items(client)

    before = client.get("/api/assistant").json()
    one_item = [item("x")]
    for body in ({"assistant_idle_mode": "<mode>x</mode>"},
                 {"assistant_input_mode": "<mode>x</mode>"},
                 {"assistant_inspection_items": one_item}):
        assert client.put("/api/assistant", json=body).status_code == 400
    body = {"assistant_idle_mode": 1, "assistant_input_mode": "<mode>x</mode>",
            "assistant_inspection_items": one_item}
    assert client.put("/api/assistant", json=body).status_code == 400
    for idle in ("<mode></mode>", "x<mode>y</mode>", "<mode>y</mode>z",
                 "<mode><mode>y</mode>", "<mode>y</mode></mode>"):
        body = {"assistant_idle_mode": idle, "assistant_input_mode": "<mode>x</mode>",
                "assistant_inspection_items": one_item}
        assert client.put("/api/assistant", json=body).status_code == 400
    for items, said in (("x", "must be a list"), (None, "must be a list"),
                        ([item("x"), item("   ", False)], "item 2 must not be empty"),
                        ([{"text": 1, "enabled": True}], "item 1 must be"),
                        ([{"text": "x", "enabled": "yes"}], "item 1 must be"),
                        ([{**item("x"), "days": [8]}], "item 1 days"),
                        ([{**item("x"), "days": "nope"}], "item 1 days"),
                        ([{**item("x"), "days": [True]}], "item 1 days"),
                        ([{**item("x"), "interval_s": 59}], "item 1 interval_s"),
                        ([{**item("x"), "interval_s": "nope"}], "item 1 interval_s"),
                        ([{**item("x"), "interval_s": True}], "item 1 interval_s"),
                        ([item("x")] * (assistant.INSPECTION_ITEMS_MAX + 1), "at most")):
        body = {"assistant_idle_mode": "<mode>x</mode>", "assistant_input_mode": "<mode>x</mode>",
                "assistant_inspection_items": items}
        r = client.put("/api/assistant", json=body)
        assert r.status_code == 400 and said in r.json()["detail"], (items, r.text)
    body = {"assistant_idle_mode": "<mode>x</mode>", "assistant_input_mode": "<mode>x</mode>",
            "assistant_inspection_items": one_item, "assistant_inspection_content": "y"}
    assert client.put("/api/assistant", json=body).status_code == 400  # the single text is gone
    after = client.get("/api/assistant").json()
    assert after["idle_mode"] == before["idle_mode"]
    assert after["input_mode"] == before["input_mode"]
    assert after["inspection_items"] == before["inspection_items"]

    body = {"assistant_idle_mode": "  <mode>\nnew idle\n</mode>\n ",
            "assistant_input_mode": "\t<mode>new input</mode>\n",
            "assistant_inspection_items": [{"text": "  hello  ", "enabled": True, "days": [3, 1, 3], "interval_s": 120},
                                           {"text": "\n第二条\n", "enabled": False}, {"text": "third"}]}
    r = client.put("/api/assistant", json=body)
    assert r.status_code == 200
    view = r.json()
    assert view["idle_mode"] == "<mode>\nnew idle\n</mode>"
    assert view["input_mode"] == "<mode>new input</mode>"
    assert view["inspection_items"] == [item("hello", True, [1, 3], 120),
                                        item("第二条", False), item("third")]  # defaults: enabled on, daily, 1800s
    # every content off is allowed: that is idle inspection off (ADR 0104)
    body["assistant_inspection_items"] = [item("hello", False)]
    assert client.put("/api/assistant", json=body).status_code == 200


def test_no_inspection_content_at_all_still_takes_events(client, monkeypatch):
    """The inspection list may be saved empty (ADR 0108): the sentinel then
    never patrols, and the webhook inputs come in and are handled as before."""
    switch_on(client, assistant_debounce_s=0, **contents([]))
    view = client.get("/api/assistant").json()
    assert view["inspection_items"] == [] and view["next_patrol_at"] is None
    db, manager = client.state.db, client.state.assistant
    assert assistant.inspection_items(db) == [] and not assistant.patrolling(db)
    assert client.get("/api/assistant/prompt-preview?trigger=heartbeat").json()["user_blocks"] == []

    backdate(manager, 1)
    client.portal.call(manager.tick)
    assert manager.queue_items() == [] and manager.session_id() is None  # nothing patrolled

    r = client.post("/api/assistants/events", headers=client.hook,
                    json={"text": "张三 的私聊超过 30 分钟未回复", "source_name": "钉钉未回复", "priority": 5})
    # no enabled items: ADR 0108 keeps inputs flowing (inspection_window is open)
    assert r.status_code == 200 and r.json() == {"pending": True, "in_window": True}
    assert [e["kind"] for e in manager.queue_items()] == ["event"]
    client.portal.call(manager.tick)  # the queue lets the batch of events out as one turn
    assert manager.queue_items() == []
    sid = manager.session_id()
    turns = db.all("SELECT instruction FROM tasks WHERE session_id = ?", (sid,))
    assert len(turns) == 1 and "张三 的私聊超过 30 分钟未回复" in turns[0]["instruction"]
    assert turns[0]["instruction"].startswith("（输入任务来源：Webhook 事件）")

    # the default comes back only on request: an emptied list stays empty
    assert client.get("/api/assistant").json()["inspection_items"] == []


def test_a_saved_single_inspection_text_becomes_the_first_item(client):
    """A database from before the list (ADR 0084) keeps its text as the one item (ADR 0104)."""
    client.state.db.set_setting("assistant_inspection_content", "旧的巡检内容")
    # the manager startup has already migrated the default list to the DB;
    # simulate a database from before the list was ever saved
    client.state.db.delete_setting("assistant_inspection_items")
    # the legacy single text is the one item, with the default daily / 1800s timing
    assert client.get("/api/assistant").json()["inspection_items"] == [item("旧的巡检内容")]
    heart = client.get("/api/assistant/prompt-preview?trigger=heartbeat").json()
    assert [b["text"] for b in heart["user_blocks"]] == ["旧的巡检内容"]
    switch_on(client, **contents([item("新的")]))
    assert client.get("/api/assistant").json()["inspection_items"] == [item("新的")]


# a reply that keeps its turn running until it is cancelled
STAY_RUNNING = [sse(tool_calls=[{"name": "bash", "arguments": {"command": "sleep 20"}}]), sse("never")]


def test_each_enabled_inspection_content_runs_as_its_own_turn(client):
    """One patrol queues every enabled item in order and the pending queue lets
    them into the session one turn at a time: the ones still waiting are in
    the queue, not the turn list. A disabled item is skipped and kept; no
    patrol starts until all have ended (ADR 0104)."""
    items = [item("巡检甲"), item("巡检乙", False), item("巡检丙")]
    switch_on(client, **contents(items))
    heart = client.get("/api/assistant/prompt-preview?trigger=heartbeat").json()
    assert [b["text"] for b in heart["user_blocks"]] == ["巡检甲", "巡检丙"]
    state = client.state
    client.fake.scripts["m"] = list(STAY_RUNNING)
    backdate(state.assistant, 1, 3)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    first = client.get(f"/api/sessions/{sid}").json()["tasks"]
    assert [t["instruction"] for t in first] == ["巡检甲"]
    wait_for(lambda: client.get(f"/api/tasks/{first[0]['id']}").json()["status"] == "running")
    assert [(e["kind"], e["text"]) for e in client.get("/api/assistant/queue").json()["items"]] == [("inspection", "巡检丙")]
    assert client.get("/api/assistant").json()["queue_length"] == 1
    client.portal.call(state.assistant.tick)  # a turn is running: nothing more leaves the queue
    assert len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 1
    client.fake.scripts["m"] = [sse("hello from the sentinel")]
    client.portal.call(state.tasks.cancel, first[0]["id"])
    wait_task(client, first[0]["id"])
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 2)
    turns = [wait_task(client, t["id"]) for t in client.get(f"/api/sessions/{sid}").json()["tasks"]]
    assert [t["instruction"] for t in turns] == ["巡检甲", "巡检丙"]
    assert [t["status"] for t in turns] == ["cancelled", "succeeded"]
    assert all(json.loads(state.db.get_task(t["id"])["meta"])["trigger"] == "idle_inspection" for t in turns)
    assert [json.loads(state.db.get_task(t["id"])["meta"])["inspection_index"] for t in turns] == [1, 3]
    assert not state.assistant.queue
    # the interval restarted when the last of them ended: no patrol right away
    client.portal.call(state.assistant.tick)
    time.sleep(0.1)
    assert len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 2
    assert client.get("/api/assistant").json()["inspection_items"] == items


def test_input_waiting_behind_a_patrol_goes_before_the_rest_of_it(client):
    """A page message that arrives while an inspection runs waits in the pending
    queue, and leaves it before the inspection contents still waiting (ADR 0104)."""
    items = [item("巡检甲"), item("巡检乙")]
    switch_on(client, **contents(items))
    state = client.state
    client.fake.scripts["m"] = list(STAY_RUNNING)
    backdate(state.assistant, 1, 2)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    first = client.get(f"/api/sessions/{sid}").json()["tasks"][0]
    wait_for(lambda: client.get(f"/api/tasks/{first['id']}").json()["status"] == "running")
    assert client.post("/api/assistant/message", json={"text": "帮我看看"}).json() == {"queued": True}
    assert [e["kind"] for e in state.assistant.queue] == ["inspection", "panel"]
    client.fake.scripts["m"] = [sse("hello from the sentinel")]
    client.portal.call(state.tasks.cancel, first["id"])
    wait_task(client, first["id"])
    texts = lambda: [t["instruction"] for t in client.get(f"/api/sessions/{sid}").json()["tasks"]]
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(texts()) == 2)
    assert texts()[1] == "（输入任务来源：值守页面）\n\n帮我看看"
    wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][1]["id"])
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(texts()) == 3)
    assert texts()[2] == "巡检乙"
    assert not state.assistant.queue


def test_assistant_mode_occupies_mode_slot_and_preserves_literal_cwd(client):
    mode_text = "<mode>MODEMARKER {cwd}</mode>"
    switch_on(client, **{**contents(DEFAULT_ITEMS), "assistant_input_mode": mode_text})
    p = client.get("/api/assistant/prompt-preview?trigger=input").json()
    assert "MODEMARKER {cwd}" in p["system_prompt"]
    assert "A person is talking with you" not in p["system_prompt"]
    out = client.post("/api/assistant/message", json={"text": "hi"}).json()
    task = wait_task(client, out["task_id"])
    assert task["status"] == "succeeded"
    system = client.fake.requests[-1]["messages"][0]["content"]
    assert "MODEMARKER {cwd}" in system
    assert "A person is talking with you" not in system


# -- per-item inspection timing (ADR 0140) -----------------------------------

def _weekdays(days=()):
    """ISO weekdays of today, so day-mask tests never depend on the clock."""
    return datetime.fromtimestamp(time.time()).isoweekday() in (days or ())


def test_each_item_has_its_own_weekdays_and_interval(client):
    """A: 60s daily, B: 120s only on today's weekday, C: 120s only on another
    weekday. Only due items on picked days join the queue, in list order."""
    today = datetime.fromtimestamp(time.time()).isoweekday()
    other = 1 if today != 1 else 2
    items = [item("甲", interval_s=60), item("乙", days=[today], interval_s=120),
             item("丙", days=[other], interval_s=120)]
    switch_on(client, **contents(items))
    state = client.state
    backdate(state.assistant, 1, 2, 3)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 1)
    first = client.get(f"/api/sessions/{sid}").json()["tasks"][0]
    assert first["instruction"] == "甲"
    assert [(e["kind"], e["text"]) for e in state.assistant.queue] == [("inspection", "乙")]
    assert state.assistant._item_due[3] < time.monotonic()  # closed weekday stays due
    # a closed weekday never fires while its item is due
    state.assistant.queue.clear()
    client.portal.call(state.assistant.tick)
    time.sleep(0.1)
    assert len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 1


def test_only_that_items_terminal_turn_resets_its_timer(client):
    """Input tasks and other items' turns do not reset an item's due time."""
    switch_on(client, **contents([item("甲", interval_s=60), item("乙", interval_s=1800)]))
    state = client.state
    now = time.monotonic()
    state.assistant._item_due[1] = now + 600  # 600s left on item 1
    for text in ("input one", "input two"):
        out = client.post("/api/assistant/message", json={"text": text}).json()
        wait_task(client, out["task_id"])
    now = time.monotonic()
    assert 590 <= state.assistant._item_due[1] - now <= 610  # input did not reset it
    # running item 1 to a terminal state resets only item 1
    state.assistant._item_due[1] = time.monotonic() - 1
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) >= 3)
    task = wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][-1]["id"])
    assert task["instruction"] == "甲"
    assert 50 <= state.assistant._item_due[1] - time.monotonic() <= 70
    assert state.assistant._item_due[2] >= time.monotonic() + 1700  # item 2 untouched


def test_busy_due_item_is_merged_to_at_most_one_pending_turn(client):
    """While an inspection item is already waiting in the queue, repeated due
    ticks do not enqueue a duplicate (ADR 0140)."""
    items = [item("甲"), item("乙")]
    switch_on(client, **contents(items))
    state = client.state
    client.fake.scripts["m"] = list(STAY_RUNNING)
    backdate(state.assistant, 1, 2)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    first = client.get(f"/api/sessions/{sid}").json()["tasks"][0]
    wait_for(lambda: client.get(f"/api/tasks/{first['id']}").json()["status"] == "running")
    assert [e["text"] for e in state.assistant.queue] == ["乙"]
    # item 1 is still running, item 2 is queued: both are due again on the next tick
    backdate(state.assistant, 1, 2)
    for _ in range(3):
        client.portal.call(state.assistant.tick)
    assert [(e["kind"], e["text"]) for e in state.assistant.queue] == [("inspection", "乙")]
    client.fake.scripts["m"] = [sse("hello from the sentinel")]
    client.portal.call(state.tasks.cancel, first["id"])
    wait_task(client, first["id"])
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 2)
    assert wait_task(client, client.get(f"/api/sessions/{sid}").json()["tasks"][1]["id"])["instruction"] == "乙"
    assert not state.assistant.queue


def test_inspection_runs_in_its_own_hours_and_inputs_share_one_window(client, monkeypatch):
    """ADR 0141: inspection needs its own days ∩ hours ∩ interval; webhook
    and panel messages share 'any enabled item's days × hours'."""
    switch_on(client, **contents([item("甲", start="00:01", end="00:02")]))
    state = client.state
    assert not assistant.inspection_window(state.db)
    backdate(state.assistant, 1)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    assert sid is None  # closed item hours: inspection does not run
    backdate(state.assistant, 1)
    monkeypatch.setattr(assistant, "_item_in_window", lambda e, ts: True)
    client.portal.call(state.assistant.tick)
    sid = client.get("/api/assistant").json()["session_id"]
    assert sid is not None
    turns = client.get(f"/api/sessions/{sid}").json()["tasks"]
    assert len(turns) == 1 and turns[0]["instruction"] == "甲"
    assert wait_task(client, turns[0]["id"])["status"] == "succeeded"
    monkeypatch.undo()  # back to the item's real (closed) hours
    # outside the item's hours, both panel messages and webhook wait
    out = client.post("/api/assistant/message", json={"text": "窗外消息"}).json()
    assert out == {"queued": True}
    assert [(e["kind"], e["text"]) for e in state.assistant.queue] == [("panel", "窗外消息")]
    assert hook_event(client, "夜间", message_id="w1").json() == {"pending": True, "in_window": False}
    client.portal.call(state.assistant.tick)
    assert len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 1
    monkeypatch.setattr(assistant, "inspection_window", lambda db, now=None: True)
    client.portal.call(state.assistant.tick)
    wait_for(lambda: len(client.get(f"/api/sessions/{sid}").json()["tasks"]) == 2)
    assert "窗外消息" in client.get(f"/api/sessions/{sid}").json()["tasks"][1]["instruction"]
    assert hook_event(client, "白天指令", message_id="w2").json()["in_window"] is True


def test_webhook_uses_enabled_items_weekdays_and_hours(client):
    """Webhook in_window is any enabled item's days × hours, regardless of due
    times; when all items are off, ADR 0108 keeps inputs flowing (ADR 0141)."""
    today = datetime.fromtimestamp(time.time()).isoweekday()
    other = 1 if today != 1 else 2
    switch_on(client, assistant_debounce_s=0,
              **contents([item("甲", days=[today], start="00:01", end="00:02", interval_s=1800)]))
    # outside the item's hours: in_window false
    assert hook_event(client, "夜间", message_id="w1").json() == {"pending": True, "in_window": False}
    # open the window by switching to an all-day item on today's weekday
    switch_on(client, **contents([item("甲", days=[today], interval_s=1800)]))
    client.portal.call(client.state.assistant.tick)  # drain the earlier pending instruction
    receipt = hook_event(client, "白天", message_id="w2").json()
    assert set(receipt) == {"task_id", "waiting", "in_window"} and receipt["in_window"] is True
    # item on another weekday: in_window false
    switch_on(client, **contents([item("乙", days=[other], interval_s=1800)]))
    assert hook_event(client, "闭日", message_id="w3").json() == {"pending": True, "in_window": False}
    assert hook_event(client, "白天", message_id="w2").json()["in_window"] is False
    # no enabled item: inputs must not deadlock (ADR 0108)
    switch_on(client, **contents([]))
    assert hook_event(client, "无条目", message_id="w4").json()["in_window"] is True


def test_legacy_timing_migrates_on_start(tmp_path):
    """Old system-level days/interval are copied onto every saved item at start,
    including the legacy folded single item (ADR 0140)."""
    d = Database(tmp_path / "migrate.db")
    try:
        d.set_setting("assistant_active_days", [1, 2, 3, 4, 5])
        d.set_setting("assistant_patrol_s", 600)
        d.set_setting("assistant_inspection_items", [{"text": "甲", "enabled": True},
                                                     {"text": "乙", "enabled": False}])
        d.set_setting("assistant_heartbeat", False)
        assistant.migrate_inspection_timing(d)
        assistant.fold_heartbeat_switch(d)
        assert assistant.inspection_items(d) == [item("甲", False, [1, 2, 3, 4, 5], 600),
                                                 item("乙", False, [1, 2, 3, 4, 5], 600)]
        assert not d.has_setting("assistant_active_days") and not d.has_setting("assistant_patrol_s")
    finally:
        d.close()

    d = Database(tmp_path / "migrate2.db")
    try:
        d.set_setting("assistant_active_days", [6, 7])
        d.set_setting("assistant_patrol_s", 120)
        d.set_setting("assistant_inspection_content", "旧内容")
        assistant.migrate_inspection_timing(d)
        assert assistant.inspection_items(d) == [item("旧内容", True, [6, 7], 120)]
    finally:
        d.close()


def test_settings_save_keeps_per_item_timing_and_resets_changed_items(client):
    """The three-item group save must persist days/interval_s on every item and
    adjust the in-memory timers without losing unchanged ones (ADR 0140)."""
    switch_on(client, **contents([item("甲", interval_s=60), item("乙", interval_s=1800)]))
    state = client.state
    now = time.monotonic()
    state.assistant._item_due[1] = now + 90  # 30s left of the saved 60s interval
    state.assistant._item_due[2] = now + 900
    view = switch_on(client, **contents([item("甲", interval_s=120), item("丙", days=[1], interval_s=600)]))
    assert view["inspection_items"] == [item("甲", interval_s=120), item("丙", days=[1], interval_s=600)]
    now = time.monotonic()
    assert 80 <= state.assistant._item_due[1] - now <= 95  # unchanged item: kept counting
    assert 590 <= state.assistant._item_due[2] - now <= 605  # new item: fresh interval


def test_empty_days_is_rejected_on_save(client):
    """ADR 0141: each item must pick at least one weekday; an empty days list is
    rejected with 400 and not saved."""
    switch_on(client, **contents([item("甲", days=[1, 2], interval_s=1800)]))
    bad = [{"text": "乙", "enabled": True, "days": [], "interval_s": 600, "start": "", "end": ""}]
    r = client.put("/api/assistant", json=contents(bad))
    assert r.status_code == 400
    assert "days" in r.json()["detail"]
    # nothing changed on the server
    saved = assistant.inspection_items(client.state.db)
    assert [e["days"] for e in saved] == [[1, 2]]


def test_legacy_empty_days_migrates_to_every_day(tmp_path):
    """Old items saved with days=[] are migrated to every day ([1..7]), because
    an item must always pick at least one weekday (ADR 0141, ADR 0108)."""
    d = Database(tmp_path / "migrate3.db")
    try:
        d.set_setting("assistant_active_days", [1, 2, 3, 4, 5])
        d.set_setting("assistant_patrol_s", 600)
        d.set_setting("assistant_active_start", "09:00")
        d.set_setting("assistant_active_end", "18:00")
        d.set_setting("assistant_inspection_items",
                      [{"text": "甲", "enabled": True, "days": []},
                       {"text": "乙", "enabled": False, "days": []}])
        assistant.migrate_inspection_timing(d)
        items = assistant.inspection_items(d)
        assert [e["days"] for e in items] == [[1, 2, 3, 4, 5], [1, 2, 3, 4, 5]]
        assert [e["start"] for e in items] == ["09:00", "09:00"]
        assert [e["end"] for e in items] == ["18:00", "18:00"]
        assert [e["interval_s"] for e in items] == [600, 600]
        for key in ("assistant_active_days", "assistant_patrol_s",
                    "assistant_active_start", "assistant_active_end"):
            assert not d.has_setting(key)
    finally:
        d.close()
