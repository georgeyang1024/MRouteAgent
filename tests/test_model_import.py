"""文件说明：模型导入（ADR 0072）的测试：读各外部 agent 的配置、探测供应商是不是 OpenAI Chat 格式、
写入勾选的模型且不重复建供应商、不覆盖已有模型，以及面板接口和命令行。不联网，探测请求用假应答。
时间：2026-11-24
"""

import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from mrouteagent import modelimport
from mrouteagent.app import State, create_app
from mrouteagent.modelimport import cli as import_cli
from mrouteagent.modelimport import probe
from mrouteagent.modelimport.common import ReadContext, strip_jsonc
from mrouteagent.modelimport.homes import CHOSEN, WINDOWS, WSL, Home


@pytest.fixture(autouse=True)
def no_config_moves(monkeypatch):
    """跑测试的机器可能用环境变量挪了自己 agent 的配置，不能漏进测试里。"""
    for var in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "PI_CODING_AGENT_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "OPENCODE_CONFIG", "OPENAI_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("mrouteagent.modelimport.process_env", lambda name: "")


def write(path: Path, text: str) -> Path:
    """写一个测试用的配置文件，自动建目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def ctx(env: dict | None = None) -> ReadContext:
    """非本机主目录的读取上下文，环境变量只来自 env。"""
    env = env or {}
    return ReadContext(local=False, getenv=lambda name: env.get(name, ""))


def read(agent_id: str, home: Path, env: dict | None = None):
    """用指定 agent 的解析器读一个主目录。"""
    return modelimport.AGENTS[agent_id].read(home, ctx(env))


# -- readers ---------------------------------------------------------------

def test_pi_reads_providers_models_and_resolves_keys(tmp_path):
    """pi：读供应商和模型，密钥按原文、环境变量、命令三种写法解析。"""
    write(tmp_path / ".pi/agent/models.json", json.dumps({"providers": {
        "relay": {"baseUrl": "https://relay.example/v1", "api": "openai-completions", "apiKey": "sk-relay-0123456789",
                  "models": [{"id": "m1", "name": "Model One", "contextWindow": 200000, "maxTokens": 8000,
                              "input": ["text", "image"]},
                             {"id": "m2", "name": "m2"}]},
        "byenv": {"baseUrl": "https://env.example/v1", "apiKey": "RELAY_KEY", "models": [{"id": "e1"}]},
        "unset": {"baseUrl": "https://unset.example/v1", "apiKey": "NOT_SET_KEY", "models": [{"id": "u1"}]},
        "cmd": {"baseUrl": "https://cmd.example/v1", "apiKey": "!op read secret", "models": [{"id": "c1"}]},
        "claude": {"baseUrl": "https://openrouter.ai/api", "api": "anthropic-messages", "models": [{"id": "x"}]},
        "override-only": {"baseUrl": "https://x.example/v1"},
    }}))
    got = read("pi", tmp_path, {"RELAY_KEY": "from-env"})
    by = {p.name: p for p in got.providers}
    assert set(by) == {"relay", "byenv", "unset", "cmd", "claude"}  # one with no models of its own is left out
    m1 = by["relay"].models[0]
    assert (m1.model, m1.label, m1.context_window, m1.max_output_tokens, m1.vision) == \
        ("m1", "Model One", 200000, 8000, True)
    assert by["relay"].models[1].label == ""  # a name equal to the id says nothing more
    assert by["relay"].key.value == "sk-relay-0123456789"
    assert by["byenv"].key.value == "from-env"
    assert (by["unset"].key.value, by["unset"].key.env) == ("", "NOT_SET_KEY")
    assert by["cmd"].key.problem == "command"  # a command is never run
    assert by["claude"].api_format == "anthropic" and by["relay"].api_format == "chat"


def test_codex_groups_models_by_their_provider(tmp_path):
    """Codex：顶层和各 profile 的模型归到各自的供应商下。"""
    write(tmp_path / ".codex/config.toml", """
model = "gpt-a"
model_provider = "relay"
model_context_window = 400000

[model_providers.relay]
name = "Relay"
base_url = "http://10.0.0.1:8317/v1"
env_key = "RELAY_KEY"
wire_api = "responses"

[model_providers.chatty]
name = "Chatty"
base_url = "https://chat.example/v1"
experimental_bearer_token = "tok-123"

