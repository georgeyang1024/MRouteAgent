"""文件说明：钉钉 Stream 接线：回调立即 ack、状态回报不漏 ticket、看护在卡住时要求重建（ADR 0071）。不连真实的钉钉。
时间：2026-11-23
"""
import logging
from types import SimpleNamespace

import pytest

dingtalk_stream = pytest.importorskip("dingtalk_stream")

from mrouteagent_messenger.dingtalk.stream import (  # noqa: E402
    _ChatbotHandler, _SdkLogFilter, _Watchdog, StreamThread,
)


def _record(level, msg, *args):
    return logging.LogRecord("sdk", level, __file__, 1, msg, args, None)


async def test_callback_is_acked_and_handed_over():
    got = []
    handler = _ChatbotHandler(got.append)
    code, _ = await handler.process(SimpleNamespace(data={"msgId": "m1"}))
    assert code == dingtalk_stream.AckMessage.STATUS_OK and got == [{"msgId": "m1"}]
    code, _ = await handler.process(SimpleNamespace(data='{"msgId": "m2"}'))
    assert got[-1] == {"msgId": "m2"}
    # 交接失败、data 坏了也照样 ack，钉钉才不会重推
    bad = _ChatbotHandler(lambda data: 1 / 0)
    assert (await bad.process(SimpleNamespace(data={"msgId": "m3"})))[0] == dingtalk_stream.AckMessage.STATUS_OK
    assert (await handler.process(SimpleNamespace(data="not json")))[0] == dingtalk_stream.AckMessage.STATUS_OK
    assert len(got) == 2


def test_sdk_status_updates_without_leaking_the_ticket(caplog):
    statuses = []
    f = _SdkLogFilter("dingtalk", statuses.append)
    with caplog.at_level(logging.INFO, logger="mrouteagent_messenger.dingtalk.stream"):
        assert f.filter(_record(logging.INFO, "endpoint is %s", {"ticket": "SECRET"})) is False
        assert f.filter(_record(logging.INFO, "open connection, url=x")) is False
        assert f.filter(_record(logging.ERROR, "[start] network exception, error=bad")) is True
    assert statuses == [True, False]
    assert "SECRET" not in caplog.text
    assert f.filter(_record(logging.ERROR, "open connection failed")) is True
    # 没有回调时照旧工作
    assert _SdkLogFilter("dingtalk").filter(_record(logging.INFO, "endpoint is x")) is False


def test_watchdog_tracks_heartbeat_and_connection_state():
    now = [0.0]
    w = _Watchdog(300.0, lambda: now[0])
    assert w.reason() is None                    # 刚启动有 5 分钟宽限
    w.observe("connected")
    now[0] = 200
    w.observe("heartbeat", False)                # 断开了，但心跳还在：不重建
    assert w.reason() is None
    now[0] = 301
    w.observe("heartbeat", False)                # 心跳还在、却 5 分钟没连上：重建
    assert "没有连上" in w.reason()
    now[0] = 400
    w.observe("heartbeat", True)                 # 重新连上，重新计时
    assert w.reason() is None
    now[0] = 701
    assert "没有心跳" in w.reason()               # 心跳停了：SDK 事件循环卡住


class _FakeConn:
    """管道假件：事件消费完后把假时钟推过 5 分钟，触发看护。"""

    def __init__(self, events, clock):
        self.events = list(events)
        self.clock = clock
        self.closed = False

    def poll(self, timeout):
        if self.events:
            return True
        self.clock[0] += 301.0
        return False

    def recv(self):
        return self.events.pop(0)

    def close(self):
        self.closed = True


class _FakeProc:
    def __init__(self):
        self.pid = 1
        self.alive = True

    def is_alive(self):
        return self.alive

    def close(self):
        pass


def test_supervise_hands_over_payloads_and_asks_for_rebuild():
    now = [0.0]
    got = []
    conn = _FakeConn([("payload", {"msgId": "m1"}), ("connected", None)], now)
    stream = StreamThread("id", "secret", got.append, label="dingtalk", clock=lambda: now[0])
    reason = stream._supervise(_FakeProc(), conn, _Watchdog(300.0, lambda: now[0]))
    assert got == [{"msgId": "m1"}]
    assert "没有心跳" in reason
    assert conn.closed is False


def test_the_sdk_names_used_exist():
    assert dingtalk_stream.ChatbotMessage.TOPIC == "/v1.0/im/bot/messages/get"
    client = dingtalk_stream.DingTalkStreamClient(dingtalk_stream.Credential("id", "secret"),
                                                  logger=logging.getLogger("x"))
    client.register_callback_handler(dingtalk_stream.ChatbotMessage.TOPIC, _ChatbotHandler(lambda d: None))
