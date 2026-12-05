"""文件说明：模型导入的 opencode 解析器，读 ``~/.config/opencode/`` 下的 config.json、opencode.json、
opencode.jsonc 并依次合并（ADR 0072）。
``provider.<id>`` 里有 ``npm``（AI SDK 包名，决定 API 格式）、``name``、``options.baseURL``、
``options.apiKey`` 和 ``models.<id>``（``name``、``limit.context``、``limit.output``、``modalities.input``）。
值里可以写 ``{env:变量}`` 或 ``{file:路径}``。配置里没写密钥的供应商，可能在
``~/.local/share/opencode/auth.json`` 里有 ``opencode auth login`` 存下的密钥。
时间：2026-11-24
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..common import (ANTHROPIC, CHAT, GEMINI, OTHER, RESPONSES, AgentConfig, Key, ModelEntry, ProviderEntry,
                      ReadContext, as_int, dedupe, label_for, read_json)

ID = "opencode"  # --agent 用的名字
NAME = "opencode"  # 给人看的名字

FILES = ("config.json", "opencode.json", "opencode.jsonc")  # 按这个顺序合并，后面的覆盖前面的
# npm 包名到 API 格式的对应；不写 npm 按 Chat，认不出的包名记为 OTHER。
PACKAGES = {
    "@ai-sdk/openai-compatible": CHAT,
    "@ai-sdk/openai": RESPONSES,
    "@ai-sdk/anthropic": ANTHROPIC,
    "@ai-sdk/google": GEMINI,
}
ENV_REF = re.compile(r"\{env:([^}]+)\}")  # {env:变量}
FILE_REF = re.compile(r"\{file:([^}]+)\}")  # {file:路径}，相对路径相对配置目录


def base_dirs(home: Path, ctx: ReadContext) -> tuple[Path, Path]:
    """（配置目录, 数据目录）；只有本机主目录才认 XDG_CONFIG_HOME、XDG_DATA_HOME。"""
    config = home / ".config"
    data = home / ".local" / "share"
    if ctx.local:
        config = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else config
        data = Path(os.environ["XDG_DATA_HOME"]) if os.environ.get("XDG_DATA_HOME") else data
    return config / "opencode", data / "opencode"


def merge(into: dict, more: dict) -> None:
    """把 more 深合并进 into，同名的字典逐层合并，其余覆盖。"""
    for k, v in more.items():
        if isinstance(v, dict) and isinstance(into.get(k), dict):
            merge(into[k], v)
        else:
            into[k] = v


def substitute(value: str, ctx: ReadContext, conf_dir: Path, home: Path) -> tuple[str, str]:
    """把配置字符串里的 ``{env:}``、``{file:}`` 填好，同时返回第一个没设置的变量名（都有时为 ""）。"""
    missing = ""

    def env(m: re.Match) -> str:
        """{env:变量} 换成变量的值，记下第一个缺的变量。"""
        nonlocal missing
        got = ctx.getenv(m.group(1).strip())
        if not got and not missing:
            missing = m.group(1).strip()
        return got

    def file(m: re.Match) -> str:
        """{file:路径} 换成文件内容，读不到时为空。"""
        raw = m.group(1).strip()
        p = Path(home / raw[2:]) if raw.startswith("~/") else Path(raw)
        if not p.is_absolute():
            p = conf_dir / p
        try:
            return p.read_text(encoding="utf-8-sig").strip()
        except OSError:
            return ""

    return FILE_REF.sub(file, ENV_REF.sub(env, value)), missing


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里的 opencode 配置；一个配置文件都没有时返回 None。"""
    conf_dir, data_dir = base_dirs(home, ctx)
    files = [conf_dir / f for f in FILES if (conf_dir / f).is_file()]
    if ctx.local and os.environ.get("OPENCODE_CONFIG") and Path(os.environ["OPENCODE_CONFIG"]).is_file():
        files.append(Path(os.environ["OPENCODE_CONFIG"]))
    if not files:
        return None
    config: dict = {}
    for f in files:
        got = read_json(f)
        if isinstance(got, dict):
            merge(config, got)
    try:
        auth = read_json(data_dir / "auth.json")
    except (OSError, ValueError):
        auth = {}
    auth = auth if isinstance(auth, dict) else {}

    providers: list[ProviderEntry] = []
    for pid, p in (config.get("provider") or {}).items():
        if not isinstance(p, dict) or not isinstance(p.get("models"), dict) or not p["models"]:
            continue
        opts = p.get("options") if isinstance(p.get("options"), dict) else {}
        base, _ = substitute(str(opts.get("baseURL") or opts.get("baseUrl") or "").strip(), ctx, conf_dir, home)
        raw_key = str(opts.get("apiKey") or "").strip()
        if raw_key:
            value, missing = substitute(raw_key, ctx, conf_dir, home)
            key = Key(value=value) if value.strip() else Key(env=missing)
        else:
            saved = auth.get(pid) if isinstance(auth.get(pid), dict) else {}
            key = Key(value=str(saved["key"]).strip()) if saved.get("type") == "api" and saved.get("key") else Key()
        npm = str(p.get("npm") or "").strip()
        models: list[ModelEntry] = []
        for model, m in p["models"].items():
            m = m if isinstance(m, dict) else {}
            limit = m.get("limit") if isinstance(m.get("limit"), dict) else {}
            inputs = (m.get("modalities") or {}).get("input") if isinstance(m.get("modalities"), dict) else None
            vision = ("image" in inputs) if isinstance(inputs, list) else (True if m.get("attachment") else None)
            model_id = str(m.get("id") or model).strip()
            models.append(ModelEntry(model=model_id, label=label_for(m.get("name"), model_id),
                                     context_window=as_int(limit.get("context")),
                                     max_output_tokens=as_int(limit.get("output")), vision=vision))
        providers.append(ProviderEntry(
            name=str(p.get("name") or pid), base_url=base,
            api_format=PACKAGES.get(npm, CHAT if not npm else OTHER), key=key, models=dedupe(models),
        ))
    return AgentConfig(files=[str(f) for f in files], providers=providers)
