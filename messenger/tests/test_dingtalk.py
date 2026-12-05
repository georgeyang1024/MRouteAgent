"""文件说明：钉钉通道：回调解析、过滤去重、回消息的通道选择与重试、表情的切换顺序。
时间：2026-11-23
"""
import pytest

from fakes import FakeDingTalk
from mrouteagent_messenger.channel import SendFailed
from mrouteagent_messenger.config import DingTalkConfig
from mrouteagent_messenger.dingtalk.api import DingTalkApi
from mrouteagent_messenger.dingtalk.channel import THINKING, DingTalkChannel
from mrouteagent_messenger.dingtalk.message import VIA, parse_message

NOW = 1_800_000_000.0
WEBHOOK = "https://oapi.dingtalk.com/robot/sendBySession?session=secret"


def payload(**over) -> dict:
    data = {
        "msgId": "msg1", "conversationId": "cid1==", "conversationType": "2", "conversationTitle": "测试群",
        "senderStaffId": "s1", "senderNick": "张三", "senderId": "$:sender", "chatbotUserId": "$:bot",
        "msgtype": "text", "text": {"content": " 你好"}, "robotCode": "ding1",
        "sessionWebhook": WEBHOOK, "sessionWebhookExpiredTime": int(NOW * 1000) + 3_600_000,
    }
    data.update(over)
    return data


def cfg(**over) -> DingTalkConfig:
    values = dict(source="dingtalk", source_name="钉钉", client_id="ding1", client_secret="sec",
                  block_users=frozenset(), block_groups=frozenset())
    values.update(over)
    return DingTalkConfig(**values)


def make(**over):
    fake = FakeDingTalk()
    api = DingTalkApi("ding1", "sec", transport=fake.transport())
    channel = DingTalkChannel(cfg(**over), api=api, retry_delays=(0, 0), clock=lambda: NOW)
    return fake, channel


# -- 解析 -----------------------------------------------------------------------------
def test_group_message():
    p = parse_message(payload(), received_ms=0)
    m = p.incoming
    assert (m.conversation, m.conversation_name, m.kind, m.sender_id, m.sender_name, m.message_id, m.text, m.quoted) == (
        "group-cid1==", "测试群", "group", "s1", "张三", "msg1", " 你好", None)
    assert m.extra == {"via": VIA, "chat_type": "group", "conversation_id": "cid1==", "user_id": "s1",
                       "sender_nick": "张三", "msg_id": "msg1", "session_webhook": WEBHOOK,
                       "webhook_expires_at": int(NOW * 1000) + 3_600_000}


def test_direct_message_and_default_webhook_expiry():
    p = parse_message(payload(conversationType="1", conversationTitle="", sessionWebhookExpiredTime=None),
                      received_ms=1000)
    m = p.incoming
    assert (m.conversation, m.conversation_name, m.kind, m.extra["chat_type"]) == ("dm-s1", "张三", "direct", "dm")
    assert m.extra["webhook_expires_at"] == 1000 + 90 * 60 * 1000


def test_non_text_quotes_and_broken_payloads():
    assert parse_message(payload(msgtype="picture", text=None, content={"downloadCode": "x"}), received_ms=0).incoming.text is None
    rich = payload(text={"content": "看看", "isReplyMsg": True,
                         "repliedMsg": {"msgType": "richText", "content": {"richText": [{"text": "a"}, {"text": "b"}]}}})
    assert parse_message(rich, received_ms=0).incoming.quoted == "ab"
    card = payload(text={"content": "这条", "repliedMsg": {"content": {"cardContent": '{"x": ["标题", {"y": "正文"}]}'}}})
    assert parse_message(card, received_ms=0).incoming.quoted == "标题\n正文"
    picture = payload(text={"content": "图", "repliedMsg": {"msgType": "picture", "content": {"downloadCode": "d"}}})
    assert parse_message(picture, received_ms=0).incoming.quoted == ""
    assert parse_message(payload(msgId=""), received_ms=0) is None


# -- 过滤与去重 -------------------------------------------------------------------------
async def test_filters_and_dedup():
    fake, ch = make(block_users=frozenset({"bad"}), block_groups=frozenset({"cidX"}))
    got = []

    async def deliver(m):
        got.append(m.message_id)

    await ch.handle_payload(payload(msgId="a"), deliver)
    await ch.handle_payload(payload(msgId="a"), deliver)                              # 重推
    await ch.handle_payload(payload(msgId="b", senderStaffId=""), deliver)            # 外部联系人
    await ch.handle_payload(payload(msgId="c", senderId="$:bot"), deliver)            # 机器人自己
    await ch.handle_payload(payload(msgId="d", senderStaffId="bad"), deliver)         # 黑名单的人
    await ch.handle_payload(payload(msgId="e", conversationId="cidX"), deliver)       # 黑名单的群
    await ch.handle_payload(payload(msgId="f", conversationId="cidX", conversationType="1"), deliver)  # 单聊不看群名单
    await ch.handle_payload(payload(msgId=None), deliver)
    assert got == ["a", "f"]
    assert ch.owns({"via": VIA}) and not ch.owns({"reply_token": "x"})
    await ch.close()


