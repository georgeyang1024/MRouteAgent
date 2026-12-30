"""Access tokens: the gate in front of the MCP endpoint and the write methods
of the panel API. Reading stays open so the panel can browse without one; a
token value is only ever returned once, when it is created."""

from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path

PREFIX = "nat_"
WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}
TOKEN_FILE = "token"  # 数据目录里的令牌文件，桌面窗口和 TUI 都读它（ADR 0012）


def write_token_file(data_dir: Path, value: str) -> Path:
    """把令牌写进 `<数据目录>/token`，覆盖原有内容，权限 600（ADR 0065）。

    只在服务新建 `default` 令牌时调用：那时库里没有别的令牌（新库，或刚
    重置），文件里原有的令牌必然已失效，覆盖不会丢掉有用的东西。写不成时
    抛 OSError，由调用方决定怎么把令牌交给人。"""
    path = Path(data_dir) / TOKEN_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        # 已有文件的权限 os.open 不会改：先收紧再写，令牌不在宽权限下落盘
        os.chmod(path, 0o600)
        f.write(value + "\n")
    return path


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(24)


def hash_token(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def has_computer(row) -> bool:
    """Whether the token may call the computer transport endpoints (ADR 0130)."""
    return bool(row and row.get("computer"))


def has_api(row) -> bool:
    """Whether the token may use the API entry points (ADR 0144/0145)."""
    return bool(row and row.get("api"))


def has_panel(row) -> bool:
    """Whether the token may use the web panel (ADR 0146)."""
    return bool(row and row.get("panel"))


def computer_only(row) -> bool:
    """A token ticked for computers and nothing else: only /api/computer/*."""
    if not has_computer(row):
        return False
    return not any(bool(row.get(k)) for k in ("admin", "api", "panel", "terminal"))


def extract_token(headers) -> str:
    """The token from `Authorization: Bearer <token>` or `X-Api-Token: <token>`.

    Works with both a headers object (FastAPI request) and a plain dict whose
    keys are already lowercase, as in an ASGI scope."""
    provided = ""
    for key, value in headers.items():
        if key.lower() == "authorization" and value.lower().startswith("bearer "):
            provided = value[7:]
            break
        if key.lower() == "x-api-token":
            provided = value
            break
    return provided.strip()