[profiles.fast]
model = "gpt-b"

[profiles.other]
model = "c-1"
model_provider = "chatty"

[profiles.local]
model = "llama"
model_provider = "ollama"
""")
    got = read("codex", tmp_path, {"RELAY_KEY": "k"})
    by = {p.name: p for p in got.providers}
    assert [m.model for m in by["Relay"].models] == ["gpt-a", "gpt-b"]
    assert by["Relay"].api_format == "responses" and by["Relay"].key.value == "k"
    assert by["Relay"].models[0].context_window == 400000
    assert by["Chatty"].api_format == "chat" and by["Chatty"].key.value == "tok-123"
    assert by["Ollama"].base_url == "http://localhost:11434/v1"


def test_claude_code_takes_the_models_its_env_names(tmp_path):
    """Claude Code：取 env 里各角色指定的模型，去掉后缀和别名。"""
    write(tmp_path / ".claude/settings.json", json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "https://gw.example/v1", "ANTHROPIC_AUTH_TOKEN": "tok",
        "ANTHROPIC_MODEL": "deep-flash",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "big[1m]", "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "Big One",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deep-flash",
        "CLAUDE_CODE_SUBAGENT_MODEL": "sub",
    }, "model": "opus"}))
    got = read("claude-code", tmp_path)
    (p,) = got.providers
    assert p.name == "" and p.api_format == "anthropic" and p.key.value == "tok"
    assert [(m.model, m.label) for m in p.models] == [("deep-flash", ""), ("big", "Big One"), ("sub", "")]


def test_claude_code_without_models_is_reported_not_skipped(tmp_path):
    """Claude Code 没配模型时照样列出并注明，不被跳过。"""
    write(tmp_path / ".claude/settings.json", "{}")
    got = read("claude-code", tmp_path)
    assert got.providers == [] and got.problems == ["no_models"]


def test_qwen_code_groups_by_address_and_key(tmp_path):
    """Qwen Code：地址和密钥相同的模型归成一个供应商，旧写法不重复。"""
    write(tmp_path / ".qwen/settings.json", json.dumps({
        "security": {"auth": {"selectedType": "openai"}},
        "model": {"name": "a1", "baseUrl": "https://a.example/v1"},
        "modelProviders": {"openai": [
            {"id": "a1", "name": "[A] One", "baseUrl": "https://a.example/v1", "envKey": "A_KEY",
             "generationConfig": {"contextWindowSize": 1000000}},
            {"id": "a2", "baseUrl": "https://a.example/v1/", "envKey": "A_KEY"},
            {"id": "b1", "baseUrl": "https://b.example/v1", "envKey": "B_KEY"},
        ]},
        "env": {"A_KEY": "ka"},
    }))
    write(tmp_path / ".qwen/.env", "export B_KEY='kb'\n")
    got = read("qwen-code", tmp_path)
    assert [[m.model for m in p.models] for p in got.providers] == [["a1", "a2"], ["b1"]]  # a1 not listed twice
    assert [p.key.value for p in got.providers] == ["ka", "kb"]
    assert got.providers[0].models[0].context_window == 1000000


def test_opencode_merges_its_files_and_reads_jsonc(tmp_path):
    """opencode：合并几个配置文件、读 JSONC、密钥取自 {env:} 或 auth.json。"""
    write(tmp_path / ".config/opencode/opencode.json", json.dumps({"provider": {}}))
    write(tmp_path / ".config/opencode/opencode.jsonc", """{
  // the relay
  "provider": {
    "relay": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "My Relay",
      "options": {"baseURL": "https://relay.example/v1", "apiKey": "{env:RELAY}"},
      "models": {
        "m1": {"name": "M One", "limit": {"context": 272000, "output": 64000}, "modalities": {"input": ["text", "image"]}},
      },
    },
    "saved": {"options": {"baseURL": "http://localhost:1234/v1"}, "models": {"x": {}}},
  },
}""")
    write(tmp_path / ".local/share/opencode/auth.json", json.dumps({"saved": {"type": "api", "key": "from-auth"}}))
    got = read("opencode", tmp_path, {"RELAY": "rk"})
    by = {p.name: p for p in got.providers}
    m1 = by["My Relay"].models[0]
    assert (m1.label, m1.context_window, m1.max_output_tokens, m1.vision) == ("M One", 272000, 64000, True)
    assert by["My Relay"].key.value == "rk" and by["My Relay"].base_url == "https://relay.example/v1"
    assert by["saved"].key.value == "from-auth"


def test_magpie_imports_upstream_providers_not_its_gateway(tmp_path):
    """magpie：导入上游供应商，没有 chat 地址时按其它格式的地址探测。"""
    write(tmp_path / ".config/magpie/providers.json", json.dumps({"providers": [
        {"id": "a", "name": "Alpha", "key": "ka", "chat": "https://a.example/v1",
         "anthropic": "https://a.example", "models": ["m1", "m2"]},
        {"id": "b", "name": "Beta", "key": "kb", "responses": "http://127.0.0.1:8045/v1",
         "anthropic": "http://127.0.0.1:8045", "models": ["r1"]},
        {"id": "c", "name": "Empty", "chat": "https://c.example/v1", "models": []},
    ]}))
    got = read("magpie", tmp_path)
    by = {p.name: p for p in got.providers}
    assert set(by) == {"Alpha", "Beta"}
    assert by["Alpha"].api_format == "chat" and by["Alpha"].alt_urls == []
    assert by["Beta"].api_format == "responses"
    assert by["Beta"].alt_urls == [("anthropic", "http://127.0.0.1:8045")]


DSH_DESKTOP = """
- id: lip
  config:
    origin: https://lip.example
    modelGateway:
      baseURL: https://gw.example/v1
      apiKeyRef: LIP_KEY
