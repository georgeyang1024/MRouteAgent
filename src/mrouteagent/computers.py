"""Computers (ADR 0130): registry, validation, binding views and remote assembly.

A computer is a reachable MRouteAgent instance registered on this machine.
This module holds the pure validation and storage helpers; the HTTP transport
lives in ``computer_transport.py`` and the panel API in ``api.py``.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import posixpath
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import agents, skills
from .defaults import DEFAULT_SETTINGS, DEFAULT_SYSTEM_PROMPT, TASK_COMPACTION_THRESHOLD
from . import llm  # noqa: F401  (kept for callers that patch module constants in tests)

BACKENDS = ("mrouteagent", "dsh", "pi", "opencode", "claude", "codex")
ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")
RESERVED_IDS = {"local"}
STATUSES = ("unknown", "online", "offline", "unauthorized", "incompatible", "error", "disabled")
OUTPUT_RETENTION_DAYS = 7


class ComputerConflict(ValueError):
    """A duplicate computer id or normalized URL."""


def P0_BACKENDS(db=None) -> list[str]:
    """Backends declared by this node (ADR 0134); lazy import avoids a cycle."""
    from . import computer_backends
    return computer_backends.node_backends(db)


def allows_self_dispatch(backend: str) -> bool:
    """Whether a computer record may point at this very service for ``backend``.

    CLI backends (pi/opencode/dsh/claude/codex) are terminal: they run a local
    CLI and never route the turn back into MRouteAgent, so the self guard of
    ADR 0130 §2 protects nothing there. ``mrouteagent`` stays refused (ADR 0135).
    """
    from . import computer_backends
    return backend in computer_backends.CLI_BACKENDS


TARGETS = ("remote", "self")
SELF_TOKEN_NAME = "local-computers"


def ensure_self_token(db) -> str:
    """The managed computer-only token for records that target this service.

    Self-target computers (ADR 0135) do not ask the user to paste a token: the
    service keeps one dedicated computer-only token, reused across records.
    """
    row = db.one(
        "SELECT id, token FROM tokens WHERE name = ? AND computer = 1 AND admin = 0 "
        "AND external = 0 AND terminal = 0 AND webhook = 0 ORDER BY id LIMIT 1",
        (SELF_TOKEN_NAME,))
    if row is not None and row.get("token"):
        return str(row["token"])
    return str(db.create_token(SELF_TOKEN_NAME, computer=True)["token"])


def _clean_target(value: Any) -> str:
    target = "remote" if value in (None, "") else str(value).strip().lower()
    if target not in TARGETS:
        raise ValueError(f"接入方式只能是 {' 或 '.join(TARGETS)}")
    return target


def self_backend_problem(backend: str, target: str) -> str:
    """Self-target records only work with terminal CLI backends (ADR 0135)."""
    if target == "self" and not allows_self_dispatch(backend):
        return "本服务只能选择 CLI 后端；mrouteagent 后端不能指向本服务自身"
    return ""


def instance_id(db) -> str:
    """This service instance's stable identifier (ADR 0130 §2), generated once."""
    with db._lock:
        current = db.get_setting("instance_id")
        if isinstance(current, str) and current:
            return current
        value = secrets.token_hex(16)
        db.set_setting("instance_id", value)
        return value


def computer_id_problem(value: Any) -> str:
    if not isinstance(value, str) or not value:
        return "电脑标识必须是非空字符串"
    if value in RESERVED_IDS:
        return f"电脑标识 {value} 是保留字"
    if not ID_RE.match(value):
        return "电脑标识只能用小写字母、数字、-、_，以字母或数字开头，最长 32 个字符"
    return ""


def normalize_url(value: Any) -> str:
    """Canonical base URL: http(s)://host[:port], no path/query/fragment/user."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("电脑地址不能为空")
    raw = value.strip()
    if any(ch.isspace() for ch in raw):
        raise ValueError("电脑地址不能包含空白")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as e:
        raise ValueError(f"电脑地址无效：{e}") from None
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("电脑地址必须以 http:// 或 https:// 开头")
    if parsed.username or parsed.password:
        raise ValueError("电脑地址不能包含用户名或密码")
    if not parsed.hostname:
        raise ValueError("电脑地址缺少主机名")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("电脑地址只能是 http(s)://主机[:端口]，不能带路径、查询或片段")
    scheme = parsed.scheme.lower()
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = 443 if scheme == "https" else 80
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    return f"{scheme}://{netloc}"


def is_public_http(url: str) -> bool:
    """Whether the URL is plain http on a non-local/non-private host."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "http":
        return False
    host = (parsed.hostname or "").lower()
    if not host or host in ("localhost",) or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified)
    except ValueError:
        return True


