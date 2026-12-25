"""Tests for multi-protocol providers: OpenAI Responses & Anthropic Messages (ADR 0115)."""

from __future__ import annotations

import json
import ssl
import httpx
import pytest
from fastapi.testclient import TestClient

from mrouteagent import llm
from mrouteagent.app import State, create_app


def _sse(events: list[tuple[str | None, dict]]) -> httpx.Response:
    parts: list[str] = []
    for ev, payload in events:
        if ev:
            parts.append(f"event: {ev}\n")
        parts.append(f"data: {json.dumps(payload, ensure_ascii=False)}\n\n")
    return httpx.Response(200, content="".join(parts).encode(), headers={"content-type": "text/event-stream"})


def test_endpoint_url_resolution():
    assert llm.resolve_api_protocol({}) == "chat_completions"
    assert llm.resolve_api_protocol({"api_protocol": "responses"}) == "responses"
    assert llm.resolve_api_protocol({"api_protocol": "anthropic"}) == "anthropic"

    assert llm.build_endpoint_url("https://api.example.com/v1", "chat_completions") == "https://api.example.com/v1/chat/completions"
    assert llm.build_endpoint_url("https://cf.api.fan", "responses") == "https://cf.api.fan/v1/responses"
    assert llm.build_endpoint_url("https://cf.api.fan/v1", "responses") == "https://cf.api.fan/v1/responses"
    assert llm.build_endpoint_url("https://cf.api.fan", "anthropic") == "https://cf.api.fan/v1/messages"
    assert llm.build_endpoint_url("https://cf.api.fan/v1", "anthropic") == "https://cf.api.fan/v1/messages"
    assert llm.build_endpoint_url("https://cf.api.fan/v1/messages", "anthropic") == "https://cf.api.fan/v1/messages"