- id: agent-default-model
  name: '@deepseek-ai/dsh-agent-default-model'
  config: {provider: lip, model: a}
- id: llm-pi-ai
  name: '@deepseek-ai/dsh-llm-pi-ai'
  config:
    providers:
      lip:
        displayName: LIP CPA
        apiKeyEnv: LIP_KEY
        api: openai-completions
        baseURL: https://gw.example/v1
        defaultInput: [text, image]
        models:
          - {id: a, name: a, contextWindow: 1048576, maxTokens: 32768}
          - {id: b, name: Model B, input: [text]}
      local:
        apiKeyEnv: MISSING_LOCAL_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:8787/v1
        models:
          - {id: l1}
"""

DSH_TUI = """
- id: llm-pi-ai
  config:
    providers:
      lip:
        displayName: LIP from tui
        apiKeyEnv: LIP_KEY
        baseURL: https://other.example/v1
        models:
          - {id: b}
          - {id: c, contextWindow: 200000}
"""

DSH_WEB = """
- id: llm-pi-ai
  config:
    providers:
      web-only:
        apiKeyEnv: LIP_KEY
        api: anthropic-messages
        baseURL: https://web.example
        models: [{id: w1}]
"""


def dsh_home(tmp_path) -> Path:
    """建一个带三个 profile、一个插件目录和凭据文件的 dsh 主目录。"""
    home = tmp_path / "home"
    write(home / ".dsh/profiles/desktop/cordis.patch.yml", DSH_DESKTOP)
    write(home / ".dsh/profiles/dsh-tui/cordis.patch.yml", DSH_TUI)
    write(home / ".dsh/profiles/web/cordis.patch.yml", DSH_WEB)
    write(home / ".dsh/profiles/some-plugin/cordis.patch.yml", "- id: something-else\n  config: {}\n")
    write(home / ".dsh/.credentials.yaml", "version: 1\nrefs:\n  LIP_KEY: lip-secret\n")
    write(home / ".dsh/settings.yaml.imported", "llm-pi-ai:\n  providers:\n    old: {baseURL: https://old.example/v1, models: [{id: o}]}\n")
    return home


def test_dsh_merges_its_profiles_into_one(tmp_path):
    """dsh：各 profile 合成一项，同一供应商的模型取并集，字段以 desktop 为准，密钥从 refs 取。"""
    home = dsh_home(tmp_path)
    got = read("dsh", home)
    assert [Path(f).parent.name for f in got.files] == ["desktop", "dsh-tui", "web"]  # 插件目录和旧配置不读
    by = {p.name: p for p in got.providers}
    assert list(by) == ["LIP CPA", "local", "web-only"]
    lip = by["LIP CPA"]
    assert lip.base_url == "https://gw.example/v1" and lip.key.value == "lip-secret" and lip.api_format == "chat"
    assert [(m.model, m.label, m.context_window, m.vision) for m in lip.models] == [
        ("a", "", 1048576, True), ("b", "Model B", None, False), ("c", "", 200000, None)]
    assert (by["local"].key.value, by["local"].key.env) == ("", "MISSING_LOCAL_KEY")
    assert by["web-only"].api_format == "anthropic"


def test_dsh_reports_a_broken_profile_and_reads_the_rest(tmp_path):
    """dsh：一个 profile 读不了只记问题，其它照读；一个配了模型的 profile 都没有时注明 no_models。"""
    home = dsh_home(tmp_path)
    write(home / ".dsh/profiles/web/cordis.patch.yml", "- id: [unclosed\n")
    got = read("dsh", home)
    assert [p.name for p in got.providers] == ["LIP CPA", "local"]
    assert got.problems and got.problems[0].startswith("read_error:web")
    empty = tmp_path / "empty"
    write(empty / ".dsh/profiles/desktop/cordis.patch.yml", "- id: lip\n  config: {}\n")
    got = read("dsh", empty)
    assert got.providers == [] and got.problems == ["no_models"]
    assert read("dsh", tmp_path / "nobody") is None


def test_jsonc_keeps_urls_inside_strings():
    """去掉 JSONC 注释时不误伤字符串里的 //。"""
    text = '{"a": "http://x//y", /* c */ "b": [1, 2,], // tail\n}'
    assert json.loads(strip_jsonc(text)) == {"a": "http://x//y", "b": [1, 2]}


