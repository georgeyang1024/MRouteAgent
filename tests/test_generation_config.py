"""生成服务配置卡片与测试连接（ADR 0091，票 01）。

只测面板 API 的外部行为：两张卡片的读写往返、密钥不回传、校验拒绝，
以及按协议各发一次最轻的 GET（用 httpx.MockTransport 假服务，不联网）。
"""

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