# -- 回消息 -----------------------------------------------------------------------------
def extra(**over):
    e = parse_message(payload(), received_ms=int(NOW * 1000)).incoming.extra
    e.update(over)
    return e


async def test_webhook_first_with_a_real_mention_in_groups():
    fake, ch = make()
    await ch.send(extra(), "答案", mention=True)
    await ch.send(extra(chat_type="dm"), "单聊", mention=True)
    (first, second) = fake.calls("sendBySession")
    assert first == {"msgtype": "markdown", "markdown": {"title": "mrouteagent", "text": "答案\n\n@s1"},
                     "at": {"atUserIds": ["s1"]}}
    assert second == {"msgtype": "markdown", "markdown": {"title": "mrouteagent", "text": "单聊"}}
    assert fake.calls("https://api.dingtalk.com") == []
    await ch.close()


async def test_expired_or_failing_webhook_falls_back_to_openapi_without_mention_text():
    fake, ch = make()
    await ch.send(extra(webhook_expires_at=int(NOW * 1000) + 30_000), "过期", mention=True)
    fake.responses["sendBySession"] = [(200, {"errcode": 300001, "errmsg": "session 过期"})]
    await ch.send(extra(chat_type="dm"), "失败")
    group = fake.calls("groupMessages/send")
    dm = fake.calls("oToMessages/batchSend")
    assert group == [{"robotCode": "ding1", "openConversationId": "cid1==", "msgKey": "sampleMarkdown",
                      "msgParam": '{"title": "mrouteagent", "text": "过期"}'}]
    assert dm[0]["userIds"] == ["s1"] and len(fake.calls("oauth2/accessToken")) == 1
    await ch.close()


async def test_retries_on_5xx_not_on_4xx_and_once_when_asked():
    fake, ch = make()
    old = extra(session_webhook="")
    fake.responses["groupMessages/send"] = [(500, {}), (200, {})]
    await ch.send(old, "重试后成功")
    assert len(fake.calls("groupMessages/send")) == 2
    fake.responses["groupMessages/send"] = [(500, {})]
    with pytest.raises(SendFailed):
        await ch.send(old, "只试一次", retry=False)
    assert len(fake.calls("groupMessages/send")) == 3
    fake.responses["groupMessages/send"] = [(403, {"code": "Forbidden"})]
    with pytest.raises(SendFailed):
        await ch.send(old, "不重试")
    assert len(fake.calls("groupMessages/send")) == 4
    with pytest.raises(SendFailed, match="没有能回到钉钉"):
        await ch.send({"via": VIA, "chat_type": "dm"}, "没地方")
    await ch.close()


async def test_access_token_is_refetched_when_rejected():
    fake, ch = make()
    fake.responses["groupMessages/send"] = [(401, {"code": "InvalidAuthentication"}), (200, {})]
    await ch.send(extra(session_webhook=""), "x")
    assert len(fake.calls("oauth2/accessToken")) == 2
    await ch.close()


# -- 表情 -------------------------------------------------------------------------------
async def test_marks_change_in_order_and_the_result_sticks():
    fake, ch = make()
    e = extra()
    ch.received(e)
    ch.progress(e, 3, 5)
    ch.progress(e, 3, 5)  # 相同文字不重复贴
    ch.finished(e, "succeeded")
    ch.progress(e, 9, 9)  # 结束后晚到的不覆盖
    await ch.drain()
    assert fake.emotions() == [("reply", THINKING), ("recall", THINKING), ("reply", "⏳3步·5工具"),
                               ("recall", "⏳3步·5工具"), ("reply", "🥳完成")]
    body = fake.calls("/emotion/reply")[0]
    assert (body["openMsgId"], body["openConversationId"], body["emotionType"]) == ("msg1", "cid1==", 2)
    await ch.close()


async def test_unknown_mark_after_restart_assumes_thinking():
    fake, ch = make()
    ch.finished(extra(msg_id="old"), "over_limit")
    await ch.drain()
    assert fake.emotions() == [("recall", THINKING), ("reply", "⚠️超限")]
    await ch.close()


async def test_failing_emotions_do_not_break_anything():
    fake, ch = make()
    fake.responses["/emotion/"] = [(400, {"code": "x"})]
    ch.received(extra())
    ch.finished(extra(), "failed")
    await ch.drain()
    assert [k for k, _ in fake.emotions()] == ["reply", "recall", "reply"]
    await ch.close()