def test_homes_are_shown_the_way_their_owner_writes_them():
    """主目录按主人的写法显示。"""
    assert Home(Path("/mnt/c/Users/me"), WINDOWS).shown == "C:\\Users\\me"
    assert Home(Path("//wsl.localhost/Ubuntu/home/me"), WSL, "Ubuntu").shown == "/home/me"


# -- probe -------------------------------------------------------------------

def listing(*ids, **extra) -> httpx.Response:
    """一个 OpenAI 格式的模型列表应答，每个模型带上 extra 里的字段。"""
    return httpx.Response(200, json={"data": [{"id": i, **extra} for i in ids]})


@pytest.fixture
def answers(monkeypatch):
    """GET {base}/models 按地址查表应答，表里没有的当作连不上；记下问过的地址和请求头。"""
    table: dict[str, object] = {}
    asked: list[tuple[str, dict]] = []

    async def fake(url, headers, timeout=10.0):
        asked.append((url, dict(headers)))
        got = table.get(url, httpx.ConnectError("refused"))
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(probe.llm, "get_through_outlets", fake)
    return table, asked


def pi_home(tmp_path, providers: dict) -> Path:
    """建一个只有 pi 配置的主目录。"""
    home = tmp_path / "home"
    write(home / ".pi/agent/models.json", json.dumps({"providers": providers}))
    return home


async def scan_pi(db, home):
    """只扫描这一个主目录（不套用本机的配置目录变量）。"""
    return await modelimport.scan(db, homes=[Home(home, CHOSEN)])


