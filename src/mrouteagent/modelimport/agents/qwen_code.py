"""文件说明：模型导入的 Qwen Code 解析器，读 ``~/.qwen/settings.json``（ADR 0072）。
``modelProviders.<格式>`` 逐个列出模型，每个带自己的 ``baseUrl`` 和 ``envKey``；密钥在同一文件的
``env``、``~/.qwen/.env`` 或进程环境里。地址和密钥都相同的模型归成一个供应商。旧版的单模型
写法（``security.auth.selectedType`` 为 ``openai``，加上 ``model.name`` 和 ``model.baseUrl``）也认。
时间：2026-11-24
"""

from __future__ import annotations

from pathlib import Path

from ..common import (ANTHROPIC, CHAT, GEMINI, OTHER, AgentConfig, Key, ModelEntry, ProviderEntry, ReadContext,
                      as_int, dedupe, env_key, label_for, read_dotenv, read_json)

ID = "qwen-code"  # --agent 用的名字
NAME = "Qwen Code"  # 给人看的名字

# modelProviders 的键到 API 格式的对应。

FORMATS = {"openai": CHAT, "anthropic": ANTHROPIC, "gemini": GEMINI, "vertex-ai": GEMINI}


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 Qwen Code 配置；没有 settings.json 时返回 None。"""
    path = home / ".qwen" / "settings.json"
    if not path.is_file():
        return None
    data = read_json(path) or {}
    env = {k: v for k, v in (data.get("env") or {}).items() if isinstance(v, str)}
    dotenv = read_dotenv(home / ".qwen" / ".env")

    def key_of(item: dict, default_var: str) -> Key:
        """一个模型条目的密钥：先看 apiKey 原文，再按 envKey（缺省 default_var）去各处 env 里找。"""
        if str(item.get("apiKey") or "").strip():
            return Key(value=str(item["apiKey"]).strip())
        var = str(item.get("envKey") or default_var).strip()
        return env_key(var, ctx, env, dotenv) if var else Key()

    groups: dict[tuple, ProviderEntry] = {}

    def add(fmt: str, base: str, key: Key, model: ModelEntry) -> None:
        """把模型放进「格式 + 地址 + 密钥」相同的那一组。"""
        ident = (fmt, base.rstrip("/"), key.value or key.env or key.problem)
        if ident not in groups:
            groups[ident] = ProviderEntry(name="", base_url=base, api_format=fmt, key=key, models=[])
        groups[ident].models.append(model)

    for fmt_name, items in (data.get("modelProviders") or {}).items():
        if not isinstance(items, list):
            continue
        fmt = FORMATS.get(str(fmt_name), OTHER)
        for item in items:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            model = str(item["id"]).strip()
            gen = item.get("generationConfig") if isinstance(item.get("generationConfig"), dict) else {}
            add(fmt, str(item.get("baseUrl") or "").strip(),
                key_of(item, "OPENAI_API_KEY" if fmt == CHAT else ""),
                ModelEntry(model=model, label=label_for(item.get("name"), model),
                           context_window=as_int(gen.get("contextWindowSize"))))

    # 旧版的单模型写法。新版里 model.name 只是从 modelProviders 里选中的那个，已经列过了，不重复加。
    auth = ((data.get("security") or {}).get("auth") or {}) if isinstance(data.get("security"), dict) else {}
    legacy = data.get("model") if isinstance(data.get("model"), dict) else {}
    listed = {m.model for p in groups.values() for m in p.models}
    if auth.get("selectedType") == "openai" and legacy.get("name") and legacy.get("baseUrl"):
        model = str(legacy["name"]).strip()
        if model not in listed:
            add(CHAT, str(legacy["baseUrl"]).strip(), key_of({}, "OPENAI_API_KEY"), ModelEntry(model=model))

    providers = []
    for p in groups.values():
        p.models = dedupe(p.models)
        providers.append(p)
    return AgentConfig(files=[str(path)], providers=providers)