@pytest.mark.asyncio
async def test_responses_protocol_request_and_streaming_tool_call():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode())
        return _sse([
            ("response.created", {"type": "response.created", "response": {"id": "resp_123"}}),
            ("response.reasoning_summary_text.delta", {"type": "response.reasoning_summary_text.delta", "delta": "thinking..."}),
            ("response.output_text.delta", {"type": "response.output_text.delta", "delta": "Checking."}),
            ("response.output_item.added", {
                "type": "response.output_item.added",
                "output_index": 1,
                "item": {"id": "fc_1", "type": "function_call", "call_id": "call_abc", "name": "read", "arguments": ""},
            }),
            ("response.function_call_arguments.delta", {
                "type": "response.function_call_arguments.delta",
                "output_index": 1,
                "item_id": "fc_1",
                "delta": '{"path": "a.py"}',
            }),
            ("response.completed", {
                "type": "response.completed",
                "response": {
                    "id": "resp_123",
                    "status": "completed",
                    "usage": {
                        "input_tokens": 1200,
                        "output_tokens": 85,
                        "total_tokens": 1285,
                        "input_tokens_details": {"cached_tokens": 900},
                    },
                },
            }),
        ])

    model = {
        "id": 2,
        "model": "gpt-6.1-sol",
        "base_url": "https://cf.api.fan/v1",
        "api_key": "sk-test",
        "api_protocol": "responses",
        "effort_param": "reasoning_effort",
        "effort_value": "high",
        "max_output_tokens": 4096,
    }
    messages = [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Inspect a.py"},
        {
            "role": "assistant",
            "content": "Running ls first.",
            "tool_calls": [{"id": "call_prev", "type": "function", "function": {"name": "ls", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "call_prev", "content": "a.py"},
    ]
    tools = [{
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        },
    }]
    deltas: list[tuple[str, str]] = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await llm.chat(
            model, messages, tools,
            session_id="sess_1",
            client=client,
            on_delta=lambda kind, chunk: deltas.append((kind, chunk)),
        )

    assert captured["url"] == "https://cf.api.fan/v1/responses"
    assert captured["headers"]["authorization"] == "Bearer sk-test"
    body = captured["body"]
    assert body["instructions"] == "Be concise."
    assert body["store"] is False
    assert body["max_output_tokens"] == 4096
    assert body["reasoning"] == {"effort": "high"}
    assert [it["type"] for it in body["input"]] == ["message", "message", "function_call", "function_call_output"]
    assert body["tools"][0]["name"] == "read"

    assert res["id"] == "resp_123"
    assert res["finish_reason"] == "tool_calls"
    assert res["message"]["content"] == "Checking."
    assert res["message"]["reasoning_content"] == "thinking..."
    assert res["message"]["tool_calls"] == [{
        "id": "call_abc",
        "type": "function",
        "function": {"name": "read", "arguments": '{"path": "a.py"}'},
    }]
    assert res["usage"] == {
        "prompt_tokens": 1200,
        "completion_tokens": 85,
        "total_tokens": 1285,
        "prompt_tokens_details": {"cached_tokens": 900},
    }
    assert ("reasoning", "thinking...") in deltas and ("content", "Checking.") in deltas


@pytest.mark.asyncio
async def test_anthropic_protocol_request_and_streaming_tool_call():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content.decode())
        return _sse([
            ("message_start", {
                "type": "message_start",
                "message": {
                    "id": "msg_01",
                    "usage": {
                        "input_tokens": 200,
                        "cache_creation_input_tokens": 300,
                        "cache_read_input_tokens": 1500,
                        "output_tokens": 1,
                    },
                },
            }),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Inspecting."}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Calling ping."}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 1}),
            ("content_block_start", {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "ping", "input": {}}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"text":"ok"}'}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 2}),
            ("content_block_start", {"type": "content_block_start", "index": 3, "content_block": {"type": "tool_use", "id": "toolu_2", "name": "pwd", "input": {}}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 3}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 64}}),
            ("message_stop", {"type": "message_stop"}),
        ])

    model = {
        "id": 3,
        "model": "claude-sonnet-4-5",
        "base_url": "https://cf.api.fan",
        "api_key": "sk-anth",
        "api_protocol": "anthropic",
        "effort_param": "reasoning_budget",
        "effort_value": "8192",
    }
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "First ask"},
        {
            "role": "assistant",
            "content": "Checking",
            "tool_calls": [
                {"id": "toolu_prev1", "type": "function", "function": {"name": "a", "arguments": '{"x":1}'}},
                {"id": "toolu_prev2", "type": "function", "function": {"name": "b", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_prev1", "content": "res1"},
        {"role": "tool", "tool_call_id": "toolu_prev2", "content": "res2"},
        {"role": "user", "content": "Now ping"},
    ]
    tools = [{
        "type": "function",
        "function": {
            "name": "ping",
            "description": "Reply to a ping.",
            "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        },
    }]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await llm.chat(model, messages, tools, tool_choice="auto", client=client)

    assert captured["url"] == "https://cf.api.fan/v1/messages"
    assert captured["headers"]["x-api-key"] == "sk-anth"
    assert captured["headers"]["anthropic-version"] == llm.ANTHROPIC_VERSION
    assert "authorization" not in captured["headers"]

    body = captured["body"]
    assert body["system"] == "You are helpful."
    assert body["max_tokens"] > 8192
    assert body["thinking"] == {"type": "enabled", "budget_tokens": 8192}
    assert body["tool_choice"] == {"type": "auto"}
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert [b["type"] for b in body["messages"][-1]["content"]] == ["tool_result", "tool_result", "text"]

    assert res["id"] == "msg_01"
    assert res["finish_reason"] == "tool_calls"
    assert res["message"]["content"] == "Calling ping."
    assert res["message"]["reasoning_content"] == "Inspecting."
    assert res["message"]["tool_calls"] == [
        {"id": "toolu_1", "type": "function", "function": {"name": "ping", "arguments": '{"text":"ok"}'}},
        {"id": "toolu_2", "type": "function", "function": {"name": "pwd", "arguments": "{}"}},
    ]
    assert res["usage"]["prompt_tokens"] == 2000
    assert res["usage"]["completion_tokens"] == 64
    assert res["usage"]["prompt_tokens_details"]["cached_tokens"] == 1500


@pytest.mark.asyncio
async def test_stream_errors_raise_llm_error():
    def resp_err(_req: httpx.Request) -> httpx.Response:
        return _sse([("response.failed", {"type": "response.failed", "response": {"error": {"message": "boom"}}})])

    def anth_err(_req: httpx.Request) -> httpx.Response:
        return _sse([("error", {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})])

    async with httpx.AsyncClient(transport=httpx.MockTransport(resp_err)) as c:
        with pytest.raises(llm.LLMError, match="boom"):
            await llm.chat({"id": 1, "model": "m", "base_url": "https://x/v1", "api_protocol": "responses"},
                           [{"role": "user", "content": "hi"}], client=c)

    async with httpx.AsyncClient(transport=httpx.MockTransport(anth_err)) as c:
        with pytest.raises(llm.LLMError, match="overloaded_error"):
            await llm.chat({"id": 1, "model": "m", "base_url": "https://x", "api_protocol": "anthropic"},
                           [{"role": "user", "content": "hi"}], client=c)


@pytest.mark.asyncio
async def test_an_unexpected_ssl_eof_is_a_retryable_llm_error():
    """An SSL disconnect that escapes as a bare SSLError (instead of being
    mapped into httpx.ConnectError) must still become an LLMError with no HTTP
    status, so the agent's retry and failover logic handles it."""
    def ssl_drop(_req: httpx.Request) -> httpx.Response:
        raise ssl.SSLError(ssl.SSL_ERROR_EOF, "EOF occurred in violation of protocol")

    async with httpx.AsyncClient(transport=httpx.MockTransport(ssl_drop)) as c:
        with pytest.raises(llm.LLMError, match="SSLError: EOF occurred") as exc:
            await llm.chat({"id": 1, "model": "m", "base_url": "https://x/v1"},
                           [{"role": "user", "content": "hi"}], client=c)
    assert exc.value.status is None and not exc.value.timeout and not exc.value.pool


def test_model_client_detects_unexpected_ssl_eof():
    """OpenSSL 3 disables UNEXPECTED_EOF_WHILE_READING by default; the model
    client turns it back on so a dropped TLS connection fails fast."""
    import asyncio
    c = llm.make_http_client()
    ctx = c._transport._pool._ssl_context
    asyncio.run(c.aclose())
    if hasattr(ssl, "OP_IGNORE_UNEXPECTED_EOF"):
        assert not ctx.options & ssl.OP_IGNORE_UNEXPECTED_EOF


def test_provider_protocol_crud_and_models_v1_fallback(tmp_path, monkeypatch):
    state = State(tmp_path / "data.db")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state)) as client:
        r = client.post("/api/providers", headers=headers, json={
            "name": "packy-cc", "base_url": "https://cf.api.fan", "api_key": "sk-1", "api_protocol": "anthropic",
        })
        assert r.status_code == 200, r.text
        pid = r.json()["id"]

        assert client.post("/api/providers", headers=headers, json={
            "name": "bad", "base_url": "https://x", "api_protocol": "grpc",
        }).status_code == 400

        assert client.get("/api/providers").json()[0]["api_protocol"] == "anthropic"

        seen: list[str] = []

        async def fake_get(url: str, _hdrs: dict, timeout: float = 10.0) -> httpx.Response:
            seen.append(url)
            if url.endswith("/v1/models"):
                return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-5"}]})
            return httpx.Response(404, text="not found")

        monkeypatch.setattr(llm, "get_through_outlets", fake_get)
        rm = client.get(f"/api/providers/{pid}/models")
        assert rm.status_code == 200, rm.text
        assert rm.json()["models"] == ["claude-sonnet-4-5"]
        assert seen == ["https://cf.api.fan/models", "https://cf.api.fan/v1/models"]

        mid = client.post("/api/models", headers=headers, json={
            "provider_id": pid, "model": "claude-sonnet-4-5", "tier": 1, "context_window": 200000,
        }).json()["id"]
        assert state.db.get_model(mid)["api_protocol"] == "anthropic"
    state.db.close()