async def test_probe_sorts_providers_into_the_four_states(db, tmp_path, answers):
    """探测把供应商分成可导入、暂不支持、探测失败，并用列表补全模型信息。"""
    table, asked = answers
    table["https://ok.example/v1/models"] = listing("m", context_length=300000,
                                                    architecture={"input_modalities": ["text", "image"]})
    table["https://denied.example/v1/models"] = httpx.Response(401, text="bad key")
    table["https://html.example/v1/models"] = httpx.Response(200, text="<html>")
    table["https://or.example/api/v1/models"] = listing("x")  # the Anthropic address plus /v1
    home = pi_home(tmp_path, {
        "ok": {"baseUrl": "https://ok.example/v1", "apiKey": "k1", "models": [{"id": "m"}]},
        "denied": {"baseUrl": "https://denied.example/v1", "apiKey": "k2", "models": [{"id": "d"}]},
        "html": {"baseUrl": "https://html.example/v1", "apiKey": "k3", "models": [{"id": "h"}]},
        "down-anthropic": {"baseUrl": "https://down.example", "api": "anthropic-messages", "models": [{"id": "z"}]},
        "or": {"baseUrl": "https://or.example/api", "api": "anthropic-messages", "apiKey": "k4",
               "models": [{"id": "x"}]},
        "placeholder": {"baseUrl": "https://ok.example/v1", "apiKey": "sk-…", "models": [{"id": "p"}]},
        "cmd": {"baseUrl": "https://ok.example/v1", "apiKey": "!pass x", "models": [{"id": "c"}]},
    })
    result = await scan_pi(db, home)
    (agent,) = result.agents
    by = {p.entry.name: p for p in agent.providers}
    assert by["ok"].outcome.status == "ok" and not by["ok"].outcome.inferred
    m = by["ok"].models[0].entry
    assert (m.context_window, m.vision) == (300000, True)  # filled in from the listing
    assert ("https://ok.example/v1/models", {"Authorization": "Bearer k1"}) in asked
    assert (by["denied"].outcome.status, by["denied"].outcome.reason) == ("failed", "http")
    assert (by["html"].outcome.status, by["html"].outcome.reason) == ("unsupported", "not_a_list")
    assert by["down-anthropic"].outcome.status == "unsupported"
    assert by["or"].outcome.status == "ok" and by["or"].outcome.inferred
    assert by["or"].base_url == "https://or.example/api/v1"
    assert (by["placeholder"].outcome.status, by["placeholder"].outcome.reason) == ("failed", "key_invalid")
    assert (by["cmd"].outcome.status, by["cmd"].outcome.reason) == ("failed", "key_command")
    assert [u for u, _ in asked].count("https://ok.example/v1/models") == 1  # placeholder and cmd never asked


async def test_the_same_address_and_key_is_probed_once(db, tmp_path, answers):
    """地址和密钥相同的供应商只探测一次。"""
    table, asked = answers
    table["https://a.example/v1/models"] = listing("m")
    home = pi_home(tmp_path, {
        "one": {"baseUrl": "https://a.example/v1", "apiKey": "k", "models": [{"id": "m"}]},
        "two": {"baseUrl": "https://a.example/v1", "apiKey": "k", "models": [{"id": "n"}]},
    })
    await scan_pi(db, home)
    assert len(asked) == 1


# -- writing ------------------------------------------------------------------

async def test_import_reuses_a_matching_provider_and_never_overwrites(db, tmp_path, answers):
    """导入复用地址和密钥相同的供应商，已有模型跳过且不被覆盖。"""
    table, _ = answers
    table["https://a.example/v1/models"] = listing("old", "new")
    pid = db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('Mine', 'https://A.example/v1/', 'k')").lastrowid
    db.execute("INSERT INTO models(provider_id, model, tier, context_window, concurrency) VALUES(?, 'old', 3, 5000, 2)",
               (pid,))
    home = pi_home(tmp_path, {"relay": {"baseUrl": "https://a.example/v1", "apiKey": "k", "models": [
        {"id": "old", "contextWindow": 999999}, {"id": "new", "name": "New One", "contextWindow": 64000}]}})
    result = await scan_pi(db, home)
    (agent,) = result.agents
    prov = agent.providers[0]
    assert prov.existing["id"] == pid
    assert [m.status for m in prov.models] == ["exists", "ok"]

    out = modelimport.apply(db, result, agent.key, [m.pick for m in prov.models])
    assert out["providers_created"] == [] and out["providers_reused"] == ["Mine"]
    assert [m["model"] for m in out["models_imported"]] == ["new"]
    assert [(m["model"], m["reason"]) for m in out["models_skipped"]] == [("old", "exists")]
    assert db.one("SELECT COUNT(*) AS n FROM providers")["n"] == 1
    old = db.one("SELECT * FROM models WHERE model = 'old'")
    assert (old["tier"], old["context_window"], old["concurrency"]) == (3, 5000, 2)  # untouched
    new = db.one("SELECT * FROM models WHERE model = 'new'")
    assert (new["provider_id"], new["label"], new["tier"], new["context_window"], new["enabled"]) == \
        (pid, "New One", 99, 64000, 1)

    again = modelimport.apply(db, result, agent.key, [m.pick for m in prov.models])
    assert again["models_imported"] == []  # a second run finds both there


