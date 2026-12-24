"""Computer transport (ADR 0130): the independent /api/computer/* REST
endpoints on a remote node and the controller that dispatches a turn to it.

Plain HTTP JSON, reusing httpx; every method requires a token with the
``computer`` permission bit, browser origins are rejected outright, and any
failure carries a machine-readable ``{"detail", "code"}`` body.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import ntpath
import os
import posixpath
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse

from . import SERVER_NAME, __version__, agents, computer_backends, computers, files
from .agent import (OverLimit, TaskFailed, is_team_member_session, load_settings,
                    over_limit_reason, team_member_prompt_section)
from .auth import (computer_only, extract_token, has_computer)
from .db import FINAL_STATUSES

log = logging.getLogger(__name__)

# Tunable constants (tests monkeypatch them to small values).
POLL_INTERVAL_S = 1.0
CONNECT_TIMEOUT_S = 5.0
REQUEST_TIMEOUT_S = 30.0
CANCEL_TIMEOUT_S = 3.0
POLL_DEADLINE_GRACE_S = 120.0
MAX_COMPUTER_HOP = 3
MAX_INPUT_BYTES = 50 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 50 * 1024 * 1024
MAX_OUTPUT_TOTAL_BYTES = 200 * 1024 * 1024
MAX_OUTPUT_FILES = 200
CONTEXT_CHAR_BUDGET = 60_000
WORKSPACE_SWEEP_DAYS = 7
SEGMENT_RE = re.compile(r"[A-Za-z0-9_.-]+\Z")
FILE_REF_RE = re.compile(r"\[文件 ([^\]]+)\]")
# Process groups of CLI backends running on this node, keyed by remote task id.
BACKEND_PROCS: dict[str, Any] = {}

KNOWN_CODES = {
    "bad_request", "unauthorized", "forbidden", "self", "loop", "incompatible",
    "not_found", "conflict", "too_large", "bad_path", "checksum", "workdir",
    "cancelled", "remote_error", "transfer", "unsupported", "disabled", "bad_url",
    "unreachable", "timeout", "over_limit",
}


class ComputerError(Exception):
    def __init__(self, code: str, message: str = "", status: int = 0, http_status: int | None = None):
        super().__init__(message or code)
        self.code = code if code in KNOWN_CODES else "bad_request"
        self.message = message or self.code
        self.status = status
        self.http_status = http_status if http_status is not None else status


class _HttpError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        self.status = status
        self.code = code
        self.detail = detail


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_windows_path(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", value or ""))


def workspace_paths(workdir: str, mode: str, origin_instance_id: str, origin_session_id: str,
                    key: str) -> dict:
    """Deterministic workspace layout shared by controller and remote node."""
    for label, value in (("origin_instance_id", origin_instance_id), ("key", key)):
        if not isinstance(value, str) or not SEGMENT_RE.match(value):
            raise ComputerError("bad_path", f"非法工作区段：{label}")
    if mode == "chat":
        if not isinstance(origin_session_id, str) or not SEGMENT_RE.match(origin_session_id):
            raise ComputerError("bad_path", "非法会话标识")
    join = ntpath.join if _is_windows_path(workdir) else posixpath.join
    if mode == "chat":
        session_root = join(workdir, "sessions", origin_instance_id, origin_session_id)
        turn_dir = join(session_root, "turns", key)
        return {"root": session_root, "session_root": session_root, "turn_dir": turn_dir,
                "inputs_dir": join(turn_dir, "inputs"), "outputs_dir": join(turn_dir, "outputs"),
                "cwd": session_root}
    root = join(workdir, "tasks", key)
    return {"root": root, "session_root": "", "turn_dir": root,
            "inputs_dir": join(root, "inputs"), "outputs_dir": join(root, "outputs"), "cwd": root}


def _fs_path(value: str) -> Path:
    return Path(value)


def _is_inside(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except (OSError, ValueError):
        return False


def _has_symlink_component(path: str | Path) -> bool:
    """True when any component of an absolute path is a symbolic link."""
    resolved = Path(os.path.abspath(str(path)))
    parts = resolved.parts
    if not parts:
        return False
    current = Path(parts[0])
    if current.is_symlink():
        return True
    for part in parts[1:]:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, path)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _probe_workdir(workdir: str) -> tuple[Path | None, str]:
    try:
        norm = computers.normalize_workdir(workdir)
    except ValueError as e:
        return None, str(e)
    path = _fs_path(norm)
    try:
        if not os.path.isabs(str(path)):
            return None, "远程工作目录必须是绝对路径"
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".mrouteagent-probe-{secrets.token_hex(4)}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return path, ""
    except OSError as e:
        return None, f"{norm} 不可写：{e}"


def _json_error(status: int, code: str, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail, "code": code}, status_code=status)


# -- client ------------------------------------------------------------------

class ComputerClient:
    """Async HTTP client for a remote node's /api/computer endpoints."""

    def __init__(self, base_url: str, token: str, http: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._owns = http is None
        self.http = http or httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(REQUEST_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
            trust_env=False,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns:
            await self.http.aclose()

    def _headers(self, extra: dict | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        if extra:
            headers.update(extra)
        return headers

    async def _request(self, method: str, path: str, *, json_body=None, content=None,
                       headers: dict | None = None, auth: bool = True) -> httpx.Response:
        url = self.base_url + path
        hdrs = self._headers(headers) if auth else dict(headers or {})
        try:
            if json_body is not None:
                resp = await self.http.request(method, url, json=json_body, headers=hdrs)
            elif content is not None:
                resp = await self.http.request(method, url, content=content, headers=hdrs)
            else:
                resp = await self.http.request(method, url, headers=hdrs)
        except httpx.TimeoutException:
            raise ComputerError("timeout", "请求超时") from None
        except httpx.ConnectError as e:
            raise ComputerError("unreachable", f"无法连接：{e}") from None
        except httpx.HTTPError as e:
            raise ComputerError("unreachable", f"网络错误：{e}") from None
        if resp.status_code >= 400:
            code, detail = "", ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    code = str(body.get("code") or "")
                    detail = str(body.get("detail") or body.get("error") or "")
            except ValueError:
                detail = resp.text[:200]
            if not code:
                code = {401: "unauthorized", 403: "forbidden", 404: "not_found",
                        409: "conflict", 413: "too_large", 400: "bad_request"}.get(resp.status_code, "bad_request")
            raise ComputerError(code, detail or f"HTTP {resp.status_code}",
                                status=resp.status_code, http_status=resp.status_code)
        return resp

    async def _json(self, method: str, path: str, **kw) -> dict:
        resp = await self._request(method, path, **kw)
        try:
            body = resp.json()
        except ValueError:
            raise ComputerError("incompatible", "远端不是兼容的 MRouteAgent 电脑节点") from None
        if not isinstance(body, dict):
            raise ComputerError("incompatible", "远端响应格式不兼容")
        return body

    async def hello(self) -> dict:
        try:
            return await self._json("GET", "/api/computer/hello")
        except ComputerError as e:
            if e.code == "not_found":
                raise ComputerError("incompatible", "远端不是兼容的 MRouteAgent 电脑节点（缺少电脑传输端点）") from None
            raise

    async def probe(self, workdir: str) -> dict:
        return await self._json("POST", "/api/computer/probe", json_body={"workdir": workdir})

    async def list_models(self, backend: str) -> dict:
        try:
            return await self._json("GET", f"/api/computer/models?backend={quote(str(backend), safe='')}")
        except ComputerError as e:
            if e.code == "not_found":
                raise ComputerError("incompatible", "远端节点不支持列出模型（缺少 /api/computer/models）") from None
            raise

    async def public_models(self) -> list:
        """Legacy-node fallback: the node's public read API ``GET /api/models``.

        Older mrouteagent nodes have no /api/computer/models; their model table
        is readable without a token (ADR 0044, read APIs need no token).
        """
        resp = await self._request("GET", "/api/models", auth=False)
        try:
            body = resp.json()
        except ValueError:
            raise ComputerError("incompatible", "远端 /api/models 响应不是 JSON") from None
        if not isinstance(body, list):
            raise ComputerError("incompatible", "远端 /api/models 响应格式不兼容")
        return body

    async def submit(self, payload: dict) -> dict:
        return await self._json("POST", "/api/computer/tasks", json_body=payload)

    async def status(self, remote_task_id: str) -> dict:
        return await self._json("GET", f"/api/computer/tasks/{remote_task_id}")

    async def cancel(self, remote_task_id: str) -> dict:
        return await self._json("POST", f"/api/computer/tasks/{remote_task_id}/cancel")

    async def release(self, remote_task_id: str) -> dict:
        return await self._json("POST", f"/api/computer/tasks/{remote_task_id}/release")

    async def upload_input(self, remote_task_id: str, name: str, data: bytes, sha256: str) -> dict:
        path = quote(str(name), safe="/")
        return await self._json(
            "PUT", f"/api/computer/tasks/{remote_task_id}/inputs/{path}", content=data,
            headers={"Content-Type": "application/octet-stream", "X-Content-Sha256": sha256})

    async def download_output(self, remote_task_id: str, name: str) -> bytes:
        path = quote(str(name), safe="/")
        resp = await self._request("GET", f"/api/computer/tasks/{remote_task_id}/outputs/{path}")
        return resp.content


# -- controller payload / context / inputs ------------------------------------

def build_context(session: dict | None, budget: int | None = None) -> list[dict]:
    """Plain-text transcript of user/assistant visible text, newest kept."""
    budget = CONTEXT_CHAR_BUDGET if budget is None else budget
    try:
        history = json.loads((session or {}).get("messages") or "[]")
    except (TypeError, ValueError):
        history = []
    picked: list[dict] = []
    total = 0
    omitted = 0
    for m in reversed(history if isinstance(history, list) else []):
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = "\n".join(str(p.get("text") or "") for p in content
                                if isinstance(p, dict) and p.get("type") == "text")
        if not isinstance(content, str) or not content.strip():
            continue
        if total + len(content) > budget and picked:
            omitted += 1
            continue
        picked.append({"role": m["role"], "content": content})
        total += len(content)
    picked.reverse()
    if omitted:
        picked.insert(0, {"role": "user", "content": f"[省略了更早的 {omitted} 条历史消息]"})
    return picked


def _rewrite_instruction(instruction: str, mapping: dict[str, str]) -> str:
    def repl(match: re.Match) -> str:
        raw = match.group(1)
        target = mapping.get(raw)
        if target is None:
            target = mapping.get(raw.strip())
        return f"[文件 {target}]" if target else match.group(0)

    return FILE_REF_RE.sub(repl, instruction)


def prepare_inputs(task: dict, instruction: str, paths: dict) -> tuple[list[dict], str, list[dict]]:
    """Collect explicit [文件 <path>] references, validate and prepare uploads."""
    try:
        attachments = json.loads(task.get("attachments") or "[]")
    except (TypeError, ValueError):
        attachments = []
    if attachments:
        raise ComputerError("bad_request", "暂不支持图片附件跨机")
    refs = FILE_REF_RE.findall(instruction or "")
    if not refs:
        return [], instruction, []
    join = ntpath.join if _is_windows_path(str(paths.get("inputs_dir") or "")) else posixpath.join
    manifest: list[dict] = []
    uploads: list[dict] = []
    mapping: dict[str, str] = {}
    by_path: dict[str, str] = {}
    used_names: set[str] = set()
    for raw in refs:
        raw = raw.strip()
        if raw in mapping:
            continue
        if not raw or "\x00" in raw or not os.path.isabs(raw):
            raise ComputerError("bad_path", f"输入文件必须是绝对路径：{raw or '(空)'}")
        if _has_symlink_component(raw) or not os.path.isfile(raw):
            raise ComputerError("bad_path", f"输入文件不存在、是符号链接或不是普通文件：{raw}")
        if raw in by_path:
            mapping[raw] = by_path[raw]
            continue
        try:
            size = os.path.getsize(raw)
        except OSError as e:
            raise ComputerError("bad_path", f"输入文件读不了：{raw}：{e}") from None
        if size > MAX_INPUT_BYTES:
            raise ComputerError("too_large", f"输入文件超过 50 MB：{os.path.basename(raw)}")
        try:
            with open(raw, "rb") as f:
                data = f.read(MAX_INPUT_BYTES + 1)
        except OSError as e:
            raise ComputerError("bad_path", f"输入文件读不了：{raw}：{e}") from None
        if len(data) > MAX_INPUT_BYTES:
            raise ComputerError("too_large", f"输入文件超过 50 MB：{os.path.basename(raw)}")
        base = os.path.basename(raw)
        if base in ("", ".", "..") or "/" in base or "\\" in base:
            raise ComputerError("bad_path", f"非法输入文件名：{base or raw}")
        name = base
        if name in used_names:
            stem, ext = os.path.splitext(base)
            n = 2
            while f"{stem}-{n}{ext}" in used_names:
                n += 1
            name = f"{stem}-{n}{ext}"
        used_names.add(name)
        digest = sha256_bytes(data)
        manifest.append({"name": name, "size": len(data), "sha256": digest})
        uploads.append({"name": name, "data": data, "size": len(data), "sha256": digest})
        remote_path = join(str(paths["inputs_dir"]), name)
        mapping[raw] = remote_path
        by_path[raw] = remote_path
    rewritten = _rewrite_instruction(instruction, mapping)
    return manifest, rewritten, uploads


def _environment_note(computer_name: str, paths: dict) -> str:
    return (
        "\n\n<computer_environment>\n"
        f"Remote computer: {computer_name}\n"
        f"Working directory: {paths.get('cwd')}\n"
        f"Session workspace root: {paths.get('session_root') or paths.get('cwd')}\n"
        f"This turn's input directory: {paths.get('inputs_dir')}\n"
        f"Write files that should be sent back to the controller into this turn's outputs directory: "
        f"{paths.get('outputs_dir')}\n"
        "Only files in that outputs directory are returned; other files in the session workspace stay "
        "for later turns.\n"
        "</computer_environment>"
    )


def _payload_model(db, assembled: dict, settings: dict, mode: str) -> dict:
    model = assembled.get("model") if isinstance(assembled.get("model"), dict) else {}
    if "pin" in model and model.get("pin") not in (None, "", 0):
        pin = model["pin"]
        if isinstance(pin, int) and not isinstance(pin, bool):
            row = db.get_model(pin)
            if row:
                return {"pin": f"{row['provider_name']}/{row['model']}"}
            return {"auto": str(settings.get("model_sort_chat" if mode in ("chat", "compact") else "model_sort_task")
                                or "speed")}
        return {"pin": str(pin)}
    if "auto" in model and model.get("auto"):
        return {"auto": str(model["auto"])}
    if model.get("sort"):
        return {"auto": str(model["sort"])}
    key = "model_sort_chat" if mode in ("chat", "compact") else "model_sort_task"
    return {"auto": str(settings.get(key) or "speed")}


def build_payload(db, task: dict, session: dict, assembled: dict | None, computer: dict,
                  paths: dict, manifest: list[dict], instruction: str,
                  extra_system: str, time_limit: float = 0) -> dict:
    """``assembled`` is None for General-agent AgentTasks (ADR 0133/0134)."""
    assembled = assembled or {}
    settings = load_settings(db)
    mode = task.get("mode") or "task"
    if mode not in ("task", "chat"):
        mode = "chat"
    keys = assembled.get("keys") or {}

    def defined_list(key: str):
        entry = keys.get(key)
        if entry and entry.get("source") == "agent" and isinstance(entry.get("value"), list):
            return list(entry["value"])
        return None

    switches = {k: bool(v) for k, v in (assembled.get("switches") or {}).items()
                if isinstance(v, bool) and not k.startswith("_")}
    agent_def = {
        "name": assembled.get("name") or "",
        "display_name": assembled.get("display_name") or assembled.get("name") or "",
        "description": (keys.get("description") or {}).get("value") or "",
        "icon": (keys.get("icon") or {}).get("value") or "🤖",
        "prompt": assembled.get("prompt_head") or "",
        "switches": switches,
        "model": _payload_model(db, assembled, settings, mode),
        "tools_allow": list(assembled.get("tools_allow") or []),
        "tools_deny": list(assembled.get("tools_deny") or []),
        "skills": defined_list("skills"),
        "mcp": defined_list("mcp"),
        "max_steps": int(assembled.get("max_steps") or 0),
        "timeout_s": int(assembled.get("timeout_s") or 0),
        "compaction_threshold": float(assembled.get("compaction_threshold") or 0),
    }
    return {
        "idempotency_key": task["id"],
        "origin_instance_id": computers.instance_id(db),
        "origin_task_id": task["id"],
        "origin_session_id": (session or {}).get("id") or "",
        "mode": mode,
        "backend": computer.get("backend") or "mrouteagent",
        "workdir": computer.get("workdir") or "",
        "instruction": instruction,
        "context": build_context(session),
        "extra_system": extra_system or "",
        "agent": agent_def,
        "inputs": manifest,
        "deadline_s": float(time_limit or 0),
        "computer_hop": 0,
        "visited": [computers.instance_id(db)],
        "computer_model": str(computer.get("model") or ""),
        "origin_computer_id": computer.get("id") or "",
        "origin_computer_name": computer.get("name") or computer.get("id") or "",
    }


def _merge_meta(db, task_id: str, **updates) -> dict:
    task = db.get_task(task_id)
    if task is None:
        return {}
    try:
        meta = json.loads(task.get("meta") or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    meta.update(updates)
    db.update_task(task_id, meta=json.dumps(meta, ensure_ascii=False))
    return meta


def _task_meta(task: dict | None) -> dict:
    try:
        meta = json.loads((task or {}).get("meta") or "{}")
        return meta if isinstance(meta, dict) else {}
    except (TypeError, ValueError):
        return {}


def _best_effort_cancel(base_url: str, token: str, remote_task_id: str) -> None:
    async def run() -> None:
        try:
            async with ComputerClient(base_url, token) as client:
                await asyncio.wait_for(client.cancel(remote_task_id), CANCEL_TIMEOUT_S)
        except BaseException:
            pass

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(run())


async def _cancel_and_wait(base_url: str, token: str, remote_task_id: str) -> None:
    try:
        async with ComputerClient(base_url, token) as client:
            await asyncio.wait_for(client.cancel(remote_task_id), CANCEL_TIMEOUT_S)
    except BaseException:
        pass


async def cancel_leftover(db, task: dict) -> None:
    """Fire-and-forget cancel for a remote task left running by a restart."""
    meta = _task_meta(task)
    cid, rid = meta.get("computer_id"), meta.get("remote_task_id")
    if not cid or not rid:
        return
    row = db.get_computer(cid)
    if not row or not row.get("url") or not row.get("token"):
        return
    _best_effort_cancel(row["url"], row["token"], rid)


async def _fetch_outputs(client: ComputerClient, db, computer_id: str, local_task_id: str,
                         remote_task_id: str, outputs: list[dict]) -> tuple[list[dict], ComputerError | None]:
    fetched: list[dict] = []
    base = computers.task_output_dir(db, computer_id, local_task_id)
    for item in outputs:
        name = str(item.get("name") or "")
        size = int(item.get("size") or 0)
        digest = str(item.get("sha256") or "")
        try:
            rel = computers.safe_relative_path(name)
        except ValueError:
            return fetched, ComputerError("bad_path", f"非法产物路径：{name}")
        try:
            data = await client.download_output(remote_task_id, rel)
        except ComputerError as e:
            return fetched, ComputerError(e.code if e.code in ("too_large", "checksum", "bad_path") else "transfer",
                                          f"{name} 传输失败：{e.message}")
        if len(data) > MAX_OUTPUT_BYTES:
            return fetched, ComputerError("too_large", f"产物超过上限：{name}")
        if len(data) != size or sha256_bytes(data) != digest:
            return fetched, ComputerError("checksum", f"产物校验失败：{name} 校验不一致")
        dest = base.joinpath(*rel.split("/"))
        try:
            # Refuse symlinks in the local destination tree.
            cur = base
            for part in rel.split("/"):
                cur = cur / part
                if cur.is_symlink():
                    raise OSError("refusing symlink in output path")
            _atomic_write(dest, data)
        except OSError as e:
            return fetched, ComputerError("transfer", f"本机写入产物失败：{name}：{e}")
        fetched.append({"name": rel, "size": size, "sha256": digest})
    return fetched, None


async def run_remote_turn(manager, task: dict, session: dict | None, assembled: dict | None,
                          time_limit: float = 0, grace: float = 0) -> dict:
    """Dispatch one turn to the computer bound to the selected agent.

    Always writes ``computer_id`` / ``computer_error_code`` and any remote
    outcome into the local task meta; returns an outcome dict with keys
    ``status`` (succeeded/failed/over_limit/cancelled), ``result``, ``error``,
    ``code``.
    """
    db = manager.db
    task_id = task["id"]
    assembled = assembled or {}
    mode = task.get("mode") or "task"
    if mode not in ("task", "chat"):
        mode = "chat"
    target_id = str(_task_meta(task).get("computer_id") or "") if mode == "task" else ""
    if not target_id:
        target_id = str(assembled.get("computer") or "")
        if not target_id:
            keys = assembled.get("keys") or {}
            target_id = str((keys.get("computer") or {}).get("value") or "")
    row = db.get_computer(target_id) if target_id else None
    computer_view = {"id": target_id, "name": row["name"] if row else target_id}
    _merge_meta(db, task_id, computer_id=target_id, computer_name=computer_view["name"], computer_hop=0)

    def fail(code: str, message: str, record: bool = False) -> dict:
        if record and row is not None:
            computers.record_dispatch_result(db, target_id, code)
        _merge_meta(db, task_id, computer_error_code=code)
        return {"status": "failed", "result": None, "error": message, "code": code}

    if row is None:
        return fail("not_found", computers.error_text(None, "not_found", fallback_id=target_id))
    if not row["enabled"]:
        return fail("disabled", computers.error_text(row, "disabled"))
    try:
        url = computers.normalize_url(row["url"])
    except ValueError as e:
        return fail("bad_url", computers.error_text(row, "bad_url", str(e)))
    if not row["token"]:
        return fail("unauthorized", computers.error_text(row, "unauthorized"), record=True)

    try:
        paths = workspace_paths(row["workdir"], mode, computers.instance_id(db),
                                (session or {}).get("id") or "", task_id)
    except ComputerError as e:
        return fail(e.code, computers.error_text(row, e.code, e.message))

    # Inputs are validated before any network request (Q6).
    try:
        manifest, rewritten, uploads = prepare_inputs(task, task.get("instruction") or "", paths)
    except ComputerError as e:
        return fail(e.code, computers.error_text(row, e.code, e.message))
    instruction = rewritten + _environment_note(row["name"], paths)
    extra_system = team_member_prompt_section(db, session) if is_team_member_session(session) else ""
    payload = build_payload(db, task, session or {}, assembled, row, paths, manifest,
                            instruction, extra_system, time_limit=time_limit)

    remote_task_id = ""
    terminal_seen = False
    client = ComputerClient(url, row["token"])
    try:
        try:
            hello = await client.hello()
        except ComputerError as e:
            return fail(e.code, computers.error_text(row, e.code, e.message), record=True)
        if (str(hello.get("instance_id") or "") == computers.instance_id(db)
                and not computers.allows_self_dispatch(row["backend"])):
            return fail("self", computers.error_text(row, "self"))
        backends = hello.get("backends") if isinstance(hello.get("backends"), list) else []
        if row["backend"] not in backends:
            return fail("incompatible", computers.error_text(
                row, "incompatible", f"远端未声明后端 {row['backend']}"), record=True)

        try:
            submitted = await client.submit(payload)
        except ComputerError as e:
            return fail(e.code, computers.error_text(row, e.code, e.message),
                        record=e.code in ("unreachable", "timeout", "unauthorized", "forbidden",
                                          "incompatible", "workdir"))
        remote_task_id = str(submitted.get("remote_task_id") or "")
        if not remote_task_id:
            return fail("incompatible", computers.error_text(row, "incompatible", "远端未返回任务标识"))
        computers.record_dispatch_result(db, target_id, "ok")
        _merge_meta(db, task_id, remote_task_id=remote_task_id, computer_id=target_id,
                    computer_name=row["name"], computer_hop=0)

        for upload in uploads:
            try:
                await client.upload_input(remote_task_id, upload["name"], upload["data"], upload["sha256"])
            except ComputerError as e:
                await _cancel_and_wait(url, row["token"], remote_task_id)
                code = e.code if e.code in ("too_large", "bad_path", "checksum") else "transfer"
                return fail(code, computers.error_text(row, code, f"{upload['name']}：{e.message}"))

        # 0 means no time limit (ADR 0130): the remote task carries an explicit
        # computer_deadline=null, and the controller polls without a total cap.
        total_limit = (float(time_limit) + grace) if time_limit and time_limit > 0 else None
        started = time.monotonic()
        while True:
            try:
                state = await client.status(remote_task_id)
            except ComputerError as e:
                await _cancel_and_wait(url, row["token"], remote_task_id)
                record = e.code in ("unreachable", "timeout")
                return fail(e.code if e.code in ("unreachable", "timeout") else "remote_error",
                            computers.error_text(row, e.code if e.code in ("unreachable", "timeout") else "remote_error",
                                                 e.message), record=record)
            status = str(state.get("status") or "")
            if status in FINAL_STATUSES:
                terminal_seen = True
                break
            if total_limit is not None and time.monotonic() - started > total_limit:
                await _cancel_and_wait(url, row["token"], remote_task_id)
                terminal_seen = True
                limit = float(time_limit)
                reason = over_limit_reason("time", limit)
                _merge_meta(db, task_id, computer_error_code="over_limit")
                return {"status": "over_limit", "result": None, "error": reason, "code": "over_limit"}
            await asyncio.sleep(POLL_INTERVAL_S)

        stats = state.get("stats") if isinstance(state.get("stats"), dict) else {}
        warnings = state.get("warnings") if isinstance(state.get("warnings"), list) else []
        remote_code = str(state.get("error_code") or "")
        if status in ("succeeded", "over_limit"):
            outputs = state.get("outputs") if isinstance(state.get("outputs"), list) else []
            fetched, fetch_err = await _fetch_outputs(client, db, target_id, task_id, remote_task_id, outputs)
            if fetch_err is None:
                # Only after every output was fetched and verified may the remote
                # one-shot workspace be released (ADR 0130 §3/§5). On a failed
                # fetch it stays for the 7-day sweep / inspection.
                try:
                    await client.release(remote_task_id)
                except ComputerError:
                    pass  # release is best effort; the sweep cleans it later
            _merge_meta(db, task_id, computer_outputs=fetched, computer_stats=stats,
                        computer_warnings=warnings, remote_task_id=remote_task_id,
                        computer_error_code="" if (fetch_err is None and status == "succeeded") else
                        (fetch_err.code if fetch_err is not None else "over_limit"),
                        computer_released=fetch_err is None)
            if fetch_err is not None:
                return fail(fetch_err.code, computers.error_text(row, fetch_err.code, fetch_err.message))
            if status == "succeeded":
                return {"status": "succeeded", "result": state.get("result") or "",
                        "error": None, "code": ""}
            reason = state.get("error") or over_limit_reason(
                "time", float(time_limit) if time_limit and time_limit > 0 else 0)
            return {"status": "over_limit", "result": state.get("result") or None,
                    "error": reason, "code": "over_limit"}
        if status == "cancelled":
            _merge_meta(db, task_id, computer_stats=stats, computer_warnings=warnings,
                        remote_task_id=remote_task_id, computer_error_code="cancelled")
            return {"status": "cancelled", "result": None,
                    "error": state.get("error") or computers.error_text(row, "cancelled"),
                    "code": "cancelled"}
        # failed
        code = remote_code if remote_code in KNOWN_CODES and remote_code not in ("bad_request",) else "remote_error"
        if code in ("unreachable", "timeout", "unauthorized", "forbidden", "incompatible", "workdir"):
            code = "remote_error"
        error = state.get("error") or "远端执行失败"
        _merge_meta(db, task_id, computer_stats=stats, computer_warnings=warnings,
                    remote_task_id=remote_task_id, computer_error_code=code)
        return {"status": "failed", "result": None,
                "error": computers.error_text(row, code, error), "code": code}
    except asyncio.CancelledError:
        if remote_task_id and not terminal_seen:
            await _cancel_and_wait(url, row["token"], remote_task_id)
        raise
    finally:
        await client.aclose()


# -- remote node: outputs, workspaces, sweep ---------------------------------

def _workspace_from_meta(meta: dict) -> dict:
    ws = meta.get("computer_workspace")
    return ws if isinstance(ws, dict) else {}


def scan_outputs(outputs_dir: str) -> list[dict]:
    base = Path(outputs_dir)
    if not base.exists():
        return []
    if base.is_symlink():
        raise ComputerError("bad_path", "outputs 目录不能是符号链接")
    if not base.is_dir():
        raise ComputerError("bad_path", "outputs 不是目录")
    items: list[dict] = []
    total = 0
    for root, dirs, names in os.walk(base, followlinks=False):
        for d in dirs:
            if os.path.islink(os.path.join(root, d)):
                raise ComputerError("bad_path", f"符号链接路径不被接受：{d}")
        for name in names:
            full = Path(root) / name
            if full.is_symlink():
                raise ComputerError("bad_path", f"符号链接路径不被接受：{name}")
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            try:
                rel = computers.safe_relative_path(rel)
            except ValueError:
                raise ComputerError("bad_path", f"非法产物路径：{rel}") from None
            if not full.is_file():
                continue
            size = full.stat().st_size
            if size > MAX_OUTPUT_BYTES:
                raise ComputerError("too_large", f"产物超过上限：{rel}（单文件最大 50 MB）")
            total += size
            if total > MAX_OUTPUT_TOTAL_BYTES:
                raise ComputerError("too_large", f"产物合计超过上限：{rel}（合计最大 200 MB）")
            if len(items) + 1 > MAX_OUTPUT_FILES:
                raise ComputerError("too_large", f"产物数量超过上限：{rel}（最多 {MAX_OUTPUT_FILES} 个文件）")
            items.append({"name": rel, "size": size, "sha256": sha256_file(full)})
    items.sort(key=lambda x: x["name"])
    return items


def _terminal_payload(db, task: dict) -> dict:
    rid = task["id"]
    meta = _task_meta(task)
    status = task["status"]
    if status not in FINAL_STATUSES:
        return {"remote_task_id": rid, "status": status}
    outputs = meta.get("computer_outputs")
    if status in ("succeeded", "over_limit") and outputs is None:
        ws = _workspace_from_meta(meta)
        try:
            scanned = scan_outputs(ws.get("outputs_dir") or "")
        except ComputerError as e:
            # Outputs over limits / bad paths turn the remote task into a failure.
            db.update_task(rid, status="failed", error=computers.error_text(
                {"name": meta.get("computer_origin_name") or ""}, e.code, e.message,
                fallback_id=meta.get("computer_id") or ""), finished_at=time.time())
            meta["computer_error_code"] = e.code
            db.update_task(rid, meta=json.dumps(meta, ensure_ascii=False))
            task = db.get_task(rid) or task
            status = task["status"]
            outputs = []
        else:
            meta["computer_outputs"] = scanned
            db.update_task(rid, meta=json.dumps(meta, ensure_ascii=False))
            outputs = scanned
    if outputs is None:
        outputs = []
    error_code = str(meta.get("computer_error_code") or "")
    if status == "failed" and not error_code:
        error_code = "remote_error"
    elif status == "cancelled" and not error_code:
        error_code = "cancelled"
    elif status == "over_limit" and not error_code:
        error_code = "over_limit"
    stats = {
        "rounds": int(task.get("rounds") or 0),
        "tool_calls": int(task.get("tool_calls") or 0),
        "prompt_tokens": int(task.get("prompt_tokens") or 0),
        "completion_tokens": int(task.get("completion_tokens") or 0),
    }
    return {
        "remote_task_id": rid, "status": status, "result": task.get("result"),
        "error": task.get("error") or "", "error_code": error_code,
        "stats": stats, "outputs": outputs,
        "warnings": meta.get("computer_warnings") or [],
    }


def _release_workspace(meta: dict) -> bool:
    ws = _workspace_from_meta(meta)
    workdir = ws.get("workdir") or ""
    mode = meta.get("computer_mode") or ("task" if not ws.get("session_root") else "chat")
    target_str = ws.get("turn_dir") or ws.get("root")
    if not target_str:
        return False
    base = Path(workdir) if workdir else None
    target = Path(target_str)
    if base is not None and not _is_inside(base, target):
        return False
    try:
        if target.exists() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.is_symlink():
            target.unlink()
        return True
    except OSError:
        return False


def sweep_workspaces(db, now: float | None = None, days: float = WORKSPACE_SWEEP_DAYS) -> int:
    """Clean old unreleased task/turn workspaces and idle chat session workspaces."""
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    removed = 0
    session_roots: dict[str, float] = {}
    rows = db.all("SELECT * FROM tasks WHERE meta LIKE '%computer_remote%'")
    for row in rows:
        meta = _task_meta(row)
        if not meta.get("computer_remote"):
            continue
        ws = _workspace_from_meta(meta)
        if not ws:
            continue
        workdir = ws.get("workdir") or ""
        base = Path(workdir) if workdir else None
        finished = float(row.get("finished_at") or row.get("created_at") or 0)
        mode = meta.get("computer_mode") or ("task" if not ws.get("session_root") else "chat")
        if meta.get("computer_released"):
            pass
        elif row["status"] in FINAL_STATUSES and finished and finished <= cutoff:
            target = Path(ws.get("turn_dir") or ws.get("root") or "")
            if target and (base is None or _is_inside(base, target)):
                try:
                    if target.exists() and not target.is_symlink():
                        shutil.rmtree(target)
                        removed += 1
                except OSError:
                    pass
            meta["computer_released"] = True
            db.update_task(row["id"], meta=json.dumps(meta, ensure_ascii=False))
        if mode == "chat" and ws.get("session_root"):
            root = ws["session_root"]
            session_roots[root] = max(session_roots.get(root, 0), finished or row.get("created_at") or 0)
    for root_str, last in session_roots.items():
        root = Path(root_str)
        try:
            mtime = root.stat().st_mtime if root.exists() else 0
        except OSError:
            mtime = 0
        if root.exists() and max(mtime, last) <= cutoff:
            try:
                shutil.rmtree(root)
                removed += 1
            except OSError:
                pass
    return removed


# -- remote node: HTTP routes ------------------------------------------------

def register(api, state) -> None:
    db = state.db

    @api.exception_handler(_HttpError)
    async def _http_error_handler(request: Request, exc: _HttpError):
        return _json_error(exc.status, exc.code, exc.detail)

    def guard(request: Request) -> dict:
        if request.headers.get("origin"):
            raise _HttpError(403, "forbidden", "cross-origin requests are not allowed")
        row = db.find_token(extract_token(request.headers))
        if row is None:
            raise _HttpError(401, "unauthorized", "missing or invalid access token")
        if not has_computer(row):
            raise _HttpError(403, "forbidden", "this access token is not allowed to use the computer endpoints")
        db.touch_token(row["id"])
        return row

    async def read_limited(request: Request, limit: int, detail: str) -> bytes:
        length = request.headers.get("content-length")
        if length and length.isdigit() and int(length) > limit:
            raise _HttpError(413, "too_large", detail)
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > limit:
                raise _HttpError(413, "too_large", detail)
        return bytes(data)

    async def body_json(request: Request) -> dict:
        raw = await read_limited(request, MAX_JSON_BYTES, "请求体超过上限")
        try:
            body = json.loads(raw.decode("utf-8") or "null")
        except Exception:
            raise _HttpError(400, "bad_request", "请求体不是有效的 JSON")
        if not isinstance(body, dict):
            raise _HttpError(400, "bad_request", "请求体必须是 JSON 对象")
        return body

    def remote_task(rid: str) -> dict:
        task = db.get_task(rid)
        if task is None or not _task_meta(task).get("computer_remote"):
            raise _HttpError(404, "not_found", "远端任务不存在")
        return task

    @api.get("/computer/hello")
    def computer_hello(request: Request):
        guard(request)
        return {"name": SERVER_NAME, "version": __version__,
                "instance_id": computers.instance_id(db),
                "backends": computers.P0_BACKENDS(db),
                "capabilities": ["tasks", "cancel", "files", "probe"]}

    @api.get("/computer/models")
    async def computer_models(request: Request, backend: str = "mrouteagent"):
        """The models this node's ``backend`` currently offers (ADR 0135)."""
        guard(request)
        backend = str(backend or "mrouteagent").strip().lower()
        if backend not in computers.P0_BACKENDS(db):
            raise _HttpError(400, "incompatible", f"本节点不支持后端 {backend}")
        models = await computer_backends.list_models(backend, db)
        return {"backend": backend, "models": models}

    @api.post("/computer/probe")
    async def computer_probe(request: Request):
        guard(request)
        body = await body_json(request)
        workdir = body.get("workdir")
        path, problem = _probe_workdir(workdir if isinstance(workdir, str) else "")
        if path is None:
            raise _HttpError(400, "workdir", problem or "工作目录不可用")
        return {"ok": True, "writable": True, "error": ""}

    @api.post("/computer/tasks")
    async def computer_submit(request: Request):
        guard(request)
        payload = await body_json(request)
        local_instance = computers.instance_id(db)
        backend = str(payload.get("backend") or "mrouteagent")
        available = computers.P0_BACKENDS(db)
        if backend not in available:
            raise _HttpError(400, "incompatible", f"本节点不支持后端 {backend}")
        origin_instance = str(payload.get("origin_instance_id") or "")
        # A terminal CLI backend on this very node is not a loop (ADR 0135): the
        # CLI never routes the turn back into MRouteAgent. mrouteagent stays refused.
        self_origin = origin_instance == local_instance
        terminal_self = self_origin and computers.allows_self_dispatch(backend)
        if self_origin and not terminal_self:
            raise _HttpError(403, "self", "不能把本机自身作为电脑派发")
        hop_raw = payload.get("computer_hop", 0)
        if isinstance(hop_raw, bool) or not isinstance(hop_raw, int) or hop_raw < 0:
            raise _HttpError(400, "bad_request", "computer_hop 必须是非负整数")
        visited = payload.get("visited")
        if visited is None:
            visited = []
        if not isinstance(visited, list) or any(not isinstance(x, str) for x in visited):
            raise _HttpError(400, "bad_request", "visited 必须是字符串列表")
        # A self dispatch carries this node in `visited` as its origin; only that
        # exact shape is allowed, any other self hit still means loop.
        self_visited = terminal_self and visited == [local_instance]
        if hop_raw > MAX_COMPUTER_HOP or (local_instance in visited and not self_visited):
            raise _HttpError(403, "loop", "电脑链路成环或超过最大跳数")

        # Payload validation.
        def need_str(key: str, allow_empty: bool = False) -> str:
            value = payload.get(key)
            if not isinstance(value, str) or (not allow_empty and not value.strip()):
                raise _HttpError(400, "bad_request", f"载荷缺少有效的 {key}")
            return value

        key = need_str("idempotency_key")
        origin_task = need_str("origin_task_id")
        mode = payload.get("mode")
        if mode not in ("task", "chat"):
            raise _HttpError(400, "bad_request", "mode 必须是 task 或 chat")
        origin_session = str(payload.get("origin_session_id") or "")
        if mode == "chat" and not origin_session:
            raise _HttpError(400, "bad_request", "chat 模式需要 origin_session_id")
        workdir_raw = need_str("workdir")
        instruction = payload.get("instruction")
        if not isinstance(instruction, str):
            raise _HttpError(400, "bad_request", "instruction 必须是字符串")
        context = payload.get("context")
        if context is None:
            context = []
        if not isinstance(context, list) or any(
                not isinstance(m, dict) or m.get("role") not in ("user", "assistant")
                or not isinstance(m.get("content"), str) for m in context):
            raise _HttpError(400, "bad_request", "context 必须是 user/assistant 文本消息列表")
        extra_system = payload.get("extra_system") or ""
        if not isinstance(extra_system, str):
            raise _HttpError(400, "bad_request", "extra_system 必须是字符串")
        agent_def = payload.get("agent")
        if not isinstance(agent_def, dict):
            raise _HttpError(400, "bad_request", "agent 必须是对象")
        inputs = payload.get("inputs")
        if inputs is None:
            inputs = []
        if not isinstance(inputs, list):
            raise _HttpError(400, "bad_request", "inputs 必须是列表")
        manifest: list[dict] = []
        for entry in inputs:
            if not isinstance(entry, dict):
                raise _HttpError(400, "bad_request", "inputs 条目格式不正确")
            name = entry.get("name")
            try:
                name = computers.safe_relative_path(str(name or ""))
                if "/" in name:
                    raise ValueError()
            except ValueError:
                raise _HttpError(400, "bad_path", f"非法输入文件名：{name}") from None
            size = entry.get("size")
            sha = entry.get("sha256")
            if not isinstance(size, int) or size < 0 or not isinstance(sha, str) or not sha:
                raise _HttpError(400, "bad_request", "inputs 条目缺少 size/sha256")
            if size > MAX_INPUT_BYTES:
                raise _HttpError(413, "too_large", f"输入文件超过 50 MB：{name}")
            manifest.append({"name": name, "size": size, "sha256": sha})
        deadline_raw = payload.get("deadline_s") or 0
        if isinstance(deadline_raw, bool) or not isinstance(deadline_raw, (int, float)) or deadline_raw < 0:
            raise _HttpError(400, "bad_request", "deadline_s 必须是非负数字")
        deadline = float(deadline_raw)

        workdir, problem = _probe_workdir(workdir_raw)
        if workdir is None:
            raise _HttpError(400, "workdir", problem or "远程工作目录不可用")
        norm_workdir = computers.normalize_workdir(workdir_raw)
        try:
            paths = workspace_paths(norm_workdir, mode, origin_instance, origin_session, key)
        except ComputerError as e:
            raise _HttpError(400, e.code, e.message) from None

        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        existing = db.one(
            "SELECT * FROM tasks WHERE json_valid(meta) "
            "AND json_extract(meta, '$.computer_idempotency.origin_instance_id') = ? "
            "AND json_extract(meta, '$.computer_idempotency.key') = ? LIMIT 1",
            (origin_instance, key))
        if existing is not None:
            old_meta = _task_meta(existing)
            old_hash = (old_meta.get("computer_idempotency") or {}).get("hash")
            if old_hash != payload_hash:
                raise _HttpError(409, "conflict", "同一幂等键的载荷不同")
            return {"remote_task_id": existing["id"], "status": existing["status"]}

        # Create workspace directories.
        try:
            Path(paths["inputs_dir"]).mkdir(parents=True, exist_ok=True)
            Path(paths["outputs_dir"]).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise _HttpError(400, "workdir", f"无法创建工作区：{e}") from None

        settings = load_settings(db)
        agent_model = agent_def.get("model") if isinstance(agent_def.get("model"), dict) else {}
        computer_model = str(payload.get("computer_model") or "").strip()
        if backend == "mrouteagent" and computer_model:
            # The computer record pins the model on a mrouteagent node (ADR 0135).
            agent_model = {"pin": computer_model}
        model_info = computers.resolve_remote_model(
            db, agent_model, mode, settings,
            computer_name=str(payload.get("origin_computer_name") or ""))
        rid = "rcpt_" + secrets.token_hex(8)
        session_id = "s_" + secrets.token_hex(8)
        meta = {
            "computer_remote": True,
            "computer_id": str(payload.get("origin_computer_id") or ""),
            "computer_origin_name": str(payload.get("origin_computer_name") or ""),
            "computer_origin": {"instance_id": origin_instance, "task_id": origin_task,
                                "session_id": origin_session},
            "computer_visited": [*visited, local_instance],
            "computer_hop": hop_raw,
            "computer_mode": mode,
            "computer_deadline": deadline if deadline and deadline > 0 else None,
            "computer_idempotency": {"origin_instance_id": origin_instance, "key": key,
                                     "hash": payload_hash},
            "computer_workspace": {**paths, "workdir": norm_workdir},
            "computer_payload": payload,
            "computer_warnings": [],
            "computer_model": model_info,
            "computer_inputs_pending": [m["name"] for m in manifest],
            "computer_released": False,
        }
        with db._lock:
            existing = db.one(
                "SELECT * FROM tasks WHERE json_valid(meta) "
                "AND json_extract(meta, '$.computer_idempotency.origin_instance_id') = ? "
                "AND json_extract(meta, '$.computer_idempotency.key') = ? LIMIT 1",
                (origin_instance, key))
            if existing is not None:
                old_meta = _task_meta(existing)
                if (old_meta.get("computer_idempotency") or {}).get("hash") != payload_hash:
                    raise _HttpError(409, "conflict", "同一幂等键的载荷不同")
                return {"remote_task_id": existing["id"], "status": existing["status"]}
            db.insert_session(session_id, paths["cwd"], "computer", f"computer:{origin_task}", "computer")
            db.update_session(session_id, messages=json.dumps(context, ensure_ascii=False))
            db.insert_task(rid, instruction, paths["cwd"], "computer", session_id, mode,
                           timeout_s=deadline or None, meta=meta, agent="")
        state.tasks.emit(rid, "status", {"status": "queued"})
        if manifest:
            # Wait for inputs before queueing; PUT inputs enqueues when complete.
            pass
        else:
            state.tasks.enqueue_remote(rid)
        return {"remote_task_id": rid, "status": "queued"}

    @api.get("/computer/tasks/{remote_task_id}")
    def computer_task_status(request: Request, remote_task_id: str):
        guard(request)
        task = remote_task(remote_task_id)
        return _terminal_payload(db, task)

    @api.post("/computer/tasks/{remote_task_id}/cancel")
    async def computer_cancel(request: Request, remote_task_id: str):
        guard(request)
        task = remote_task(remote_task_id)
        if task["status"] not in FINAL_STATUSES:
            computer_backends.cancel(remote_task_id, BACKEND_PROCS)
            state.tasks.cancel(remote_task_id)
        fresh = db.get_task(remote_task_id) or task
        return {"remote_task_id": remote_task_id, "status": fresh["status"]}

    @api.put("/computer/tasks/{remote_task_id}/inputs/{path:path}")
    async def computer_upload_input(request: Request, remote_task_id: str, path: str):
        guard(request)
        task = remote_task(remote_task_id)
        try:
            name = computers.safe_relative_path(path)
            if "/" in name:
                raise ValueError()
        except ValueError:
            raise _HttpError(400, "bad_path", "非法输入路径") from None
        meta = _task_meta(task)
        pending = meta.get("computer_inputs_pending")
        if not isinstance(pending, list):
            pending = []
        if task["status"] in FINAL_STATUSES or (task["status"] == "running"):
            raise _HttpError(409, "conflict", "任务已不在等待输入状态")
        if name not in pending:
            raise _HttpError(409 if name in (meta.get("computer_inputs_done") or []) else 400,
                             "conflict" if name in (meta.get("computer_inputs_done") or []) else "bad_path",
                             "该输入文件未声明或已上传")
        manifest = {m["name"]: m for m in (meta.get("computer_payload") or {}).get("inputs") or []
                    if isinstance(m, dict)}
        entry = manifest.get(name)
        if entry is None:
            raise _HttpError(400, "bad_path", "未声明的输入文件")
        data = await read_limited(request, MAX_INPUT_BYTES, "输入文件超过 50 MB")
        expected_sha = (request.headers.get("x-content-sha256") or "").strip().lower()
        if not expected_sha:
            raise _HttpError(400, "bad_request", "缺少 X-Content-Sha256")
        if len(data) != int(entry.get("size") or 0) or sha256_bytes(data) != str(entry.get("sha256") or ""):
            raise _HttpError(400, "checksum", f"输入文件校验不一致：{name}")
        if expected_sha != sha256_bytes(data):
            raise _HttpError(400, "checksum", f"输入文件校验不一致：{name}")
        ws = _workspace_from_meta(meta)
        target = Path(ws.get("inputs_dir") or "") / name
        base = Path(ws.get("inputs_dir") or "")
        if not ws.get("inputs_dir") or not _is_inside(base, target):
            raise _HttpError(400, "bad_path", "非法输入路径")
        try:
            _atomic_write(target, data)
        except OSError as e:
            raise _HttpError(400, "workdir", f"写入输入文件失败：{e}") from None
        meta["computer_inputs_pending"] = [n for n in pending if n != name]
        done = list(meta.get("computer_inputs_done") or [])
        if name not in done:
            done.append(name)
        meta["computer_inputs_done"] = done
        db.update_task(remote_task_id, meta=json.dumps(meta, ensure_ascii=False))
        if not meta["computer_inputs_pending"]:
            state.tasks.enqueue_remote(remote_task_id)
        return {"ok": True, "name": name, "bytes": len(data),
                "pending": meta["computer_inputs_pending"]}

    @api.get("/computer/tasks/{remote_task_id}/outputs/{path:path}")
    def computer_download_output(request: Request, remote_task_id: str, path: str):
        guard(request)
        task = remote_task(remote_task_id)
        try:
            rel = computers.safe_relative_path(path)
        except ValueError:
            raise _HttpError(400, "bad_path", "非法产物路径") from None
        payload = _terminal_payload(db, task)
        task = db.get_task(remote_task_id) or task
        meta = _task_meta(task)
        if task["status"] not in FINAL_STATUSES:
            raise _HttpError(409, "conflict", "任务尚未结束")
        outputs = meta.get("computer_outputs") or []
        entry = next((o for o in outputs if o.get("name") == rel), None)
        if entry is None:
            raise _HttpError(404, "not_found", "产物不存在")
        ws = _workspace_from_meta(meta)
        base = Path(ws.get("outputs_dir") or "")
        target = base.joinpath(*rel.split("/"))
        cur = base
        for part in rel.split("/"):
            cur = cur / part
            if cur.is_symlink():
                raise _HttpError(400, "bad_path", "符号链接路径不被接受")
        if not _is_inside(base, target):
            raise _HttpError(400, "bad_path", "非法产物路径")
        if not target.is_file():
            raise _HttpError(404, "not_found", "产物不存在")
        return FileResponse(str(target), media_type="application/octet-stream",
                            filename=rel,
                            headers={"X-Content-Sha256": str(entry.get("sha256") or ""),
                                     "Content-Length": str(int(entry.get("size") or target.stat().st_size))})

    @api.post("/computer/tasks/{remote_task_id}/release")
    def computer_release(request: Request, remote_task_id: str):
        guard(request)
        task = remote_task(remote_task_id)
        meta = _task_meta(task)
        _release_workspace(meta)
        meta["computer_released"] = True
        db.update_task(remote_task_id, meta=json.dumps(meta, ensure_ascii=False))
        return {"ok": True}
