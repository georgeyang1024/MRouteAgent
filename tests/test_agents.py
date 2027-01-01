"""agent 配置内核的测试（spec 0116 / ADR 0116）：YAML 解析与校验、两级查找、
key 覆盖合成、系统上限与位置硬限制、提示词合成与失败语义。"""

from __future__ import annotations

import json
import os

import pytest

from mrouteagent import agents, skills
from mrouteagent.agent import load_settings
from mrouteagent.app import State
from mrouteagent.defaults import DEFAULT_SYSTEM_PROMPT


@pytest.fixture
def state(tmp_path):
    st = State(tmp_path / "data" / "data.db")
    yield st
    st.db.close()


@pytest.fixture
def layout(tmp_path, monkeypatch):
    """完整测试布局：data/ 是数据目录（系统 agent、系统 Skill），proj/ 是临时
    项目（.git + .agents/agents）；系统 agent 与系统 Skill 目录都指到这里。"""
    data = tmp_path / "data"
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    (proj / ".agents" / "agents").mkdir(parents=True)
    (data / "agents").mkdir(parents=True)
    (data / "skills").mkdir(parents=True)
    monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", str(data / "agents"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(data / "skills"))
    return {"data": data, "proj": proj}


@pytest.fixture
def settings(state):
    """一轮装配用的系统设置快照（agent.load_settings 同路径）。"""
    return load_settings(state.db)


def make_agent(layout, name, text, suffix=".yaml", system=False):
    base = layout["data"] / "agents" if system else layout["proj"] / ".agents" / "agents"
    file = base / f"{name}{suffix}"
    file.write_text(text, encoding="utf-8")
    return file


def make_skill(base, name, body="第一步。第二步。"):
    d = base / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: 做事\n---\n{body}", encoding="utf-8")
    return d


