"""Agent 设置页的管理接口（票 04）：清单与「被谁用着」、逐 key 详情、预览、
多选目录、系统 agent 的 CRUD/导入与删除保护。只测外部行为（HTTP 形状与磁盘）。"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from conftest import add_model
from mrouteagent import agents, integrations, skills
from mrouteagent.app import State, create_app


AGENT = "description: 只读评审者\nicon: 🔍\nprompt: |\n  你是评审者。只读不改。\nmodel:\n  auto: low\nskills: []\nmax_steps: 9\n"


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    proj = tmp_path / "proj"
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    (proj / ".git").mkdir(parents=True)
    (proj / ".agents" / "agents").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(data / "skills"))
    state = State(data / "data.db")
    add_model(state.db, "m")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        c.layout = {"data": data, "proj": proj}
        yield c
    state.db.close()


def sys_file(client, name, text=AGENT):
    file = client.layout["data"] / "agents" / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def proj_file(client, name, text=AGENT):
    file = client.layout["proj"] / ".agents" / "agents" / f"{name}.yaml"
    file.write_text(text, encoding="utf-8")
    return file


def new_session(client, agent=""):
    body = {"cwd": str(client.layout["proj"])}
    if agent:
        body["agent"] = agent
    r = client.post("/api/sessions", json=body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def running_task(db, sid, agent, status="running"):
    tid = "t_" + agent + "_" + status + "_" + sid[:4]
    db.insert_task(tid, "任务", str(agent), "", session_id=sid, agent=agent)
    db.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))
    return tid


# -- 清单与「被谁用着」 -----------------------------------------------------------

def test_list_reports_status_usage_and_project_shadowing(client):
    sys_file(client, "reviewer")
    sys_file(client, "broken", "model: 不是映射\n")
    proj_file(client, "reviewer", "description: 项目版评审者\n")
    sid = new_session(client, "reviewer")
    running_task(client.state.db, sid, "reviewer")
    client.state.db.set_setting("integration_agent", "reviewer")
    client.state.db.set_setting("assistant_agent", "reviewer")
    out = client.get("/api/agents", params={"cwd": str(client.layout["proj"])}).json()
    assert out["cwd"] == str(client.layout["proj"])
    by = {(a["name"], a["source"]): a for a in out["items"]}
    assert by[("reviewer", "project")]["used"] == {
        "integration": True, "assistant": True, "sessions": 1, "running_tasks": 1}
    assert by[("reviewer", "system")]["shadowed"] is True
    assert by[("reviewer", "system")]["used"]["sessions"] == 0
    bad = by[("broken", "system")]
    assert bad["ok"] is False and bad["errors"] and bad["status"] == "error"
    assert by[("reviewer", "project")]["status"] == "ok"
    assert by[("reviewer", "project")]["description"] == "项目版评审者"
    assert out["system_dir"] == agents.system_agents_dir()


def test_list_note_only_agent_is_warn_and_missing_file_is_reported(client):
    sys_file(client, "noted", "description: 有提示\nskills: [ghost]\n")
    out = client.get("/api/agents").json()
    row = next(a for a in out["items"] if a["name"] == "noted")
    assert row["status"] == "warn" and any("ghost" in e for e in row["errors"])
    (client.layout["data"] / "agents" / "noted.yaml").unlink()
    # a missing selected agent is still listed by the other slot's setting:
    # the panel shows it in red instead of silently dropping the name.
    client.state.db.set_setting("integration_agent", "noted")
    out = client.get("/api/agents").json()
    assert any(a["name"] == "noted" and a["status"] == "missing" for a in out["items"])


def test_agent_name_key_is_a_display_name_and_editable_through_the_api(client):
    sys_file(client, "analyst", "name: 数据分析师\ndescription: 分析\n")
    out = client.get("/api/agents").json()
    row = next(a for a in out["items"] if a["name"] == "analyst")
    assert row["name"] == "analyst" and row["display_name"] == "数据分析师"
    detail = client.get("/api/agents/analyst").json()
    assert detail["name"] == "analyst" and detail["display_name"] == "数据分析师"
    assert detail["brief"]["display_name"] == "数据分析师"
    raw = client.get("/api/agents/analyst/raw").json()
    assert raw["display_name"] == "数据分析师" and raw["keys"]["name"] == "数据分析师"
    rendered = client.post("/api/agents/render", json={"rows": [
        {"key": "name", "defined": True, "value": "首席分析师"},
        {"key": "description", "defined": True, "value": "分析"},
    ]}).json()
    assert "name: 首席分析师" in rendered["yaml"]
    assert client.put("/api/agents/system/analyst", json={"yaml": rendered["yaml"]}).status_code == 200
    assert client.get("/api/agents/analyst").json()["brief"]["display_name"] == "首席分析师"


def test_detail_returns_every_key_with_source_and_inactive_marks(client):
    sys_file(client, "reviewer", "description: 只读评审者\nschedules: true\nmcp: []\n")
    out = client.get("/api/agents/reviewer", params={"slot": "assistant"}).json()
    assert out["name"] == "reviewer" and out["slot"] == "assistant"
    keys = out["config"]["keys"]
    assert keys["description"] == {"value": "只读评审者", "source": "agent", "active": True}
    assert keys["skills"]["source"] == "system"  # not defined by the agent
    assert keys["mcp"]["value"] == [] and keys["mcp"]["source"] == "agent"
    assert keys["schedules"]["active"] is False  # 值守位置硬限制
    assert out["config"]["warnings"]
    assert out["system_config"]["page"] == agents.SLOT_PAGES["assistant"]
    assert out["system_config"]["prompt"]  # 未定义 prompt 的行要显示系统模板前段
    assert {item["key"] for item in out["scenario_limits"]} == {"schedules", "vision", "computer"}
    assert out["brief"]["status"] == "ok"
    assert client.get("/api/agents/ghost").status_code == 404
    assert client.get("/api/agents/reviewer", params={"slot": "nope"}).status_code == 400
    assert client.get("/api/agents/reviewer", params={"slot": "task"}).status_code == 400  # ADR 0133


def test_detail_and_brief_mark_internal_agent(client):
    sys_file(client, "helper", "description: 辅助\na2a: true\ninternal: true\n")
    out = client.get("/api/agents/helper").json()
    assert out["internal"] is True and out["brief"]["internal"] is True
    items = client.get("/api/agents", params={"cwd": str(client.layout["proj"])}).json()["items"]
    item = next(a for a in items if a["name"] == "helper")
    assert item["internal"] is True


def test_detail_of_prompt_file_agent_reports_error(client):
    sys_file(client, "old", "description: 老写法\nprompt_file: head.md\n")
    r = client.get("/api/agents/old")
    assert r.status_code == 200, r.text
    assert r.json()["brief"]["status"] == "error" and "prompt_file" in r.json()["brief"]["error"]
    assert r.json()["scenario_limits"]


def test_detail_of_broken_agent_reports_error_instead_of_500(client):
    sys_file(client, "broken", "description: 坏了\nmodel: 3\n")
    r = client.get("/api/agents/broken")
    assert r.status_code == 200, r.text
    assert r.json()["brief"]["status"] == "error" and r.json()["config"] is None


# -- 预览与多选目录 ---------------------------------------------------------------

def test_preview_composes_the_full_prompt_and_skill_blocks(client):
    skill = client.layout["data"] / "skills" / "review"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\ndescription: 评审\n---\n用中文写问题清单。", encoding="utf-8")
    sys_file(client, "reviewer", "description: 评审者\nprompt: |\n  你是评审者。只读。\nskills: [review]\n")
    out = client.get("/api/agents/reviewer/preview", params={"slot": "chat"}).json()
    assert "你是评审者。只读。" in out["system_prompt"]
    assert "<environment>" in out["system_prompt"]
    assert "<agent_skills>" in out["system_prompt"] and "用中文写问题清单。" in out["system_prompt"]
    assert out["skill_files"][0]["source"] == "system"
    assert out["slot"] == "chat" and out["keys"]["prompt"]["source"] == "agent"
    assert client.get("/api/agents/ghost/preview").status_code == 404
    assert client.get("/api/agents/reviewer/preview", params={"slot": "nope"}).status_code == 400


def test_catalog_groups_skills_and_mcp_by_source_with_off_flags(client):
    sys_skill = client.layout["data"] / "skills" / "sys-off"
    sys_skill.mkdir(parents=True)
    (sys_skill / "SKILL.md").write_text("---\nname: sys-off\ndescription: 系统关掉的\n---\n步骤。", encoding="utf-8")
    proj_skill = client.layout["proj"] / ".agents" / "skills" / "proj-one"
    proj_skill.mkdir(parents=True)
    (proj_skill / "SKILL.md").write_text("---\nname: proj-one\ndescription: 本仓库的\n---\n步骤。", encoding="utf-8")
    client.state.db.set_setting("system_skills_off", ["sys-off"])
    client.state.db.execute("INSERT INTO downstream(name, config, enabled) VALUES(?, ?, ?)",
                            ("active", "{}", 1))
    client.state.db.execute("INSERT INTO downstream(name, config, enabled) VALUES(?, ?, ?)",
                            ("stopped", "{}", 0))
    (client.layout["proj"] / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "repo": {"command": "true"}}}), encoding="utf-8")
    out = client.get("/api/agents/catalog", params={"cwd": str(client.layout["proj"])}).json()
    assert out["cwd"] == str(client.layout["proj"])
    skills_by_src = {g["source"]: {s["name"]: s for s in g["items"]} for g in out["skills"]}
    assert skills_by_src["system"]["sys-off"]["chars"] > 0
    assert skills_by_src["system"]["sys-off"]["off"] is True
    assert skills_by_src["project"]["proj-one"]["description"] == "本仓库的"
    mcp_by_src = {g["source"]: {s["name"]: s for s in g["items"]} for g in out["mcp"]}
    assert mcp_by_src["system"]["stopped"]["disabled"] is True
    assert mcp_by_src["system"]["active"]["off"] is False
    assert mcp_by_src["project"]["repo"]["source"] == "project"
    assert out["max_skill_chars"] == agents.MAX_SKILLS_CHARS


# -- 系统 agent 的新建/编辑/导入/删除 --------------------------------------------

def test_system_agent_create_edit_and_delete(client):
    r = client.post("/api/agents/system", json={"name": "reviewer", "yaml": AGENT})
    assert r.status_code == 200, r.text
    file = client.layout["data"] / "agents" / "reviewer.yaml"
    assert file.exists() and "只读评审者" in file.read_text(encoding="utf-8")
    assert client.post("/api/agents/system", json={"name": "reviewer", "yaml": AGENT}).status_code == 409
    changed = AGENT.replace("只读评审者", "改过的说明")
    assert client.put("/api/agents/system/reviewer", json={"yaml": changed}).status_code == 200
    assert "改过的说明" in file.read_text(encoding="utf-8")
    assert client.delete("/api/agents/system/reviewer").status_code == 200
    assert not file.exists()
    # 文件已经不在了：再删只是清掉还指着这个名字的会话与任务（missing），不报 404
    again = client.delete("/api/agents/system/reviewer")
    assert again.status_code == 200 and again.json()["missing"] is True
    assert client.put("/api/agents/system/reviewer", json={"yaml": AGENT}).status_code == 404


def test_create_validates_name_description_yaml_and_reserved_name(client):
    base = {"yaml": AGENT}
    for bad in ("点名", "main", "Main", "-x", "a" * 65, ""):
        r = client.post("/api/agents/system", json={**base, "name": bad})
        assert r.status_code in (400, 409), (bad, r.text)
    assert not list((client.layout["data"] / "agents").iterdir())
    r = client.post("/api/agents/system", json={"name": "bad", "yaml": "description: 不知道的 key\n"})
    assert r.status_code == 200  # unknown keys are warnings, not errors
    r = client.post("/api/agents/system", json={"name": "bad2", "yaml": "model: 3\n"})
    assert r.status_code == 400 and "description" in r.text
    assert client.post("/api/agents/system", json={"name": "bad3", "yaml": "description: x\n\x00bad:"}).status_code == 400
    # 大小写字母的名字（如 piAgent）可以新建（2026-12-25）
    assert client.post("/api/agents/system", json={"name": "piAgent", "yaml": AGENT}).status_code == 200


def test_import_from_upload_and_local_path_reject_duplicates(client):
    r = client.post("/api/agents/import", files={"file": ("uploaded.yaml", AGENT.encode(), "text/yaml")})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "uploaded"
    assert (client.layout["data"] / "agents" / "uploaded.yaml").exists()
    r = client.post("/api/agents/import", files={"file": ("uploaded.yaml", AGENT.encode(), "text/yaml")})
    assert r.status_code == 409
    r = client.post("/api/agents/import", files={"file": ("bad.txt", b"description: x\n")})
    assert r.status_code == 400
    other = client.layout["proj"] / "from-disk.yml"
    other.write_text("description: 本机文件\n", encoding="utf-8")
    r = client.post("/api/agents/import", json={"path": str(other)})
    assert r.status_code == 200 and r.json()["name"] == "from-disk"
    r = client.post("/api/agents/import", json={"path": str(client.layout["data"] / "data.db")})
    assert r.status_code == 400
    assert client.post("/api/agents/import", json={}).status_code == 400


def test_delete_protects_integration_and_assistant_but_allows_sessions(client):
    sys_file(client, "reviewer")
    db = client.state.db
    db.set_setting("integration_agent", "reviewer")
    r = client.delete("/api/agents/system/reviewer")
    assert r.status_code == 409 and "接入" in r.text
    db.set_setting("integration_agent", "")
    db.set_setting("assistant_agent", "reviewer")
    r = client.delete("/api/agents/system/reviewer")
    assert r.status_code == 409 and "值守" in r.text
    db.set_setting("assistant_agent", "")
    sid = new_session(client, "reviewer")
    running_task(client.state.db, sid, "reviewer")
    r = client.delete("/api/agents/system/reviewer")
    assert r.status_code == 200, r.text
    assert r.json()["sessions"] == 1
    assert not (client.layout["data"] / "agents" / "reviewer.yaml").exists()


def test_project_agent_is_read_only_but_can_be_copied(client):
    proj_file(client, "reviewer")
    r = client.put("/api/agents/system/reviewer", json={"yaml": AGENT},
                   params={"cwd": str(client.layout["proj"])})
    # The write routes address system agents by definition; a project file of
    # the same name must never be overwritten or deleted.
    assert r.status_code in (404, 405, 409)
    assert "只读评审者" in (client.layout["proj"] / ".agents" / "agents" / "reviewer.yaml").read_text(encoding="utf-8")
    r = client.post("/api/agents/system", json={"name": "copied", "yaml": "description: 复制来的\n"})
    assert r.status_code == 200
    copy = client.layout["proj"] / "copy-source.yaml"
    copy.write_text("description: 项目文件复制来的\n", encoding="utf-8")
    r = client.post("/api/agents/import", json={"path": str(copy), "name": "copied"})
    assert r.status_code == 409  # importing under an existing name is a duplicate
    assert "copied" in [a["name"] for a in client.get("/api/agents").json()["items"]]


def test_form_rows_render_to_yaml_and_raw_file_is_readable(client):
    sys_file(client, "reviewer", AGENT)
    raw = client.get("/api/agents/reviewer/raw").json()
    assert raw["yaml"] == AGENT and raw["keys"]["max_steps"] == 9
    rows = [
        {"key": "description", "defined": True, "value": "表单说明"},
        {"key": "skills", "defined": True, "value": []},
        {"key": "max_steps", "defined": True, "value": "12"},
        {"key": "memory", "defined": False, "value": True},
    ]
    out = client.post("/api/agents/render", json={"rows": rows})
    assert out.status_code == 200, out.text
    text = out.json()["yaml"]
    assert "description: 表单说明" in text and "skills: []" in text
    assert "max_steps: 12" in text and "memory" not in text
    # 不可写的行被忽略，不认识的 key 也不落盘
    assert client.post("/api/agents/render", json={"rows": [{"key": "main", "defined": True, "value": "x"}]}).json()["yaml"] == "{}\n"
    assert client.get("/api/agents/ghost/raw").status_code == 404
    proj_file(client, "proj-a", "description: 项目文件\n")
    raw2 = client.get("/api/agents/proj-a/raw", params={"cwd": str(client.layout["proj"])}).json()
    assert raw2["keys"]["description"] == "项目文件"


def test_writes_need_a_token(client):
    no_auth = TestClient(create_app(client.state))
    r = no_auth.post("/api/agents/system", json={"name": "x", "yaml": AGENT})
    assert r.status_code == 401


# -- Agent 层级与 internal（ADR 0148 补充二 / 票 08） ------------------------------

def test_list_parent_is_validated_ordered_and_detail_keeps_raw(client):
    proj = client.layout["proj"]
    sys_file(client, "sys-root", "description: 系统根\n")
    sys_file(client, "sys-child", "description: 系统孩子\nparent: proj-root\n")
    sys_file(client, "dangling", "description: 指不存在\nparent: ghost\n")
    sys_file(client, "selfie", "description: 指自己\nparent: selfie\n")
    sys_file(client, "cyc-a", "description: 环甲\nparent: cyc-b\n")
    sys_file(client, "cyc-b", "description: 环乙\nparent: cyc-a\n")
    sys_file(client, "cyc-child", "description: 挂环\nparent: cyc-a\n")
    proj_file(client, "proj-root", "description: 项目根\n")
    proj_file(client, "proj-child", "description: 项目孩子\nparent: proj-root\n")
    out = client.get("/api/agents", params={"cwd": str(proj)}).json()
    items = out["items"]
    names = [a["name"] for a in items]
    # 项目一级在前、系统一级在后，同级按名字；子级跟随父级；环上回一级、挂环保留。
    assert names == [
        "proj-root", "proj-child", "sys-child",
        "cyc-a", "cyc-child", "cyc-b", "dangling", "selfie", "sys-root",
    ]
    by = {a["name"]: a for a in items}
    assert by["proj-root"]["parent"] == "" and by["proj-root"]["internal"] is False
    assert by["proj-child"]["parent"] == "proj-root"
    assert by["sys-child"]["parent"] == "proj-root"  # 挂到项目父级下
    assert by["dangling"]["parent"] == "" and by["dangling"]["status"] == "warn"
    assert any("parent:" in n and "ghost" in n for n in by["dangling"]["notes"])
    assert any("parent:" in n and "ghost" in n for n in by["dangling"]["errors"])
    assert by["selfie"]["parent"] == "" and by["selfie"]["status"] == "warn"
    assert by["cyc-a"]["parent"] == "" and by["cyc-b"]["parent"] == ""
    assert by["cyc-a"]["status"] == "warn" and by["cyc-b"]["status"] == "warn"
    assert by["cyc-child"]["parent"] == "cyc-a"
    # 详情里的 parent 行仍显示写下的原值，提示与列表一致。
    detail = client.get("/api/agents/dangling").json()
    assert detail["config"]["keys"]["parent"] == {"value": "ghost", "source": "agent", "active": True}
    assert any("parent:" in n and "ghost" in n for n in detail["notes"])
    raw = client.get("/api/agents/dangling/raw").json()
    assert raw["keys"]["parent"] == "ghost"
    detail_cycle = client.get("/api/agents/cyc-a").json()
    assert detail_cycle["config"]["keys"]["parent"]["value"] == "cyc-b"
    assert any("成环" in n for n in detail_cycle["notes"])


def test_shadowed_system_row_keeps_raw_absent_and_effective_parent_wins(client):
    proj = client.layout["proj"]
    proj_file(client, "base", "description: 项目版\n")
    sys_file(client, "base", "description: 系统版\nparent: kid\n")
    sys_file(client, "kid", "description: 孩子\nparent: base\n")
    out = client.get("/api/agents", params={"cwd": str(proj)}).json()
    rows = [(a["name"], a["source"], bool(a.get("shadowed")), a["parent"]) for a in out["items"]]
    assert rows == [("base", "project", False, ""), ("kid", "system", False, "base"),
                    ("base", "system", True, "")]
    by = {(a["name"], a["source"]): a for a in out["items"]}
    assert by[("kid", "system")]["status"] == "ok"
    assert not any("parent:" in n for n in by[("base", "system")]["notes"])


def test_internal_is_listed_with_flag_but_not_in_team_selection(client):
    proj = client.layout["proj"]
    sys_file(client, "lead", "description: 领头\n")
    sys_file(client, "helper", "description: 辅助\ninternal: true\nparent: lead\n")
    items = client.get("/api/agents", params={"cwd": str(proj)}).json()["items"]
    by = {a["name"]: a for a in items}
    assert by["helper"]["internal"] is True and by["helper"]["parent"] == "lead"
    assert by["helper"]["ok"] is True  # still listed for the settings page and the tree select
    assert all("internal" in a and "parent" in a for a in items)
    r = client.post("/api/sessions", json={"cwd": str(proj), "team": True})
    assert r.status_code == 200, r.text
    gid = r.json()["id"]
    members = client.get(f"/api/sessions/{gid}/team-members").json()["items"]
    agents_in_team = [m["agent"] for m in members]
    assert "lead" in agents_in_team and "helper" not in agents_in_team
    # 缺文件的已选 agent 也带齐 internal/parent 字段。
    client.state.db.set_setting("integration_agent", "gone")
    items = client.get("/api/agents").json()["items"]
    gone = next(a for a in items if a["name"] == "gone")
    assert gone["status"] == "missing" and gone["internal"] is False and gone["parent"] == ""
