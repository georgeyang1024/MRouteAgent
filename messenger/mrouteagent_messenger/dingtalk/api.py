"""文件说明：钉钉出站接口：sessionWebhook、OpenAPI 发消息、表情回应、取 accessToken。

钉钉接口的几个坑（已真机验证）：
- sessionWebhook 过期或限流时回 HTTP 200 加非 0 errcode，按失败处理；
- 单聊 batchSend 的失败藏在 invalidStaffIdList、flowControlledStaffIdList 里，同样按失败处理；
- 表情必须带 openMsgId 和 openConversationId，文字放 emotionName、textEmotion.text，同一个 emotionId
  配不同文字显示不同的文字表情。
sessionWebhook 地址本身就是凭据：错误信息只写异常类型，不带地址。
时间：2026-11-23
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx

log = logging.getLogger(__name__)

OPENAPI = "https://api.dingtalk.com"
HTTP_TIMEOUT = 10.0
TOKEN_REFRESH_MARGIN = 300           # accessToken 离过期还剩这么多秒就重取
EMOTION_ID = 2659900                 # 文字表情用的 emotionId（真机验证）
EMOTION_BACKGROUND = "im_bg_1"
EMOTION_RETRY_DELAYS = (0.5, 1.5)    # 表情接口偶发 HTTP 500，5xx 和超时重试


class DingTalkError(Exception):
    """调钉钉失败。status 是 HTTP 状态码（连不上、超时、限流为 None）；retryable 表示值得稍后重试。"""

    def __init__(self, message: str, status: int | None = None, *, retryable: bool | None = None):
        super().__init__(message)
        self.status = status
        self.retryable = (status is None or status >= 500) if retryable is None else retryable


class DingTalkApi:
    """一个钉钉应用的出站客户端。client_id 即 AppKey，也是企业内部应用机器人的 robotCode。"""

    def __init__(self, client_id: str, client_secret: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self.robot_code = client_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT, transport=transport)
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = asyncio.Lock()

    async def access_token(self, *, refresh: bool = False) -> str:
        """取 accessToken，缓存到过期前 5 分钟；并发调用只取一次。"""
        async with self._token_lock:
            if not refresh and self._token and time.time() < self._token_expires:
                return self._token
            body = {"appKey": self._client_id, "appSecret": self._client_secret}
            resp = await self._post(OPENAPI + "/v1.0/oauth2/accessToken", body, "accessToken")
            if resp.status_code >= 400:
                raise DingTalkError(f"取 accessToken 失败：HTTP {resp.status_code} {resp.text[:200]}", resp.status_code)
            try:
                data = resp.json()
                self._token = str(data["accessToken"])
                self._token_expires = time.time() + int(data["expireIn"]) - TOKEN_REFRESH_MARGIN
            except (ValueError, KeyError, TypeError) as e:
                raise DingTalkError("取 accessToken 的返回看不懂") from e
            return self._token

    async def _post(self, url: str, body: dict, label: str, headers: dict | None = None) -> httpx.Response:
        """POST JSON；连不上、超时转成 DingTalkError（不带地址）。"""
        try:
            return await self._http.post(url, json=body, headers=headers)
        except httpx.TimeoutException as e:
            raise DingTalkError(f"{label} 超时") from e
        except httpx.HTTPError as e:
            raise DingTalkError(f"{label} 连接失败：{type(e).__name__}") from e

    async def _openapi(self, path: str, body: dict) -> dict:
        """调新版 OpenAPI；accessToken 失效时重取一次再试。"""
        for attempt in range(2):
            token = await self.access_token(refresh=attempt > 0)
            resp = await self._post(OPENAPI + path, body, path, headers={"x-acs-dingtalk-access-token": token})
            if resp.status_code < 400:
                try:
                    return resp.json() if resp.content else {}
                except ValueError:
                    return {}
            if attempt == 0 and resp.status_code in (400, 401) and "InvalidAuthentication" in resp.text:
                continue
            raise DingTalkError(f"{path} HTTP {resp.status_code}: {resp.text[:300]}", resp.status_code)
        raise DingTalkError(f"{path} accessToken 重取后仍无效", 401)  # pragma: no cover - 循环内已返回或抛出

    async def post_session_webhook(self, url: str, payload: dict) -> None:
        """经 sessionWebhook 发一条消息；失败抛 DingTalkError，由调用方改走 OpenAPI。"""
        resp = await self._post(url, payload, "sessionWebhook")
        if resp.status_code >= 400:
            raise DingTalkError(f"sessionWebhook HTTP {resp.status_code}: {resp.text[:200]}", resp.status_code)
        try:
            data = resp.json()
        except ValueError as e:
            raise DingTalkError("sessionWebhook 返回的不是 JSON") from e
        errcode = data.get("errcode", 0) if isinstance(data, dict) else None
        if errcode not in (0, "0"):
            errmsg = data.get("errmsg", "") if isinstance(data, dict) else ""
            raise DingTalkError(f"sessionWebhook errcode={errcode} {errmsg}")

    async def send_group_markdown(self, conversation_id: str, title: str, text: str) -> None:
        """OpenAPI 往群里发一条 Markdown（`groupMessages/send`）。"""
        body = {
            "robotCode": self.robot_code,
            "openConversationId": conversation_id,
            "msgKey": "sampleMarkdown",
            "msgParam": json.dumps({"title": title, "text": text}, ensure_ascii=False),
        }
        await self._openapi("/v1.0/robot/groupMessages/send", body)

    async def send_dm_markdown(self, user_id: str, title: str, text: str) -> None:
        """OpenAPI 给一个人发一条单聊 Markdown（`oToMessages/batchSend`）。"""
        body = {
            "robotCode": self.robot_code,
            "userIds": [user_id],
            "msgKey": "sampleMarkdown",
            "msgParam": json.dumps({"title": title, "text": text}, ensure_ascii=False),
        }
        data = await self._openapi("/v1.0/robot/oToMessages/batchSend", body)
        if data.get("flowControlledStaffIdList"):
            raise DingTalkError("batchSend 被限流")
        if data.get("invalidStaffIdList"):
            raise DingTalkError(f"batchSend 失败：invalid={data['invalidStaffIdList']}", 400)

    async def emotion_reply(self, msg_id: str, conversation_id: str, text: str) -> bool:
        """在原消息上贴一个文字表情；失败只记日志，返回是否成功。"""
        return await self._emotion("/v1.0/robot/emotion/reply", msg_id, conversation_id, text)

    async def emotion_recall(self, msg_id: str, conversation_id: str, text: str) -> bool:
        """撤掉原消息上的文字表情，入参与贴的时候相同。"""
        return await self._emotion("/v1.0/robot/emotion/recall", msg_id, conversation_id, text)

    async def _emotion(self, path: str, msg_id: str, conversation_id: str, text: str) -> bool:
        body = {
            "robotCode": self.robot_code,
            "openMsgId": msg_id,
            "openConversationId": conversation_id,
            "emotionType": 2,
            "emotionName": text,
            "textEmotion": {"emotionId": str(EMOTION_ID), "emotionName": text, "text": text,
                            "backgroundId": EMOTION_BACKGROUND},
        }
        for attempt in range(len(EMOTION_RETRY_DELAYS) + 1):
            try:
                await self._openapi(path, body)
                return True
            except DingTalkError as e:
                if e.retryable and attempt < len(EMOTION_RETRY_DELAYS):
                    await asyncio.sleep(EMOTION_RETRY_DELAYS[attempt])
                    continue
                log.warning("%s 失败 msg_id=%s 表情=%s：%s", path, msg_id, text, e)
                return False
        return False  # pragma: no cover

    async def close(self) -> None:
        """关掉连接池。"""
        await self._http.aclose()