def normalize_workdir(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("远程工作目录不能为空")
    raw = value.strip()
    if "\x00" in raw:
        raise ValueError("远程工作目录包含非法字符")
    if raw.startswith("/"):
        norm = posixpath.normpath(raw)
        if norm.startswith("//"):
            norm = "/" + norm.lstrip("/")
        if norm == "/":
            raise ValueError("远程工作目录不能是根目录")
        return norm
    if re.match(r"^[A-Za-z]:[\\/]", raw):
        drive, rest = raw[:2], raw[2:].replace("/", "\\")
        parts = [p for p in rest.split("\\") if p not in ("", ".")]
        if any(p == ".." for p in parts):
            raise ValueError("远程工作目录不能包含 ..")
        if not parts:
            raise ValueError("远程工作目录不能是根目录")
        return drive + "\\" + "\\".join(parts)
    raise ValueError("远程工作目录必须是绝对路径（/… 或 X:\\…）")


def workdir_problem(value: Any) -> str:
    try:
        normalize_workdir(value)
        return ""
    except ValueError as e:
        return str(e)


def mask_token(token: str) -> str:
    """A masked hint that never reproduces the secret."""
    if not token:
        return ""
    n = len(token)
    if n < 12:
        return "•" * max(n, 8)
    return token[:4] + "•" * 8 + token[-4:]


def _clean_name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("电脑名称不能为空")
    name = value.strip()
    if len(name) > 64:
        raise ValueError("电脑名称最长 64 个字符")
    return name


def _clean_backend(value: Any) -> str:
    backend = "mrouteagent" if value in (None, "") else str(value).strip().lower()
    if backend not in BACKENDS:
        raise ValueError(f"不支持的后端：{backend}（可选：{'/'.join(BACKENDS)}）")
    return backend


def _clean_token(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("电脑令牌必须是字符串")
    token = value.strip()
    if not token:
        raise ValueError("电脑令牌不能为空")
    if len(token) > 512:
        raise ValueError("电脑令牌最长 512 个字符")
    return token


MAX_MODEL_CHARS = 200


def _clean_model(value: Any) -> str:
    """The model a computer's backend runs with (ADR 0135); '' = backend default."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("电脑模型必须是字符串")
    model = value.strip()
    if len(model) > MAX_MODEL_CHARS:
        raise ValueError(f"电脑模型最长 {MAX_MODEL_CHARS} 个字符")
    if any(ch.isspace() or ord(ch) < 32 for ch in model):
        raise ValueError("电脑模型不能包含空白或控制字符")
    return model


def validate_new(data: dict) -> dict:
    cid = str(data.get("id") or "")
    problem = computer_id_problem(cid)
    if problem:
        raise ValueError(problem)
    backend = _clean_backend(data.get("backend"))
    target = _clean_target(data.get("target"))
    if target == "self":
        problem = self_backend_problem(backend, target)
        if problem:
            raise ValueError(problem)
    return {
        "id": cid,
        "name": _clean_name(data.get("name")),
        "backend": backend,
        "target": target,
        "url": normalize_url(data.get("url")),
        "token": _clean_token(data.get("token")),
        "workdir": normalize_workdir(data.get("workdir")),
        "model": _clean_model(data.get("model")),
        "enabled": 1 if data.get("enabled", True) else 0,
    }


def _is_unchanged_token(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    return value.strip() == "" or "•" in value or "…" in value


def validate_update(data: dict) -> dict:
    out: dict = {}
    if "name" in data and data["name"] is not None:
        out["name"] = _clean_name(data["name"])
    if "backend" in data and data["backend"] is not None:
        out["backend"] = _clean_backend(data["backend"])
    if "target" in data and data["target"] is not None:
        out["target"] = _clean_target(data["target"])
    if "url" in data and data["url"] is not None:
        out["url"] = normalize_url(data["url"])
    if "token" in data and not _is_unchanged_token(data["token"]):
        out["token"] = _clean_token(data["token"])
    if "workdir" in data and data["workdir"] is not None:
        out["workdir"] = normalize_workdir(data["workdir"])
    if "model" in data and data["model"] is not None:
        out["model"] = _clean_model(data["model"])
    if "enabled" in data and data["enabled"] is not None:
        out["enabled"] = 1 if data["enabled"] else 0
    return out


def binding_view(db, computer_id: str | None) -> dict | None:
    if not computer_id:
        return None
    row = db.get_computer(computer_id)
    if row is None:
        return {"id": computer_id, "name": computer_id, "exists": False, "enabled": False,
                "status": "missing", "backend": "mrouteagent"}
    status = row["status"] if row["enabled"] else "disabled"
    return {"id": row["id"], "name": row["name"], "exists": True, "enabled": bool(row["enabled"]),
            "status": status, "backend": row["backend"]}


def task_computer_view(db, meta: dict | None) -> dict | None:
    """The computer view of a local dispatched task or a remote computer task."""
    if not isinstance(meta, dict):
        return None
    if meta.get("computer_remote"):
        origin = meta.get("computer_origin") or {}
        cid = str(meta.get("computer_id") or "")
        row = db.get_computer(cid) if cid else None
        if row is not None:
            view = binding_view(db, cid)
        else:
            view = {"id": cid, "name": meta.get("computer_origin_name") or cid or origin.get("instance_id") or "",
                    "exists": True if not cid else False, "enabled": True, "status": "unknown",
                    "backend": "mrouteagent"}
        view = dict(view or {})
        view["source"] = "remote"
        view["origin_instance_id"] = origin.get("instance_id") or ""
        view["origin_task_id"] = origin.get("task_id") or ""
        view["origin_session_id"] = origin.get("session_id") or ""
        return view
    cid = str(meta.get("computer_id") or "")
    if not cid:
        return None
    row = db.get_computer(cid)
    if row is not None:
        return binding_view(db, cid)
    return {"id": cid, "name": meta.get("computer_name") or cid, "exists": False,
            "enabled": False, "status": "missing", "backend": "mrouteagent"}


def bound_agents(db, cwd: str = "", computer_id: str | None = None) -> list[dict]:
    """Agents whose YAML binds `computer_id`, across system, project and sessions."""
    seen: dict[str, str] = {}
    candidates: list[str] = []

    def add_paths(directory: str) -> None:
        try:
            for entry in os.listdir(directory):
                if entry.endswith(agents.SUFFIXES):
                    file = os.path.join(directory, entry)
                    if os.path.isfile(file):
                        candidates.append(file)
        except OSError:
            pass

    add_paths(agents.system_agents_dir())
    if cwd:
        for directory in agents.project_dirs(cwd):
            add_paths(directory)
    # Sessions remember the (agent, cwd) pairs they ran with.
    for row in db.all("SELECT DISTINCT agent, cwd FROM sessions WHERE agent != ''"):
        path = agents.find(row["cwd"] or ".", row["agent"])
        if path:
            candidates.append(path)
    for key in ("integration_agent", "assistant_agent"):
        name = str(db.get_setting(key) or "").strip()
        if not name:
            continue
        for here in (cwd or ".",):
            path = agents.find(here, name)
            if path:
                candidates.append(path)
    for path in dict.fromkeys(candidates):
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            definition = agents.load(path, name)
        except agents.AgentError:
            continue
        bound = definition["keys"].get("computer")
        if not bound:
            continue
        if computer_id is not None and bound != computer_id:
            continue
        seen.setdefault(bound + "\0" + name, definition["keys"].get("name") or name)
    out = []
    for key, display in seen.items():
        bound, name = key.split("\0", 1)
        if computer_id is None or bound == computer_id:
            out.append({"name": name, "display_name": display})
    return out


def public_item(db, row: dict, cwd: str = "") -> dict:
    raw_backends, token = row.get("remote_backends") or "[]", row.get("token") or ""
    try:
        backends = json.loads(raw_backends)
    except (TypeError, ValueError):
        backends = []
    return {
        "id": row["id"], "name": row["name"], "backend": row["backend"],
        "target": row.get("target") or "remote",
        "url": row["url"],
        "workdir": row["workdir"], "model": row.get("model") or "",
        "enabled": bool(row["enabled"]),
        "status": row["status"] if row["enabled"] else "disabled",
        "status_error": row["status_error"] or "",
        "latency_ms": row["latency_ms"], "remote_version": row["remote_version"] or "",
        "remote_backends": backends if isinstance(backends, list) else [],
        "instance_id": row["instance_id"] or "",
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "token_set": bool(token), "token_mask": mask_token(token),
        "bound_agents": bound_agents(db, cwd, row["id"]),
        "public_http": is_public_http(row["url"]),
    }


def list_items(db, cwd: str = "") -> list[dict]:
    return [public_item(db, row, cwd) for row in db.list_computers()]


def create(db, data: dict, cwd: str = "") -> dict:
    fields = validate_new(data)
    with db._lock:
        if db.get_computer(fields["id"]) is not None:
            raise ComputerConflict(f"电脑标识 {fields['id']} 已存在")
        for row in db.list_computers():
            if row["url"] == fields["url"] and row["backend"] == fields["backend"]:
                raise ComputerConflict(
                    f"电脑地址 {fields['url']}（后端 {fields['backend']}）已被 {row['id']} 使用")
        row = db.insert_computer(fields)
    return public_item(db, row, cwd)


def update(db, computer_id: str, data: dict, cwd: str = "") -> dict:
    if "id" in data and data.get("id") not in (None, computer_id):
        raise ValueError("电脑标识创建后不可修改")
    current = db.get_computer(computer_id)
    if current is None:
        raise KeyError(computer_id)
    fields = validate_update(data)
    target = fields.get("target", current.get("target") or "remote")
    backend = fields.get("backend", current["backend"])
    if target == "self":
        problem = self_backend_problem(backend, target)
        if problem:
            raise ValueError(problem)
    with db._lock:
        if "url" in fields or "backend" in fields:
            url = fields.get("url", current["url"])
            backend = fields.get("backend", current["backend"])
            for row in db.list_computers():
                if row["id"] != computer_id and row["url"] == url and row["backend"] == backend:
                    raise ComputerConflict(
                        f"电脑地址 {url}（后端 {backend}）已被 {row['id']} 使用")
        row = db.update_computer(computer_id, **fields)
    return public_item(db, row, cwd)


def delete(db, computer_id: str) -> bool:
    return db.delete_computer(computer_id)


# -- connection results and state write-back ---------------------------------

def write_connect_result(db, computer_id: str, result: dict) -> None:
    code = result.get("code") or ""
    if code in ("self", "bad_url"):
        return
    status = {
        "ok": "online", "unauthorized": "unauthorized", "forbidden": "unauthorized",
        "unreachable": "offline", "timeout": "offline", "incompatible": "incompatible",
        "workdir": "error",
    }.get(code, "error")
    fields: dict[str, Any] = {
        "status": status, "status_error": "" if code == "ok" else (result.get("message") or ""),
        "last_checked_at": time.time(),
    }
    if code == "ok":
        fields["latency_ms"] = result.get("latency_ms")
        fields["remote_version"] = result.get("version") or ""
        backends = result.get("backends") or []
        fields["remote_backends"] = json.dumps(backends, ensure_ascii=False)
        fields["instance_id"] = result.get("instance_id") or ""
    db.update_computer(computer_id, **fields)


def record_dispatch_result(db, computer_id: str, code: str) -> None:
    """Write a dispatch's network/auth outcome back to the computer (Q15)."""
    mapping = {
        "ok": ("online", ""),
        "unreachable": ("offline", "不可达"),
        "timeout": ("offline", "超时"),
        "unauthorized": ("unauthorized", "令牌无效或已失效"),
        "forbidden": ("unauthorized", "令牌缺少「电脑」权限"),
        "incompatible": ("incompatible", "不兼容"),
        "workdir": ("error", "远程工作目录不可用"),
    }
    if code not in mapping:
        return
    status, message = mapping[code]
    db.update_computer(computer_id, status=status, status_error=message, last_checked_at=time.time())


def error_text(computer: dict | None, code: str, detail: str = "", fallback_id: str = "") -> str:
    """Readable failure text carrying the computer's display name."""
    name = (computer or {}).get("name") or (computer or {}).get("id") or fallback_id or "电脑"
    detail = (detail or "").strip()
    if code == "not_found":
        return f"电脑「{name}」不存在（可能已被删除）"
    if code == "disabled":
        return f"电脑「{name}」已停用"
    if code == "self":
        return "不能把本机自己绑定为电脑（实例标识相同）"
    if code == "bad_url":
        return "电脑地址无效：需要 http(s)://主机:端口"
    if code == "unreachable":
        return f"电脑「{name}」不可用：无法连接" + (f"（{detail}）" if detail else "")
    if code == "timeout":
        return f"电脑「{name}」不可用：连接或等待超时"
    if code == "unauthorized":
        return f"电脑「{name}」认证失败：令牌无效或已失效"
    if code == "forbidden":
        return f"电脑「{name}」拒绝接入：令牌缺少「电脑」权限"
    if code == "incompatible":
        return f"电脑「{name}」不兼容" + (f"：{detail}" if detail else "：缺少电脑传输能力")
    if code == "workdir":
        return f"电脑「{name}」工作目录不可用" + (f"：{detail}" if detail else "")
    if code == "loop":
        return "拒绝派发：电脑链路成环或超过最大跳数"
    if code == "remote_error":
        return f"电脑「{name}」执行失败" + (f"：{detail}" if detail else "")
    if code == "transfer":
        return f"产物回传失败：{detail}" if detail else "产物回传失败"
    if code == "too_large":
        return f"文件超过上限" + (f"：{detail}" if detail else "")
    if code == "bad_path":
        return f"非法路径" + (f"：{detail}" if detail else "")
    if code == "checksum":
        return f"文件校验不一致" + (f"：{detail}" if detail else "")
    if code == "cancelled":
        return f"电脑「{name}」任务已取消"
    if code == "over_limit":
        return f"电脑「{name}」任务超限" + (f"：{detail}" if detail else "")
    return f"电脑「{name}」失败" + (f"：{detail}" if detail else f"（{code}）")


# -- local output directory --------------------------------------------------

def outputs_root(db) -> Path:
    return Path(db.path).parent / "computer-outputs"


def task_output_dir(db, computer_id: str, task_id: str) -> Path:
    if (computer_id_problem(computer_id) or task_id in ("", ".", "..")
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", task_id or "")):
        raise ValueError("非法的电脑或任务标识")
    return outputs_root(db) / computer_id / task_id


def safe_relative_path(value: str) -> str:
    """A relative POSIX path with no escape: no absolute, .., empty, backslash."""
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("非法路径")
    value = value.replace("\\", "/")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError("非法路径")
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("非法路径")
    return "/".join(parts)


def resolve_output(db, computer_id: str, task_id: str, rel: str) -> Path | None:
    """Resolve a returned output file safely; None when missing, ValueError on escape."""
    rel = safe_relative_path(rel)
    base = task_output_dir(db, computer_id, task_id)
    target = base.joinpath(*rel.split("/"))
    # No symlink in any component.
    cur = base
    for part in rel.split("/"):
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("符号链接路径不被接受")
    try:
        resolved = target.resolve()
        base_resolved = base.resolve()
        resolved.relative_to(base_resolved)
    except (OSError, ValueError):
        raise ValueError("路径越界") from None
    if not target.is_file():
        return None
    return target


def sweep_local_outputs(db, retention_days: float = OUTPUT_RETENTION_DAYS) -> int:
    """Remove local output directories of deleted/expired tasks."""
    root = outputs_root(db)
    if not root.is_dir():
        return 0
    removed = 0
    cutoff = time.time() - retention_days * 86400
    try:
        computers_dirs = list(root.iterdir())
    except OSError:
        return 0
    for cdir in computers_dirs:
        if not cdir.is_dir():
            continue
        for tdir in list(cdir.iterdir()):
            if not tdir.is_dir():
                continue
            task = db.get_task(tdir.name)
            stale = task is None
            if task is not None:
                finished = float(task.get("finished_at") or 0)
                stale = bool(finished and finished < cutoff)
            if stale:
                try:
                    shutil.rmtree(tdir)
                    removed += 1
                except OSError:
                    pass
        try:
            if not any(cdir.iterdir()):
                cdir.rmdir()
        except OSError:
            pass
    return removed


# -- connection test ---------------------------------------------------------

async def test_connection(db, *, url: str, token: str, workdir: str, backend: str = "mrouteagent",
                          computer_id: str | None = None, http=None) -> dict:
    """One connection test: hello, self check, backend capability, probe workdir."""
    from . import computer_transport
    started = time.monotonic()
    client = computer_transport.ComputerClient(url, token, http=http)
    try:
        hello = await client.hello()
    except computer_transport.ComputerError as e:
        code = e.code
        message = e.message
        if code == "unauthorized":
            message = "令牌无效或已失效"
        elif code == "forbidden":
            message = "令牌缺少「电脑」权限"
        elif code == "timeout":
            message = "连接超时"
        elif code == "incompatible":
            message = e.message or "不是兼容的 MRouteAgent 电脑节点"
        return {"ok": False, "code": code, "message": message,
                "http_status": e.http_status}
    latency_ms = round((time.monotonic() - started) * 1000, 1)
    remote_instance = str(hello.get("instance_id") or "")
    if (remote_instance and remote_instance == instance_id(db)
            and not allows_self_dispatch(backend)):
        return {"ok": False, "code": "self", "message": error_text(None, "self")}
    backends = hello.get("backends") or []
    if not isinstance(backends, list):
        backends = []
    if backend not in backends:
        return {"ok": False, "code": "incompatible",
                "message": error_text({"name": hello.get("name") or ""}, "incompatible",
                                      f"远端未声明后端 {backend}"),
                "latency_ms": latency_ms, "version": hello.get("version") or "",
                "backends": backends, "instance_id": remote_instance}
    try:
        await client.probe(workdir)
    except computer_transport.ComputerError as e:
        code = e.code if e.code in ("workdir", "incompatible") else e.code
        return {"ok": False, "code": code, "message": e.message, "latency_ms": latency_ms,
                "version": hello.get("version") or "", "backends": backends,
                "instance_id": remote_instance}
    return {"ok": True, "code": "ok",
            "message": f"连接成功：{hello.get('name') or url}（版本 {hello.get('version') or '?'}）",
            "latency_ms": latency_ms, "version": hello.get("version") or "",
            "backends": backends, "instance_id": remote_instance,
            "remote_name": hello.get("name") or ""}


async def probe_backends(db, *, url: str, token: str, http=None) -> dict:
    """Hello-only probe for the add/edit form: which backends the target declares.

    No workdir probe and no backend check — the form uses it right after the
    address is entered, before any other field is filled in (ADR 0136).
    """
    from . import computer_transport
    client = computer_transport.ComputerClient(url, token, http=http)
    try:
        try:
            hello = await client.hello()
        except computer_transport.ComputerError as e:
            code, message = e.code, e.message
            if code == "unauthorized":
                message = "令牌无效或已失效"
            elif code == "forbidden":
                message = "令牌缺少「电脑」权限"
            elif code == "timeout":
                message = "连接超时"
            elif code == "incompatible":
                message = e.message or "不是兼容的 MRouteAgent 电脑节点"
            return {"ok": False, "code": code, "message": message,
                    "http_status": e.http_status, "backends": []}
        backends = hello.get("backends") or []
        if not isinstance(backends, list):
            backends = []
        return {"ok": True, "code": "ok", "message": "",
                "backends": [str(b) for b in backends if isinstance(b, str) and b.strip()],
                "version": hello.get("version") or "",
                "remote_name": hello.get("name") or "",
                "instance_id": str(hello.get("instance_id") or "")}
    finally:
        await client.aclose()


async def fetch_models(db, *, url: str, token: str, backend: str = "mrouteagent",
                       http=None) -> dict:
    """Ask the target node which models its ``backend`` currently offers (ADR 0135)."""
    from . import computer_transport
    client = computer_transport.ComputerClient(url, token, http=http)
    try:
        try:
            hello = await client.hello()
        except computer_transport.ComputerError as e:
            code, message = e.code, e.message
            if code == "unauthorized":
                message = "令牌无效或已失效"
            elif code == "forbidden":
                message = "令牌缺少「电脑」权限"
            elif code == "timeout":
                message = "连接超时"
            elif code == "incompatible":
                message = e.message or "不是兼容的 MRouteAgent 电脑节点"
            return {"ok": False, "code": code, "message": message, "models": []}
        remote_instance = str(hello.get("instance_id") or "")
        if (remote_instance and remote_instance == instance_id(db)
                and not allows_self_dispatch(backend)):
            return {"ok": False, "code": "self", "message": error_text(None, "self"),
                    "models": []}
        backends = hello.get("backends") or []
        if not isinstance(backends, list):
            backends = []
        if backend not in backends:
            return {"ok": False, "code": "incompatible",
                    "message": error_text({"name": hello.get("name") or ""}, "incompatible",
                                          f"远端未声明后端 {backend}"),
                    "models": [], "backends": backends}
        name = hello.get("name") or ""
        models: list[str] = []
        try:
            out = await client.list_models(backend)
        except computer_transport.ComputerError as e:
            if e.code == "incompatible" and backend == "mrouteagent":
                # An older mrouteagent node (e.g. the router's 0.6.2 build) has
                # no /api/computer/models; its model table is readable through
                # the public read API /api/models (ADR 0044, ADR 0135).
                try:
                    rows = await client.public_models()
                except computer_transport.ComputerError as e2:
                    code = e2.code if e2.code in ("timeout", "unreachable", "incompatible",
                                                  "unauthorized", "forbidden") else "remote_error"
                    return {"ok": False, "code": code,
                            "message": error_text({"name": name}, code, e2.message), "models": []}
                models = _model_labels_from_public(rows)
            else:
                code = e.code if e.code in ("timeout", "unreachable", "incompatible",
                                            "unsupported", "workdir") else "remote_error"
                return {"ok": False, "code": code,
                        "message": error_text({"name": name}, code, e.message), "models": []}
        else:
            raw = out.get("models") if isinstance(out.get("models"), list) else []
            models = [str(m) for m in raw if isinstance(m, str) and m.strip()]
        return {"ok": True, "code": "ok", "message": "", "models": models,
                "backends": backends}
    finally:
        await client.aclose()


def _model_labels_from_public(rows: Any) -> list[str]:
    """provider/model labels from a legacy node's GET /api/models rows."""
    out: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        provider = str(row.get("provider_name") or "").strip()
        model = str(row.get("model") or "").strip()
        if not provider or not model:
            continue
        if row.get("enabled") is False or row.get("provider_enabled") is False:
            continue
        label = f"{provider}/{model}"
        if label not in out:
            out.append(label)
    return out


# -- remote (server side) assembly ------------------------------------------

def resolve_remote_model(db, spec: dict | None, mode: str, settings: dict, computer_name: str = "") -> dict:
    """Resolve the payload's model choice against this node's own model table."""
    spec = spec if isinstance(spec, dict) else {}
    pin = spec.get("pin")
    if pin not in (None, ""):
        if isinstance(pin, int) and not isinstance(pin, bool):
            row = db.get_model(pin)
            label = f"{row['provider_name']}/{row['model']}" if row else str(pin)
        else:
            label = str(pin).strip()
        row = db.one(
            "SELECT m.id, m.enabled, p.enabled AS provider_enabled FROM models m "
            "JOIN providers p ON p.id = m.provider_id WHERE p.name || '/' || m.model = ?",
            (label,))
        if row is None or not row["enabled"] or not row["provider_enabled"]:
            name = computer_name or "远端"
            return {"pinned_id": None, "order": None,
                    "error": f"电脑「{name}」上找不到可用模型 {label}（不自动换用其它模型）"}
        return {"pinned_id": int(row["id"]), "order": None, "error": ""}
    order = spec.get("auto") if spec.get("auto") is not None else spec.get("sort")
    if order is None:
        # The payload carries the effective switches/model choice; fall back to
        # this node's own setting for the mode.
        order = settings.get("model_sort_chat" if mode in ("chat", "compact") else "model_sort_task") \
            or DEFAULT_SETTINGS.get("model_sort_chat" if mode in ("chat", "compact") else "model_sort_task")
    return {"pinned_id": None, "order": str(order), "error": ""}


def _remote_skills_section(db, names: list[str]) -> tuple[str, list[dict], list[str]]:
    by_name = {s["name"]: s for s in skills.system_only(skills.system_off(db))}
    blocks, statuses, warnings, total = [], [], [], 0
    for name in names:
        skill = by_name.get(name)
        if skill is None:
            statuses.append({"name": name, "source": None, "path": "", "chars": 0, "ok": False,
                             "reason": "远端找不到"})
            warnings.append(f"Skill <{name}> 远端找不到，未提供")
            continue
        try:
            body = agents._skill_body(skill["path"], name)
        except agents.AgentError as e:
            statuses.append({"name": name, "source": "system", "path": skill["path"], "chars": 0,
                             "ok": False, "reason": str(e)})
            warnings.append(str(e))
            continue
        total += len(body)
        if total > agents.MAX_SKILLS_CHARS:
            warnings.append(f"Skill <{name}> 使合计超过 {agents.MAX_SKILLS_CHARS} 字，未提供")
            statuses.append({"name": name, "source": "system", "path": skill["path"], "chars": 0,
                             "ok": False, "reason": "合计超限"})
            continue
        blocks.append(f'<skill name="{name}">\n{body}\n\nBase directory of this skill: '
                      f'{os.path.dirname(skill["path"])}\n'
                      "Relative paths in the instructions above start from this directory.\n</skill>")
        statuses.append({"name": name, "source": "system", "path": skill["path"], "chars": len(body),
                         "ok": True, "reason": ""})
    if not blocks:
        return "", statuses, warnings
    section = ("<agent_skills>\n"
               "The agent's configuration lists these skills by name; their instructions follow in full, "
               "so there is no load_skill tool here. Use each block's base directory for the relative "
               "paths its instructions mention.\n\n" + "\n\n".join(blocks) + "\n</agent_skills>")
    return section, statuses, warnings


def _remote_mcp_statuses(names: list[str], known=(), disabled=()) -> tuple[list[dict], list[str]]:
    known, disabled = set(known or ()), set(disabled or ())
    out, warnings = [], []
    for name in names:
        if name in disabled:
            out.append({"name": name, "source": "system", "ok": False, "reason": "被系统停用"})
            warnings.append(f"MCP 服务器 <{name}> 被系统停用，未提供")
        elif name in known:
            out.append({"name": name, "source": "system", "ok": True, "reason": ""})
        else:
            out.append({"name": name, "source": None, "ok": False, "reason": "远端找不到"})
            warnings.append(f"MCP 服务器 <{name}> 远端找不到，未提供")
    return out, warnings


def remote_assembled(db, task: dict, settings: dict, system_mcp=(), system_mcp_disabled=(), **_extra) -> dict:
    """Build the assembled configuration for a remote computer task from the
    payload sent with the turn (no local agent lookup, no project context)."""
    meta = {}
    try:
        meta = json.loads(task.get("meta") or "{}")
    except (TypeError, ValueError):
        meta = {}
    payload = meta.get("computer_payload") or {}
    definition = payload.get("agent") or {}
    mode = task.get("mode") or payload.get("mode") or "task"
    name = str(definition.get("name") or "agent")
    display = str(definition.get("display_name") or name)
    warnings: list[str] = []

    switches = {k: bool(v) for k, v in (definition.get("switches") or {}).items() if isinstance(v, bool)}
    switches["project_mcp"] = False
    switches["project_instructions"] = False
    switches["schedules"] = False
    switches["vision"] = False
    switches["send_message"] = False
    if "tasks" not in switches:
        switches["tasks"] = bool(switches.get("subagents"))
    if "subagents" not in switches:
        switches["subagents"] = bool(switches.get("tasks"))
    skills_names = definition.get("skills")
    if skills_names is not None and not isinstance(skills_names, list):
        skills_names = []
    switches["skills_full"] = skills_names is not None
    switches["skill_tool"] = skills_names is None
    switches["_skills"] = skills.system_only(skills.system_off(db))

    template = db.get_setting("system_prompt") or DEFAULT_SYSTEM_PROMPT
    head = definition.get("prompt") or ""
    prompt_swapped = bool(head)
    prompt = agents.swap_head(template, head) if head else template

    agent_skills, skill_files = "", []
    if skills_names is not None:
        agent_skills, skill_files, skill_warnings = _remote_skills_section(db, skills_names)
        warnings += skill_warnings

    mcp_list = definition.get("mcp")
    if mcp_list is not None and not isinstance(mcp_list, list):
        mcp_list = []
    mcp_statuses: list[dict] = []
    if mcp_list is not None:
        mcp_statuses, mcp_warnings = _remote_mcp_statuses(
            mcp_list, known=system_mcp, disabled=system_mcp_disabled)
        warnings += mcp_warnings

    keys: dict[str, dict] = {}
    for key in agents.BOOL_KEYS:
        keys[key] = {"value": switches.get(key, False), "source": "agent", "active": True}
    keys["description"] = {"value": str(definition.get("description") or ""), "source": "agent", "active": True}
    keys["icon"] = {"value": str(definition.get("icon") or "🤖"), "source": "agent", "active": True}
    keys["computer"] = {"value": "", "source": "agent", "active": True,
                        "note": "随轮下发的绑定不在远端二次套用"}
    model_spec = definition.get("model") if isinstance(definition.get("model"), dict) else {}
    keys["model"] = {"value": model_spec, "source": "agent", "active": True}
    max_steps = int(definition.get("max_steps") or 0)
    timeout_s = int(definition.get("timeout_s") or 0)
    try:
        compaction = float(definition.get("compaction_threshold") or TASK_COMPACTION_THRESHOLD)
    except (TypeError, ValueError):
        compaction = float(TASK_COMPACTION_THRESHOLD)
    keys["max_steps"] = {"value": max_steps, "source": "agent", "active": True}
    keys["timeout_s"] = {"value": timeout_s, "source": "agent", "active": True}
    keys["compaction_threshold"] = {"value": compaction, "source": "agent", "active": True}
    if skills_names is not None:
        keys["skills"] = {"value": skills_names, "source": "agent", "active": True}
    if mcp_list is not None:
        keys["mcp"] = {"value": mcp_list, "source": "agent", "active": True}
    tools_allow = list(definition.get("tools_allow") or [])
    tools_deny = list(definition.get("tools_deny") or [])
    keys["tools_allow"] = {"value": tools_allow, "source": "agent", "active": True}
    keys["tools_deny"] = {"value": tools_deny, "source": "agent", "active": True}

    out = {
        "name": name, "display_name": display, "path": "", "slot": "task" if mode == "task" else "chat",
        "page": "", "source": "system", "keys": keys, "switches": switches,
        "model": model_spec or {"sort": str(settings.get("model_sort_task" if mode == "task" else "model_sort_chat")
                                         or DEFAULT_SETTINGS["model_sort_task"])},
        "max_steps": max_steps, "timeout_s": timeout_s, "compaction_threshold": compaction,
        "prompt": prompt, "prompt_head": head, "prompt_swapped": prompt_swapped,
        "agent_skills": agent_skills, "skill_files": skill_files, "mcp": mcp_statuses,
        "tools_allow": tools_allow, "tools_deny": tools_deny,
        "warnings": warnings, "notes": [],
    }
    return out
