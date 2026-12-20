"""对话选 agent（票 02 / spec 0116）：切换接口、模型同步、拒绝开关修改、
快照失效、缺 agent 该轮失败、tasks.agent 记录。"""

from __future__ import annotations

import json
import random

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import agents, skills
from mrouteagent.agent import Agent, TaskFailed, load_settings
from mrouteagent.app import State, create_app
from mrouteagent.scheduler import Scheduler


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """data/ 是数据目录（系统 agent、系统 Skill），proj/ 是项目（.git + .agents）。"""
    data = tmp_path / "data"
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / ".agents" / "agents").mkdir(parents=True)
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(data / "skills"))
    return {"data": data, "proj": proj}


def make_agent(layout, name, text, system=False):
    base = layout["data"] / "agents" if system else layout["proj"] / ".agents" / "agents"
    file = base / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


@pytest.fixture
def client(tmp_path, layout):
    state = State(tmp_path / "data" / "data.db")
    add_model(state.db, "m")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.state.layout = layout
        yield c


def new_session(client, cwd) -> dict:
    r = client.post("/api/sessions", json={"cwd": str(cwd)})
    assert r.status_code == 200, r.text
    return r.json()


# -- 切换接口与模型同步 ---------------------------------------------------------

def test_put_agent_selects_it_and_syncs_the_model(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "reviewer",
               "description: 只读评审\nmodel: {auto: high}\nmax_steps: 7\n")
    r = client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"})
    assert r.status_code == 200, r.text
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["agent"] == "reviewer"
    assert session["agent_info"]["name"] == "reviewer" and session["agent_info"]["status"] == "ok"
    # the model silently becomes the agent's: auto high, no pin
    assert session["model_id"] is None and session["auto_order"] == "high"
    # the per-key actual configuration travels with the session
    config = session["agent_config"]
    assert config["max_steps"] == 7 and config["keys"]["max_steps"] == {"value": 7, "source": "agent", "active": True}
    assert config["keys"]["skills"]["source"] == "system"  # not defined: the chat settings decide
    assert "agent_skills" not in config and "prompt" not in config  # full text stays server-side