async def test_a_new_provider_gets_a_free_name_and_defaults(db, tmp_path, answers):
    """新供应商重名时改名，新模型用默认值。"""
    table, _ = answers
    table["https://b.example/v1/models"] = listing("m")
    db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('relay', 'https://other.example/v1', 'x')")
    home = pi_home(tmp_path, {"relay": {"baseUrl": "https://b.example/v1/", "apiKey": "k", "models": [{"id": "m"}]}})
    result = await scan_pi(db, home)
    agent = result.agents[0]
    out = modelimport.apply(db, result, agent.key, [agent.providers[0].models[0].pick])
    assert out["providers_created"] == ["relay (pi)"]
    p = db.one("SELECT * FROM providers WHERE name = 'relay (pi)'")
    assert (p["base_url"], p["api_key"], p["api_key_env"]) == ("https://b.example/v1", "k", "")
    m = db.one("SELECT * FROM models WHERE model = 'm'")
    assert (m["context_window"], m["max_output_tokens"], m["vision"], m["effort_param"]) == (128000, None, 0, "")
    assert m["price_input"] is None  # "m" matches no rule of the default price table (ADR 0105)


async def test_an_imported_model_gets_the_default_price(db, tmp_path, answers):
    """导入的模型按默认价格表带上价格，并记下当天的价格（ADR 0105）。"""
    table, _ = answers
    table["https://d.example/v1/models"] = listing("deepseek-v4.1-flash")
    home = pi_home(tmp_path, {"ds": {"baseUrl": "https://d.example/v1", "apiKey": "k",
                                     "models": [{"id": "deepseek-v4.1-flash"}]}})
    result = await scan_pi(db, home)
    agent = result.agents[0]
    modelimport.apply(db, result, agent.key, [agent.providers[0].models[0].pick])
    m = db.one("SELECT * FROM models WHERE model = 'deepseek-v4.1-flash'")
    assert (m["price_input"], m["price_output"], m["price_cache"]) == (2, 8, 0.04)
    assert db.one("SELECT COUNT(*) AS n FROM model_prices WHERE model LIKE '%/deepseek-v4.1-flash'")["n"] == 1


async def test_a_key_left_in_a_variable_is_stored_by_its_name(db, tmp_path, answers, monkeypatch):
    """解析不出的密钥按变量名存；探测失败的模型要 include_failed 才导入。"""
    table, _ = answers
    table["https://c.example/v1/models"] = httpx.Response(401, text="no key")
    monkeypatch.delenv("MISSING_RELAY_KEY", raising=False)
    home = pi_home(tmp_path, {"relay": {"baseUrl": "https://c.example/v1", "apiKey": "MISSING_RELAY_KEY",
                                        "models": [{"id": "m"}]}})
    result = await scan_pi(db, home)
    agent = result.agents[0]
    pick = agent.providers[0].models[0].pick
    out = modelimport.apply(db, result, agent.key, [pick])  # failed probe: not without include_failed
    assert out["models_imported"] == [] and out["models_skipped"][0]["reason"] == "failed"
    out = modelimport.apply(db, result, agent.key, [pick], include_failed=True)
    assert len(out["models_imported"]) == 1
    p = db.one("SELECT * FROM providers")
    assert (p["api_key"], p["api_key_env"]) == ("", "MISSING_RELAY_KEY")


async def test_unsupported_models_are_never_written(db, tmp_path, answers):
    """暂不支持的模型无论如何都不写入。"""
    home = pi_home(tmp_path, {"a": {"baseUrl": "https://gone.example", "api": "anthropic-messages",
                                    "models": [{"id": "m"}]}})
    result = await scan_pi(db, home)
    agent = result.agents[0]
    out = modelimport.apply(db, result, agent.key, [agent.providers[0].models[0].pick], include_failed=True)
    assert out["models_imported"] == [] and db.one("SELECT COUNT(*) AS n FROM providers")["n"] == 0


async def test_unknown_picks_are_refused(db, tmp_path, answers):
    """点名扫描结果里没有的 agent 或模型时报错。"""
    home = pi_home(tmp_path, {"a": {"baseUrl": "https://x.example/v1", "models": [{"id": "m"}]}})
    result = await scan_pi(db, home)
    with pytest.raises(modelimport.ImportInputError):
        modelimport.apply(db, result, result.agents[0].key, ["0:nope"])
    with pytest.raises(modelimport.ImportInputError):
        modelimport.apply(db, result, "nobody@here", [])


