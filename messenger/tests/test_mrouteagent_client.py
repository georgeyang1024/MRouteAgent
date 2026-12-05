"""文件说明：接入接口客户端：请求体、错误映射、事件流解析。
时间：2026-11-23
"""
import json

import httpx
import pytest

from mrouteagent_messenger.mrouteagent import MRouteAgentClient, MRouteAgentError


def make(handler) -> MRouteAgentClient:
    return MRouteAgentClient("http://nl:8730/", "tok", "dingtalk", transport=httpx.MockTransport(handler))


async def test_requests_carry_the_source_and_the_token():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, dict(request.url.params),
                     json.loads(request.content) if request.content else None, request.headers["authorization"]))
        return httpx.Response(200, json={"ok": True})

    client = make(handler)
    await client.send_message({"conversation": "c", "text": "hi"})
    await client.compact("c", "保留结论", extra={"via": "x"}, message_id="m1")
    await client.status("c")
    await client.close()
    assert seen[0] == ("POST", "/api/integrations/messages", {}, {"source": "dingtalk", "conversation": "c", "text": "hi"},
                       "Bearer tok")
    assert seen[1][3] == {"source": "dingtalk", "conversation": "c", "instructions": "保留结论",
                          "message_id": "m1", "extra": {"via": "x"}}
    assert seen[2][:3] == ("GET", "/api/integrations/status", {"source": "dingtalk", "conversation": "c"})


@pytest.mark.parametrize("status, text", [
    (404, "没有打开「接入」"), (403, "拒绝了接入请求"), (409, "还没有历史"), (500, "HTTP 500")])
async def test_errors_become_one_line_for_people(status, text):
    client = make(lambda r: httpx.Response(status, json={"detail": "还没有历史"}))
    with pytest.raises(MRouteAgentError) as info:
        await client.new_session("c")
    assert info.value.status == status and text in info.value.user_text()
    await client.close()


async def test_unreachable():
    def handler(request):
        raise httpx.ConnectError("refused")

    client = make(handler)
    with pytest.raises(MRouteAgentError) as info:
        await client.stop("c")
    assert info.value.status is None and "连不上" in info.value.user_text()
    await client.close()


async def test_event_stream_is_parsed_and_resumes_from_the_given_id():
    body = (": ping\n\n"
            "event: ready\ndata: {\"type\": \"ready\", \"after\": 41}\n\n"
            "id: 42\nevent: turn_finished\ndata: {\"type\": \"turn_finished\", \"task_id\": \"rcpt_1\"}\n\n"
            "id: 43\nevent: progress\ndata: {\"task_id\": \"rcpt_2\"}\n\n"
            "data: not json\n\n")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        seen["last"] = request.headers.get("last-event-id")
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    client = make(handler)
    events = [e async for e in client.events(41)]
    await client.close()
    assert seen == {"params": {"source": "dingtalk", "after": "41"}, "last": "41"}
    assert events == [{"type": "ready", "after": 41}, {"type": "turn_finished", "task_id": "rcpt_1", "id": 42},
                      {"task_id": "rcpt_2", "id": 43, "type": "progress"}]


async def test_event_stream_refused():
    client = make(lambda r: httpx.Response(401, text="no"))
    with pytest.raises(MRouteAgentError) as info:
        async for _ in client.events(-1):
            pass
    assert info.value.status == 401
    await client.close()