def make_mcp_json(layout, servers: dict):
    import json
    (layout["proj"] / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def names(items):
    return [a["name"] for a in items]


# -- 命名规则 -------------------------------------------------------------------

def test_name_rules_reject_bad_files(layout):
    make_agent(layout, "-lead", "description: 连字符开头\n")
    make_agent(layout, "点名", "description: 非 ASCII\n")
    make_agent(layout, "a" * 65, "description: 太长\n")
    make_agent(layout, "main", "description: 保留名\n")
    make_agent(layout, "ok_name-1", "description: 合规\n")
    make_agent(layout, "piAgent", "description: 驼峰也行\n")
    listed = agents.list_agents(str(layout["proj"]))
    bad = {a["name"]: a for a in listed if not a["ok"]}
    assert set(bad) == {"-lead", "点名", "a" * 65, "main"}
    assert all("名字" in e for a in bad.values() for e in a["errors"])
    assert "main" in bad["main"]["errors"][0]  # main 保留写明原因
    ok = {a["name"]: a for a in listed if a["ok"]}
    assert set(ok) == {"ok_name-1", "piAgent"}
    assert ok["ok_name-1"]["description"] == "合规"


def test_find_refuses_invalid_names(layout):
    make_agent(layout, "点名", "description: x\n")
    assert agents.find(str(layout["proj"]), "点名") is None
    assert "main" in agents.name_problem("Main")  # 保留字不计大小写
    make_agent(layout, "piAgent", "description: 驼峰\n")
    assert agents.find(str(layout["proj"]), "piAgent").endswith("piAgent.yaml")
    with pytest.raises(agents.AgentError, match="main"):
        agents.resolve("chat", "main", str(layout["proj"]), {})


def test_yml_suffix_is_recognized(layout, settings):
    make_agent(layout, "reviewer", "description: yml 也认\n", suffix=".yml")
    assert agents.find(str(layout["proj"]), "reviewer").endswith(".yml")
    out = agents.resolve("chat", "reviewer", str(layout["proj"]), settings)
    assert out["keys"]["description"]["value"] == "yml 也认"


# -- YAML 解析与校验 ---------------------------------------------------------------

def test_name_key_sets_display_name_and_falls_back_to_agent_key(layout, settings):
    make_agent(layout, "analyst", "name: 数据分析师\ndescription: 分析\n")
    make_agent(layout, "plain", "description: 无显示名\n")
    listed = {a["name"]: a for a in agents.list_agents(str(layout["proj"]))}
    assert listed["analyst"]["display_name"] == "数据分析师"
    assert listed["plain"]["display_name"] == "plain"
    out = agents.resolve("chat", "analyst", str(layout["proj"]), settings)
    assert out["name"] == "analyst" and out["display_name"] == "数据分析师"
    assert agents.display_name(str(layout["proj"]), "analyst") == "数据分析师"
    assert agents.display_name(str(layout["proj"]), "plain") == "plain"
    assert agents.display_name(str(layout["proj"]), "ghost") == "ghost"


@pytest.mark.parametrize("value", ["123", "''", "'" + "长" * 65 + "'", '"甲\\n乙"'])
def test_name_key_must_be_a_bounded_single_line_string(layout, value):
    make_agent(layout, "badname", f"description: x\nname: {value}\n")
    listed = agents.list_agents(str(layout["proj"]))
    assert not listed[0]["ok"] and "name" in listed[0]["errors"][0]


def test_description_required_and_bounded(layout):
    make_agent(layout, "nodesc", "modify_exec: false\n")
    make_agent(layout, "longdesc", "description: " + "长" * 201 + "\n")
    bad = {a["name"]: a for a in agents.list_agents(str(layout["proj"])) if not a["ok"]}
    assert set(bad) == {"nodesc", "longdesc"}
    assert "description" in bad["nodesc"]["errors"][0]
    assert "200" in bad["longdesc"]["errors"][0]


def test_unknown_keys_ignored_with_note(layout, settings):
    make_agent(layout, "extra", "description: 有多余 key\nfoo: 1\n")
    listed = agents.list_agents(str(layout["proj"]))
    assert listed[0]["ok"] and "foo" in listed[0]["notes"][0]
    out = agents.resolve("chat", "extra", str(layout["proj"]), settings)
    assert "foo" in out["notes"][0]


@pytest.mark.parametrize("text,match", [
    ("description: x\nmodify_exec: 不是布尔\n", "modify_exec"),
    ("description: x\nskills: code-review\n", "skills"),  # 字符串不是列表
    ("description: x\nmcp: [1, 2]\n", "mcp"),
    ("description: x\ncompaction_threshold: 0.1\n", "compaction_threshold"),
    ("description: x\nmax_steps: -1\n", "max_steps"),
    ("description: x\ntimeout_s: '900'\n", "timeout_s"),
    ("description: x\nmodel: high\n", "model"),
    ("description: x\nmodel: {auto: low, pin: a/b}\n", "model"),
    ("description: x\nicon: 3\n", "icon"),
    ("description: x\nprompt: 123\n", "prompt"),
])
def test_type_errors_fail_whole_file(layout, text, match):
    make_agent(layout, "broken", text)
    with pytest.raises(agents.AgentError, match=match):
        agents.resolve("chat", "broken", str(layout["proj"]), {})
    listed = agents.list_agents(str(layout["proj"]))
    assert not listed[0]["ok"] and match in listed[0]["errors"][0]


def test_yaml_syntax_error_reports_agent_and_path(layout):
    make_agent(layout, "bad", "description: [未闭合\n")
    with pytest.raises(agents.AgentError, match="bad.*YAML"):
        agents.resolve("chat", "bad", str(layout["proj"]), {})


# -- 两级查找 -------------------------------------------------------------------

def test_project_wins_over_system_and_innermost_wins(layout, settings):
    make_agent(layout, "dup", "description: 系统的\n", system=True)
    make_agent(layout, "dup", "description: 项目的\n")
    out = agents.resolve("chat", "dup", str(layout["proj"]), settings)
    assert out["source"] == "project" and out["keys"]["description"]["value"] == "项目的"
    make_agent(layout, "deep", "description: 仓库根层\n")
    sub = layout["proj"] / "sub"
    sub.mkdir()
    (sub / ".agents" / "agents").mkdir(parents=True)
    (sub / ".agents" / "agents" / "deep.yaml").write_text("description: 近层\n", encoding="utf-8")
    out = agents.resolve("chat", "deep", str(sub), settings)
    assert out["keys"]["description"]["value"] == "近层"


def test_system_agent_found_when_no_project_copy(layout, settings):
    make_agent(layout, "solo", "description: 系统的\n", system=True)
    out = agents.resolve("chat", "solo", str(layout["proj"]), settings)
    assert out["source"] == "system" and out["keys"]["description"]["value"] == "系统的"
    assert out["path"].startswith(str(layout["data"] / "agents"))


def test_home_level_never_counts_as_project_level(layout, settings, monkeypatch):
    home = layout["data"] / "home"
    (home / ".agents" / "agents").mkdir(parents=True)
    (home / ".agents" / "agents" / "homer.yaml").write_text("description: 家里的\n", encoding="utf-8")
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(home) if p == "~" else p)
    assert agents.project_dirs(str(home)) == []  # home 不是一层
    with pytest.raises(agents.AgentError, match="找不到 agent <homer>"):
        agents.resolve("chat", "homer", str(home), settings)