async def test_a_config_that_cannot_be_read_does_not_stop_the_scan(db, tmp_path, answers):
    """一个配置读不了不影响整个扫描。"""
    table, _ = answers
    table["https://x.example/v1/models"] = listing("m")
    home = pi_home(tmp_path, {"a": {"baseUrl": "https://x.example/v1", "models": [{"id": "m"}]}})
    write(home / ".codex/config.toml", "this is = = not toml")
    result = await scan_pi(db, home)
    by = {a.agent: a for a in result.agents}
    assert by["pi"].count("ok") == 1
    assert by["codex"].problems[0]["code"] == "read_error"


# -- panel API and CLI -----------------------------------------------------------

def test_the_panel_scans_and_imports_with_a_write_token(tmp_path, answers, monkeypatch):
    """面板接口：要写令牌，密钥打码，扫描后导入，过期和点名错误分别报 409、400。"""
    table, _ = answers
    table["https://x.example/v1/models"] = listing("m")
    home = pi_home(tmp_path, {"relay": {"baseUrl": "https://x.example/v1", "apiKey": "sk-secret-0123456789abcdef",
                                        "models": [{"id": "m"}]}})
    monkeypatch.setenv("MROUTEAGENT_SEED_HOME", str(home))
    state = State(tmp_path / "data.db")
    anon = TestClient(create_app(state))
    assert anon.post("/api/import/models/scan").status_code == 401  # reads keys, sends requests: a write
    c = TestClient(create_app(state), headers={"Authorization": f"Bearer {state.db.new_default_token}"})
    scan = c.post("/api/import/models/scan").json()
    (agent,) = [a for a in scan["agents"] if a["agent"] == "pi"]
    prov = agent["providers"][0]
    assert "0123456789abcdef" not in prov["key"]  # masked
    assert agent["counts"]["ok"] == 1
    pick = prov["models"][0]["pick"]
    r = c.post("/api/import/models", json={"scan_id": scan["scan_id"], "agent": agent["key"], "picks": [pick]})
    assert r.status_code == 200 and r.json()["models_imported"][0]["model"] == "m"
    assert [m["model"] for m in c.get("/api/models").json()] == ["m"]
    r = c.post("/api/import/models", json={"scan_id": "gone", "agent": agent["key"], "picks": [pick]})
    assert r.status_code == 409
    r = c.post("/api/import/models", json={"scan_id": scan["scan_id"], "agent": agent["key"], "picks": ["9:x"]})
    assert r.status_code == 400


class Args:
    """命令行参数的替身，默认值和 argparse 一致（--yes 默认打开，不进交互）。"""

    def __init__(self, **kw):
        """用给定的参数覆盖默认值。"""
        self.list = False
        self.agent = None
        self.model = None
        self.all = False
        self.include_failed = False
        self.yes = True
        self.__dict__.update(kw)


def test_cli_lists_then_imports_by_name(tmp_path, answers, monkeypatch, capsys):
    """命令行：列出、--all 导入（不含探测失败的）、--model 点名导入。"""
    table, _ = answers
    table["https://x.example/v1/models"] = listing("m1", "m2")
    table["https://y.example/v1/models"] = httpx.Response(401, text="no")
    home = pi_home(tmp_path, {
        "relay": {"baseUrl": "https://x.example/v1", "apiKey": "k", "models": [{"id": "m1"}, {"id": "m2"}]},
        "broken": {"baseUrl": "https://y.example/v1", "apiKey": "k", "models": [{"id": "b1"}]},
    })
    monkeypatch.setenv("MROUTEAGENT_SEED_HOME", str(home))
    data = tmp_path / "data"
    data.mkdir()
    assert import_cli.run_import_model(Args(list=True), data) == 0
    listed = capsys.readouterr().out
    assert "[ok" in listed and "m1" in listed and "[failed" in listed

    assert import_cli.run_import_model(Args(agent="pi", all=True), data) == 0
    out = capsys.readouterr().out
    assert "2 models imported" in out  # the failed one stays out without --include-failed

    assert import_cli.run_import_model(Args(agent="pi", model=["b1"]), data) == 0  # named on purpose
    assert "1 models imported" in capsys.readouterr().out

    assert import_cli.run_import_model(Args(agent="nobody", all=True), data) == 2
