"""文件说明：模型导入（ADR 0072）里各外部 agent 配置的统一形态与公用读取工具。
agents/ 下每个解析器把一个 agent 自己的文件读成 AgentConfig：有哪些供应商、各自声明的
地址、密钥和 API 格式，以及每个供应商下列出的模型。本文件不联网、不碰数据库，探测和
写库在后面的步骤里做。
时间：2026-11-24
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# 配置可能声明的 API 格式。mrouteagent 只会调用 CHAT；其余格式在探测拿到 OpenAI 模型列表时
# 也可以导入（格式由探测推断）。
CHAT = "chat"
RESPONSES = "responses"
ANTHROPIC = "anthropic"
GEMINI = "gemini"
OTHER = "other"

# 环境变量名的样子，用来和密钥原文区分。
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")


@dataclass
class Key:
    """一个供应商的密钥，能从配置里拿到多少就是多少。"""
    value: str = ""  # 密钥原文；读不出来时为空
    env: str = ""  # 读不出原文时，密钥应来自的环境变量名；为空表示没有
    problem: str = ""  # 拿不到密钥的原因代码，如 "command"（要执行命令才能拿到，不执行）


@dataclass
class ModelEntry:
    """外部 agent 配置里的一个模型。"""
    model: str  # 模型 ID，调用时发给供应商的名字
    label: str = ""  # 配置里的显示名，和 ID 相同时为空；写库时截到 40 字
    context_window: int | None = None  # 上下文容量（token），配置没写时为 None
    max_output_tokens: int | None = None  # 最大输出（token），配置没写时为 None
    vision: bool | None = None  # 能否接收图片；None 表示配置没说


@dataclass
class ProviderEntry:
    """外部 agent 配置里的一个供应商及其下的模型。"""
    name: str  # agent 给它起的名字；没有名字时为 ""
    base_url: str  # 接口地址；配置里没有地址时为 ""
    api_format: str  # 配置声明的 API 格式：CHAT、RESPONSES、ANTHROPIC、GEMINI 或 OTHER
    key: Key  # 密钥
    models: list[ModelEntry]  # 配置里列出的模型，已去重
    # base_url 探测不通时接着试的（格式, 地址）：magpie 每种格式各给一个地址。
    alt_urls: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class AgentConfig:
    """一个外部 agent 在一个主目录里的配置。"""
    files: list[str]  # 读过的配置文件路径
    providers: list[ProviderEntry]  # 读到的供应商，可能为空
    # 读取时遇到的问题，形如 "代码" 或 "代码:详情"，如 "no_models"、"read_error:..."
    problems: list[str] = field(default_factory=list)


@dataclass
class ReadContext:
    """解析器读配置文件以外的东西（环境变量等）时用的上下文。"""
    # 是否是本进程所在系统自己的主目录：只有它才认 CODEX_HOME 这类变量，
    # 这些变量属于本进程，不属于 WSL 的另一侧。
    local: bool
    getenv: Callable[[str], str]  # 按名字取环境变量，取不到返回 ""


def process_env(name: str) -> str:
    """取本进程的环境变量；Windows 上取不到时再查注册表里的用户环境变量。

    桌面窗口拉起的服务进程可能早于变量设置就启动了，进程环境里没有它。"""
    value = os.environ.get(name, "")
    if value or platform.system() != "Windows":
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            got, _ = winreg.QueryValueEx(key, name)
            return str(got or "")
    except OSError:
        return ""


def env_key(name: str, ctx: ReadContext, *extra: dict[str, str]) -> Key:
    """变量 name 里的密钥：先查 agent 自带的 env（extra），再查本进程；都没有时只记变量名。"""
    for env in extra:
        value = env.get(name)
        if isinstance(value, str) and value.strip():
            return Key(value=value.strip())
    value = ctx.getenv(name).strip()
    return Key(value=value) if value else Key(env=name)


def strip_jsonc(text: str) -> str:
    """把带注释和尾逗号的 JSONC（opencode.jsonc）转成普通 JSON。

    字符串原样保留，地址里的 ``//`` 不会被当成注释。"""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def read_json(path: Path) -> Any:
    """读 JSON 或 JSONC 文件，带不带 BOM 都可以。"""
    text = path.read_text(encoding="utf-8-sig")
    try:
        return json.loads(text)
    except ValueError:
        return json.loads(strip_jsonc(text))


def read_dotenv(path: Path) -> dict[str, str]:
    """读 .env 文件里的 ``KEY=value`` 行；文件不存在时返回空。"""
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


def as_int(value: Any) -> int | None:
    """把配置值转成正整数，转不了或不是正数时返回 None。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def label_for(name: Any, model: str) -> str:
    """配置给模型的显示名；和模型 ID 相同或为空时返回 ""。"""
    name = str(name or "").strip()
    return "" if not name or name == model else name


def dedupe(models: list[ModelEntry]) -> list[ModelEntry]:
    """按顺序去重，每个模型 ID 只留一个；后出现的补全先出现的缺失字段。"""
    seen: dict[str, ModelEntry] = {}
    for m in models:
        if m.model not in seen:
            seen[m.model] = m
            continue
        first = seen[m.model]
        first.label = first.label or m.label
        first.context_window = first.context_window or m.context_window
        first.max_output_tokens = first.max_output_tokens or m.max_output_tokens
        first.vision = first.vision if first.vision is not None else m.vision
    return list(seen.values())


def config_dir(ctx: ReadContext, home: Path, env: str, default: str) -> Path:
    """配置目录：``<home>/<default>``；本机主目录上若设了 env（如 CODEX_HOME）则用它指向的目录。"""
    if ctx.local:
        moved = os.environ.get(env, "").strip()
        if moved:
            return Path(moved).expanduser()
    return home / default