def test_max_agents_cap(layout):
    for i in range(105):
        make_agent(layout, f"agent-{i:03d}", f"description: 第 {i} 个\n", system=True)
    listed = agents.list_agents(str(layout["proj"]))
    assert len(listed) == agents.MAX_AGENTS == 100 and "agent-000" in names(listed)


def test_available_lists_ok_agents_only(layout):
    make_agent(layout, "alpha", "description: 甲\n")
    make_agent(layout, "beta", "description: 乙\n")
    make_agent(layout, "bad", "icon: 3\n")
    ok = agents.available(str(layout["proj"]))
    assert names(ok) == ["alpha", "beta"] and ok[0]["description"] == "甲"


# -- key 覆盖合成与来源标注 ---------------------------------------------------------

def test_chat_slot_override_and_sources(layout, state, settings):
    state.db.set_setting("default_session_vision", True)  # 系统值与默认不同，验证来源
    settings = load_settings(state.db)
    make_agent(layout, "reviewer", (
        "description: 只读评审\n"
        "modify_exec: false\n"
        "memory: false\n"
        "max_steps: 40\n"
        "timeout_s: 900\n"
        "compaction_threshold: 0.6\n"
        "skills: []\n"
        "mcp: []\n"
        "model: {auto: low}\n"
        "tools_deny: [write]\n"))
    out = agents.resolve("chat", "reviewer", str(layout["proj"]), settings)
    keys = out["keys"]
    assert keys["modify_exec"] == {"value": False, "source": "agent", "active": True}
    assert keys["vision"] == {"value": True, "source": "system", "active": True}  # 没定义走系统配置
    assert keys["skills"]["source"] == "agent" and keys["skills"]["value"] == []  # 空列表也算定义了
    assert keys["mcp"]["source"] == "agent" and keys["mcp"]["value"] == []
    assert keys["tools_deny"]["source"] == "agent" and keys["tools_deny"]["value"] == ["write"]
    assert keys["tools_allow"]["source"] == "system" and keys["tools_allow"]["note"] == "不过滤"
    assert keys["model"]["value"] == {"auto": "low"}
    assert out["model"] == {"auto": "low"}
    assert out["max_steps"] == 40 and out["timeout_s"] == 900 and out["compaction_threshold"] == 0.6
    assert out["switches"]["modify_exec"] is False and out["switches"]["memory"] is False
    assert out["switches"]["skills_full"] is True and out["switches"]["skill_tool"] is False
    assert out["switches"]["vision"] is True and out["switches"]["schedules"] is True


def test_undefined_limits_follow_slot_system_config(layout, settings):
    make_agent(layout, "plain", "description: 只写必填\n")
    chat = agents.resolve("chat", "plain", str(layout["proj"]), settings)
    assert chat["max_steps"] == settings["max_steps_chat"]
    assert chat["timeout_s"] == settings["chat_timeout_s"]
    assert chat["compaction_threshold"] == settings["compaction_threshold_chat"]
    assert chat["model"] == {"sort": settings["model_sort_chat"]}
    assert chat["keys"]["skills"]["source"] == "system" and chat["keys"]["skills"]["value"] is None
    # ADR 0133：任务不再是 agent 位置，任务一律用通用 agent
    with pytest.raises(ValueError, match="位置"):
        agents.resolve("task", "plain", str(layout["proj"]), settings)


