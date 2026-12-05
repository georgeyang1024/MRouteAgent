"""文件说明：模型导入的 Claude Code 解析器，读 ``~/.claude/settings.json`` 的 ``env``（ADR 0072）。
只有一个 Anthropic 格式的供应商：``ANTHROPIC_BASE_URL``（没设时是官方 API），密钥取
``ANTHROPIC_AUTH_TOKEN`` 或 ``ANTHROPIC_API_KEY``。模型是 env 里各角色指定的模型，加上顶层
``model``（是 ID 而不是别名时）。``apiKeyHelper`` 给的密钥要执行命令，一律不执行。
时间：2026-11-24
"""

from __future__ import annotations

import re
from pathlib import Path

from ..common import (ANTHROPIC, AgentConfig, Key, ModelEntry, ProviderEntry, ReadContext, config_dir, dedupe,
                      label_for, read_json)

ID = "claude-code"  # --agent 用的名字
NAME = "Claude Code"  # 给人看的名字

OFFICIAL = "https://api.anthropic.com"  # 没设 ANTHROPIC_BASE_URL 时的官方地址
ROLE_VAR = re.compile(r"ANTHROPIC_DEFAULT_([A-Z0-9]+)_MODEL")  # 各角色（OPUS、SONNET…）的模型变量
OTHER_VARS = ("ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
KEY_VARS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")  # 按这个顺序取密钥
# model 字段里可能写的别名，不是模型 ID。
ALIASES = {"default", "best", "opus", "sonnet", "haiku", "fable", "opusplan"}
SUFFIX = re.compile(r"\[[^\]]*\]$")  # "[1m]" 这类后缀是 Claude Code 的选项，不属于模型 ID


def model_id(value: object) -> str:
    """去掉后缀后的模型 ID；是别名或为空时返回 ""。"""
    text = SUFFIX.sub("", str(value or "").strip()).strip()
    return "" if text.lower() in ALIASES else text


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 Claude Code 配置；没有 settings.json 时返回 None，有但没配模型时注明 no_models。"""
    path = config_dir(ctx, home, "CLAUDE_CONFIG_DIR", ".claude") / "settings.json"
    if not path.is_file():
        return None
    data = read_json(path) or {}
    env = {k: v for k, v in (data.get("env") or {}).items() if isinstance(v, str)}

    models: list[ModelEntry] = []

    def add(value: object, label: object = "") -> None:
        """把一个变量指定的模型记下来。"""
        model = model_id(value)
        if model:
            models.append(ModelEntry(model=model, label=label_for(label, model)))

    add(env.get("ANTHROPIC_MODEL"))
    for var, value in env.items():
        if ROLE_VAR.fullmatch(var):
            add(value, env.get(var + "_NAME"))
    for var in OTHER_VARS:
        add(env.get(var))
    add(data.get("model"))
    if not models:
        return AgentConfig(files=[str(path)], providers=[], problems=["no_models"])

    key = Key()
    for var in KEY_VARS:
        if env.get(var, "").strip():
            key = Key(value=env[var].strip())
            break
    else:
        if str(data.get("apiKeyHelper") or "").strip():
            key = Key(problem="command")
        else:
            for var in KEY_VARS:
                value = ctx.getenv(var).strip()
                if value:
                    key = Key(value=value)
                    break
    base = (env.get("ANTHROPIC_BASE_URL") or "").strip() or OFFICIAL
    provider = ProviderEntry(name="", base_url=base, api_format=ANTHROPIC, key=key, models=dedupe(models))
    return AgentConfig(files=[str(path)], providers=[provider])
