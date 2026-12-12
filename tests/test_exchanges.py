"""文件说明：沟通次数（ADR 0063）的测试：一轮结束时什么算一次沟通、标记怎么打，
统计怎么按消息发出的日期和模型汇总，旧库怎么补上标记列。
时间：2026-11-20
"""
import asyncio
import json
import random
import sqlite3
import time

import httpx
import pytest

from conftest import FakeLLM, add_exchange, add_model, sse
from mrouteagent.agent import Agent
from mrouteagent.db import Database
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager, is_exchange


def manager(db, fake):
    """用假模型起一个任务管理器，做法同 test_sessions。"""
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


# -- 什么算一次沟通 ---------------------------------------------------------------

@pytest.mark.parametrize("task, status, expected", [
    ({"mode": "chat", "caller": "panel", "models": '["p/a"]'}, "succeeded", True),
    ({"mode": "chat", "caller": "tui", "models": '["p/a"]'}, "cancelled", True),  # 人点停止、插话
    ({"mode": "chat", "caller": "integration:dingtalk", "models": '["p/a"]'}, "succeeded", True),
    ({"mode": "chat", "caller": "panel", "models": '["p/a"]'}, "failed", False),
    ({"mode": "chat", "caller": "panel", "models": '["p/a"]'}, "over_limit", True),  # 超限也交了回答（ADR 0103）
    ({"mode": "chat", "caller": "schedule", "models": '["p/a"]'}, "succeeded", False),  # 定时任务不是人在说话
    ({"mode": "chat", "caller": "delivery", "models": '["p/a"]'}, "succeeded", False),  # 回送消息也不是（ADR 0114）
    ({"mode": "task", "caller": "mcp", "models": '["p/a"]'}, "succeeded", False),  # 智能体任务
    ({"mode": "compact", "caller": "panel", "models": '["p/a"]'}, "succeeded", False),  # 手动压缩
    ({"mode": "chat", "caller": "panel", "models": '["p/a", "p/b"]'}, "succeeded", False),  # 换过模型
    ({"mode": "chat", "caller": "panel", "models": "[]"}, "cancelled", False),  # 选到模型之前就取消
])
def test_what_counts_as_an_exchange(task, status, expected):
    assert is_exchange(task, status) is expected


async def test_a_finished_chat_turn_is_marked(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("hi")]}))
    await tm.start()
    receipt = tm.send(tm.create_session(str(tmp_path)), "hello")
    assert (await tm.wait(receipt, 5))["status"] == "succeeded"
    assert db.get_task(receipt)["exchange"] == 1
    await tm.stop()


async def test_a_stopped_chat_turn_is_marked(db, tmp_path):
    """人点了停止：模型一次都还没答完，也算一次沟通。"""
    add_model(db, "m")
    fake = FakeLLM({"m": [sse(tool_calls=[{"name": "bash", "arguments": {"command": "touch started; sleep 30"}}])]})
    tm = manager(db, fake)
    await tm.start()
    receipt = tm.send(tm.create_session(str(tmp_path)), "long job")
    for _ in range(200):
        if (tmp_path / "started").exists():
            break
        await asyncio.sleep(0.02)
    tm.cancel(receipt)
    assert (await tm.wait(receipt, 5))["status"] == "cancelled"
    assert db.get_task(receipt)["exchange"] == 1
    await tm.stop()


async def test_a_pinned_turn_that_retried_in_place_is_marked(db, tmp_path, monkeypatch):
    """钉死的模型原地重试后答完：自始至终一个模型，照算。"""
    monkeypatch.setattr("mrouteagent.agent.RETRY_DELAY_S", 0)
    chosen = add_model(db, "chosen")
    tm = manager(db, FakeLLM({"chosen": [httpx.Response(500, text="boom"), sse("done")]}))
    await tm.start()
    sid = tm.create_session(str(tmp_path))
    db.update_session(sid, model_id=chosen)
    receipt = tm.send(sid, "hello")
    assert (await tm.wait(receipt, 5))["status"] == "succeeded"
    assert json.loads(db.get_task(receipt)["models"]) == ["fake/chosen"]
    assert db.get_task(receipt)["exchange"] == 1
    await tm.stop()