def test_task_slot_is_gone_and_assistant_clamps_schedules(layout, settings):
    make_agent(layout, "runner", "description: 干活\nschedules: true\nsubagents: true\n")
    with pytest.raises(ValueError, match="位置"):
        agents.resolve("task", "runner", str(layout["proj"]), settings)
    out = agents.resolve("assistant", "runner", str(layout["proj"]), settings)
    assert out["keys"]["schedules"]["active"] is False  # 值守没有定时任务工具
    assert any("定时任务" in w for w in out["warnings"])
    assert out["switches"]["schedules"] is False
    # subagents 在对话/接入/值守都不钳制（ADR 0133）
    assert out["keys"]["subagents"]["active"] is True and out["switches"]["tasks"] is True


def test_a2a_slot_fixed_off_and_yaml_overrides(layout, settings):
    make_agent(layout, "helper", "description: helper\na2a: true\n", system=True)
    out = agents.resolve("a2a", "helper", str(layout["proj"]), settings)
    sw = out["switches"]
    for key in ("project_mcp", "system_mcp", "skills", "system", "project_instructions",
                "system_instructions", "vision", "schedules", "memory", "subagents", "tasks"):
        assert sw[key] is False, key
    assert sw["modify_exec"] is True  # other switches follow the chat settings
    # YAML memory/subagents open those two; vision/schedules stay clamped off.
    make_agent(layout, "opened", "description: open\na2a: true\nmemory: true\nsubagents: true\n"
                                 "vision: true\nschedules: true\nskills: [review]\n", system=True)
    out2 = agents.resolve("a2a", "opened", str(layout["proj"]), settings)
    sw2 = out2["switches"]
    assert sw2["memory"] is True and sw2["subagents"] is True and sw2["tasks"] is True
    assert sw2["vision"] is False and sw2["schedules"] is False and sw2["skills"] is False
    assert out2["keys"]["vision"]["active"] is False and out2["keys"]["schedules"]["active"] is False
    assert out2["agent_skills"] == "" and out2["keys"]["skills"]["active"] is False
    assert any("A2A" in w for w in out2["warnings"])
    # The panel slot list stays the original three (a2a is internal only).
    assert agents.SLOTS == ("chat", "integration", "assistant")


def test_scenario_limits_table():
    limits = {item["key"]: item for item in agents.scenario_limits()}
    assert limits["schedules"]["scenarios"] == ["assistant"]
    assert limits["vision"]["scenarios"] == ["integration"]
    assert "subagents" not in limits and "task" not in limits["schedules"]["scenarios"]
    assert all(item["reason"] for item in limits.values())


def test_assistant_slot(layout, state, settings):
    state.db.set_setting("assistant_model_id", 5)
    settings = load_settings(state.db)
    make_agent(layout, "sentinel", "description: 值守\nschedules: true\n")
    out = agents.resolve("assistant", "sentinel", str(layout["proj"]), settings,
                         outbound=True)
    assert out["keys"]["schedules"]["active"] is False and out["switches"]["schedules"] is False
    assert out["switches"]["send_message"] is True  # 外发白名单非空才有
    assert out["model"] == {"pin": 5}
    assert out["compaction_threshold"] == 0.2 and out["max_steps"] == agents.ASSISTANT_MAX_STEPS
    out2 = agents.resolve("assistant", "sentinel", str(layout["proj"]), settings, outbound=False)
    assert out2["switches"]["send_message"] is False


def test_integration_slot(layout, state, settings):
    state.db.set_setting("integration_switches", {"modify_exec": False, "system_mcp": False})
    state.db.set_setting("integration_model_id", 3)
    settings = load_settings(state.db)
    make_agent(layout, "bridge", "description: 接入\nvision: true\n")
    out = agents.resolve("integration", "bridge", str(layout["proj"]), settings)
    assert out["keys"]["vision"]["active"] is False  # 接入不收图片，定义了也不生效
    assert any("不收图片" in w for w in out["warnings"])
    assert out["switches"]["vision"] is False
    assert out["keys"]["modify_exec"]["value"] is False and out["keys"]["modify_exec"]["source"] == "system"
    assert out["switches"]["system_mcp"] is False
    assert out["model"] == {"pin": 3}


