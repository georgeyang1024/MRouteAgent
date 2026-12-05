"""文件说明：模型导入时把供应商、模型和库里已有的对上，并写入数据库（ADR 0072）。
规范化后的地址和有效密钥都相同，就是同一个供应商：复用，不会建第二个。供应商下已有同一模型 ID，
就是已有模型：跳过，从不覆盖。
时间：2026-11-24
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

from .common import Key, ModelEntry

DEFAULT_CONTEXT = 128000  # 配置和探测都没给上下文时用的值（token），和面板新建模型的默认值一致
DEFAULT_TIER = 99  # 导入的模型放在最不优先的一档，和手动新建一样
LABEL_MAX = 40  # label 最长字数，和面板一致


def normalize_url(url: str) -> str:
    """比较用的地址：去掉末尾的 /，协议和主机转小写。"""
    url = (url or "").strip().rstrip("/")
    parts = urlsplit(url)
    if not parts.scheme:
        return url.lower()
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))


def key_identity(api_key: str, api_key_env: str) -> tuple[str, str]:
    """比较用的密钥：有原文用原文（设了值的环境变量也算原文），否则用变量名，都没有为空。"""
    if api_key:
        return ("value", api_key)
    if api_key_env:
        value = os.environ.get(api_key_env, "")
        return ("value", value) if value else ("env", api_key_env)
    return ("", "")


def find_provider(db, base_url: str, key: Key) -> dict | None:
    """找地址和密钥都相同的已有供应商。"""
    want = (normalize_url(base_url), key_identity(key.value, key.env))
    for p in db.list_providers():
        if (normalize_url(p["base_url"]), key_identity(p["api_key"], p["api_key_env"])) == want:
            return p
    return None


def existing_models(db, provider_id: int) -> set[str]:
    """供应商下已有的模型 ID。"""
    return {r["model"] for r in db.all("SELECT model FROM models WHERE provider_id = ?", (provider_id,))}


def free_name(db, name: str, agent_name: str) -> str:
    """新供应商的名字：重名时依次试 ``名字 (agent)``、``名字 (agent) 2``…；名字里已带 agent 名的直接加序号。"""
    taken = {p["name"] for p in db.list_providers()}
    if name not in taken:
        return name
    base = f"{name} ({agent_name})" if agent_name and agent_name not in name else name
    if base not in taken:
        return base
    n = 2
    while f"{base} {n}" in taken:
        n += 1
    return f"{base} {n}"


def create_provider(db, name: str, base_url: str, key: Key) -> int:
    """新建一个启用的供应商，返回 id；有原文存原文，否则存环境变量名。"""
    cur = db.execute(
        "INSERT INTO providers(name, base_url, api_key, api_key_env, enabled) VALUES(?, ?, ?, ?, 1)",
        (name, base_url.strip().rstrip("/"), key.value, "" if key.value else key.env),
    )
    return int(cur.lastrowid)


def create_model(db, provider_id: int, m: ModelEntry) -> int:
    """新建一个启用的模型，返回 id；档位 99、并发不限、不设思考强度。"""
    cur = db.execute(
        "INSERT INTO models(provider_id, model, label, tier, context_window, max_output_tokens, "
        "concurrency, effort_param, effort_value, vision, enabled) VALUES(?, ?, ?, ?, ?, ?, 0, '', '', ?, 1)",
        (provider_id, m.model, (m.label or "")[:LABEL_MAX], DEFAULT_TIER, m.context_window or DEFAULT_CONTEXT,
         m.max_output_tokens or None, int(bool(m.vision))),
    )
    return int(cur.lastrowid)
