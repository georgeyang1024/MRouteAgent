"""Node-local execution backends for computer tasks (ADR 0130 §6, ADR 0134).

A computer node declares the CLI backends it actually has via ``node_backends``;
the HTTP control/file channel stays in ``computer_transport`` and every backend
runs inside a workspace with a minimal, backend-specific environment.  No
credential ever enters a task payload, a log, the database or an API response.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
import yaml

from .winproc import hidden_creationflags

log = logging.getLogger(__name__)

BACKEND_ENV = "MROUTEAGENT_COMPUTER_BACKENDS"
CLI_BACKENDS = ("dsh", "pi", "opencode", "claude", "codex")
BASE_ENV_KEYS = (
    "PATH", "HOME", "CODEX_HOME", "LANG", "LC_ALL", "TERM", "TMPDIR", "TEMP", "TMP",
    "USER", "LOGNAME", "SHELL", "NO_PROXY", "no_proxy",
    "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
    "ALL_PROXY", "all_proxy",
)
MAX_PROMPT_CHARS = 40_000
MAX_ERROR_CHARS = 300
MODELS_TIMEOUT_S = 30.0
IS_WINDOWS = sys.platform == "win32"
DETECT_CACHE_TTL_S = 30.0
_DETECT_CACHE: dict[str, tuple[float, tuple[str, ...]]] = {}

SECRET_RE = re.compile(
    r"(?:(?:sk|oc_sk|Bearer|api[_-]?key|token|secret|password)\s*[:=]?\s*)[A-Za-z0-9_+./-]{12,}",
    re.IGNORECASE,
)
_DSH_REF_RE = re.compile(r"^\s{2}([A-Z0-9_]+):\s*\"?([^\"\s#]+)\"?\s*$", re.M)
_OPENCODE_KEY_RE = re.compile(
    r'"opencode-go"\s*:\s*\{[^}]*"apiKey"\s*:\s*"([^"]+)"', re.S)
_HERMES_BRIDGE_RE = re.compile(
    r'-\s*name:\s*opencode-go-bridge\s+base_url:\s*(\S+)\s+api_key:\s*(\S+)', re.S)


@dataclass
class BackendSpec:
    backend: str
    cwd: str
    inputs_dir: str
    outputs_dir: str
    instruction: str
    context: list[dict] = field(default_factory=list)
    extra_system: str = ""
    agent_def: dict = field(default_factory=dict)
    deadline_s: float | None = None
    task_id: str = ""
    model: str = ""  # the computer record's chosen model (ADR 0135); '' = backend default


@dataclass
class BackendResult:
    ok: bool
    result: str = ""
    error: str = ""
    error_code: str = ""
    stats: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _empty_stats() -> dict:
    return {"rounds": 0, "tool_calls": 0, "prompt_tokens": 0, "completion_tokens": 0}


def _clip(text: Any, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[:limit] + "…"


def sanitize_error(text: Any, limit: int = MAX_ERROR_CHARS) -> str:
    """Strip credential-shaped strings from an error before it can be stored."""
    cleaned = SECRET_RE.sub("[已脱敏]", str(text or ""))
    cleaned = cleaned.replace("\x00", "")
    return _clip(" ".join(cleaned.split()), limit)


# -- credential discovery (read from this node only, never echoed) ------------

def _dsh_refs() -> dict[str, str]:
    path = Path.home() / ".dsh" / ".credentials.yaml"
    try:
        return dict(_DSH_REF_RE.findall(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError):
        return {}


def _dsh_credential() -> str:
    return os.environ.get("OPENCODE_GO_API_KEY", "").strip() or _dsh_refs().get("OPENCODE_GO_API_KEY", "")


def _pi_credential() -> str:
    env = os.environ.get("OPENCODE_API_KEY", "").strip()
    if env:
        return env
    try:
        raw = (Path.home() / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8")
        match = _OPENCODE_KEY_RE.search(raw)
        if match:
            return match.group(1).strip()
    except (OSError, UnicodeError):
        pass
    refs = _dsh_refs()
    return (refs.get("OPENCODE_API_KEY") or refs.get("OPENCODE_GO_API_KEY") or "").strip()


def _opencode_executable() -> str:
    path = shutil.which("opencode")
    if path:
        return path
    candidate = Path.home() / ".opencode" / "bin" / "opencode"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        try:
            done = subprocess.run([str(candidate), "--version"], capture_output=True,
                                  timeout=5, check=False,
                                  **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {}))
            if done.returncode == 0:
                return str(candidate)
        except (OSError, subprocess.SubprocessError):
            return ""
    return ""


def _hermes_bridge() -> tuple[str, str]:
    """Local OpenAI-compatible bridge configured for Hermes (base_url, key)."""
    try:
        raw = (Path.home() / ".hermes" / "config.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return "", ""
    match = _HERMES_BRIDGE_RE.search(raw)
    return (match.group(1).strip(), match.group(2).strip()) if match else ("", "")


def _codex_auth_json_key() -> str:
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if not codex_home:
        return ""
    try:
        auth = json.loads((Path(codex_home) / "auth.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return ""
    if not isinstance(auth, dict):
        return ""
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "api_key"):
        if isinstance(auth.get(key), str) and auth[key].strip():
            return auth[key].strip()
    return str((auth.get("tokens") or {}).get("access_token") or "").strip()


def _codex_credential() -> tuple[str, str]:
    """(api_key, base_url) for codex 0.180 from this node only."""
    hermes_base, hermes_key = _hermes_bridge()
    key = (os.environ.get("CODEX_API_KEY", "").strip()
           or os.environ.get("OPENAI_API_KEY", "").strip()
           or _codex_auth_json_key()
           or hermes_key)
    base = (os.environ.get("OPENAI_BASE_URL", "").strip()
            or os.environ.get("CODEX_BASE_URL", "").strip()
            or hermes_base)
    return key, base


def _backend_credential(backend: str) -> dict[str, str]:
    if backend == "dsh":
        key = _dsh_credential()
        return {"OPENCODE_GO_API_KEY": key} if key else {}
    if backend == "pi":
        key = _pi_credential()
        return {"OPENCODE_API_KEY": key} if key else {}
    # opencode reads its own config under HOME; claude/codex use their own CLI
    # auth stores or an explicit key in this node's environment.
    if backend == "claude" and os.environ.get("ANTHROPIC_API_KEY"):
        return {"ANTHROPIC_API_KEY": os.environ["ANTHROPIC_API_KEY"]}
    if backend == "codex":
        key, base = _codex_credential()
        # Never inject the key into a context with no matching endpoint.
        if key and base:
            return {"CODEX_API_KEY": key, "OPENAI_BASE_URL": base}
        return {}
    return {}


def _safe_proxy(value: str) -> str:
    """Keep proxy host/port (including IPv6 brackets) but drop any userinfo."""
    try:
        parts = urlsplit(value)
        if parts.username or parts.password:
            hostport = parts.netloc.rsplit("@", 1)[-1]
            return urlunsplit((parts.scheme, hostport, parts.path, parts.query, parts.fragment))
    except ValueError:
        return ""
    return value


def _child_env(backend: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {}
    for key in BASE_ENV_KEYS:
        value = os.environ.get(key)
        if value is None:
            continue
        env[key] = _safe_proxy(value) if "PROXY" in key.upper() else value
    # A CLI's own HOME config is needed (opencode.json, credentials, auth store).
    env.update(_backend_credential(backend))
    if extra:
        env.update(extra)
    return env


def _is_available(backend: str) -> bool:
    if backend == "dsh":
        return bool(shutil.which("dsh") and _dsh_credential())
    if backend == "pi":
        return bool(shutil.which("pi") and _pi_credential())
    if backend == "opencode":
        return bool(_opencode_executable())
    if backend == "claude":
        return bool(shutil.which("claude"))  # 仅桩测：本机未安装
    if backend == "codex":
        key, base = _codex_credential()
        return bool(shutil.which("codex") and key and base)
    return False


def detected_backends() -> list[str]:
    """Backends whose CLI (and required credential, when applicable) is present.

    Cached briefly so anonymous/frequent hello calls cannot spawn subprocesses
    repeatedly and exhaust the thread pool (security review).
    """
    fingerprint = "\0".join(
        os.environ.get(k, "") for k in ("PATH", "HOME", "CODEX_HOME", "OPENCODE_GO_API_KEY",
                                         "OPENCODE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
                                         "CODEX_API_KEY", "OPENAI_BASE_URL", "CODEX_BASE_URL"))
    now = time.monotonic()
    hit = _DETECT_CACHE.get(fingerprint)
    if hit is not None and now - hit[0] < DETECT_CACHE_TTL_S:
        return list(hit[1])
    found = tuple(b for b in CLI_BACKENDS if _is_available(b))
    _DETECT_CACHE.clear()
    _DETECT_CACHE[fingerprint] = (now, found)
    return list(found)


def node_backends(db=None) -> list[str]:
    """Backends this node declares in /computer/hello (ADR 0134 §1).

    ``MROUTEAGENT_COMPUTER_BACKENDS`` restricts the declaration to a ``|``-separated
    allowlist; it never bypasses availability detection.  ``mrouteagent`` is always
    included as the base protocol backend.
    """
    detected = detected_backends()
    allow_raw = os.environ.get(BACKEND_ENV)
    if allow_raw is not None and allow_raw.strip():
        allow = {part.strip().lower() for part in re.split(r"[|,;\s]+", allow_raw) if part.strip()}
        selected = [b for b in detected if b in allow]
    else:
        selected = detected
    return ["mrouteagent", *selected]


# -- prompt composition and output parsing -----------------------------------

def _environment_note(spec: BackendSpec) -> str:
    """Explicit absolute output directory so direct /computer/tasks submissions
    (which bypass the controller's <computer_environment>) also land files in
    the only directory scan_outputs collects (ADR 0130 §5)."""
    if "<computer_environment>" in (spec.instruction or ""):
        return ""
    return (
        "\n\n<computer_environment>\n"
        f"Working directory: {spec.cwd}\n"
        f"This turn's input directory: {spec.inputs_dir}\n"
        f"This turn's output directory (absolute path): {spec.outputs_dir}\n"
        "When the task asks to produce any file, create it directly inside the output directory "
        "using that absolute path (with your file-write tool or shell). Only regular files "
        "inside that exact directory are collected and returned; files elsewhere are NOT returned.\n"
        "</computer_environment>"
    )


def _compose_prompt(spec: BackendSpec, system_flag: bool) -> tuple[str, str]:
    system_text = "\n\n".join(
        part.strip() for part in (str(spec.agent_def.get("prompt") or ""), str(spec.extra_system or ""))
        if part and str(part).strip()
    )
    history = "\n\n".join(
        f"{m.get('role')}: {m.get('content')}" for m in (spec.context or [])
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
    )
    parts = []
    if history:
        parts.append("<历史对话>\n" + _clip(history, MAX_PROMPT_CHARS) + "\n</历史对话>")
    parts.append(str(spec.instruction or "") + _environment_note(spec))
    instruction = "\n\n".join(parts)
    if system_flag:
        return instruction, _clip(system_text, MAX_PROMPT_CHARS)
    if system_text:
        instruction = "<角色与规则>\n" + _clip(system_text, MAX_PROMPT_CHARS) + "\n</角色与规则>\n\n" + instruction
    return instruction, ""


def _ndjson_events(stdout: str) -> list[dict]:
    events = []
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


def _usage_from(usage: Any, in_keys: tuple[str, ...], out_keys: tuple[str, ...]) -> tuple[int, int]:
    if not isinstance(usage, dict):
        return 0, 0
    pin = next((int(usage[k]) for k in in_keys if isinstance(usage.get(k), (int, float))), 0)
    pout = next((int(usage[k]) for k in out_keys if isinstance(usage.get(k), (int, float))), 0)
    return max(0, pin), max(0, pout)


def _parse_dsh(stdout: str) -> tuple[str, dict, list[str]]:
    stats = _empty_stats()
    texts, final_text = [], ""
    pin, pout = 0, 0
    for event in _ndjson_events(stdout):
        kind = str(event.get("type") or "")
        if kind == "final" and isinstance(event.get("text"), str):
            final_text = event["text"]
        elif kind == "text" and isinstance(event.get("text"), str):
            texts.append(event["text"])
        elif kind in ("tool_call", "tool_start", "tool_use"):
            stats["tool_calls"] += 1
        elif kind == "status":
            if event.get("phase") == "step_end":
                i, o = _usage_from(event.get("usage"), ("inputTokens", "input_tokens"),
                                   ("outputTokens", "output_tokens"))
                pin, pout = max(pin, i), max(pout, o)
            if isinstance(event.get("turn"), int) and event["turn"] > stats["rounds"]:
                stats["rounds"] = event["turn"]
    text = final_text if final_text else "".join(texts)
    stats["rounds"] = stats["rounds"] or 1
    stats["prompt_tokens"], stats["completion_tokens"] = pin, pout
    return text.strip(), stats, []


def _parse_opencode(stdout: str) -> tuple[str, dict, list[str]]:
    stats = _empty_stats()
    texts = []
    pin, pout = 0, 0
    events = _ndjson_events(stdout)
    for event in events:
        kind = str(event.get("type") or "")
        part = event.get("part") if isinstance(event.get("part"), dict) else {}
        if kind == "text":
            if isinstance(part.get("text"), str):
                texts.append(part["text"])
            elif isinstance(event.get("text"), str):
                texts.append(event["text"])
        elif kind == "step_finish":
            stats["rounds"] += 1
            i, o = _usage_from(part.get("tokens") or event.get("tokens"),
                               ("input", "input_tokens"), ("output", "output_tokens"))
            pin += i
            pout += o
        elif kind == "tool_use" or part.get("type") in ("tool-invocation", "tool-call"):
            stats["tool_calls"] += 1
    if not events:
        return stdout.strip(), stats, []
    stats["rounds"] = stats["rounds"] or 1
    stats["prompt_tokens"], stats["completion_tokens"] = pin, pout
    return "".join(texts).strip(), stats, []


def _parse_plain(stdout: str) -> tuple[str, dict, list[str]]:
    text = (stdout or "").strip()
    if text.startswith("{") and "\n" not in text:
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("text"), str):
            return obj["text"].strip(), _empty_stats() | {"rounds": 1}, []
    stats = _empty_stats()
    stats["rounds"] = 1 if text else 0
    return text, stats, []


def _parse_claude(stdout: str) -> tuple[str, dict, list[str]]:
    raw = (stdout or "").strip()
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            stats = _empty_stats()
            usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
            stats["prompt_tokens"], stats["completion_tokens"] = _usage_from(
                usage, ("input_tokens",), ("output_tokens",))
            stats["rounds"] = max(1, int(obj.get("num_turns") or 1))
            text = obj.get("result")
            if isinstance(text, str) and text.strip():
                return text.strip(), stats, []
    return _parse_plain(stdout)


def _parse_codex(stdout: str) -> tuple[str, dict, list[str]]:
    events = _ndjson_events(stdout)
    if not events:
        return _parse_plain(stdout)
    stats = _empty_stats()
    texts, pin, pout = [], 0, 0
    for event in events:
        kind = str(event.get("type") or "")
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            if isinstance(item.get("text"), str):
                texts.append(item["text"])
        elif kind in ("item.completed", "tool_call") and item.get("type") in (
                "command_execution", "tool_call", "file_change"):
            stats["tool_calls"] += 1
        elif kind == "turn.completed":
            stats["rounds"] += 1
            i, o = _usage_from(event.get("usage") or item.get("usage"),
                               ("input_tokens",), ("output_tokens",))
            pin += i
            pout += o
    stats["rounds"] = stats["rounds"] or 1
    stats["prompt_tokens"], stats["completion_tokens"] = pin, pout
    return "".join(texts).strip(), stats, []


# -- subprocess execution ----------------------------------------------------

def _model_hint(spec: BackendSpec) -> str:
    if spec.model:
        # The computer record's chosen model (ADR 0135) is used verbatim so the
        # adapters keep a provider prefix ("opencode-go/glm-5.3-flash").
        return str(spec.model).strip()
    model = spec.agent_def.get("model") if isinstance(spec.agent_def, dict) else None
    if isinstance(model, dict):
        hint = model.get("pin") or model.get("label") or ""
    else:
        hint = model or ""
    if isinstance(hint, int):
        hint = ""
    hint = str(hint).strip()
    # A pinned label "provider/model" names the provider for this node's model
    # table; CLI adapters that configure their own provider take only the model.
    if "/" in hint and spec.backend in ("pi", "opencode", "codex"):
        hint = hint.rsplit("/", 1)[1]
    return hint


def _dsh_model_patch(spec: BackendSpec) -> tuple[tempfile.TemporaryDirectory | None, str]:
    """A temporary patch overlay pinning dsh's default model (ADR 0135)."""
    raw = str(spec.model or "").strip()
    if not raw:
        return None, ""
    provider, name = raw.split("/", 1) if "/" in raw else ("", raw)
    config: dict[str, str] = {"model": name}
    if provider:
        config["provider"] = provider
    try:
        tmp = tempfile.TemporaryDirectory(prefix="mra-dsh-model-")
        path = Path(tmp.name) / "model.patch.yml"
        path.write_text(yaml.safe_dump([{"id": "agent-default-model", "config": config}],
                                       allow_unicode=True), encoding="utf-8")
        return tmp, str(path)
    except (OSError, yaml.YAMLError):
        return None, ""


def _commands(spec: BackendSpec, instruction: str, system: str) -> tuple[list[str], str | None]:
    """Build argv and optional stdin text for each backend (never via a shell)."""
    model = _model_hint(spec)
    if spec.backend == "dsh":
        argv = ["dsh", "--profile", "headless"]
        patch = Path.home() / ".dsh" / "profiles" / "dsh-tui" / "cordis.patch.yml"
        if patch.is_file():
            argv += ["--patch", str(patch)]
        argv += ["--json", "-"]  # '-' reads the task from stdin, no extra positional args
        return argv, instruction
    if spec.backend == "pi":
        argv = ["pi", "--no-session"]
        if system:
            argv += ["--append-system-prompt", system]
        provider, name = "", ""
        if model:
            if "/" in model:
                provider, name = (model.split("/", 1) if spec.model else model.rsplit("/", 1))
            else:
                name = model
        if not name:
            provider, name = "opencode-go", "glm-5.3-flash"
        argv += ["--provider", provider or "opencode-go", "--model", name, "-p", instruction]
        return argv, None
    if spec.backend == "opencode":
        exe = _opencode_executable()
        argv = [exe or "opencode", "run", "--format", "json", "--auto"]
        if model and "/" in model:
            argv += ["--model", model]
        argv += ["--", instruction]  # prevent option injection via instruction text
        return argv, None
    if spec.backend == "claude":  # 仅桩测：本机未安装
        argv = ["claude", "-p", instruction, "--output-format", "json"]
        if system:
            argv += ["--append-system-prompt", system]
        return argv, None
    if spec.backend == "codex":  # codex CLI 0.180.0 (ADR 0134 §3)
        argv = ["codex", "exec", "--json", "--skip-git-repo-check",
                "--sandbox", "workspace-write", "--ephemeral",
                "-c", 'approval_policy="never"']
        if model:
            argv += ["--model", model]
        argv.append("-")
        return argv, instruction
    raise ValueError(f"不支持的后端：{spec.backend}")


_PARSERS: dict[str, Callable[[str], tuple[str, dict, list[str]]]] = {
    "dsh": _parse_dsh,
    "pi": _parse_plain,
    "opencode": _parse_opencode,
    "claude": _parse_claude,
    "codex": _parse_codex,
}


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _kill_group_now(proc: asyncio.subprocess.Process) -> None:
    _kill_group(proc)
    if proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def cancel(task_id: str, proc_registry: dict[str, Any]) -> bool:
    """Terminate the process group registered for ``task_id`` (idempotent)."""
    proc = proc_registry.pop(task_id, None)
    if proc is None:
        return False
    _kill_group_now(proc)
    return True


async def _execute(spec: BackendSpec, proc_registry: dict[str, Any],
                   argv: list[str], stdin_text: str | None) -> BackendResult:
    stats = _empty_stats()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=spec.cwd, env=_child_env(spec.backend),
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {"start_new_session": True}))
    except (OSError, ValueError) as e:
        return BackendResult(False, error=sanitize_error(f"无法启动后端 {spec.backend}：{e}"),
                             error_code="remote_error", stats=stats)
    proc_registry[spec.task_id] = proc
    deadline = float(spec.deadline_s) if isinstance(spec.deadline_s, (int, float)) and spec.deadline_s > 0 else None
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(stdin_text.encode("utf-8") if stdin_text is not None else None),
            timeout=deadline)
    except asyncio.TimeoutError:
        _kill_group_now(proc)
        try:
            await proc.wait()
        except OSError:
            pass
        return BackendResult(False, error=f"后端 {spec.backend} 超过时限 {deadline:g} 秒",
                             error_code="timeout", stats=stats)
    except asyncio.CancelledError:
        _kill_group_now(proc)
        proc_registry.pop(spec.task_id, None)
        raise
    finally:
        proc_registry.pop(spec.task_id, None)
    stdout, stderr = stdout_b.decode("utf-8", "replace"), stderr_b.decode("utf-8", "replace")
    if proc.returncode != 0:
        detail = sanitize_error(stderr or stdout) or f"退出码 {proc.returncode}"
        return BackendResult(False, error=f"后端 {spec.backend} 执行失败：{detail}",
                             error_code="remote_error", stats=stats)
    text, stats, warnings = _PARSERS[spec.backend](stdout)
    if not text:
        detail = sanitize_error(stderr) or "未返回最终文本"
        return BackendResult(False, error=f"后端 {spec.backend} 无有效结果：{detail}",
                             error_code="remote_error", stats=stats)
    return BackendResult(True, result=text, stats=stats, warnings=warnings)