# -- 系统上限收口 -----------------------------------------------------------------

def test_system_skill_off_drops_only_system_copy(layout, state, settings):
    make_skill(layout["proj"] / ".agents" / "skills", "review", body="项目版的步骤。")
    make_skill(layout["data"] / "skills", "review", body="系统版的步骤。")
    make_skill(layout["data"] / "skills", "sysone", body="只有系统有。")
    state.db.set_setting("system_skills_off", ["review", "sysone"])
    settings = load_settings(state.db)
    make_agent(layout, "checker", "description: 检查\nskills: [review, sysone, missing]\n")
    out = agents.resolve("chat", "checker", str(layout["proj"]), settings)
    statuses = {s["name"]: s for s in out["skill_files"]}
    assert statuses["review"]["ok"] and statuses["review"]["source"] == "project"  # 项目同名保留
    assert "项目版" in out["agent_skills"] and "系统版" not in out["agent_skills"]
    assert not statuses["sysone"]["ok"] and statuses["sysone"]["reason"] == "被系统关掉"
    assert not statuses["missing"]["ok"] and statuses["missing"]["reason"] == "找不到"
    assert len([w for w in out["warnings"] if "sysone" in w]) == 1
    assert any("missing" in w for w in out["warnings"])  # 找不到只警告，不失败


def test_agent_skills_section_order_and_base_dirs(layout):
    make_skill(layout["proj"] / ".agents" / "skills", "beta", body="B 的步骤。")
    make_skill(layout["data"] / "skills", "alpha", body="A 的步骤。")
    make_agent(layout, "skilled", "description: 有技能\nskills: [beta, alpha]\n")
    out = agents.resolve("chat", "skilled", str(layout["proj"]), {})
    assert out["agent_skills"].startswith("<agent_skills>")
    assert out["agent_skills"].index("B 的步骤。") < out["agent_skills"].index("A 的步骤。")  # 按列出顺序
    assert out["agent_skills"].count("Base directory of this skill:") == 2
    assert str(layout["proj"] / ".agents" / "skills" / "beta") in out["agent_skills"]


def test_agent_skills_size_limits(layout):
    make_skill(layout["proj"] / ".agents" / "skills", "big", body="字" * (agents.MAX_SKILL_CHARS + 1))
    make_agent(layout, "one", "description: 一\nskills: [big]\n")
    with pytest.raises(agents.AgentError, match="40000"):
        agents.resolve("chat", "one", str(layout["proj"]), {})


def test_agent_skills_total_limit(layout, monkeypatch):
    # 合计上限（120000）在单文件 ≤40000 时到不了，用小限位验证同一条逻辑。
    monkeypatch.setattr(agents, "MAX_SKILL_CHARS", 70)
    monkeypatch.setattr(agents, "MAX_SKILLS_CHARS", 200)
    for i in range(7):
        make_skill(layout["proj"] / ".agents" / "skills", f"s{i}", body="字" * 30)
    make_agent(layout, "many", "description: 多\nskills: [s0, s1, s2, s3, s4, s5, s6]\n")
    with pytest.raises(agents.AgentError, match="200"):
        agents.resolve("chat", "many", str(layout["proj"]), {})


def test_mcp_resolution_project_first_and_caps(layout, settings):
    make_mcp_json(layout, {"alpha": {"command": "echo"}, "gamma": {"command": "echo"}})
    make_agent(layout, "connector", "description: 连接\nmcp: [alpha, beta, gamma, delta]\n")
    out = agents.resolve("chat", "connector", str(layout["proj"]), settings,
                         system_mcp=["beta", "gamma"], system_mcp_disabled=["beta"])
    statuses = {s["name"]: s for s in out["mcp"]}
    assert statuses["alpha"] == {"name": "alpha", "source": "project", "ok": True, "reason": ""}
    assert statuses["gamma"]["source"] == "project" and statuses["gamma"]["ok"]  # 项目同名优先于系统
    assert statuses["beta"]["source"] == "system" and not statuses["beta"]["ok"]
    assert statuses["beta"]["reason"] == "被系统停用"
    assert statuses["delta"]["reason"] == "找不到" and not statuses["delta"]["ok"]
    assert len([w for w in out["warnings"] if "beta" in w]) == 1
    assert not any(w for w in out["warnings"] if "gamma" in w)


