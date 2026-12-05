"""文件说明：模型导入的 Codex 解析器，读 ``~/.codex/config.toml``（ADR 0072）。
模型是顶层的 ``model`` 和各 profile 的 ``model``，各自归到它的 ``model_provider`` 下（默认取
顶层的，再没有就是内置的 ``openai``）。``model_providers.<id>`` 里有 ``name``、``base_url``、
``env_key`` 和 ``wire_api``；内置供应商在那里没有条目。
时间：2026-11-24
"""

from __future__ import annotations

import sys
from pathlib import Path

from ..common import (CHAT, RESPONSES, AgentConfig, Key, ModelEntry, ProviderEntry, ReadContext, as_int,
                      config_dir, dedupe, env_key, read_json)

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - 只在 3.10 上走这里，标准库还没有 tomllib
    import tomli as tomllib

ID = "codex"  # --agent 用的名字
NAME = "Codex"  # 给人看的名字

# 内置的本地供应商：model_providers 里没有条目，地址固定。
BUILTIN = {
    "ollama": ("Ollama", "http://localhost:11434/v1"),
    "oss": ("Ollama", "http://localhost:11434/v1"),
    "lmstudio": ("LM Studio", "http://localhost:1234/v1"),
}


def openai_key(codex_dir: Path, ctx: ReadContext) -> Key:
    """内置 OpenAI 供应商的密钥：``codex login`` 存下的 API key，否则取 OPENAI_API_KEY。

    用 ChatGPT 账号登录的没有密钥可给。"""
    try:
        auth = read_json(codex_dir / "auth.json")
    except (OSError, ValueError):
        auth = None
    if isinstance(auth, dict) and isinstance(auth.get("OPENAI_API_KEY"), str) and auth["OPENAI_API_KEY"].strip():
        return Key(value=auth["OPENAI_API_KEY"].strip())
    return env_key("OPENAI_API_KEY", ctx)


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 Codex 配置；没有 config.toml 时返回 None。"""
    codex_dir = config_dir(ctx, home, "CODEX_HOME", ".codex")
    path = codex_dir / "config.toml"
    if not path.is_file():
        return None
    data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    default_provider = str(data.get("model_provider") or "openai")
    uses: dict[str, list[ModelEntry]] = {}

    def add(section: dict) -> None:
        """把顶层或一个 profile 里的模型记到它的供应商下。"""
        model = str(section.get("model") or "").strip()
        if not model:
            return
        pid = str(section.get("model_provider") or default_provider)
        uses.setdefault(pid, []).append(ModelEntry(
            model=model,
            context_window=as_int(section.get("model_context_window") or data.get("model_context_window")),
            max_output_tokens=as_int(section.get("model_max_output_tokens") or data.get("model_max_output_tokens")),
        ))

    add(data)
    for profile in (data.get("profiles") or {}).values():
        if isinstance(profile, dict):
            add(profile)

    configured = data.get("model_providers") or {}
    providers: list[ProviderEntry] = []
    for pid, models in uses.items():
        conf = configured.get(pid)
        if isinstance(conf, dict):
            if str(conf.get("experimental_bearer_token") or "").strip():
                key = Key(value=str(conf["experimental_bearer_token"]).strip())
            elif str(conf.get("env_key") or "").strip():
                key = env_key(str(conf["env_key"]).strip(), ctx)
            else:
                key = Key()
            providers.append(ProviderEntry(
                name=str(conf.get("name") or pid), base_url=str(conf.get("base_url") or "").strip(),
                api_format=RESPONSES if conf.get("wire_api") == "responses" else CHAT, key=key,
                models=dedupe(models),
            ))
        elif pid == "openai":
            base = (ctx.getenv("OPENAI_BASE_URL") if ctx.local else "") or "https://api.openai.com/v1"
            providers.append(ProviderEntry(name="OpenAI", base_url=base, api_format=RESPONSES,
                                           key=openai_key(codex_dir, ctx), models=dedupe(models)))
        elif pid in BUILTIN:
            name, base = BUILTIN[pid]
            providers.append(ProviderEntry(name=name, base_url=base, api_format=CHAT, key=Key(),
                                           models=dedupe(models)))
        else:  # 配置里引用了但没有定义的供应商：没有地址，探测时记为暂不支持
            providers.append(ProviderEntry(name=pid, base_url="", api_format=CHAT, key=Key(),
                                           models=dedupe(models)))
    return AgentConfig(files=[str(path)], providers=providers)
