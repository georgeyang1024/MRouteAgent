"""文件说明：调 mrouteagent 的接入接口（ADR 0057）：送消息、开新会话、中断、压缩、查状态，订阅事件流。

请求都带 `Authorization: Bearer <令牌>`，令牌要勾「外部 API 接入」。mrouteagent 只当服务端，从不主动连本程序：
本程序送消息进去，再从事件流取回每一轮的结果。一个客户端只对应一个来源（一个通道）。
mrouteagent 在本机，不经代理：忽略环境里的代理变量（与 mrouteagent 的终端客户端相同）。
时间：2026-11-23
"""
from __future__ import annotations

import json
import logging
from typing import AsyncIterator

import httpx

log = logging.getLogger(__name__)

HTTP_TIMEOUT = 30.0
# 事件流上 mrouteagent 每 15 秒发一行保活注释；60 秒读不到任何字节就当连接已死，断开重连
STREAM_READ_TIMEOUT = 60.0


class MRouteAgentError(Exception):
    """调用 mrouteagent 失败。status 是 HTTP 状态码，连不上或超时为 None；detail 是 mrouteagent 给的原因。"""

    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail

    def user_text(self) -> str:
        """给聊天里的人看的一句话（细节只进日志）。"""
        if self.status is None:
            return "⚠️ mrouteagent 暂时连不上，请稍后再试"
        if self.status == 404:
            return "⚠️ mrouteagent 没有打开「接入」，请联系管理员"
        if self.status in (401, 403):
            return "⚠️ mrouteagent 拒绝了接入请求（令牌无效或未允许外部 API 接入），请联系管理员"
        if self.status == 409:
            return f"⚠️ {self.detail or '当前状态下不能这样做'}"
        if self.status == 400:
            return f"⚠️ 请求不被接受：{self.detail or '参数不对'}"
        return f"⚠️ mrouteagent 出错了（HTTP {self.status}），请稍后再试"


class MRouteAgentClient:
    """一个来源的接入接口客户端。所有方法失败时抛 MRouteAgentError；可在同一事件循环里并发调用。"""

    def __init__(self, base_url: str, token: str, source: str, *, transport: httpx.AsyncBaseTransport | None = None):
        self._url = base_url.rstrip("/")
        self.source = source
        self._http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=HTTP_TIMEOUT,
            trust_env=False,
            transport=transport,
        )

    async def _request(self, method: str, path: str, *, json_body: dict | None = None,
                       params: dict | None = None) -> dict:
        """发一个普通请求并解析 JSON；非 2xx、连不上、超时都转成 MRouteAgentError。"""
        try:
            resp = await self._http.request(method, self._url + path, json=json_body, params=params)
        except httpx.HTTPError as e:
            raise MRouteAgentError(f"mrouteagent {method} {path} 不可达：{type(e).__name__}: {e}") from e
        try:
            data = resp.json() if resp.content else {}
        except ValueError:
            data = {"raw": resp.text[:200]}
        if resp.status_code >= 300:
            detail = data.get("detail") if isinstance(data, dict) else ""
            raise MRouteAgentError(f"mrouteagent {method} {path} → HTTP {resp.status_code}: {str(data)[:200]}",
                               resp.status_code, detail if isinstance(detail, str) else "")
        return data if isinstance(data, dict) else {"value": data}

    async def send_message(self, body: dict) -> dict:
        """送一条消息（`POST /api/integrations/messages`），返回 session_id、task_id、duplicate、waiting。"""
        return await self._request("POST", "/api/integrations/messages", json_body={"source": self.source, **body})

    async def new_session(self, conversation: str) -> dict:
        """让这段对话的当前会话不再是当前的，下一条消息新建会话。"""
        return await self._request("POST", "/api/integrations/new",
                                   json_body={"source": self.source, "conversation": conversation})

    async def stop(self, conversation: str) -> dict:
        """中断当前会话正在跑的一轮和排队的消息，返回取消的条数 cancelled。"""
        return await self._request("POST", "/api/integrations/stop",
                                   json_body={"source": self.source, "conversation": conversation})

    async def compact(self, conversation: str, instructions: str = "", *, extra: dict | None = None,
                      message_id: str = "") -> dict:
        """压缩也是这个会话的一轮。带上指令那条来信的 message_id 和附加字段，结束事件里 trigger 为
        message，可以照样回复到那条指令所在的对话。"""
        body: dict = {"source": self.source, "conversation": conversation, "instructions": instructions}
        if message_id:
            body["message_id"] = message_id
        if extra:
            body["extra"] = extra
        return await self._request("POST", "/api/integrations/compact", json_body=body)

    async def status(self, conversation: str) -> dict:
        """查这段对话当前会话的状态；没有当前会话时 session_id 为 None。"""
        return await self._request("GET", "/api/integrations/status",
                                   params={"source": self.source, "conversation": conversation})

    async def events(self, after: int) -> AsyncIterator[dict]:
        """连上本来源的事件流，逐个产出事件（含 id、type、conversation、task_id、data）。

        after 为负数表示不补发、只要以后的；连接断开时迭代结束；连不上或非 2xx 抛 MRouteAgentError。
        """
        headers = {"Accept": "text/event-stream"}
        if after > 0:
            headers["Last-Event-ID"] = str(after)
        timeout = httpx.Timeout(HTTP_TIMEOUT, read=STREAM_READ_TIMEOUT)
        params = {"source": self.source, "after": str(after)}
        try:
            async with self._http.stream("GET", self._url + "/api/integrations/events", params=params,
                                         headers=headers, timeout=timeout) as resp:
                if resp.status_code >= 300:
                    text = (await resp.aread()).decode("utf-8", errors="replace")
                    raise MRouteAgentError(f"mrouteagent 事件流 → HTTP {resp.status_code}: {text[:200]}", resp.status_code)
                async for event in parse_sse(resp.aiter_lines()):
                    yield event
        except httpx.HTTPError as e:
            raise MRouteAgentError(f"mrouteagent 事件流断开：{type(e).__name__}: {e}") from e

    async def close(self) -> None:
        """关掉底层连接池。"""
        await self._http.aclose()


async def parse_sse(lines: AsyncIterator[str]) -> AsyncIterator[dict]:
    """把 text/event-stream 的行拆成事件。

    `data` 是 JSON；JSON 里没有 id、type 时用 SSE 的 `id`、`event` 字段补上（`ready` 事件不带编号）。
    以冒号开头的注释行（mrouteagent 的保活）跳过；不是 JSON 对象的 data 记日志后丢弃。
    """
    fields: dict[str, str] = {}
    data_lines: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data_lines:
                text = "\n".join(data_lines)
                try:
                    event = json.loads(text)
                except json.JSONDecodeError:
                    log.warning("事件流里有一条不是 JSON 的数据，丢弃：%s", text[:200])
                    event = None
                if isinstance(event, dict):
                    if "id" not in event and fields.get("id", "").isdigit():
                        event["id"] = int(fields["id"])
                    if "type" not in event and fields.get("event"):
                        event["type"] = fields["event"]
                    yield event
            fields, data_lines = {}, []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "data":
            data_lines.append(value)
        elif name in ("id", "event"):
            fields[name] = value
