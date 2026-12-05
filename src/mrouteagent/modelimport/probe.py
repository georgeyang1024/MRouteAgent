"""文件说明：用一次 ``GET {base}/models`` 探测供应商是不是 OpenAI Chat 格式（ADR 0072）。
返回 200 且带 ``{"data": [...]}`` 就算是。这一步不花钱，能证明地址、密钥和列表的 OpenAI 形态，
但不调用 /chat/completions。声明为其它格式的供应商探测通过也可以导入，并标为「格式由探测推断」。
时间：2026-11-24
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .. import llm
from .common import ANTHROPIC, CHAT, ProviderEntry

# 探测结果
OK = "ok"  # 是 OpenAI Chat，可导入
UNSUPPORTED = "unsupported"  # 暂不支持：确认不是，或声明为其它格式且探测不通，不可导入
FAILED = "failed"  # 探测失败：连不上、鉴权失败等，可以带警告导入


@dataclass
class Outcome:
    """一个供应商的探测结果。"""
    status: str  # OK、UNSUPPORTED 或 FAILED
    base_url: str = ""  # 应答了的那个地址；都没应答时为 ""
    reason: str = ""  # 原因代码，面板和 CLI 各自翻译成文字
    detail: str = ""  # 原因的细节，如 HTTP 状态和返回内容的开头
    inferred: bool = False  # 配置声明为其它格式，但探测通过、可以导入
    meta: dict[str, dict] = field(default_factory=dict)  # 列表里每个模型 ID 带的元数据


def addresses(p: ProviderEntry) -> list[tuple[str, str]]:
    """按尝试顺序列出（格式, 地址）。

    Anthropic 地址常常就是 OpenAI 地址去掉 ``/v1``（如 OpenRouter 的 ``…/api``），所以再补一个加
    ``/v1`` 的。"""
    out: list[tuple[str, str]] = []
    for fmt, url in [(p.api_format, p.base_url), *p.alt_urls]:
        url = url.strip().rstrip("/")
        if not url:
            continue
        out.append((fmt, url))
        if fmt == ANTHROPIC and not url.endswith("/v1"):
            out.append((fmt, url + "/v1"))
    return out


def listing_meta(data: list) -> dict[str, dict]:
    """从网关在列表里带的字段（magpie、OpenRouter 等）取每个模型的上下文、最大输出和是否收图片。"""
    out: dict[str, dict] = {}
    for m in data:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        top = m.get("top_provider") if isinstance(m.get("top_provider"), dict) else {}
        arch = m.get("architecture") if isinstance(m.get("architecture"), dict) else {}
        mods = m.get("modalities") if isinstance(m.get("modalities"), dict) else {}
        inputs = mods.get("input") or arch.get("input_modalities")
        meta: dict[str, Any] = {
            "context_window": m.get("context_window") or m.get("context_length") or top.get("context_length"),
            "max_output_tokens": m.get("max_output_tokens") or top.get("max_completion_tokens"),
            "vision": ("image" in inputs) if isinstance(inputs, list) else None,
        }
        out[str(m["id"])] = meta
    return out


async def probe_one(p: ProviderEntry, timeout: float) -> Outcome:
    """探测一个供应商，按 ADR 0072 的规则归到三种结果之一。"""
    if p.key.problem:
        return Outcome(FAILED, reason="key_" + p.key.problem)
    if not p.key.value.isascii() or any(c in p.key.value for c in "\r\n"):
        # 配置里留着 "sk-…" 这类占位符：请求头装不下非 ASCII 字符，直接判为不可用。
        return Outcome(FAILED, reason="key_invalid")
    tries = addresses(p)
    if not tries:
        return Outcome(UNSUPPORTED, reason="no_address")
    headers = {"Authorization": f"Bearer {p.key.value}"} if p.key.value else {}
    reason, detail = "", ""
    for fmt, url in tries:
        try:
            resp = await llm.get_through_outlets(url + "/models", headers, timeout=timeout)
        except Exception as e:  # noqa: BLE001 - 地址来自别人的配置，什么状态都可能有，只算这一个探测失败
            reason, detail = "network", f"{type(e).__name__}: {e}".strip().rstrip(":")
            continue
        if resp.status_code != 200:
            reason, detail = "http", f"HTTP {resp.status_code}: {resp.text[:160].strip()}"
            continue
        try:
            data = resp.json().get("data")
        except (ValueError, AttributeError):
            data = None
        if not isinstance(data, list):
            reason, detail = "not_a_list", resp.text[:160].strip()
            continue
        return Outcome(OK, base_url=url, inferred=p.api_format != CHAT, meta=listing_meta(data))
    if p.api_format != CHAT:
        # 声明为其它格式，又找不到 OpenAI 模型列表：mrouteagent 用不了。
        return Outcome(UNSUPPORTED, reason="format", detail=f"{p.api_format}; {detail}" if detail else p.api_format)
    if reason == "not_a_list":
        return Outcome(UNSUPPORTED, reason=reason, detail=detail)
    return Outcome(FAILED, reason=reason, detail=detail)


async def probe_all(providers: list[ProviderEntry], timeout: float = 8.0) -> list[Outcome]:
    """并发探测，按顺序每个供应商一个结果；地址和密钥都相同的只请求一次。"""
    pending: dict[tuple, asyncio.Task] = {}
    order: list[tuple] = []
    for p in providers:
        ident = (tuple(addresses(p)), p.key.value, p.key.problem, p.api_format)
        order.append(ident)
        if ident not in pending:
            pending[ident] = asyncio.ensure_future(probe_one(p, timeout))
    if pending:
        await asyncio.gather(*pending.values())
    return [pending[ident].result() for ident in order]
