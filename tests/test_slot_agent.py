"""接入/值守选 agent（票 06 / spec 0116）：固定工作目录的两级查找、每轮装配、
硬限制收口、模型对齐、设置校验，以及 agent 缺失时整轮失败与告警（不回退主 agent）。"""

from __future__ import annotations

import json
import time

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents, assistant, integrations
from mrouteagent.agent import load_settings
from mrouteagent.app import State, create_app
from mrouteagent.tools.base import ToolContext

FINAL = ("succeeded", "failed", "over_limit", "cancelled")
CONV = "group-cidAB+/c=="


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """data/ 是数据目录，<data>/integrations 与 <data>/assistant 是两个固定工作目录。"""
    data = tmp_path / "data"
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    for slot in ("integrations", "assistant"):
        (data / slot / ".agents" / "agents").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    return {"data": data}


@pytest.fixture
def client(tmp_path, layout):
    state = State(layout["data"] / "data.db")
    add_model(state.db, "m")
    fake = FakeLLM({"m": [sse("hello from the agent")]})
    state.agent.http = fake.client()
    state.db.set_setting("assistant_active_start", "")
    state.db.set_setting("assistant_active_end", "")
    panel = {"Authorization": f"Bearer {state.db.new_default_token}"}
    ext = state.db.create_token("bot", api=True)["token"]
    hook = state.db.create_token("pusher", api=True)["token"]
    with TestClient(create_app(state), headers=panel) as c:
        c.state = state
        c.fake = fake
        c.ext = {"Authorization": f"Bearer {ext}"}
        c.hook = {"Authorization": f"Bearer {hook}"}
        c.layout = layout
        yield c


def make_agent(client, slot, name, text):
    """slot 为 'integration' / 'assistant' / 'system'：前两者写在固定工作目录的项目 agent 里。"""
    base = (client.layout["data"] / ("integrations" if slot == "integration" else "assistant")
            / ".agents" / "agents") if slot != "system" else client.layout["data"] / "agents"
    file = base / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def message(client, text="hi", message_id="m1", **more):
    body = {"source": "dingtalk", "source_name": "钉钉", "conversation": CONV, "conversation_name": "项目群",
            "kind": "group", "sender": {"id": "10001", "name": "张三"}, "message_id": message_id, "text": text,
            **more}
    return client.post("/api/integrations/messages", json=body, headers=client.ext)


def hook_event(client, text, message_id=None):
    body = {"text": text}
    if message_id:
        body["message_id"] = message_id
    return client.post("/api/assistants/webhook", json=body, headers=client.hook)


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


def notices(client):
    return [e["data"]["text"] for e in client.state.integrations.events_after("dingtalk", 0)
            if e["type"] == "notice"]


def assembled_in(client, session):
    """这一轮的装配：与 Agent.run 走同一条 resolve，按会话判断位置与固定工作目录。"""
    return client.state.agent.agent_config(session, load_settings(client.state.db))


def tool_names(client, session, assembled):
    ctx = ToolContext(cwd=session["cwd"], settings=load_settings(client.state.db),
                      manager=client.state.agent.manager, db=client.state.db,
                      task={"id": "t_probe", "cwd": session["cwd"], "mode": "chat"})
    return list(client.state.agent.toolset(session, load_settings(client.state.db), ctx, assembled)[0])


# -- 设置校验与保存 --------------------------------------------------------------

def test_slot_agent_settings_validate_and_save(client):
    assert client.get("/api/settings").json()["integration_agent"] == ""
    assert client.get("/api/assistant").json()["agent"] == ""
    make_agent(client, "integration", "int-writer", "description: 接入写手\n")
    make_agent(client, "system", "sys-reviewer", "description: 系统评审\n")
    for name in ("Bad", "main", "a/b", "x" * 65, "ghost"):
        assert client.put("/api/settings", json={"integration_agent": name}).status_code == 400, name
        assert client.put("/api/assistant", json={"assistant_agent": name}).status_code == 400, name
    assert client.put("/api/settings", json={"integration_agent": "int-writer"}).status_code == 200
    assert client.get("/api/settings").json()["integration_agent"] == "int-writer"
    assert client.put("/api/assistant", json={"assistant_agent": "sys-reviewer"}).status_code == 200
    assert client.get("/api/assistant").json()["agent"] == "sys-reviewer"
    assert client.put("/api/assistant", json={"assistant_agent": ""}).status_code == 200
    assert client.get("/api/assistant").json()["agent"] == ""


