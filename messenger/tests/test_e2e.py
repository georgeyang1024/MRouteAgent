"""文件说明：端到端：真实启动的 mrouteagent（临时数据目录、假模型）+ 本程序的核心与钉钉通道 + 假钉钉接口。

mrouteagent 在本进程的另一个线程里由 uvicorn 起在一个空闲端口上，本程序经真实的 HTTP 和事件流和它交互；
钉钉一侧不连 Stream，直接把回调数据交给通道，出站请求由假钉钉接口记录。没装 mrouteagent 时跳过。
时间：2026-11-23
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import httpx
import pytest

pytest.importorskip("mrouteagent")
uvicorn = pytest.importorskip("uvicorn")

from fakes import FakeDingTalk  # noqa: E402
from mrouteagent_messenger.config import DingTalkConfig  # noqa: E402
from mrouteagent_messenger.dingtalk.api import DingTalkApi  # noqa: E402
from mrouteagent_messenger.dingtalk.channel import DingTalkChannel  # noqa: E402
from mrouteagent_messenger.events import EventPump  # noqa: E402
from mrouteagent_messenger.inbound import Inbound  # noqa: E402
from mrouteagent_messenger.mrouteagent import MRouteAgentClient  # noqa: E402
from mrouteagent_messenger.state import DailyProgressStore, LastEventStore  # noqa: E402

NOW_MS = lambda: int(time.time() * 1000)  # noqa: E731
WEBHOOK = "https://oapi.dingtalk.com/robot/sendBySession?session=e2e"


def _fake_llm_reply(request: httpx.Request) -> httpx.Response:
    """OpenAI 兼容的流式回复：一句固定的话。"""
    chunks = [{"choices": [{"delta": {"content": "hello from mrouteagent"}}]},
              {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


@pytest.fixture
def mrouteagent_server(tmp_path, monkeypatch, tmp_path_factory):
    """起一个打开了接入的 mrouteagent，返回 (地址, 外部 API 接入令牌, State)。"""
    import tempfile

    import mrouteagent.agent
    from mrouteagent.app import State, create_app

    # 与 mrouteagent 自己的测试一样隔离：不读写真实数据目录、系统说明文件和系统临时目录
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(mrouteagent.agent, "SYSTEM_INSTRUCTIONS_FILE", str(tmp_path / "system" / "AGENTS.md"))
    monkeypatch.setattr(mrouteagent.agent, "RETRY_DELAY_S", 0)
    temp = str(tmp_path_factory.mktemp("temp"))
    monkeypatch.setattr(tempfile, "tempdir", temp)
    monkeypatch.setenv("TMPDIR", temp)
    monkeypatch.setenv("TEMP", temp)

    state = State(tmp_path / "data.db")
    pid = state.db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('fake', 'http://fake/v1', 'k')").lastrowid
    state.db.execute("INSERT INTO models(provider_id, model, tier, context_window, enabled) VALUES(?, 'm', 1, 100000, 1)",
                     (pid,))
    state.agent.http = httpx.AsyncClient(transport=httpx.MockTransport(_fake_llm_reply))
    panel = state.db.new_default_token
    external = state.db.create_token("messenger", external=True)["token"]

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "mrouteagent 没起来"
    url = f"http://127.0.0.1:{port}"
    r = httpx.put(url + "/api/settings", json={"integration_enabled": True},
                  headers={"Authorization": f"Bearer {panel}"}, trust_env=False)
    assert r.status_code == 200, r.text
    yield url, external, state
    server.should_exit = True
    thread.join(timeout=10)


def callback(msg_id: str, text: str, *, group: bool = True, expires_in_ms: int = 3_600_000) -> dict:
    """一条钉钉机器人消息回调。"""
    return {
        "msgId": msg_id, "conversationId": "cidE2E==", "conversationType": "2" if group else "1",
        "conversationTitle": "端到端群" if group else "", "senderStaffId": "s1", "senderNick": "张三",
        "senderId": "$:s1", "chatbotUserId": "$:bot", "msgtype": "text", "text": {"content": text},
        "sessionWebhook": WEBHOOK, "sessionWebhookExpiredTime": NOW_MS() + expires_in_ms,
    }


async def until(cond, timeout=15.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("等不到预期的结果")


async def test_messages_commands_and_replies_round_trip(mrouteagent_server, tmp_path):
    url, token, state = mrouteagent_server
    fake = FakeDingTalk()
    cfg = DingTalkConfig(source="dingtalk-test", source_name="钉钉", client_id="ding1", client_secret="sec",
                         block_users=frozenset(), block_groups=frozenset())
    channel = DingTalkChannel(cfg, api=DingTalkApi("ding1", "sec", transport=fake.transport()), retry_delays=(0,))
    client = MRouteAgentClient(url, token, cfg.source)
    inbound = Inbound(client, channel)
    pump = EventPump(client, channel, LastEventStore(tmp_path / "messenger" / "last_event_id.dingtalk-test"),
                     DailyProgressStore(tmp_path / "messenger" / "progress_sent.dingtalk-test.json"))
    pump_task = asyncio.create_task(pump.run())
    await until(lambda: pump.connected)
    webhook_texts = lambda: [b["markdown"]["text"] for b in fake.calls("sendBySession")]  # noqa: E731
    try:
        # 群里 @ 一句：模型的回复经 sessionWebhook 回到群里并 @ 提问的人，表情从思考中换成完成
        await channel.handle_payload(callback("m1", " 你好"), inbound.handle)
        await until(lambda: "hello from mrouteagent\n\n@s1" in webhook_texts())
        reply = next(b for b in fake.calls("sendBySession") if "hello" in b["markdown"]["text"])
        assert reply["at"] == {"atUserIds": ["s1"]}
        await until(lambda: ("reply", "🥳完成") in fake.emotions())
        assert fake.emotions() == [("reply", "🤔思考中"), ("recall", "🤔思考中"), ("reply", "🥳完成")]
        session = next(s for s in state.db.all("SELECT * FROM sessions") if s["ext_source"] == "dingtalk-test")
        assert session["ext_conversation"] == "group-cidE2E==" and session["title"] == "端到端群"
        task = state.db.one("SELECT instruction FROM tasks WHERE session_id = ?", (session["id"],))
        assert task["instruction"] == "[钉钉·端到端群] 张三：\n你好"

        # /status 直接回复；/new 之后下一条消息进新会话
        await channel.handle_payload(callback("m2", "/status"), inbound.handle)
        await until(lambda: any(t.startswith("**会话** 端到端群") for t in webhook_texts()))
        await channel.handle_payload(callback("m3", "/new"), inbound.handle)
        await until(lambda: any(t.startswith("🆕") for t in webhook_texts()))

        # sessionWebhook 快过期：改走 OpenAPI，不补 @ 文字
        await channel.handle_payload(callback("m4", "再来", expires_in_ms=10_000), inbound.handle)
        await until(lambda: len(fake.calls("groupMessages/send")) == 1)
        param = json.loads(fake.calls("groupMessages/send")[0]["msgParam"])
        assert param["text"] == "hello from mrouteagent"
        sessions = [s for s in state.db.all("SELECT * FROM sessions") if s["ext_source"] == "dingtalk-test"]
        assert len(sessions) == 2

        # 单聊：每人一个会话，回复不 @
        await channel.handle_payload(callback("m5", "单聊一句", group=False), inbound.handle)
        await until(lambda: webhook_texts().count("hello from mrouteagent") == 1)

        # 别的程序用同一个来源送进去的轮次（附加字段没有本程序的标记）：事件照收，不回钉钉
        before = len(fake.requests)
        other = await client.send_message({"conversation": "group-other", "conversation_name": "别的群",
                                           "kind": "group", "sender": {"id": "s9", "name": "李四"},
                                           "message_id": "x1", "text": "hi", "extra": {"reply_token": "rt"}})
        await until(lambda: state.db.one("SELECT status FROM tasks WHERE id = ?", (other["task_id"],))["status"]
                    == "succeeded")
        await asyncio.sleep(0.5)
        assert len(fake.requests) == before
        last = pump.last_id
        assert last > 0 and int((tmp_path / "messenger" / "last_event_id.dingtalk-test").read_text()) == last
    finally:
        pump_task.cancel()
        await asyncio.gather(pump_task, return_exceptions=True)
        await channel.drain()
        await channel.close()
        await client.close()
