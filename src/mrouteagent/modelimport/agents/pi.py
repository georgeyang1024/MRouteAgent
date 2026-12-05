"""文件说明：模型导入的 pi 解析器，读 ``~/.pi/agent/models.json``（ADR 0072）。
``providers.<名字>`` 里有 ``baseUrl``、``api``、``apiKey`` 和 ``models`` 列表（``id``、``name``、
``contextWindow``、``maxTokens``、``input``）。``apiKey`` 可以是密钥原文、存密钥的环境变量名，
或 ``!命令``；命令一律不执行。
时间：2026-11-24
"""

from __future__ import annotations

from pathlib import Path

from ..common import (ANTHROPIC, CHAT, ENV_NAME, GEMINI, OTHER, RESPONSES, AgentConfig, Key, ModelEntry,
                      ProviderEntry, ReadContext, as_int, config_dir, dedupe, label_for, read_json)

ID = "pi"  # --agent 用的名字
NAME = "pi"  # 给人看的名字

# pi 的 api 字段到 API 格式的对应；google-* 归为 Gemini，不写按 Chat。

FORMATS = {
    "openai-completions": CHAT,
    "openai-responses": RESPONSES,
    "openai-codex-responses": RESPONSES,
    "azure-openai-responses": RESPONSES,
    "anthropic-messages": ANTHROPIC,
}


def api_format(api: str) -> str:
    """pi 的 api 字段对应的 API 格式。"""
    if not api:
        return CHAT
    if api in FORMATS:
        return FORMATS[api]
    return GEMINI if api.startswith("google") else OTHER


def pi_key(raw: str, ctx: ReadContext) -> Key:
    """按 pi 的规则解析 apiKey：``!`` 开头是命令（不执行），像变量名的先查环境变量，其余是原文。"""
    raw = (raw or "").strip()
    if not raw:
        return Key()
    if raw.startswith("!"):
        return Key(problem="command")
    if ENV_NAME.fullmatch(raw):
        value = ctx.getenv(raw).strip()
        return Key(value=value) if value else Key(env=raw)
    return Key(value=raw)


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 pi 配置；没有配置文件时返回 None。"""
    path = config_dir(ctx, home, "PI_CODING_AGENT_DIR", ".pi/agent") / "models.json"
    if not path.is_file():
        return None
    data = read_json(path)
    providers: list[ProviderEntry] = []
    for name, p in ((data or {}).get("providers") or {}).items():
        if not isinstance(p, dict):
            continue
        models: list[ModelEntry] = []
        for m in p.get("models") or []:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            model = str(m["id"]).strip()
            inputs = m.get("input")
            models.append(ModelEntry(
                model=model, label=label_for(m.get("name"), model),
                context_window=as_int(m.get("contextWindow")), max_output_tokens=as_int(m.get("maxTokens")),
                vision=("image" in inputs) if isinstance(inputs, list) else None,
            ))
        if not models:  # 只改了内置供应商的地址，没有自己的模型可导入
            continue
        providers.append(ProviderEntry(
            name=str(name), base_url=str(p.get("baseUrl") or "").strip(),
            api_format=api_format(str(p.get("api") or "")), key=pi_key(str(p.get("apiKey") or ""), ctx),
            models=dedupe(models),
        ))
    return AgentConfig(files=[str(path)], providers=providers)