def test_agents_endpoint_lists_both_sources_and_assembles_each_slot(client):
    root = str(integrations.root(client.state.db))
    make_agent(client, "integration", "int-writer", "description: 项目写手\nvision: true\nmax_steps: 7\n")
    make_agent(client, "system", "sys-reviewer", "description: 系统评审\nschedules: true\n")
    items = client.get("/api/agents", params={"cwd": root}).json()["items"]
    by_name = {a["name"]: a for a in items}
    assert by_name["int-writer"]["source"] == "project"
    assert by_name["sys-reviewer"]["source"] == "system"
    int_detail = client.get("/api/agents/int-writer", params={"cwd": root, "slot": "integration"})
    assert int_detail.status_code == 200, int_detail.text
    cfg = int_detail.json()["config"]
    assert cfg["slot"] == "integration" and cfg["max_steps"] == 7
    assert cfg["keys"]["vision"]["source"] == "agent" and cfg["keys"]["vision"]["active"] is False
    assert cfg["switches"]["vision"] is False
    asst_detail = client.get("/api/agents/sys-reviewer",
                             params={"cwd": str(assistant.root(client.state.db)), "slot": "assistant"})
    assert asst_detail.status_code == 200, asst_detail.text
    cfg = asst_detail.json()["config"]
    assert cfg["slot"] == "assistant" and cfg["keys"]["schedules"]["active"] is False
    assert cfg["switches"]["schedules"] is False
    assert client.get("/api/agents/int-writer", params={"cwd": root, "slot": "nope"}).status_code == 400


# -- 接入每轮装配 ----------------------------------------------------------------

def test_integration_turn_follows_the_selected_agent_and_setting_changes(client):
    first = make_agent(client, "integration", "int-a", "description: 第一版\nmax_steps: 7\nprompt: |\n  你是接入甲。\n")
    second = make_agent(client, "integration", "int-b", "description: 第二版\nmax_steps: 11\n")
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    assert client.put("/api/settings", json={"integration_agent": "int-a"}).status_code == 200
    out = message(client).json()
    task = wait_task(client, out["task_id"])
    assert task["status"] == "succeeded", task
    session = client.state.db.get_session(out["session_id"])
    assert session["agent"] == "int-a"
    assert client.state.db.get_task(out["task_id"])["agent"] == "int-a"
    cfg = assembled_in(client, session)
    assert cfg["slot"] == "integration" and cfg["max_steps"] == 7
    assert cfg["source"] == "project" and cfg["prompt_swapped"] is True
    # agent 没定义的压缩阈值照旧跟着接入设置改
    assert client.put("/api/settings", json={"integration_compaction_threshold": 0.5}).status_code == 200
    assert assembled_in(client, session)["compaction_threshold"] == 0.5
    # 改了设置，旧会话的下一轮跟着换
    assert client.put("/api/settings", json={"integration_agent": "int-b"}).status_code == 200
    assert client.state.db.get_session(out["session_id"])["agent"] == "int-b"
    second_out = message(client, "again", message_id="m2").json()
    task2 = wait_task(client, second_out["task_id"])
    assert task2["status"] == "succeeded", task2
    assert client.state.db.get_task(second_out["task_id"])["agent"] == "int-b"
    assert assembled_in(client, client.state.db.get_session(out["session_id"]))["max_steps"] == 11
    first.unlink()


def test_integration_hard_limits_and_delegation_tools(client):
    make_agent(client, "integration", "int-tools", "description: 工具\nvision: true\nschedules: true\nsubagents: true\n")
    assert client.put("/api/settings", json={
                                             "integration_agent": "int-tools"}).status_code == 200
    out = message(client).json()
    wait_task(client, out["task_id"])
    session = client.state.db.get_session(out["session_id"])
    cfg = assembled_in(client, session)
    assert cfg["keys"]["vision"]["active"] is False and cfg["switches"]["vision"] is False
    assert cfg["switches"]["tasks"] is True  # subagents 开着的 agent 可以委派
    names = tool_names(client, session, cfg)
    assert "view_image" not in names  # 接入本来可以有定时任务，只有图片是硬限制
    assert "mcp__mrouteagent__submit_tasks" in names
    # subagents 关掉时委派工具消失
    make_agent(client, "integration", "int-tools", "description: 工具\nsubagents: false\n")
    assert client.put("/api/settings", json={"integration_agent": "int-tools"}).status_code == 200
    cfg = assembled_in(client, client.state.db.get_session(out["session_id"]))
    assert cfg["switches"]["tasks"] is False
    assert "mcp__mrouteagent__submit_tasks" not in tool_names(
        client, client.state.db.get_session(out["session_id"]), cfg)


def test_a_missing_integration_agent_fails_the_turn_and_reports_it(client):
    file = make_agent(client, "integration", "int-gone", "description: 会被删掉\n")
    assert client.put("/api/settings", json={
                                             "integration_agent": "int-gone"}).status_code == 200
    file.unlink()
    out = message(client).json()
    task = wait_task(client, out["task_id"])
    assert task["status"] == "failed" and "int-gone" in task["error"]
    assert client.state.db.get_session(out["session_id"])["agent"] == "int-gone"  # 不回退主 agent
    finished = [e for e in client.state.integrations.events_after("dingtalk", 0)
                if e["type"] == "turn_finished" and e["task_id"] == out["task_id"]]
    assert finished and finished[-1]["data"]["status"] == "failed"
    assert "int-gone" in (finished[-1]["data"].get("error") or "")