def test_generation_service_cap(layout):
    make_agent(layout, "artist", "description: 画\nimage_gen: true\nvideo_gen: true\n")
    out = agents.resolve("chat", "artist", str(layout["proj"]), {})
    assert out["switches"]["image_gen"] is False and any("图片" in w for w in out["warnings"])
    assert out["keys"]["image_gen"]["note"] == "生成服务未配置地址"
    out = agents.resolve("chat", "artist", str(layout["proj"]), {}, image_gen_ready=True, video_gen_ready=True)
    assert out["switches"]["image_gen"] is True and out["switches"]["video_gen"] is True
    assert not out["warnings"]


# -- 提示词合成 -------------------------------------------------------------------

def test_prompt_swaps_head_keeps_tail_and_placeholders(layout, settings):
    make_agent(layout, "reviewer", "description: 评审\nprompt: |\n  你是评审者。\n  <rules>\n  - 只读不改\n  </rules>\n")
    out = agents.resolve("chat", "reviewer", str(layout["proj"]), settings,
                         system_prompt=DEFAULT_SYSTEM_PROMPT)
    assert out["prompt_swapped"] is True and out["prompt"].startswith("你是评审者。")
    assert "只读不改" in out["prompt"] and "<rules>" in out["prompt"]
    assert "Do what was asked" not in out["prompt"]  # 默认模板的前段整个换掉
    assert "<environment>" in out["prompt"]  # 后段原样保留
    assert "Working directory: {cwd}" in out["prompt"]
    for placeholder in ("{date}", "{os}", "{session_id}"):
        assert placeholder in out["prompt"]  # 占位符留给逐轮渲染
    assert out["keys"]["prompt"]["source"] == "agent"


def test_prompt_without_environment_marker_uses_default_tail(layout):
    make_agent(layout, "reviewer", "description: 评审\nprompt: 自定义角色段\n")
    out = agents.resolve("chat", "reviewer", str(layout["proj"]), {}, system_prompt="自定义模板\n{mode}\n")
    assert "自定义模板" not in out["prompt"]  # 前段被换掉
    assert "自定义角色段" in out["prompt"]
    assert "Working directory: {cwd}" in out["prompt"]  # 后段取默认模板的


def test_prompt_file_rejected(layout):
    make_agent(layout, "reviewer", "description: 评审\nprompt_file: head.md\n")
    with pytest.raises(agents.AgentError, match="已不再支持 prompt_file"):
        agents.resolve("chat", "reviewer", str(layout["proj"]), {})


def test_prompt_file_rejected_even_with_prompt(layout):
    make_agent(layout, "reviewer", "description: 评审\nprompt: 输入框里的\nprompt_file: head.md\n")
    with pytest.raises(agents.AgentError, match="已不再支持 prompt_file"):
        agents.resolve("chat", "reviewer", str(layout["proj"]), {})


def test_prompt_size_limit(layout):
    make_agent(layout, "long", "description: 长\nprompt: " + "字" * (agents.MAX_PROMPT_CHARS + 1) + "\n")
    with pytest.raises(agents.AgentError, match="40000"):
        agents.resolve("chat", "long", str(layout["proj"]), {})


def test_prompt_undefined_leaves_template_and_marks_source(layout):
    make_agent(layout, "plain", "description: 无提示词\n")
    out = agents.resolve("chat", "plain", str(layout["proj"]), {}, system_prompt="模板\n<environment>\n...")
    assert out["prompt"] == "模板\n<environment>\n..." and out["prompt_swapped"] is False
    assert out["keys"]["prompt"]["source"] == "system" and out["keys"]["prompt"]["value"] is None


# -- 失败语义 -------------------------------------------------------------------

def test_missing_agent_fails_with_available_list(layout, settings):
    make_agent(layout, "alpha", "description: 甲\n")
    with pytest.raises(agents.AgentError) as exc:
        agents.resolve("chat", "nope", str(layout["proj"]), settings)
    assert "nope" in str(exc.value) and "alpha" in str(exc.value)


