"""文件说明：模型导入的 magpie 解析器，读 ``~/.config/magpie/providers.json`` 里的上游供应商（ADR 0072）。
magpie 是网关加配置管理器，不是 agent。导入的是它保存的每个上游供应商，不经它的网关：
``providers[]`` 里有 ``name``、``key``、每种 API 格式各一个地址（``chat``、``responses``、
``anthropic``、``gemini``），以及 ``models``（人挑出来要用的模型）。
时间：2026-11-24
"""

from __future__ import annotations

import os
from pathlib import Path

from ..common import (ANTHROPIC, CHAT, GEMINI, RESPONSES, AgentConfig, Key, ModelEntry, ProviderEntry, ReadContext,
                      as_int, dedupe, label_for, read_json)

ID = "magpie"  # --agent 用的名字
NAME = "magpie"  # 给人看的名字

ORDER = (RESPONSES, ANTHROPIC, GEMINI)  # 没有 chat 地址时按这个顺序探测其它地址


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 magpie 上游供应商；没有 providers.json 时返回 None。"""
    config = home / ".config"
    if ctx.local and os.environ.get("XDG_CONFIG_HOME"):
        config = Path(os.environ["XDG_CONFIG_HOME"])
    path = config / "magpie" / "providers.json"
    if not path.is_file():
        return None
    data = read_json(path) or {}
    providers: list[ProviderEntry] = []
    for p in data.get("providers") or []:
        if not isinstance(p, dict):
            continue
        models: list[ModelEntry] = []
        for m in p.get("models") or []:
            if isinstance(m, str) and m.strip():
                models.append(ModelEntry(model=m.strip()))
            elif isinstance(m, dict) and m.get("id"):
                model = str(m["id"]).strip()
                models.append(ModelEntry(model=model, label=label_for(m.get("name"), model),
                                         context_window=as_int(m.get("window") or m.get("context_window")),
                                         max_output_tokens=as_int(m.get("max_output_tokens"))))
        if not models:
            continue
        urls = [(fmt, str(p.get(fmt) or "").strip()) for fmt in (CHAT, *ORDER)]
        urls = [(fmt, url) for fmt, url in urls if url]
        chat = [(fmt, url) for fmt, url in urls if fmt == CHAT]
        tried = chat or urls
        fmt, base = tried[0] if tried else (CHAT, "")
        key = str(p.get("key") or "").strip()
        providers.append(ProviderEntry(
            name=str(p.get("name") or p.get("id") or ""), base_url=base, api_format=fmt,
            key=Key(value=key) if key else Key(), models=dedupe(models),
            alt_urls=[] if chat else urls[1:],
        ))
    return AgentConfig(files=[str(path)], providers=providers)
