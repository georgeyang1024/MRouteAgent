"""生成服务配置卡片与测试连接（ADR 0091，票 01）。

只测面板 API 的外部行为：两张卡片的读写往返、密钥不回传、校验拒绝，
以及按协议各发一次最轻的 GET（用 httpx.MockTransport 假服务，不联网）。
"""

import json

import httpx
import pytest
from starlette.testclient import TestClient

import mrouteagent.api as api_module
from mrouteagent.app import State, create_app


def panel(tmp_path):
    state = State(tmp_path / "data.db")
    token = state.db.new_default_token
    client = TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"})
    return state, client


def fake_outlets(monkeypatch, handler):
    """把面板所用的出网 GET 换成假服务，同时记下真实的 URL/请求头/超时。"""
    seen = []

    async def get(url, headers, timeout=10.0):
        seen.append((url, dict(headers), timeout))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await client.get(url, headers=headers)

    monkeypatch.setattr(api_module.llm, "get_through_outlets", get)
    return seen


def test_round_trip_keeps_two_cards_and_never_returns_the_key(tmp_path):
    state, c = panel(tmp_path)
    rows = c.get("/api/generation").json()
    assert [(r["kind"], r["configured"], r["api_key_set"]) for r in rows] == [
        ("image", False, False), ("video", False, False)]
    assert all("api_key" not in r for r in rows)  # 连打码串都没有，只有布尔标记

    secret = "sk-generation-secret-0123456789"
    saved = c.put("/api/generation/image", json={
        "protocol": "openai", "base_url": "https://img.example/v1", "api_key": secret,
        "model": "gpt-image-1", "size": "1024x1024", "batch_size": 2, "timeout_s": 45,
    })
    assert saved.status_code == 200
    assert secret not in saved.text and saved.json()["api_key_set"] is True
    image = c.get("/api/generation").json()[0]
    assert {k: image[k] for k in ("kind", "protocol", "base_url", "model", "size", "batch_size", "timeout_s")} == {
        "kind": "image", "protocol": "openai", "base_url": "https://img.example/v1", "model": "gpt-image-1",
        "size": "1024x1024", "batch_size": 2, "timeout_s": 45.0}
    assert "api_key" not in image and secret not in c.get("/api/generation").text
    assert secret not in c.get("/api/settings").text  # 密钥不在会整体吐给前端的 settings 里

    video = c.put("/api/generation/video", json={
        "protocol": "comfyui", "base_url": "http://localhost:8188", "timeout_s": 12,
        "workflow_template": '{"1": {"inputs": {"text": "{{prompt}}"}}}',
    })
    assert video.status_code == 200 and video.json()["api_key_set"] is False
    by_kind = {r["kind"]: r for r in c.get("/api/generation").json()}
    assert by_kind["video"]["workflow_template"].startswith('{"1"')
    assert by_kind["image"]["base_url"] == "https://img.example/v1"  # 两张卡片互不影响
    assert state.db.one("SELECT api_key FROM generation_services WHERE kind = 'image'")["api_key"] == secret

    # 留空的密钥 = 不改，其它字段照常更新。
    changed = c.put("/api/generation/image", json={"model": "gpt-image-2", "api_key": ""})
    assert changed.status_code == 200 and changed.json()["api_key_set"] is True
    assert c.get("/api/generation").json()[0]["model"] == "gpt-image-2"
    assert state.db.one("SELECT api_key FROM generation_services WHERE kind = 'image'")["api_key"] == secret


def test_blank_key_after_delete_does_not_resurrect_the_deleted_key(tmp_path):
    """恢复默认真删密钥：之后 PUT 留空仍是「不改」，密钥不会凭空复活。"""
    state, c = panel(tmp_path)
    secret = "sk-deleted-secret-0123456789"
    assert c.put("/api/generation/image", json={
        "protocol": "openai", "base_url": "http://img.example", "api_key": secret,
    }).status_code == 200
    assert c.delete("/api/generation/image").json()["api_key_set"] is False

    again = c.put("/api/generation/image", json={"base_url": "http://img.example", "api_key": ""})
    assert again.status_code == 200 and again.json()["api_key_set"] is False
    assert c.get("/api/generation").json()[0]["available"] is False
    assert state.db.one("SELECT api_key FROM generation_services WHERE kind = 'image'")["api_key"] == ""