def test_unknown_slot_rejected(layout):
    with pytest.raises(ValueError, match="位置"):
        agents.resolve("elsewhere", "x", str(layout["proj"]), {})


def test_filter_tools_supports_wildcard():
    tools = ["bash", "write", "edit", "grep", "execute_sql"]
    assert agents.filter_tools(tools, allow=["ba*"], deny=["*it"]) == ["bash"]
    assert agents.filter_tools(tools, deny=["exec*"]) == ["bash", "write", "edit", "grep"]
    assert agents.filter_tools(tools) == tools


# -- agent 定义 mcp 的 keyed 例外（ADR 0116，评审修复） ----------------------------

def test_agent_mcp_with_project_server_opens_project_mcp(layout, settings):
    """任务位默认不读项目配置（ADR 0035）；agent 定义了 mcp 且列了能解析的
    项目服务器时，这一轮才开 project_mcp（keyed 例外），且只连它列的。"""
    (layout["proj"] / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"repo-dev": {"command": "true"}, "other": {"command": "true"}}}),
        encoding="utf-8")
    make_agent(layout, "withproj", "description: 用项目工具\nmcp: [repo-dev]\n")
    out = agents.resolve("integration", "withproj", str(layout["proj"]), settings)
    assert out["switches"]["project_mcp"] is True
    assert [s["name"] for s in out["mcp"] if s["source"] == "project"] == ["repo-dev"]


def test_agent_mcp_without_project_server_keeps_project_mcp_closed(layout, settings):
    """agent 只列系统 MCP 服务器时不开 project_mcp：不替它启动没点名的命令。"""
    make_agent(layout, "sysonly", "description: 只用系统的\nmcp: [core]\n")
    out = agents.resolve("integration", "sysonly", str(layout["proj"]), settings, system_mcp=("core",))
    assert out["switches"]["project_mcp"] is False


# -- Agent 层级（ADR 0148 补充二 / 票 08） ------------------------------------------

def test_resolve_tree_validates_parent_cycles_and_preorder(layout):
    make_agent(layout, "p-alpha", "description: 项目一级\n")
    make_agent(layout, "p-root", "description: 项目根\n")
    make_agent(layout, "p-child", "description: 项目孩子\nparent: p-root\n")
    make_agent(layout, "z-child", "description: 项目孩子二\nparent: p-root\n")
    make_agent(layout, "s-root", "description: 系统根\n", system=True)
    make_agent(layout, "s-child", "description: 系统孩子\nparent: p-root\n", system=True)
    make_agent(layout, "s-dangling", "description: 指不存在\nparent: ghost\n", system=True)
    make_agent(layout, "s-self", "description: 指自己\nparent: s-self\n", system=True)
    make_agent(layout, "cyc-a", "description: 环甲\nparent: cyc-b\n", system=True)
    make_agent(layout, "cyc-b", "description: 环乙\nparent: cyc-a\n", system=True)
    make_agent(layout, "cyc-child", "description: 挂环上\nparent: cyc-a\n", system=True)
    raw = agents.list_agents(str(layout["proj"]))
    items = agents.resolve_tree(raw)
    by = {a["name"]: a for a in items}
    # 项目一级在前、系统在后，同级按名字；子级跟在父级后（同级也按名字）。
    assert names(items) == [
        "p-alpha", "p-root", "p-child", "s-child", "z-child",
        "cyc-a", "cyc-child", "cyc-b", "s-dangling", "s-root", "s-self",
    ]
    assert by["p-child"]["parent"] == "p-root"
    assert by["s-child"]["parent"] == "p-root"  # 系统 child 挂在项目 root 下
    assert by["s-dangling"]["parent"] == ""
    assert any(n.startswith(agents.PARENT_NOTE_PREFIX) and "ghost" in n
               for n in by["s-dangling"]["notes"])
    assert by["s-self"]["parent"] == ""
    assert any(n.startswith(agents.PARENT_NOTE_PREFIX) for n in by["s-self"]["notes"])
    # 环上每个回到一级，挂在环上的仍留在原处。
    assert by["cyc-a"]["parent"] == "" and by["cyc-b"]["parent"] == ""
    assert any("成环" in n for n in by["cyc-a"]["notes"])
    assert any("成环" in n for n in by["cyc-b"]["notes"])
    assert by["cyc-child"]["parent"] == "cyc-a"
    assert not any(n.startswith(agents.PARENT_NOTE_PREFIX) for n in by["cyc-child"]["notes"])
    # resolve_tree 是纯函数：不改 list_agents 的原始 parent。
    raw_by = {a["name"]: a for a in raw}
    assert raw_by["s-dangling"]["parent"] == "ghost"
    assert names(agents.tree(str(layout["proj"]))) == names(items)