async def _run_dsh(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    prompt, system = _compose_prompt(spec, system_flag=False)
    argv, stdin_text = _commands(spec, prompt, system)
    tmp, patch_path = _dsh_model_patch(spec)
    if patch_path:
        idx = argv.index("--json") if "--json" in argv else len(argv)
        argv = argv[:idx] + ["--patch", patch_path] + argv[idx:]
    try:
        return await _execute(spec, proc_registry, argv, stdin_text)
    finally:
        if tmp is not None:
            tmp.cleanup()


async def _run_pi(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    prompt, system = _compose_prompt(spec, system_flag=True)
    argv, stdin_text = _commands(spec, prompt, system)
    return await _execute(spec, proc_registry, argv, stdin_text)


async def _run_opencode(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    prompt, system = _compose_prompt(spec, system_flag=False)
    argv, stdin_text = _commands(spec, prompt, system)
    return await _execute(spec, proc_registry, argv, stdin_text)


async def _run_claude(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    prompt, system = _compose_prompt(spec, system_flag=True)
    argv, stdin_text = _commands(spec, prompt, system)
    return await _execute(spec, proc_registry, argv, stdin_text)


async def _run_codex(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    prompt, system = _compose_prompt(spec, system_flag=False)
    argv, stdin_text = _commands(spec, prompt, system)
    return await _execute(spec, proc_registry, argv, stdin_text)


BACKEND_ADAPTERS: dict[str, Callable[[BackendSpec, dict[str, Any]], Any]] = {
    "dsh": _run_dsh,
    "pi": _run_pi,
    "opencode": _run_opencode,
    "claude": _run_claude,
    "codex": _run_codex,
}


async def run(spec: BackendSpec, proc_registry: dict[str, Any]) -> BackendResult:
    adapter = BACKEND_ADAPTERS.get(spec.backend)
    if adapter is None:
        return BackendResult(False, error=f"不支持的后端：{spec.backend}",
                             error_code="unsupported", stats=_empty_stats())
    if not Path(spec.cwd).is_dir():
        return BackendResult(False, error=f"工作目录不可用：{spec.cwd}",
                             error_code="remote_error", stats=_empty_stats())
    return await adapter(spec, proc_registry)


# -- model listing per backend (ADR 0135) -----------------------------------

async def _capture(argv: list[str], env: dict[str, str], timeout: float = MODELS_TIMEOUT_S) -> str:
    """Run a list command and return its stdout, or '' on any failure."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(Path.home()), env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {"start_new_session": True}))
    except (OSError, ValueError):
        return ""
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        _kill_group_now(proc)
        return ""
    return out.decode("utf-8", "replace") if proc.returncode == 0 else ""


def _mrouteagent_models(db) -> list[str]:
    if db is None:
        return []
    rows = db.all(
        "SELECT m.model AS model, p.name AS provider FROM models m "
        "JOIN providers p ON p.id = m.provider_id "
        "WHERE m.enabled = 1 AND p.enabled = 1 ORDER BY p.name, m.model")
    return [f"{r['provider']}/{r['model']}" for r in rows]


class _TolerantYamlLoader(yaml.SafeLoader):
    """dsh profile patches carry ``!!js`` expressions we never evaluate."""


_TolerantYamlLoader.add_multi_constructor("", lambda loader, suffix, node: None)


def _dsh_models() -> list[str]:
    """Models declared in the dsh profile patch the adapter runs with."""
    path = Path.home() / ".dsh" / "profiles" / "dsh-tui" / "cordis.patch.yml"
    try:
        entries = yaml.load(path.read_text(encoding="utf-8"), Loader=_TolerantYamlLoader)
    except (OSError, UnicodeError, yaml.YAMLError):
        return []
    if not isinstance(entries, list):
        return []
    out: list[str] = []
    for entry in entries:
        cfg = entry.get("config") if isinstance(entry, dict) else None
        providers = cfg.get("providers") if isinstance(cfg, dict) else None
        if not isinstance(providers, dict):
            continue
        for pname, pcfg in providers.items():
            models = pcfg.get("models") if isinstance(pcfg, dict) else None
            if not isinstance(models, list):
                continue
            for m in models:
                mid = m.get("id") if isinstance(m, dict) else None
                if isinstance(mid, str) and mid.strip():
                    value = f"{pname}/{mid.strip()}"
                    if value not in out:
                        out.append(value)
    return out


def _pi_models_from_output(text: str) -> list[str]:
    out: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("Warning:"):
            continue
        parts = stripped.split()
        if len(parts) < 2 or parts[0] in ("provider", "Extensions"):
            continue
        value = f"{parts[0]}/{parts[1]}"
        if "/" not in value or value in out:
            continue
        out.append(value)
    return out


def _opencode_models_from_output(text: str) -> list[str]:
    out: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or any(ch.isspace() for ch in stripped) or "/" not in stripped:
            continue
        if stripped not in out:
            out.append(stripped)
    return out


async def _codex_models(client: httpx.AsyncClient | None = None) -> list[str]:
    key, base = _codex_credential()
    if not base:
        return []
    url = base.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    owns = client is None
    client = client or httpx.AsyncClient(timeout=10.0, trust_env=False, follow_redirects=False)
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            return []
        body = resp.json()
    except Exception:
        return []
    finally:
        if owns:
            await client.aclose()
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        mid = item.get("id") if isinstance(item, dict) else None
        if isinstance(mid, str) and mid.strip() and mid.strip() not in out:
            out.append(mid.strip())
    return out


async def list_models(backend: str, db=None) -> list[str]:
    """Models the node's ``backend`` currently offers (ADR 0135).

    mrouteagent: enabled rows in this node's model table (provider/model).
    dsh: models declared in the profile patch the adapter runs with.
    pi: ``pi --list-models`` rows; opencode: ``opencode models`` lines.
    codex: ids from the node-local provider endpoint (its /v1/models).
    """
    backend = str(backend or "mrouteagent").strip().lower()
    if backend == "mrouteagent":
        return _mrouteagent_models(db)
    if backend not in CLI_BACKENDS or backend == "claude":
        return []
    if backend == "dsh":
        return _dsh_models()
    if backend == "pi":
        env = _child_env("pi")
        env.setdefault("PATH", os.environ.get("PATH", ""))
        return _pi_models_from_output(await _capture(["pi", "--list-models"], env))
    if backend == "opencode":
        exe = _opencode_executable()
        if not exe:
            return []
        env = _child_env("opencode")
        env.setdefault("PATH", os.environ.get("PATH", ""))
        return _opencode_models_from_output(await _capture([exe, "models"], env))
    if backend == "codex":
        return await _codex_models()
    return []