def test_put_agent_pin_pins_the_model(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    model = client.state.db.one("SELECT m.id, p.name AS pname, m.model FROM models m "
                                "JOIN providers p ON p.id = m.provider_id")
    make_agent(client.state.layout, "pinned", f"description: 钉模型\nmodel: {{pin: '{model['pname']}/{model['model']}'}}\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "pinned"}).status_code == 200
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["model_id"] == model["id"] and session["auto_order"] is None


def test_put_agent_random_draws_and_pins_once(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "dice", "description: 随机\nmodel: {auto: random}\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "dice"}).status_code == 200
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["model_id"] and session["auto_order"] is None


def test_put_agent_without_model_key_goes_back_to_the_chat_setting(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    client.put(f"/api/sessions/{sid}", json={"model_id": client.state.db.one("SELECT id FROM models")["id"]})
    make_agent(client.state.layout, "plain", "description: 无模型\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "plain"}).status_code == 200
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["model_id"] is None and session["auto_order"] is None


def test_put_unknown_or_broken_agent_is_refused(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    r = client.put(f"/api/sessions/{sid}", json={"agent": "nope"})
    assert r.status_code == 400 and "nope" in r.json()["detail"]
    make_agent(client.state.layout, "broken", "description: 坏的\nmodel: 不是对象\n")
    r = client.put(f"/api/sessions/{sid}", json={"agent": "broken"})
    assert r.status_code == 400 and "broken" in r.json()["detail"]
    assert client.get(f"/api/sessions/{sid}").json()["agent"] == ""


def test_session_with_agent_refuses_switch_and_limit_changes(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "reviewer", "description: 只读\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"}).status_code == 200
    for body in ({"skills": False}, {"max_steps": 5}, {"timeout_s": 30}, {"compaction_threshold": 0.5},
                 {"agent": "reviewer", "skills": True}):
        r = client.put(f"/api/sessions/{sid}", json=body)
        assert r.status_code == 400, body
        assert "agent <reviewer>" in r.json()["detail"]
    # the model picker stays open, and the title still renames
    assert client.put(f"/api/sessions/{sid}", json={"title": "评审", "auto_order": "low"}).status_code == 200


def test_switching_back_to_the_main_agent_keeps_the_model_and_unlocks(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "reviewer", "description: 只读\nmodel: {auto: low}\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"}).status_code == 200
    assert client.get(f"/api/sessions/{sid}").json()["auto_order"] == "low"
    assert client.put(f"/api/sessions/{sid}", json={"agent": ""}).status_code == 200
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["agent"] == "" and session["agent_info"] is None
    assert session["auto_order"] == "low"  # the model is not touched by going back
    assert client.put(f"/api/sessions/{sid}", json={"skills": False}).status_code == 200


def test_new_session_with_an_agent_starts_on_its_configuration(client):
    make_agent(client.state.layout, "reviewer", "description: 只读\nmodel: {auto: high}\n")
    r = client.post("/api/sessions", json={"cwd": str(client.state.layout["proj"]), "agent": "reviewer"})
    assert r.status_code == 200, r.text
    session = r.json()
    assert session["agent"] == "reviewer" and session["auto_order"] == "high"


def test_session_list_carries_the_agent_brief(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "reviewer", "description: 只读\nicon: 🔍\n")
    client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"})
    rows = client.get("/api/sessions", params={"source": "chat"}).json()["items"]
    row = next(x for x in rows if x["id"] == sid)
    assert row["agent"] == "reviewer" and row["agent_info"]["icon"] == "🔍" and row["agent_info"]["status"] == "ok"
    # a deleted file shows as missing, not as an error of the list
    (client.state.layout["proj"] / ".agents" / "agents" / "reviewer.yaml").unlink()
    row = next(x for x in client.get("/api/sessions").json()["items"] if x["id"] == sid)
    assert row["agent_info"]["status"] == "missing"


def test_session_brief_carries_the_yaml_display_name(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "analyst", "name: 数据分析师\ndescription: 分析\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "analyst"}).status_code == 200
    session = client.get(f"/api/sessions/{sid}").json()
    assert session["agent"] == "analyst"
    assert session["agent_info"]["name"] == "analyst"
    assert session["agent_info"]["display_name"] == "数据分析师"
    rows = client.get("/api/sessions", params={"source": "chat"}).json()["items"]
    row = next(x for x in rows if x["id"] == sid)
    assert row["agent_info"]["display_name"] == "数据分析师"


def test_agents_list_offers_project_and_system_agents(client):
    make_agent(client.state.layout, "proj-a", "description: 项目\n")
    make_agent(client.state.layout, "sys-a", "description: 系统\n", system=True)
    items = client.get("/api/agents", params={"cwd": str(client.state.layout["proj"])}).json()["items"]
    by_name = {a["name"]: a for a in items}
    assert by_name["proj-a"]["source"] == "project" and by_name["sys-a"]["source"] == "system"


def test_agent_detail_assembles_the_chat_position(client):
    make_agent(client.state.layout, "reviewer", "description: 只读\nskills: []\ncompaction_threshold: 0.4\n")
    body = client.get("/api/agents/reviewer", params={"cwd": str(client.state.layout["proj"])}).json()
    assert body["config"]["compaction_threshold"] == 0.4
    assert body["config"]["switches"]["skills_full"] is True and body["config"]["switches"]["skill_tool"] is False
    assert client.get("/api/agents/ghost", params={"cwd": str(client.state.layout["proj"])}).status_code == 404


def test_info_reports_the_agents_actual_configuration(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    make_agent(client.state.layout, "reviewer", "description: 只读\nprompt: |\n  你是评审者。\nmax_steps: 9\n")
    client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"})
    info = client.get(f"/api/sessions/{sid}/info").json()
    assert info["agent"]["brief"]["name"] == "reviewer"
    assert info["agent"]["config"]["keys"]["max_steps"]["source"] == "agent"
    assert "你是评审者" in info["system_prompt"]
    assert info["agent"]["config"]["keys"]["prompt"]["source"] == "agent"


# -- 一轮的装配：提示词、工具、限额与 tasks.agent --------------------------------

def make_agent_runner(db, fake, seed=0):
    return Agent(db, Scheduler(db, random.Random(seed)), None, fake.client())


async def chat_turn(agent, tmp_path, instruction="你好"):
    events = []
    task = agent.db.get_task("t1")
    try:
        result = await agent.run(task, lambda t, d: t != "delta" and events.append((t, d)))
    except TaskFailed as e:
        return e, events
    return result, events


def prepare_chat(db, tmp_path, agent_name=""):
    add_model(db, "m")
    db.insert_session("s_chat", str(tmp_path / "proj"), "chat", "对话")
    if agent_name:
        db.update_session("s_chat", agent=agent_name)
    db.insert_task("t1", "你好", str(tmp_path / "proj"), "panel", "s_chat", "chat")
    return db.get_task("t1")


async def test_turn_uses_the_agents_prompt_skills_and_switches(db, tmp_path, layout):
    (layout["proj"] / ".agents" / "skills" / "notes").mkdir(parents=True)
    (layout["proj"] / ".agents" / "skills" / "notes" / "SKILL.md").write_text(
        "---\nname: notes\ndescription: 记笔记\n---\n先写结论。", encoding="utf-8")
    make_agent(layout, "reviewer", "description: 只读\nprompt: |\n  你是评审者，只读不改。\n"
                                   "skills: [notes]\nmax_steps: 3\ncompaction_threshold: 0.3\n")
    tmp_path.joinpath("proj").mkdir(exist_ok=True)
    fake = FakeLLM({"m": [sse("好的")]})
    agent = make_agent_runner(db, fake)
    task = prepare_chat(db, tmp_path, "reviewer")
    result, _ = await chat_turn(agent, tmp_path)
    assert result == "好的"
    system = fake.requests[0]["messages"][0]["content"]
    assert "你是评审者，只读不改。" in system and "<environment>" in system
    assert "<agent_skills>" in system and "先写结论。" in system
    # the full-text skills replace the on-demand tool and its list
    names = {t["function"]["name"] for t in fake.requests[0]["tools"]}
    assert "load_skill" not in names
    # the turn records the agent it ran under
    assert db.get_task(task["id"])["agent"] == "reviewer"


async def test_turn_records_the_main_agent_as_empty(db, tmp_path):
    fake = FakeLLM({"m": [sse("好")]})
    agent = make_agent_runner(db, fake)
    task = prepare_chat(db, tmp_path, "")
    await chat_turn(agent, tmp_path)
    assert db.get_task(task["id"])["agent"] == ""


async def test_missing_agent_fails_the_turn_without_falling_back(db, tmp_path, layout):
    fake = FakeLLM({"m": [sse("不该到这一步")]})
    agent = make_agent_runner(db, fake)
    task = prepare_chat(db, tmp_path, "gone")
    error, _ = await chat_turn(agent, tmp_path)
    assert isinstance(error, TaskFailed) and "gone" in str(error)
    assert fake.requests == []  # nothing was sent: no quiet fallback to the main agent
    assert db.get_task(task["id"])["agent"] == "gone"  # the row keeps the agent it failed on


async def test_agent_timeout_is_what_the_turn_will_use(db, tmp_path, layout):
    make_agent(layout, "slow", "description: 慢\ntimeout_s: 42\n")
    fake = FakeLLM({"m": [sse("好")]})
    agent = make_agent_runner(db, fake)
    prepare_chat(db, tmp_path, "slow")
    session = db.get_session("s_chat")
    assert agent.agent_timeout(session) == 42.0
    db.update_session("s_chat", agent="")
    assert agent.agent_timeout(db.get_session("s_chat")) is None


# -- 快照 -----------------------------------------------------------------------

def test_switching_the_agent_marks_the_snapshot_stale(client):
    sid = new_session(client, client.state.layout["proj"])["id"]
    db = client.state.db
    db.save_prompt_snapshot(sid, db.save_system_prompt("x", "hash-x"))
    make_agent(client.state.layout, "reviewer", "description: 只读\n")
    assert client.put(f"/api/sessions/{sid}", json={"agent": "reviewer"}).status_code == 200
    assert db.get_prompt_snapshot(sid)["stale"] == 1


async def test_editing_the_agent_file_gives_a_new_prompt_version(db, tmp_path, layout):
    make_agent(layout, "reviewer", "description: 只读\nprompt: |\n  第一版。\n")
    tmp_path.joinpath("proj").mkdir(exist_ok=True)
    fake = FakeLLM({"m": [sse("一")]})
    agent = make_agent_runner(db, fake)
    task = prepare_chat(db, tmp_path, "reviewer")
    await agent.run(task, lambda t, d: None)
    first = db.get_prompt_snapshot("s_chat")["prompt_id"]
    # the file changes: the next turn's version is a new one even the same day
    make_agent(layout, "reviewer", "description: 只读\nprompt: |\n  第二版。\n")
    db.insert_task("t2", "再来", str(tmp_path / "proj"), "panel", "s_chat", "chat")
    await make_agent_runner(db, FakeLLM({"m": [sse("二")]})).run(db.get_task("t2"), lambda t, d: None)
    second = db.get_prompt_snapshot("s_chat")["prompt_id"]
    assert second != first
    assert "第二版。" in db.get_system_prompt(second)["content"]