# -- 值守每轮装配与模型对齐 -------------------------------------------------------

def test_an_invalid_yaml_agent_fails_integration_without_falling_back(client):
    file = make_agent(client, "system", "int-bad", "description: 起初是好的\n")
    assert client.put("/api/settings", json={
                                             "integration_agent": "int-bad"}).status_code == 200
    file.write_text("description: 坏的\nmax_steps: 不是整数\n", encoding="utf-8")
    out = message(client).json()
    task = wait_task(client, out["task_id"])
    assert task["status"] == "failed" and "int-bad" in task["error"]
    assert client.state.db.get_session(out["session_id"])["agent"] == "int-bad"


def test_assistant_agent_aligns_the_model_every_turn(client):
    file = make_agent(client, "system", "asst-a", "description: 值守甲\nmodel: {auto: low}\nmax_steps: 5\n")
    assert client.put("/api/assistant", json={"assistant_agent": "asst-a",
                                              "assistant_model_sort": "speed"}).status_code == 200
    sid = client.portal.call(client.state.assistant.ensure_session)
    session = client.state.db.get_session(sid)
    assert session["agent"] == "asst-a" and session["auto_order"] == "low"
    cfg = assembled_in(client, session)
    assert cfg["slot"] == "assistant" and cfg["max_steps"] == 5 and cfg["source"] == "system"
    # 文件改了，下一轮重新读：模型与限额都跟着新文件
    file.write_text("description: 值守甲\nmodel: {auto: high}\nmax_steps: 8\n", encoding="utf-8")
    client.portal.call(client.state.assistant.ensure_session)
    session = client.state.db.get_session(sid)
    assert session["auto_order"] == "high"
    assert assembled_in(client, session)["max_steps"] == 8
    # 没定义 model 时回到值守设置的选择
    file.write_text("description: 值守甲\nmax_steps: 8\n", encoding="utf-8")
    client.portal.call(client.state.assistant.ensure_session)
    assert client.state.db.get_session(sid)["auto_order"] == "speed"
    # 换回主 agent 时保留会话当前的模型
    assert client.put("/api/assistant", json={"assistant_agent": ""}).status_code == 200
    client.portal.call(client.state.assistant.ensure_session)
    assert client.state.db.get_session(sid)["agent"] == ""
    assert client.state.db.get_session(sid)["auto_order"] == "speed"


def test_assistant_hard_limits_and_delegation_tools(client):
    make_agent(client, "assistant", "asst-tools", "description: 工具\nschedules: true\nsubagents: true\n")
    assert client.put("/api/assistant", json={"assistant_agent": "asst-tools"}).status_code == 200
    sid = client.portal.call(client.state.assistant.ensure_session)
    session = client.state.db.get_session(sid)
    cfg = assembled_in(client, session)
    assert cfg["keys"]["schedules"]["active"] is False and cfg["switches"]["schedules"] is False
    assert cfg["switches"]["tasks"] is True
    assert cfg["switches"]["send_message"] is False  # 白名单空，agent 改不了外发
    names = tool_names(client, session, cfg)
    assert "schedule_create" not in names and "mcp__mrouteagent__submit_tasks" in names
    # 有白名单仍由白名单决定，agent 只决定工具组
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    assert client.put("/api/assistant", json={
        "assistant_outbound": [{"source": "dingtalk", "conversation": CONV, "alert": False}]}).status_code == 200
    assert assembled_in(client, client.state.db.get_session(sid))["switches"]["send_message"] is True


def test_a_missing_assistant_agent_fails_the_turn_and_alerts(client):
    file = make_agent(client, "assistant", "asst-gone", "description: 会被删掉\n")
    assert client.put(f"/api/tokens/{client.state.db.one('SELECT id FROM tokens WHERE name = ?', ('bot',))['id']}",
                      json={"api": True}).status_code == 200
    conv = message(client, "seed", message_id="seed-1")
    wait_task(client, conv.json()["task_id"])
    assert client.put("/api/assistant", json={
        "assistant_enabled": True,
        "assistant_outbound": [{"source": "dingtalk", "conversation": CONV, "alert": True}],
        "assistant_debounce_s": 0,
        "assistant_agent": "asst-gone"}).status_code == 200
    sid = client.portal.call(client.state.assistant.ensure_session)
    assert client.state.db.get_session(sid)["agent"] == "asst-gone"
    file.unlink()
    receipt = hook_event(client, "看看").json()["task_id"]
    task = wait_task(client, receipt)
    assert task["status"] == "failed" and "asst-gone" in task["error"]
    assert client.state.db.get_session(sid)["agent"] == "asst-gone"  # 不回退主 agent
    wait_for(lambda: any("值守的一轮失败" in text and "asst-gone" in text for text in notices(client)))
    assert any("值守的一轮失败" in text and "asst-gone" in text for text in notices(client))
