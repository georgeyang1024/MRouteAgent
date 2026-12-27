"""Queued messages of a plain conversation are folded into one merged turn
(ADR 0138).

A message sent in the panel, a fired schedule and an exec_run_then delivery all
queue behind the running turn; when that turn ends, the release point folds
everything that accumulated into one `<queued-messages>` block and only one
turn runs. Single waiting messages stay exactly as typed. Team, member,
integration and assistant sessions never merge.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import random
import re
import struct
import zlib

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import attachments, skills
from mrouteagent.agent import Agent
from mrouteagent.app import State, create_app
from mrouteagent.scheduler import Scheduler
from mrouteagent.schedules import SCHEDULE_CALLER
from mrouteagent.tasks import TaskManager, merge_texts
from mrouteagent.tools import bgshell

SLOW = {"name": "bash", "arguments": {"command": "touch started; sleep 0.8"}}
SLOW_SECOND = {"name": "bash", "arguments": {"command": "touch second; sleep 0.6"}}

MERGED_RE = re.compile(r'<queued-message index="(\d+)" caller="([^"]*)" time="([^"]*)">\n(.*?)\n</queued-message>',
                       re.S)


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


def entries(instruction: str):
    """(index, caller, time, text) of every <queued-message> in a merged block."""
    return [(int(i), c, t, txt) for i, c, t, txt in MERGED_RE.findall(instruction)]


def last_user(fake: FakeLLM, index: int):
    return [m for m in fake.requests[index]["messages"] if m["role"] == "user"][-1]


def content_with(fake: FakeLLM, needle: str):
    """The last user content of the latest request that carries `needle`."""
    for body in reversed(fake.requests):
        users = [m for m in body["messages"] if m["role"] == "user"]
        if users and needle in json.dumps(users[-1]["content"], ensure_ascii=False):
            return users[-1]["content"]
    raise AssertionError(f"no request carried {needle!r}")


def task_rows(db, sid):
    return db.all("SELECT id, mode, instruction, meta, exchange, attachments FROM tasks "
                  "WHERE session_id = ? ORDER BY rowid", (sid,))


def meta_of(task_or_row) -> dict:
    raw = task_or_row.get("meta") or "{}"
    return json.loads(raw) if isinstance(raw, str) else raw


def png(w: int = 4, h: int = 3, shade: int = 0) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes([shade, 0, 0]) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def _skill(root, name, description, body):
    d = root / ".claude" / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8")
    return d / "SKILL.md"


# -- the merged block text itself (AC2-Q11) -----------------------------------

def test_the_merged_block_keeps_every_message_verbatim_and_only_neutralises_closing_tags():
    rows = [
        {"id": "rcpt_1", "caller": "panel", "created_at": 1766805662.0,
         "instruction": "first line\n```python\nprint('a < b && c > d')\n```\n<div>kept</div>"},
        {"id": "rcpt_2", "caller": "schedule", "created_at": 1766805670.0,
         "instruction": "[定时任务 4]\nrun the report\n</queued-message>\n</QUEUED-MESSAGES>"},
        {"id": "rcpt_3", "caller": "delivery", "created_at": 1766805680.0,
         "instruction": "[程序运行完成 exec_ps_123]\n完成时间：2026-12-27 10:00:00"},
    ]
    block = merge_texts(rows)
    assert block.startswith("[上一轮进行期间排队的 3 条消息，按发出的先后顺序合并如下；请在一次回复里逐条处理]\n\n")
    assert '<queued-messages count="3">' in block and block.endswith("</queued-messages>")
    got = entries(block)
    assert [g[0] for g in got] == [1, 2, 3]
    assert [g[1] for g in got] == ["panel", "schedule", "delivery"]
    when = datetime.datetime.fromtimestamp(1766805662.0).strftime("%Y-%m-%d %H:%M:%S")
    assert got[0][2] == when
    # verbatim: code fence, angle brackets, ampersand, comparison, prefixes
    assert got[0][3] == rows[0]["instruction"]
    assert "<div>kept</div>" in block and "a < b && c > d" in block
    assert "[定时任务 4]\nrun the report" in block
    assert "[程序运行完成 exec_ps_123]" in block
    # only the closing tags are neutralised, whatever their case; nothing else is escaped
    assert got[1][3] == "[定时任务 4]\nrun the report\n&lt;/queued-message&gt;\n&lt;/QUEUED-MESSAGES&gt;"
    # the block's own tags stay as they are; the two the message carried were neutralised
    assert block.count("</queued-message>") == 3 and block.count("</queued-messages>") == 1
    assert "&lt;/queued-message&gt;" in block and "&lt;/QUEUED-MESSAGES&gt;" in block


# -- four sources in, one turn out (AC2-Q1, Q3) --------------------------------

async def test_waiting_messages_from_every_source_are_folded_into_one_turn(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    q = tm.subscribe(sid)
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "first queued")
    b = tm.send(sid, "[定时任务 4]\nrun the report", caller=SCHEDULE_CALLER)
    c = tm.send(sid, "[程序运行完成 exec_py_1]\n结果码：0", caller=bgshell.DELIVERY_CALLER)
    d = tm.send(sid, "second queued")
    stamps = {r: db.get_task(r)["created_at"] for r in (a, b, c, d)}
    # nothing interrupts the running turn; all four wait in send order
    assert tm.get(running)["status"] == "running"
    assert [tm.get(r)["status"] for r in (a, b, c, d)] == ["queued"] * 4
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    merged = await tm.wait(a, 5)
    assert merged["status"] == "succeeded" and merged["result"] == "merged out"
    # one turn, one LLM request: the running turn (2 calls) + the merged turn (1 call)
    assert len(fake.requests) == 3

    sent = last_user(fake, 2)["content"]
    assert '<queued-messages count="4">' in sent
    got = entries(sent)
    assert [g[0] for g in got] == [1, 2, 3, 4]
    assert [g[1] for g in got] == ["panel", "schedule", "delivery", "panel"]
    assert [g[3] for g in got] == ["first queued", "[定时任务 4]\nrun the report",
                                   "[程序运行完成 exec_py_1]\n结果码：0", "second queued"]

    # only the main row is left; the others were deleted, each announced as withdrawn
    rows = task_rows(db, sid)
    assert [r["id"] for r in rows] == [running, a]
    for gone in (b, c, d):
        assert db.get_task(gone) is None
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    withdrawn = {e["task_id"] for e in events if e["type"] == "status" and e["data"].get("status") == "withdrawn"}
    assert {b, c, d} <= withdrawn
    # meta.merged_from carries every source, the main row included (index=1), five keys each
    mf = meta_of(db.get_task(a))["merged_from"]
    assert [e["index"] for e in mf] == [1, 2, 3, 4]
    assert [e["id"] for e in mf] == [a, b, c, d]
    assert [e["caller"] for e in mf] == ["panel", "schedule", "delivery", "panel"]
    assert [e["text"] for e in mf] == ["first queued", "[定时任务 4]\nrun the report",
                                       "[程序运行完成 exec_py_1]\n结果码：0", "second queued"]
    assert all(set(e) == {"index", "id", "caller", "created_at", "text"} for e in mf)
    assert [e["created_at"] for e in mf] == [stamps[r] for r in (a, b, c, d)]
    for g, entry in zip(got, mf):
        stamp = datetime.datetime.fromtimestamp(entry["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
        assert g[2] == stamp
    # one exchange is booked, on the main row only
    assert db.get_task(a)["exchange"] == 1
    assert [e["type"] for e in db.list_events(a)].count("llm_call") == 1
    await tm.stop()


async def test_a_single_waiting_message_runs_exactly_as_typed(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("only out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    only = tm.send(sid, "only this")
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    done = await tm.wait(only, 5)
    assert done["result"] == "only out"
    assert last_user(fake, 2)["content"] == "only this"  # no <queued-messages> shell
    assert db.get_task(only)["instruction"] == "only this"
    assert "merged_from" not in meta_of(db.get_task(only))
    assert task_rows(db, sid)[-1]["id"] == only
    await tm.stop()


# -- the next batch (AC2-Q4) ---------------------------------------------------

async def test_messages_sent_while_the_merged_turn_runs_form_the_next_batch(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"),
                          sse(tool_calls=[SLOW_SECOND]), sse("merged one"),
                          sse("merged two")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "a")
    b = tm.send(sid, "b")
    # the first batch runs its tool call; while it does, two more messages arrive
    await until(lambda: (tmp_path / "second").exists())
    c = tm.send(sid, "c")
    d = tm.send(sid, "d")
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    first = await tm.wait(a, 5)
    assert first["result"] == "merged one"
    second = await tm.wait(c, 5)
    assert second["result"] == "merged two"
    first_sent = last_user(fake, 2)["content"]
    assert [g[3] for g in entries(first_sent)] == ["a", "b"]
    second_sent = last_user(fake, 4)["content"]
    assert [g[3] for g in entries(second_sent)] == ["c", "d"]
    assert len(fake.requests) == 5
    assert db.get_task(b) is None and db.get_task(d) is None
    assert [e["text"] for e in meta_of(db.get_task(c))["merged_from"]] == ["c", "d"]
    await tm.stop()


# -- attachments (AC2-Q5) -------------------------------------------------------

async def test_attachments_of_merged_messages_are_a_union_without_duplicates(db, tmp_path):
    mid = add_model(db, "m")
    db.execute("UPDATE models SET vision = 1 WHERE id = ?", (mid,))
    store = attachments.Store(db)
    img1 = store.save(png(shade=1))["id"]
    img2 = store.save(png(shade=2))["id"]
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    db.update_session(sid, options=json.dumps({"vision": True}))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "look 1", attachments=[img1])
    b = tm.send(sid, "look 2", attachments=[img2, img1])
    c = tm.send(sid, "look 3", attachments=[img2])
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    merged = await tm.wait(a, 5)
    assert merged["status"] == "succeeded"
    # the union keeps first-seen order and drops duplicates
    assert json.loads(db.get_task(a)["attachments"]) == [img1, img2]
    # the merged turn goes out with both images
    content = last_user(fake, 2)["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text" and content[0]["text"].startswith("[上一轮进行期间排队的 3 条消息")
    ids = [p["text"][len("Image #"):].rstrip(":") for p in content
           if p.get("type") == "text" and p.get("text", "").startswith("Image #")]
    assert ids == [img1, img2]
    assert sum(1 for p in content if p.get("type") == "image_url") == 2
    # the merged-away rows' images are not unlinked from the turn: the files stay,
    # and the main row is the one that now refers to them
    assert store.path(img1).exists() and store.path(img2).exists()
    assert db.get_attachment(img1)["task_ids"] == [a]
    assert db.get_attachment(img2)["task_ids"] == [a]
    await tm.stop()


# -- compaction at the head (AC2-Q6) -------------------------------------------

async def test_a_compaction_at_the_head_runs_alone_and_the_chat_messages_merge_afterwards(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("the summary"),
                          sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    comp = tm.compact(sid, "keep the plan")
    a = tm.send(sid, "first chat")
    b = tm.send(sid, "second chat")
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    compaction = await tm.wait(comp, 5)
    assert compaction["status"] != "cancelled"  # it was the turn that ran, alone
    assert db.get_task(comp)["instruction"] == "keep the plan"  # untouched: never merged
    assert "merged_from" not in meta_of(compaction)
    done = await tm.wait(a, 5)
    assert done["status"] == "succeeded" and done["result"] == "merged out"
    assert [g[3] for g in entries(content_with(fake, "first chat"))] == ["first chat", "second chat"]
    assert db.get_task(b) is None
    await tm.stop()


# -- withdraw and interrupt around the merge (AC2-Q8) -------------------------

async def test_a_message_taken_back_before_the_merge_is_not_in_the_block(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "keep 1")
    b = tm.send(sid, "drop me")
    c = tm.send(sid, "keep 2")
    assert tm.withdraw(b) is not None
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    done = await tm.wait(a, 5)
    assert done["result"] == "merged out"
    assert [g[3] for g in entries(last_user(fake, 2)["content"])] == ["keep 1", "keep 2"]
    assert [e["id"] for e in meta_of(db.get_task(a))["merged_from"]] == [a, c]
    await tm.stop()


async def test_a_merged_row_cannot_be_taken_back_and_the_next_turn_is_not_merged_again(db, tmp_path):
    add_model(db, "m")
    db.set_setting("max_concurrency", 1)
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("merged out"), sse("third out")]})
    tm = manager(db, fake)
    await tm.start()
    blocker = tm.submit("occupies the only runner", str(tmp_path))
    await until(lambda: (tmp_path / "started").exists())
    sid = tm.create_session(str(tmp_path))
    a = tm.send(sid, "one")
    b = tm.send(sid, "two")
    c = tm.send(sid, "three")
    # a release point while the runner is busy: taking back the last row merges the two before it
    assert tm.withdraw(c) is not None
    row = db.get_task(a)
    assert [g[3] for g in entries(row["instruction"])] == ["one", "two"]
    assert db.get_task(b) is None
    assert row["status"] == "queued"  # formed, not started: it waits for the free runner
    # a merged row is immutable: it counts as started and cannot be taken back
    assert tm.withdraw(a) is None
    assert db.get_task(a) is not None
    # releasing the runner starts the merged block; the next message runs alone
    tm.cancel(blocker)
    assert (await tm.wait(a, 5))["result"] == "merged out"
    d = tm.send(sid, "four")
    done = await tm.wait(d, 5)
    assert done["result"] == "third out"
    assert content_with(fake, "four") == "four"
    await tm.stop()


async def test_taking_back_a_merged_row_over_the_api_is_a_conflict(client, tmp_path):
    import time

    work = tmp_path / "work"
    work.mkdir()
    sid = client.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    # two rows waiting, then a third taken back: the release point folds the first two
    slow = sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 0.8"}}])
    client.fake.scripts["m"] = [slow, sse("first out"), sse("merged out")]

    def tasks():
        return client.get(f"/api/sessions/{sid}").json()["tasks"]

    def wait_for(cond):
        for _ in range(200):
            if cond():
                return
            time.sleep(0.05)
        raise AssertionError("condition not reached")

    first = client.post(f"/api/sessions/{sid}/messages", json={"text": "go"}).json()["task_id"]
    wait_for(lambda: tasks()[0]["status"] == "running")
    a = client.post(f"/api/sessions/{sid}/messages", json={"text": "one"}).json()["task_id"]
    client.post(f"/api/sessions/{sid}/messages", json={"text": "two"})
    c = client.post(f"/api/sessions/{sid}/messages", json={"text": "three"}).json()["task_id"]
    assert client.delete(f"/api/tasks/{c}").status_code == 200
    wait_for(lambda: len(tasks()) == 2 and tasks()[1]["id"] == a)
    assert [g[3] for g in entries(tasks()[1]["instruction"])] == ["one", "two"]
    assert tasks()[1]["merged_from"][0]["id"] == a and len(tasks()[1]["merged_from"]) == 2
    assert client.delete(f"/api/tasks/{a}").status_code == 409  # merged: counts as started
    assert client.get(f"/api/tasks/{a}").status_code == 200
    wait_for(lambda: client.get(f"/api/tasks/{first}").json()["status"] == "succeeded"
             and client.get(f"/api/tasks/{a}").json()["status"] == "succeeded")
    got = client.get(f"/api/tasks/{a}").json()
    assert got["result"] == "merged out"
    assert [e["text"] for e in got["merged_from"]] == ["one", "two"]
    await_s = client.get(f"/api/sessions/{sid}").json()
    assert [t["merged_from"] for t in await_s["tasks"]][0] == []  # the ordinary turn carries an empty list
    assert len(await_s["tasks"]) == 2


# -- which sessions merge (AC2-Q9) ---------------------------------------------

def _chat_session(tm: TaskManager, tmp_path) -> str:
    return tm.create_session(str(tmp_path))


async def _two_waiting_are_not_merged(db, tmp_path, prepare):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("second out"), sse("third out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = _chat_session(tm, tmp_path)
    prepare(sid)
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    one = tm.send(sid, "one")
    two = tm.send(sid, "two")
    tm.cancel(running)
    assert (await tm.wait(running, 5))["status"] == "cancelled"
    first_row = await tm.wait(one, 5)
    assert first_row is not None and first_row["instruction"] == "one"
    second_row = await tm.wait(two, 5)
    assert second_row is not None and second_row["instruction"] == "two"
    assert db.get_task(one) is not None and db.get_task(two) is not None
    assert "merged_from" not in meta_of(db.get_task(one))
    await tm.stop()


async def test_an_assistant_session_does_not_merge(db, tmp_path):
    await _two_waiting_are_not_merged(db, tmp_path, lambda sid: db.set_setting("assistant_session_id", sid))


async def test_an_integration_session_does_not_merge(db, tmp_path):
    await _two_waiting_are_not_merged(
        db, tmp_path, lambda sid: db.execute("UPDATE sessions SET ext_source = 'wechat' WHERE id = ?", (sid,)))


async def test_a_team_member_session_does_not_merge(db, tmp_path):
    await _two_waiting_are_not_merged(
        db, tmp_path, lambda sid: db.execute("UPDATE sessions SET team_id = 'g_team' WHERE id = ?", (sid,)))


async def test_a_team_container_session_does_not_merge_on_a_restart(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("out")]})
    tm = manager(db, fake)
    sid = tm.create_session(str(tmp_path), source="team")
    db.insert_task("rcpt_team1", "one", str(tmp_path), "panel", sid, "chat")
    db.insert_task("rcpt_team2", "two", str(tmp_path), "panel", sid, "chat")
    await tm.start()
    rows = task_rows(db, sid)
    assert [r["instruction"] for r in rows] == ["one", "two"]
    assert all("merged_from" not in meta_of(r) for r in rows)
    await tm.stop()


# -- restart (AC2-Q10) ---------------------------------------------------------

async def test_a_restart_merges_rows_left_queued_without_a_running_turn(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("merged out")]})
    tm = manager(db, fake)
    sid = tm.create_session(str(tmp_path))
    db.insert_task("rcpt_r1", "one", str(tmp_path), "panel", sid, "chat")
    db.insert_task("rcpt_r2", "two", str(tmp_path), "panel", sid, "chat")
    db.insert_task("rcpt_r3", "three", str(tmp_path), "panel", sid, "chat")
    await tm.start()
    rows = task_rows(db, sid)
    assert [r["id"] for r in rows] == ["rcpt_r1"]
    assert [g[3] for g in entries(rows[0]["instruction"])] == ["one", "two", "three"]
    done = await tm.wait("rcpt_r1", 5)
    assert done["status"] == "succeeded" and done["result"] == "merged out"
    await tm.stop()


async def test_a_merged_row_left_queued_is_not_wrapped_again_on_a_restart(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("out")]})
    tm = manager(db, fake)
    sid = tm.create_session(str(tmp_path))
    merged_text = '<queued-messages count="2">\nkept as is\n</queued-messages>'
    db.insert_task("rcpt_m1", merged_text, str(tmp_path), "panel", sid, "chat", meta={"merged_from": [
        {"index": 1, "id": "rcpt_m1", "caller": "panel", "created_at": 1.0, "text": "a"},
        {"index": 2, "id": "rcpt_m2", "caller": "panel", "created_at": 2.0, "text": "b"},
    ]})
    db.insert_task("rcpt_after", "next one", str(tmp_path), "panel", sid, "chat")
    await tm.start()
    rows = task_rows(db, sid)
    assert [r["id"] for r in rows] == ["rcpt_m1", "rcpt_after"]
    assert rows[0]["instruction"] == merged_text  # immutable: neither re-wrapped nor joined by the next row
    assert rows[1]["instruction"] == "next one"
    assert await tm.wait("rcpt_m1", 5)
    after = await tm.wait("rcpt_after", 5)
    assert after["instruction"] == "next one"  # it runs alone, unwrapped
    assert last_user(fake, 1)["content"] == "next one"
    await tm.stop()


# -- /skill in a merged turn (AC2-Q14) ----------------------------------------

async def test_skills_named_in_merged_messages_are_all_attached_once(db, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / ".git").mkdir()
    _skill(tmp_path, "release", "how to cut a release", "Tag first, then publish.")
    _skill(tmp_path, "lint", "how to lint", "Run the linter.")
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "/release v2")
    b = tm.send(sid, "/lint src")
    c = tm.send(sid, "/release again")
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    done = await tm.wait(a, 5)
    assert done["status"] == "succeeded" and done["result"] == "merged out"
    sent = last_user(fake, 2)["content"]
    assert sent.startswith("[上一轮进行期间排队的 3 条消息")
    assert sent.count("<requested_skills>") == 1 and sent.count("</requested_skills>") == 1
    tail = sent[sent.index("<requested_skills>"):]
    assert "Tag first, then publish." in tail and "Run the linter." in tail
    assert tail.count("Tag first, then publish.") == 1 and tail.count("Run the linter.") == 1
    assert sent.index("</queued-messages>") < sent.index("<requested_skills>")  # after the merged block
    event = next(e for e in db.list_events(a) if e["type"] == "skills_attached")
    assert sorted(s["name"] for s in event["data"]["skills"]) == ["lint", "release"]
    # what is stored stays bare: no skill text in the instruction or in merged_from
    stored = db.get_task(a)
    assert "Tag first, then publish." not in stored["instruction"]
    assert [e["text"] for e in meta_of(stored)["merged_from"]] == ["/release v2", "/lint src", "/release again"]
    await tm.stop()


async def test_a_merged_turn_without_a_named_skill_attaches_nothing(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[SLOW]), sse("first out"), sse("merged out")]})
    tm = manager(db, fake)
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    running = tm.send(sid, "go")
    await until(lambda: (tmp_path / "started").exists())
    a = tm.send(sid, "plain one")
    tm.send(sid, "/unknown-not-a-skill two")
    assert (await tm.wait(running, 5))["status"] == "succeeded"
    await tm.wait(a, 5)
    sent = last_user(fake, 2)["content"]
    assert "<requested_skills>" not in sent
    assert not [e for e in db.list_events(a) if e["type"] == "skills_attached"]
    await tm.stop()


# -- API exposure (AC2-Q3) -----------------------------------------------------

@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hi there")]})
    state.agent.http = fake.client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.fake = fake
        yield c