async def test_an_automatic_turn_retried_on_the_same_model_is_marked(db, tmp_path):
    """自动模式第一次失败只在原模型上重试一次；成功答完仍算一次沟通。"""
    add_model(db, "m")
    fake = FakeLLM({"m": [httpx.ConnectError("refused"), sse("done")]})
    tm = manager(db, fake)
    await tm.start()
    receipt = tm.send(tm.create_session(str(tmp_path)), "hello")
    assert (await tm.wait(receipt, 5))["status"] == "succeeded"
    assert [r["model"] for r in fake.requests] == ["m", "m"]
    assert json.loads(db.get_task(receipt)["models"]) == ["fake/m"]
    assert db.get_task(receipt)["exchange"] == 1
    await tm.stop()


async def test_a_turn_that_failed_over_to_another_model_is_not_marked(db, tmp_path):
    add_model(db, "a", tier=1)  # conftest 把对话排序定为低档优先：先试 a
    add_model(db, "b", tier=9)
    tm = manager(db, FakeLLM({"a": [httpx.Response(500, text="boom")], "b": [sse("done")]}))
    await tm.start()
    receipt = tm.send(tm.create_session(str(tmp_path)), "hello")
    assert (await tm.wait(receipt, 5))["status"] == "succeeded"
    assert json.loads(db.get_task(receipt)["models"]) == ["fake/a", "fake/b"]
    assert db.get_task(receipt)["exchange"] == 0
    await tm.stop()


async def test_scheduled_messages_and_agent_tasks_are_not_marked(db, tmp_path):
    add_model(db, "m")
    tm = manager(db, FakeLLM({"m": [sse("tick"), sse("done")]}))
    await tm.start()
    scheduled = tm.send(tm.create_session(str(tmp_path)), "[定时任务 x]\nping", caller="schedule")
    assert (await tm.wait(scheduled, 5))["status"] == "succeeded"
    task = tm.submit("from mcp", str(tmp_path))
    assert (await tm.wait(task, 5))["status"] == "succeeded"
    assert db.get_task(scheduled)["exchange"] == 0
    assert db.get_task(task)["exchange"] == 0
    await tm.stop()


# -- 统计与排名的数据 ---------------------------------------------------------------

def test_exchange_counts_per_model(db, tmp_path):
    add_exchange(db, "fake/m", n=2)
    add_exchange(db, "fake/n")
    db.insert_task("plain", "hi", str(tmp_path), "panel", mode="chat")
    db.update_task("plain", status="succeeded", models='["fake/n"]')  # 没打标记的轮不算
    assert db.model_exchange_counts() == {"fake/m": 2, "fake/n": 1}


def test_stats_count_exchanges_by_sent_date_and_model(db):
    today = time.strftime("%Y-%m-%d")
    earlier = time.time() - 86400 * 2
    earlier_day = time.strftime("%Y-%m-%d", time.localtime(earlier))
    db.log_model_usage(time.time(), "rcpt_u", None, "fake/m", 10, 10)
    add_exchange(db, "fake/m", n=2)
    add_exchange(db, "fake/m", created_at=earlier)  # 按消息发出的日期归日
    add_exchange(db, "fake/n")  # 只有沟通、没有用量的模型也有一行
    by_model = {r["model"]: r for r in db.stats(("model",))}
    assert (by_model["fake/m"]["exchanges"], by_model["fake/m"]["calls"]) == (3, 1)
    assert (by_model["fake/n"]["exchanges"], by_model["fake/n"]["calls"]) == (1, 0)
    assert {r["date"]: r["exchanges"] for r in db.stats(("date",))} == {earlier_day: 1, today: 3}
    assert [r["exchanges"] for r in db.stats(("model",), model="fake/n")] == [1]
    assert {r["model"]: r["exchanges"] for r in db.stats(("model",), start=today)} == {"fake/m": 2, "fake/n": 1}


def test_an_old_tasks_table_gets_the_exchange_column(tmp_path):
    """旧库启动时补上标记列，已有的行都是 0：历史不回填。"""
    path = tmp_path / "old.db"
    Database(path).close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE tasks DROP COLUMN exchange")
    conn.execute("INSERT INTO tasks(id, instruction, cwd, status, created_at, mode, models) "
                 "VALUES('old', 'hi', '/tmp', 'succeeded', 1.0, 'chat', '[\"fake/m\"]')")
    conn.commit()
    conn.close()
    db = Database(path)
    assert db.get_task("old")["exchange"] == 0
    assert db.model_exchange_counts() == {}
    db.close()