def test_writes_need_a_token_and_bad_address_or_timeout_is_rejected(tmp_path):
    state, c = panel(tmp_path)
    anon = TestClient(create_app(state))
    assert anon.put("/api/generation/image", json={"base_url": "http://x"}).status_code == 401
    assert anon.post("/api/generation/image/test").status_code == 401
    assert anon.get("/api/generation").status_code == 200  # 读接口不返回密钥，也不需要令牌

    c.put("/api/generation/image", json={"base_url": "http://good.example", "timeout_s": 20})
    bad = [
        ({"base_url": ""}, "base_url"),
        ({"base_url": "   "}, "base_url"),
        ({"timeout_s": 0}, "timeout_s"),
        ({"timeout_s": -1}, "timeout_s"),
        ({"timeout_s": "abc"}, "timeout_s"),
        ({"timeout_s": "nan"}, "timeout_s"),
        ({"timeout_s": "inf"}, "timeout_s"),
        ({"batch_size": 0}, "batch_size"),
        ({"protocol": "unknown"}, "protocol"),
    ]
    for body, field in bad:
        r = c.put("/api/generation/image", json=body)
        assert r.status_code == 400 and field in r.json()["detail"], (body, r.text)
    assert c.put("/api/generation/nope", json={"base_url": "http://x"}).status_code == 404
    assert c.post("/api/generation/image/test", json={"base_url": ""}).status_code == 400
    row = c.get("/api/generation").json()[0]
    assert row["base_url"] == "http://good.example" and row["timeout_s"] == 20.0


@pytest.mark.parametrize("protocol,extra,path,header", [
    ("openai", {"model": "gpt-image-1"}, "/models", ("Authorization", "Bearer sk-test-key-1234567890")),
    ("comfyui", {"workflow_template": "{}"}, "/system_stats", None),
    ("comfy_router", {"model": "black-forest-labs/flux-schnell"},
     "/v2/models/black-forest-labs/flux-schnell", ("X-API-Key", "sk-test-key-1234567890")),
])
def test_probe_uses_the_light_endpoint_and_the_protocol_header(tmp_path, monkeypatch, protocol, extra, path, header):
    _, c = panel(tmp_path)
    seen = fake_outlets(monkeypatch, lambda request: httpx.Response(200, json={"ok": True}))
    body = {"protocol": protocol, "base_url": "http://gen.example/", "api_key": "sk-test-key-1234567890",
            "timeout_s": 30, **extra}
    assert c.put("/api/generation/image", json=body).status_code == 200
    # 页面加载不自动探测：只有下面这个 POST 会出网。
    assert seen == []
    result = c.post("/api/generation/image/test")
    assert result.status_code == 200 and result.json()["ok"] is True
    assert seen == [("http://gen.example" + path,
                     dict([header] if header else []), 8.0)]
    assert c.get("/api/generation").json()[0]["base_url"] == "http://gen.example/"


def test_probe_failure_only_marks_that_card(tmp_path, monkeypatch):
    _, c = panel(tmp_path)
    c.put("/api/generation/image", json={"base_url": "http://image.example", "api_key": "first-key"})
    c.put("/api/generation/video", json={"protocol": "comfy_router", "base_url": "http://video.example",
                                          "api_key": "second-key", "model": "provider/model"})
    seen = fake_outlets(monkeypatch, lambda request: httpx.Response(401, text="unauthorized"))
    bad = c.post("/api/generation/video/test")
    assert bad.status_code == 200 and bad.json()["ok"] is False
    assert "401" in bad.json()["error"]
    assert seen[0][0] == "http://video.example/v2/models/provider/model"
    assert seen[0][1]["X-API-Key"] == "second-key"
    # 失败不抛给整张表单：另一张卡片还在，也不出网。
    rows = c.get("/api/generation").json()
    assert [r["kind"] for r in rows] == ["image", "video"]
    assert rows[0]["base_url"] == "http://image.example" and len(seen) == 1

    # 超时也是「这一项失败」的一句人话，不影响已保存配置。
    def timeout(request):
        raise httpx.ReadTimeout("too slow", request=request)

    fake_outlets(monkeypatch, timeout)
    out = c.post("/api/generation/image/test").json()
    assert out["ok"] is False and "timed out after 8s" in out["error"]
    assert c.get("/api/generation").json()[0]["api_key_set"] is True


def test_probe_error_does_not_echo_credentials_embedded_in_the_address(tmp_path, monkeypatch):
    _, c = panel(tmp_path)
    fake_outlets(monkeypatch, lambda request: httpx.Response(500))
    out = c.post("/api/generation/image/test",
                 json={"base_url": "http://user:hunter2@probe.example/v1", "api_key": "sk-secret"}).json()
    assert out["ok"] is False and "500" in out["error"]
    assert "hunter2" not in out["error"]


def test_probe_can_test_an_unsaved_draft_and_rejects_a_bad_router_model(tmp_path, monkeypatch):
    _, c = panel(tmp_path)
    seen = fake_outlets(monkeypatch, lambda request: httpx.Response(200))
    # 未保存的新地址随请求带过去，不先写库，也不需要自动保存。
    out = c.post("/api/generation/image/test", json={"base_url": "http://draft.example/v1", "api_key": "draft-key"})
    assert out.status_code == 200 and out.json()["ok"] is True
    assert seen == [("http://draft.example/v1/models", {"Authorization": "Bearer draft-key"}, 8.0)]
    assert c.get("/api/generation").json()[0]["configured"] is False

    r = c.post("/api/generation/video/test", json={"protocol": "comfy_router", "base_url": "http://x",
                                                    "model": "no-slash"})
    assert r.status_code == 400 and "provider/model" in r.json()["detail"]