def test_resolve_tree_remote_rank_and_parent_rules():
    items = [
        {"name": "rem", "source": "remote", "kind": "remote", "parent": "", "errors": [], "notes": []},
        {"name": "sys", "source": "system", "parent": "", "errors": [], "notes": []},
        {"name": "proj", "source": "project", "parent": "", "errors": [], "notes": []},
        {"name": "local", "source": "system", "parent": "rem", "errors": [], "notes": []},
        {"name": "aux", "source": "system", "internal": True, "parent": "rem", "errors": [], "notes": []},
    ]
    out = agents.resolve_tree(items)
    # project -> system -> remote (matches frontend SOURCE_RANK), same rank by name
    assert [a["name"] for a in out] == ["proj", "aux", "local", "sys", "rem"]
    by = {a["name"]: a for a in out}
    assert by["rem"]["parent"] == ""
    # local/parent entries never hang under a remote A2A node
    assert by["local"]["parent"] == "" and by["aux"]["parent"] == ""
    assert by["proj"]["parent"] == "" and by["sys"]["parent"] == ""


def test_resolve_tree_shadowing_uses_effective_and_ignores_shadowed(layout):
    make_agent(layout, "base", "description: 项目版\n")
    make_agent(layout, "base", "description: 系统版\nparent: kid\n", system=True)
    make_agent(layout, "kid", "description: 孩子\nparent: base\n", system=True)
    make_agent(layout, "p2", "description: 项目孩子\nparent: base\n")
    items = agents.tree(str(layout["proj"]))
    assert [(a["name"], a.get("source"), bool(a.get("shadowed"))) for a in items] == [
        ("base", "project", False), ("kid", "system", False), ("p2", "project", False),
        ("base", "system", True),
    ]
    eff = {a["name"]: a for a in items if not a.get("shadowed")}
    assert eff["kid"]["parent"] == "base" and eff["p2"]["parent"] == "base"
    assert not any(n.startswith(agents.PARENT_NOTE_PREFIX) for a in eff.values() for n in a["notes"])
    shadowed = next(a for a in items if a.get("shadowed"))
    assert shadowed["parent"] == ""
    assert not any(n.startswith(agents.PARENT_NOTE_PREFIX) for n in shadowed["notes"])


def test_available_excludes_internal_even_with_a_valid_parent(layout, settings):
    make_agent(layout, "lead", "description: 领头\n")
    make_agent(layout, "helper", "description: 辅助\ninternal: true\nparent: lead\n")
    assert names(agents.available(str(layout["proj"]))) == ["lead"]
    listed = {a["name"]: a for a in agents.list_agents(str(layout["proj"]))}
    assert listed["helper"]["internal"] is True and listed["helper"]["parent"] == "lead"
    # 按名字仍然能选、能装配（给模型的清单才不含它）。
    out = agents.resolve("chat", "helper", str(layout["proj"]), settings)
    assert out["name"] == "helper"
    with pytest.raises(agents.AgentError) as exc:
        agents.resolve("chat", "nope", str(layout["proj"]), settings)
    assert "lead" in str(exc.value) and "helper" not in str(exc.value)


@pytest.mark.parametrize("text", [
    "description: x\nparent: 123\n",
    "description: x\nparent: 'bad/name'\n",
    "description: x\nparent: ''\n",
    "description: x\nparent:\n  - a\n",
])
def test_parent_type_and_format_errors(layout, text):
    make_agent(layout, "badparent", text)
    items = {a["name"]: a for a in agents.list_agents(str(layout["proj"]))}
    assert items["badparent"]["ok"] is False and any("parent" in e for e in items["badparent"]["errors"])
