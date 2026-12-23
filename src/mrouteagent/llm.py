"""OpenAI-compatible chat completions client (streaming).

One call either returns an assistant message or raises LLMError. What counts
as a failure is deliberately narrow and mechanical: no first token within the
first-token timeout, the stream going silent for longer than the idle timeout
once output has started, a network error, a non-200 response, or an empty
reply. The caller reacts to any LLMError by failing over to another model.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
import platform
import ssl
import time
from urllib.parse import urlsplit
import uuid
from typing import Any, Callable, NamedTuple

import certifi
import httpx

from . import __version__

def windows_system_proxy() -> str:
    """The proxy Windows itself is configured to use, if any, as a URL.

    Browsers honor this setting, but httpx only reads proxy environment
    variables, so a server that browses through the system proxy needs this
    read out of the registry to reach the internet the same way.
    """
    if platform.system() != "Windows":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            return server if "://" in server else f"http://{server}"
    except OSError:
        return ""


async def get_through_outlets(url: str, headers: dict[str, str], timeout: float = 10.0) -> httpx.Response:
    """GET `url`，依次试本机的每个出口，直到连上为止。

    服务可能在代理后面，对话流量经别的途径（代理环境变量、Windows 系统代理）出去，所以直连
    不通时逐个出口重试再放弃；没有代理环境变量时前两种尝试相同，只试直连。所有出口都连不上
    时抛出最后一个 httpx.HTTPError；连上了就原样返回，不论 HTTP 状态。面板「列出可用模型」
    和模型导入的探测（ADR 0072）共用它。
    """
    attempts: list[dict] = []
    if any(v.lower() in ("http_proxy", "https_proxy", "all_proxy") for v in os.environ):
        attempts += [{"trust_env": True}, {"trust_env": False}]
    else:
        attempts += [{"trust_env": False}]
    system_proxy = windows_system_proxy()
    if system_proxy:
        attempts.append({"trust_env": False, "proxy": system_proxy})
    last: httpx.HTTPError | None = None
    for kw in attempts:
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=timeout, **kw) as client:
                return await client.get(url, headers=headers)
        except httpx.HTTPError as e:
            last = e
    assert last is not None
    raise last


# The header a conversation's id travels in. The name is OpenCode's (its Go
# plan requires it); other providers ignore a header they do not know.
SESSION_HEADER = "x-opencode-session"

# Wire protocols supported on providers (ADR 0115).
API_PROTOCOLS = ("chat_completions", "responses", "anthropic")
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_DEFAULT_MAX_TOKENS = 8192


def resolve_api_protocol(model: dict) -> str:
    raw = str(model.get("api_protocol") or "").strip().lower()
    return raw if raw in API_PROTOCOLS else "chat_completions"


def build_endpoint_url(base_url: str, protocol: str) -> str:
    """Resolve the streaming endpoint from a provider's base URL (ADR 0115).

    Bare hosts (no path segment) get `/v1/responses` or `/v1/messages` so
    Anthropic SDK-style base URLs like `https://api.anthropic.com` work as-is.
    """
    base = base_url.strip().rstrip("/")
    suffix = _PROTOCOLS[protocol].suffix
    if base.endswith(suffix):
        return base
    if protocol != "chat_completions" and not urlsplit(base).path.rstrip("/"):
        return f"{base}/v1{suffix}"
    return base + suffix


def strict_ssl_context() -> ssl.SSLContext:
    """The TLS context for model calls: re-enable detection of an unexpected
    EOF from the peer.

    OpenSSL 3 turns `UNEXPECTED_EOF_WHILE_READING` off by default in
    `create_default_context()`, so when the proxy or the upstream drops a TLS
    connection mid-call, the handshake does not always raise — the call can
    instead fail later with an opaque `ConnectError` or hang until the stream
    times out. Turning the option back on makes the disconnect surface right
    away as `ssl.SSLEOFError`, which `chat()` converts into a retryable
    `LLMError` (like any other network error)."""
    if os.environ.get("SSL_CERT_FILE"):
        ctx = ssl.create_default_context(cafile=os.environ["SSL_CERT_FILE"])
    elif os.environ.get("SSL_CERT_DIR"):
        ctx = ssl.create_default_context(capath=os.environ["SSL_CERT_DIR"])
    else:
        ctx = ssl.create_default_context(cafile=certifi.where())
    if hasattr(ssl, "OP_IGNORE_UNEXPECTED_EOF"):
        ctx.options &= ~ssl.OP_IGNORE_UNEXPECTED_EOF
    return ctx


def make_http_client() -> httpx.AsyncClient:
    """The client a model call goes out on: keepalive connections are not
    pooled, so every call opens its tunnel through the proxy exit that is
    current now (the panel host's proxy switches exits from time to time, and
    a pooled tunnel is a corpse waiting to be reused). A proxy environment
    variable httpx cannot parse (`ALL_PROXY=socks://…`, which the proxy tool
    exports but httpx only accepts as socks5://) would otherwise make every
    client — and with it the whole service — fail to start: go out without
    the environment's proxies instead."""
    ssl_context = strict_ssl_context()
    try:
        return httpx.AsyncClient(limits=httpx.Limits(max_keepalive_connections=0),
                                 verify=ssl_context)
    except ValueError:
        return httpx.AsyncClient(limits=httpx.Limits(max_keepalive_connections=0),
                                 verify=ssl_context, trust_env=False)


class LLMError(Exception):
    """One failed model call.

    `timeout` tells the two kinds apart: the model was still thinking when a
    deadline passed, or something else broke. A turn that only ever timed out
    still records its wait in the delivery flow (ADR 0100).

    `status` is the HTTP status the provider answered with, when there was one:
    a 4xx/5xx is the provider's verdict on this call and is not retried on the
    same model (ADR 0102 revision). A timeout, a network error, an empty reply
    or an error inside the stream carries no status and stays retryable.

    `pool` marks a connection-pool exhaustion (httpx.PoolTimeout): the client
    never granted a connection at all. The caller asks the client's owner to
    rebuild it, because a wedged pool never clears by itself."""

    def __init__(self, message: str, *, timeout: bool = False, status: int | None = None,
                 pool: bool = False):
        super().__init__(message)
        self.timeout = timeout
        self.status = status
        self.pool = pool


def resolve_api_key(model: dict) -> str:
    if model.get("api_key"):
        return model["api_key"]
    env = model.get("api_key_env")
    return os.environ.get(env, "") if env else ""


def effort_body(model: dict) -> dict[str, Any] | None:
    """The thinking-strength field for this model: {"<param>": <typed value>}.

    The panel stores both as strings; true/false become JSON booleans and whole
    numbers become integers, so `enable_thinking: false` and
    `reasoning_budget: 0` reach the provider in the shape it expects. No
    parameter (or an empty value) means the field is not sent at all.
    """
    param = (model.get("effort_param") or "").strip()
    value = model.get("effort_value")
    if not param or value in (None, ""):
        return None
    text = str(value).strip()
    if text.lower() == "true":
        return {param: True}
    if text.lower() == "false":
        return {param: False}
    if text.lstrip("-").isdigit():
        return {param: int(text)}
    return {param: text}


def estimate_tokens(text: str) -> int:
    """Rough token estimate: ~4 ASCII chars per token, ~1 token per non-ASCII char."""
    if not text:
        return 0
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    return ascii_chars // 4 + (len(text) - ascii_chars) + 1


def _text_of(content: Any) -> str:
    """The text of a message's content: a string, or the text parts of a list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def estimate_message_tokens(messages: list[dict], images: Any = None, vision: bool = False) -> int:
    """Rough token count of a history. The images a message carries (`_images`)
    count as what the model will get (ADR 0053): the image itself, the OpenAI
    way, when `vision` is set and the turn's image switch is on; a placeholder
    line otherwise. `images` is the turn's `attachments.TurnImages`."""
    total = 0
    for m in messages:
        total += 4 + estimate_tokens(_text_of(m.get("content")))
        total += estimate_tokens(m.get("reasoning_content") or "")
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function", {})
            total += 8 + estimate_tokens(fn.get("name", "")) + estimate_tokens(fn.get("arguments", ""))
        for image_id in m.get("_images") or []:
            total += images.tokens(image_id, vision) if images is not None else 25
    return total


def _json_object_text(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def wire_messages(messages: list[dict], model: dict | int, images: Any = None) -> list[dict]:
    """Strip private keys before sending.

    `reasoning_content` is only replayed to the model that produced it: some
    providers require it back on tool-call turns, others reject unknown fields.

    A tool call whose arguments are not a JSON object (a model that wrote
    broken JSON, or an empty string for "no arguments") goes out as `{}`.
    Such a call never ran (its tool result says why), but providers that
    validate the history (vLLM-style servers) refuse the whole request with
    HTTP 400 on it, and since every later turn replays it, the conversation
    would be stuck for good. The stored history keeps what the model wrote.

    Images (ADR 0053): a message carries its images as `_images`, a list of
    ids, and nothing else in the history changes with them. Here they are
    expanded for the model at hand. With the turn's image switch on and a
    vision model, a user message's content becomes text followed by the
    images, each after a line `[image #<id> WxH]` naming it; a tool message cannot hold images, so it says where they are and
    one user message after the run of tool results carries them. Any other
    model, or the switch off, gets a placeholder line per image instead.
    `images` is the turn's `attachments.TurnImages`; None means no images
    can be shown, only placeholders.
    """
    from . import attachments  # images only; keeps this module's imports light

    model_id = model["id"] if isinstance(model, dict) else model
    vision = images is not None and images.sees(model if isinstance(model, dict) else None)
    out: list[dict] = []
    call_names: dict[str, str] = {}
    pending: list[tuple[str, list[str]]] = []  # tool images waiting for the end of the tool results

    def placeholder(image_id: str) -> str:
        if images is None:  # no turn: just say an image was there
            return attachments.placeholder(image_id)
        return images.placeholder(image_id, vision)

    def captioned(parts: list[dict], image_id: str) -> None:
        # The caption stays even when the file has gone: the text sent never
        # depends on the file, so the prompt cache holds (view_image says it is gone).
        parts.append({"type": "text", "text": images.label(image_id)})
        url = images.data_url(image_id)
        if url:
            parts.append({"type": "image_url", "image_url": {"url": url}})

    def flush() -> None:
        parts: list[dict] = []
        for name, ids in pending:
            parts.append({"type": "text", "text": f"Images returned by the tool {name}:"})
            for image_id in ids:
                captioned(parts, image_id)
        pending.clear()
        if parts:
            out.append({"role": "user", "content": parts})

    for m in messages:
        if m.get("role") != "tool" and pending:
            flush()
        w = {k: v for k, v in m.items() if not k.startswith("_")}
        if "reasoning_content" in w and m.get("_model_id") != model_id:
            del w["reasoning_content"]
        if w.get("tool_calls"):
            calls = []
            for tc in w["tool_calls"]:
                fn = tc.get("function") or {}
                if not _json_object_text(fn.get("arguments")):
                    tc = {**tc, "function": {**fn, "arguments": "{}"}}
                calls.append(tc)
                call_names[tc.get("id", "")] = fn.get("name", "")
            w["tool_calls"] = calls
        ids = [i for i in (m.get("_images") or []) if isinstance(i, str)]
        if ids:
            text = _text_of(w.get("content"))
            if w.get("role") == "user" and vision:
                # each image is named by a caption before it, so the model
                # knows its id for view_image (ADR 0053)
                parts = [{"type": "text", "text": text}] if text else []
                for image_id in ids:
                    captioned(parts, image_id)
                w["content"] = parts
            elif w.get("role") == "tool" and vision:
                lines = [images.placeholder(i, True) for i in ids]
                w["content"] = "\n".join([text, *lines]) if text else "\n".join(lines)
                pending.append((call_names.get(m.get("tool_call_id", ""), "tool"), ids))
            else:
                lines = [placeholder(i) for i in ids]
                w["content"] = "\n".join([text, *lines]) if text else "\n".join(lines)
        out.append(w)
    if pending:
        flush()
    return out


def _request_headers(model: dict, session_id: str | None, *, anthropic: bool = False) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"mrouteagent/{__version__}",
        SESSION_HEADER: session_id or f"mrouteagent-{uuid.uuid4().hex}",
    }
    key = resolve_api_key(model)
    if anthropic:
        headers["anthropic-version"] = ANTHROPIC_VERSION
        if key:
            headers["x-api-key"] = key
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _system_text(wire: list[dict]) -> str:
    return "\n\n".join(t for m in wire if m.get("role") == "system" and (t := _text_of(m.get("content"))))


def _build_chat_request(
    model: dict, wire: list[dict], tools: list[dict] | None,
    *, tool_choice: str | None, max_tokens: int | None, session_id: str | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    body: dict[str, Any] = {
        "model": model["model"],
        "messages": wire,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if tools:
        body["tools"] = tools
        if tool_choice:
            body["tool_choice"] = tool_choice
    limit = max_tokens or model.get("max_output_tokens")
    if limit:
        body["max_tokens"] = int(limit)
    extra = effort_body(model)
    if extra:
        body.update(extra)
    return body, _request_headers(model, session_id)


def _responses_user_parts(content: Any) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return [{"type": "input_text", "text": content or ""}]
    parts: list[dict[str, Any]] = []
    for p in content:
        if p.get("type") == "text" and p.get("text"):
            parts.append({"type": "input_text", "text": p["text"]})
        elif p.get("type") == "image_url" and (url := (p.get("image_url") or {}).get("url")):
            parts.append({"type": "input_image", "image_url": url})
    return parts or [{"type": "input_text", "text": ""}]


def _build_responses_request(
    model: dict, wire: list[dict], tools: list[dict] | None,
    *, tool_choice: str | None, max_tokens: int | None, session_id: str | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    input_items: list[dict[str, Any]] = []
    for m in wire:
        role, content = m.get("role"), m.get("content")
        if role == "user":
            input_items.append({"type": "message", "role": "user", "content": _responses_user_parts(content)})
        elif role == "assistant":
            if text := _text_of(content):
                input_items.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
            for idx, tc in enumerate(m.get("tool_calls") or []):
                fn = tc["function"]
                input_items.append({
                    "type": "function_call",
                    "call_id": tc.get("id") or f"call_{idx}",
                    "name": fn.get("name") or "",
                    "arguments": fn.get("arguments") or "{}",
                })
        elif role == "tool":
            input_items.append({"type": "function_call_output", "call_id": m.get("tool_call_id") or "", "output": _text_of(content)})

    body: dict[str, Any] = {"model": model["model"], "input": input_items, "stream": True, "store": False}
    if sys_text := _system_text(wire):
        body["instructions"] = sys_text
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "name": fn["name"],
                **({"description": fn["description"]} if fn.get("description") else {}),
                "parameters": fn.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in tools if t.get("type") == "function" and (fn := t["function"])
        ]
        if tool_choice:
            body["tool_choice"] = tool_choice
    if limit := (max_tokens or model.get("max_output_tokens")):
        body["max_output_tokens"] = int(limit)

    param, val = (model.get("effort_param") or "").strip(), (model.get("effort_value") or "").strip()
    if param in ("reasoning_effort", "reasoning") and val:
        body["reasoning"] = {"effort": val}
    elif extra := effort_body(model):
        body.update(extra)
    return body, _request_headers(model, session_id)


def _anthropic_image_block(url: str) -> dict[str, Any]:
    if url.startswith("data:"):
        header, _, payload = url[5:].partition(",")
        if ";base64" in header and payload:
            media_type = header.split(";", 1)[0].strip() or "image/png"
            return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": payload}}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _anthropic_user_blocks(content: Any) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return [{"type": "text", "text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    for p in content:
        if p.get("type") == "text" and p.get("text"):
            blocks.append({"type": "text", "text": p["text"]})
        elif p.get("type") == "image_url" and (url := (p.get("image_url") or {}).get("url")):
            blocks.append(_anthropic_image_block(url))
    return blocks


def _build_anthropic_request(
    model: dict, wire: list[dict], tools: list[dict] | None,
    *, tool_choice: str | None, max_tokens: int | None, session_id: str | None,
) -> tuple[dict[str, Any], dict[str, str]]:
    out_msgs: list[dict[str, Any]] = []

    def push(role: str, blocks: list[dict[str, Any]]) -> None:
        if not blocks:
            return
        # Anthropic requires strict user/assistant alternation; merge consecutive same-role turns.
        if out_msgs and out_msgs[-1]["role"] == role:
            out_msgs[-1]["content"].extend(blocks)
        else:
            out_msgs.append({"role": role, "content": list(blocks)})

    for m in wire:
        role, content = m.get("role"), m.get("content")
        if role == "user":
            push("user", _anthropic_user_blocks(content))
        elif role == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id") or "", "content": _text_of(content)}])
        elif role == "assistant":
            blocks = [{"type": "text", "text": text}] if (text := _text_of(content)) else []
            for idx, tc in enumerate(m.get("tool_calls") or []):
                fn = tc["function"]
                try:
                    parsed = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    parsed = {}
                blocks.append({
                    "type": "tool_use",
                    "id": tc.get("id") or f"toolu_{idx}",
                    "name": fn.get("name") or "",
                    "input": parsed if isinstance(parsed, dict) else {},
                })
            push("assistant", blocks)

    limit = int(max_tokens or model.get("max_output_tokens") or ANTHROPIC_DEFAULT_MAX_TOKENS)
    body: dict[str, Any] = {"model": model["model"], "messages": out_msgs, "max_tokens": limit, "stream": True}
    if sys_text := _system_text(wire):
        body["system"] = sys_text
    if tools and tool_choice != "none":
        body["tools"] = [
            {
                "name": fn["name"],
                "description": fn.get("description") or "",
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in tools if t.get("type") == "function" and (fn := t["function"])
        ]
        if tool_choice in ("auto", "required"):
            body["tool_choice"] = {"type": "any" if tool_choice == "required" else "auto"}

    param = (model.get("effort_param") or "").strip()
    if (extra := effort_body(model)) and param in ("reasoning_budget", "enable_thinking"):
        budget = (int(extra[param]) if param == "reasoning_budget"
                  else (min(4096, max(1024, body["max_tokens"] // 2)) if extra[param] else 0))
        body["thinking"] = {"type": "enabled", "budget_tokens": budget} if budget > 0 else {"type": "disabled"}
        if budget > 0 and body["max_tokens"] <= budget:
            body["max_tokens"] = budget + 4096
    return body, _request_headers(model, session_id, anthropic=True)


@dataclass
class _StreamState:
    on_delta: Callable[[str, str], None] | None = None
    content: list[str] = field(default_factory=list)
    reasoning: list[str] = field(default_factory=list)
    calls: dict[int, dict] = field(default_factory=dict)
    usage: dict[str, Any] | None = None
    finish_reason: str | None = None
    response_id: str = ""
    first_token: float | None = None
    item_indices: dict[str, int] = field(default_factory=dict)  # Responses: item_id -> output_index
    anth_usage: dict[str, int] = field(default_factory=lambda: {"in": 0, "out": 0, "create": 0, "read": 0})

    def touch(self) -> None:
        if self.first_token is None:
            self.first_token = time.monotonic()

    def emit(self, kind: str, delta: str) -> None:
        if not delta:
            return
        self.touch()
        (self.content if kind == "content" else self.reasoning).append(delta)
        if self.on_delta:
            self.on_delta(kind, delta)

    def slot(self, index: int | None, item_id: str | None = None) -> dict:
        if index is None and item_id and item_id in self.item_indices:
            index = self.item_indices[item_id]
        if index is None:
            index = len(self.calls)
        if item_id:
            self.item_indices[item_id] = index
        return self.calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})


def _feed_chat_chunk(st: _StreamState, chunk: dict, _event: str) -> None:
    if chunk.get("error"):
        raise LLMError(f"error in stream: {json.dumps(chunk['error'], ensure_ascii=False)[:500]}")
    if chunk.get("usage"):
        st.usage = chunk["usage"]
    if not st.response_id and isinstance(chunk.get("id"), str):
        st.response_id = chunk["id"]
    for choice in chunk.get("choices") or []:
        if choice.get("finish_reason"):
            st.finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        st.emit("content", delta.get("content") or "")
        st.emit("reasoning", delta.get("reasoning_content") or "")
        for tc in delta.get("tool_calls") or []:
            st.touch()
            slot = st.slot(tc.get("index", 0))
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            slot["function"]["name"] += fn.get("name") or ""
            slot["function"]["arguments"] += fn.get("arguments") or ""


def _feed_responses_chunk(st: _StreamState, chunk: dict, event: str) -> None:
    ev = chunk.get("type") or event
    if ev in ("error", "response.failed"):
        err = chunk.get("error") or (chunk.get("response") or {}).get("error") or chunk
        raise LLMError(f"error in stream: {json.dumps(err, ensure_ascii=False)[:500]}")
    if ev in ("response.created", "response.in_progress"):
        rid = (chunk.get("response") or {}).get("id")
        if not st.response_id and isinstance(rid, str):
            st.response_id = rid
    elif ev == "response.output_text.delta":
        st.emit("content", chunk.get("delta") or "")
    elif ev in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta", "response.reasoning.delta"):
        st.emit("reasoning", chunk.get("delta") or "")
    elif ev in ("response.output_item.added", "response.output_item.done"):
        item = chunk.get("item") or {}
        if item.get("type") == "function_call":
            st.touch()
            slot = st.slot(chunk.get("output_index"), item.get("id"))
            slot["id"] = slot["id"] or item.get("call_id") or item.get("id") or ""
            slot["function"]["name"] = slot["function"]["name"] or item.get("name") or ""
            slot["function"]["arguments"] = slot["function"]["arguments"] or item.get("arguments") or ""
        elif ev == "response.output_item.done" and item.get("type") == "message" and not st.content:
            for blk in item.get("content") or []:
                if blk.get("type") in ("output_text", "text") and blk.get("text"):
                    st.emit("content", blk["text"])
    elif ev == "response.function_call_arguments.delta" and chunk.get("delta"):
        st.touch()
        st.slot(chunk.get("output_index"), chunk.get("item_id"))["function"]["arguments"] += chunk["delta"]
    elif ev == "response.function_call_arguments.done":
        slot = st.slot(chunk.get("output_index"), chunk.get("item_id"))
        slot["function"]["name"] = slot["function"]["name"] or chunk.get("name") or ""
        slot["function"]["arguments"] = slot["function"]["arguments"] or chunk.get("arguments") or ""
    elif ev in ("response.completed", "response.incomplete"):
        resp_obj = chunk.get("response") or {}
        if not st.response_id and isinstance(resp_obj.get("id"), str):
            st.response_id = resp_obj["id"]
        if u := resp_obj.get("usage"):
            pin, pout = int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
            cached = int((u.get("input_tokens_details") or {}).get("cached_tokens") or 0)
            st.usage = {
                "prompt_tokens": pin, "completion_tokens": pout,
                "total_tokens": int(u.get("total_tokens") or (pin + pout)),
                "prompt_tokens_details": {"cached_tokens": cached},
            }
        if ev == "response.incomplete":
            reason = (resp_obj.get("incomplete_details") or {}).get("reason") or "length"
            st.finish_reason = "length" if reason == "max_output_tokens" else reason
        else:
            st.finish_reason = "tool_calls" if any(c["function"]["name"] for c in st.calls.values()) else "stop"


def _feed_anthropic_chunk(st: _StreamState, chunk: dict, event: str) -> None:
    ev = chunk.get("type") or event
    if ev == "error" or chunk.get("error"):
        raise LLMError(f"error in stream: {json.dumps(chunk.get('error') or chunk, ensure_ascii=False)[:500]}")
    if ev == "message_start":
        msg = chunk.get("message") or {}
        if not st.response_id and isinstance(msg.get("id"), str):
            st.response_id = msg["id"]
        _update_anth_usage(st, msg.get("usage"))
    elif ev == "content_block_start":
        idx, blk = int(chunk.get("index", len(st.calls))), chunk.get("content_block") or {}
        btype = blk.get("type")
        if btype == "tool_use":
            st.touch()
            slot = st.slot(idx)
            slot["id"], slot["function"]["name"] = blk.get("id") or "", blk.get("name") or ""
            if isinstance(blk.get("input"), dict) and blk["input"]:
                slot["function"]["arguments"] = json.dumps(blk["input"], ensure_ascii=False)
        elif btype == "text":
            st.emit("content", blk.get("text") or "")
        elif btype == "thinking":
            st.emit("reasoning", blk.get("thinking") or "")
    elif ev == "content_block_delta":
        idx, delta = int(chunk.get("index", 0)), chunk.get("delta") or {}
        dtype = delta.get("type")
        if dtype == "text_delta":
            st.emit("content", delta.get("text") or "")
        elif dtype == "thinking_delta":
            st.emit("reasoning", delta.get("thinking") or "")
        elif dtype == "input_json_delta" and delta.get("partial_json"):
            st.touch()
            st.slot(idx)["function"]["arguments"] += delta["partial_json"]
    elif ev == "content_block_stop":
        idx = int(chunk.get("index", -1))
        if idx in st.calls and not st.calls[idx]["function"]["arguments"]:
            st.calls[idx]["function"]["arguments"] = "{}"
    elif ev == "message_delta":
        if sr := (chunk.get("delta") or {}).get("stop_reason"):
            st.finish_reason = {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length"}.get(sr, sr)
        _update_anth_usage(st, chunk.get("usage"))


def _update_anth_usage(st: _StreamState, u: dict | None) -> None:
    if not u:
        return
    for dst, src in (("out", "output_tokens"), ("in", "input_tokens"),
                     ("create", "cache_creation_input_tokens"), ("read", "cache_read_input_tokens")):
        if u.get(src) is not None:
            st.anth_usage[dst] = int(u[src])


def _finalize_anthropic(st: _StreamState) -> None:
    au = st.anth_usage
    total_in = au["in"] + au["create"] + au["read"]
    if total_in or au["out"]:
        st.usage = {
            "prompt_tokens": total_in, "completion_tokens": au["out"],
            "total_tokens": total_in + au["out"],
            "prompt_tokens_details": {"cached_tokens": au["read"]},
            **({"cache_creation_input_tokens": au["create"]} if au["create"] else {}),
        }


class _Protocol(NamedTuple):
    suffix: str
    build: Callable[..., tuple[dict[str, Any], dict[str, str]]]
    feed: Callable[[_StreamState, dict, str], None]
    finalize: Callable[[_StreamState], None] | None = None


_PROTOCOLS: dict[str, _Protocol] = {
    "chat_completions": _Protocol("/chat/completions", _build_chat_request, _feed_chat_chunk),
    "responses": _Protocol("/responses", _build_responses_request, _feed_responses_chunk),
    "anthropic": _Protocol("/messages", _build_anthropic_request, _feed_anthropic_chunk, _finalize_anthropic),
}


async def chat(
    model: dict,
    messages: list[dict],
    tools: list[dict] | None = None,
    *,
    idle_timeout: float = 10.0,
    first_token_timeout: float | None = None,
    tool_choice: str | None = None,
    max_tokens: int | None = None,
    client: httpx.AsyncClient | None = None,
    on_delta: Callable[[str, str], None] | None = None,
    session_id: str | None = None,
    images: Any = None,
) -> dict[str, Any]:
    """Run one streaming LLM call over Chat Completions, Responses, or Anthropic Messages (ADR 0115).

    `session_id` names the conversation the call belongs to. It goes out as a
    request header so a provider can route the calls of one conversation to the
    same place and reuse its prompt cache; OpenCode Go refuses a request
    without it (MissingSessionID). A call that belongs to no conversation
    (the panel's model test) gets an id of its own.

    `images` is the turn's `attachments.TurnImages`: how the images the
    history carries are sent to this model (see `wire_messages`).

    Returns {"message": assistant message, "usage": {...} | None, "finish_reason": str | None}.
    """
    protocol = resolve_api_protocol(model)
    codec = _PROTOCOLS[protocol]
    wire = wire_messages(messages, model, images)
    body, headers = codec.build(
        model, wire, tools, tool_choice=tool_choice, max_tokens=max_tokens, session_id=session_id,
    )
    url = build_endpoint_url(model["base_url"], protocol)

    # Two different waits: a model may think for a long time before its first
    # token (large prompts, reasoning models, cold local models), but once it
    # is producing output a long silence means the stream is dead. Total
    # generation time is unbounded.
    first_timeout = float(first_token_timeout or idle_timeout)
    timeout = httpx.Timeout(connect=min(first_timeout, 30.0), read=first_timeout, write=30.0, pool=30.0)

    st = _StreamState(on_delta=on_delta)
    started = time.monotonic()
    current_event = ""

    own_client = client is None
    if own_client:
        client = make_http_client()
    try:
        async with client.stream("POST", url, json=body, headers=headers, timeout=timeout) as resp:
            if resp.status_code != 200:
                text = (await resp.aread()).decode("utf-8", "replace")
                raise LLMError(f"HTTP {resp.status_code}: {text[:500]}", status=resp.status_code)
            lines = resp.aiter_lines().__aiter__()
            while True:
                budget = (first_timeout - (time.monotonic() - started)) if st.first_token is None else idle_timeout
                try:
                    line = await asyncio.wait_for(lines.__anext__(), max(budget, 0.001))
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    if st.first_token is None:
                        raise LLMError(f"no first token within {first_timeout:g}s", timeout=True) from None
                    raise LLMError(f"stream went silent for {idle_timeout:g}s", timeout=True) from None
                if line.startswith("event:"):
                    current_event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                codec.feed(st, chunk, current_event)
    except httpx.TimeoutException as e:
        if isinstance(e, httpx.PoolTimeout):
            # No connection was ever granted: the pool itself is wedged (this
            # is not a slow provider). Retryable, and the caller rebuilds the
            # client so the next attempt starts on a fresh pool.
            raise LLMError("connection pool exhausted (httpx.PoolTimeout)", timeout=True, pool=True) from e
        raise LLMError(f"no response within {first_timeout:g}s ({type(e).__name__})", timeout=True) from e
    except (httpx.HTTPError, ssl.SSLError, OSError) as e:
        # httpcore maps TLS failures into httpx.ConnectError/ReadError, but a
        # bare ssl.SSLError (or an OSError escaped from the transport) must
        # not break out of chat() as an unhandled exception: the agent retries
        # only LLMError, so anything else would kill the turn with no retry and
        # no failover.
        raise LLMError(f"network error: {type(e).__name__}: {e}") from e
    finally:
        if own_client:
            await client.aclose()

    if codec.finalize:
        codec.finalize(st)

    tool_calls = [st.calls[i] for i in sorted(st.calls) if st.calls[i]["function"]["name"]]
    for n, tc in enumerate(tool_calls):
        if not tc["id"]:
            tc["id"] = f"call_{n}"
    text = "".join(st.content)
    if not text.strip() and not tool_calls:
        raise LLMError("empty response: no content and no tool calls")

    message: dict[str, Any] = {"role": "assistant", "content": text, "_model_id": model["id"]}
    if st.reasoning:
        message["reasoning_content"] = "".join(st.reasoning)
    if tool_calls:
        message["tool_calls"] = tool_calls
    ended = time.monotonic()
    total_ms = (ended - started) * 1000
    gen_ms = (ended - st.first_token) * 1000 if st.first_token is not None else 0.0
    # Output speed is output tokens over the time spent generating them, i.e.
    # from the first token on. A provider that sends the whole reply in one
    # burst leaves no usable generation time, so the whole call is used instead.
    basis_ms = gen_ms if gen_ms >= 200 else total_ms
    # A sub-millisecond basis truncates to 0, and 0 means "not timed" in the
    # stats (db.stats: only gen_ms > 0 counts toward the pace). The call did
    # finish, so floor it at 1 ms to keep it timed (test_stats 的偶发).
    basis_ms = max(basis_ms, 1.0)
    if st.usage and st.usage.get("completion_tokens"):
        out_tokens, estimated = int(st.usage["completion_tokens"]), False
    else:
        out_tokens = estimate_message_tokens([message]) - 4
        estimated = True
    timing = {
        "ttft_ms": int((st.first_token - started) * 1000) if st.first_token is not None else None,
        "gen_ms": int(basis_ms),
        "out_tokens": out_tokens,
        "tokens_per_s": round(out_tokens / (basis_ms / 1000), 1) if basis_ms > 0 else None,
        "estimated": estimated,  # the provider reported no usage; tokens were estimated from the text
    }
    return {"message": message, "usage": st.usage, "finish_reason": st.finish_reason, "timing": timing,
            "id": st.response_id}