@pytest.mark.parametrize("protocol,extra,available_without_key", [
    ("openai", {"model": "gpt-image-1"}, False),
    ("comfyui", {"workflow_template": "{}"}, True),
    ("comfy_router", {"model": "provider/model"}, False),
])
def test_available_needs_a_saved_key_except_for_comfyui(tmp_path, protocol, extra, available_without_key):
    """面板拿 available 判断能不能显示生成开关；「已填写」不等于「可用」。"""
    _, c = panel(tmp_path)
    card = c.put("/api/generation/image", json={
        "protocol": protocol, "base_url": "http://gen.example", **extra,
    })
    assert card.status_code == 200
    row = c.get("/api/generation").json()[0]
    assert row["configured"] is True and row["available"] is available_without_key

    assert c.put("/api/generation/image", json={"api_key": "sk-test-key-0123456789"}).status_code == 200
    row = c.get("/api/generation").json()[0]
    assert row["available"] is True and row["api_key_set"] is True


def test_reset_clears_switches_with_one_statement_per_store(tmp_path):
    """一处 SQL 清开关：json('false') 写入 JSON 布尔，不逐行 UPDATE；坏数据不动。"""
    state, c = panel(tmp_path)
    db = state.db
    for i in range(3):
        db.insert_session(f"s_{i}", str(tmp_path), "chat",
                          options=json.dumps({"image_gen": True, "video_gen": True, "memory": False}))
    db.insert_session("s_bad", str(tmp_path), "chat", options="not json")
    db.set_project_options(str(tmp_path), json.dumps({"image_gen": True, "video_gen": True, "skills": True}))
    db.set_project_options(str(tmp_path / "empty"), "")

    statements = []
    db._conn.set_trace_callback(statements.append)
    try:
        assert c.delete("/api/generation/image").status_code == 200
    finally:
        db._conn.set_trace_callback(None)
    updates = [s for s in statements
               if s.startswith("UPDATE sessions SET options") or s.startswith("UPDATE projects SET options")]
    assert len(updates) == 2, updates  # sessions 与 projects 各一条，不是每行一条
    assert all("json_set(" in s and "json('false')" in s for s in updates), updates

    for sid in ("s_0", "s_1", "s_2"):
        options = json.loads(db.get_session(sid)["options"])
        assert options["image_gen"] is False
        assert options["video_gen"] is True and options["memory"] is False
    assert db.get_session("s_bad")["options"] == "not json"
    options = json.loads(db.get_project(str(tmp_path))["options"])
    assert options["image_gen"] is False and options["video_gen"] is True and options["skills"] is True
    assert db.get_project(str(tmp_path / "empty"))["options"] == ""


def test_reset_restores_defaults_removes_key_and_clears_switches(tmp_path):
    """恢复默认：删掉卡片与密钥，并把会话/项目/任务三处开关一起置 false。"""
    state, c = panel(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    sid = c.post("/api/sessions", json={"cwd": str(work)}).json()["id"]
    assert c.put(f"/api/sessions/{sid}", json={"image_gen": True, "video_gen": True}).status_code == 200
    assert c.put("/api/settings", json={"task_generate_image": True, "task_generate_video": True}).status_code == 200
    secret = "sk-reset-secret-0123456789"
    assert c.put("/api/generation/image", json={
        "protocol": "openai", "base_url": "http://image.example", "api_key": secret,
    }).status_code == 200
    assert c.put("/api/generation/video", json={
        "protocol": "comfyui", "base_url": "http://video.example",
    }).status_code == 200

    reset = c.delete("/api/generation/image")
    assert reset.status_code == 200
    out = reset.json()
    assert (out["kind"], out["protocol"], out["base_url"], out["timeout_s"],
            out["api_key_set"], out["configured"], out["available"]) == (
        "image", "openai", "", 300.0, False, False, False)
    assert state.db.one("SELECT api_key FROM generation_services WHERE kind = 'image'") is None
    rows = {r["kind"]: r for r in c.get("/api/generation").json()}
    assert rows["image"]["base_url"] == "" and rows["image"]["available"] is False
    assert rows["video"]["base_url"] == "http://video.example" and rows["video"]["available"] is True

    assert c.get(f"/api/sessions/{sid}").json()["options"]["image_gen"] is False
    assert c.get(f"/api/sessions/{sid}").json()["options"]["video_gen"] is True
    assert c.get("/api/sessions/defaults", params={"cwd": str(work)}).json()["image_gen"] is False
    settings = c.get("/api/settings").json()
    assert settings["task_generate_image"] is False and settings["task_generate_video"] is True

    assert c.delete("/api/generation/nope").status_code == 404
    anon = TestClient(create_app(state))
    assert anon.delete("/api/generation/video").status_code == 401
    assert c.delete("/api/generation/video").status_code == 200
    assert c.get("/api/generation").json()[1]["timeout_s"] == 1200.0
