"""Generation jobs (ADR 0091): submit, run in the background, land the files.

A generation is not a turn. `submit` writes a `gen_jobs` row, starts an asyncio
task and returns the id at once; the turn can end, the session can be deleted,
and the job still runs to the end and writes its files. Nothing is resumed
after a restart (the rows of the previous process are marked lost), and a
failure is never retried — the provider has most likely charged for it already,
so its own words go back to the model as they are.

At most MAX_PER_SESSION jobs run at once per session; an image has IMAGE
seconds, a video VIDEO seconds, unless the service card sets its own timeout.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import secrets
import time
from pathlib import Path

import httpx

from . import attachments, genproto
from .attachments import ImageError
from .db import Database
from .tools.fs import resolve_path

# Images and videos share one per-session counter: the limit applies to both kinds together.
MAX_PER_SESSION = 4  # generation jobs running at once, per session
IMAGE_TIMEOUT_S = 300.0  # an image with no result by then has failed
VIDEO_TIMEOUT_S = 1200.0
KINDS = ("image", "video")
DEFAULT_TIMEOUT_S = {"image": IMAGE_TIMEOUT_S, "video": VIDEO_TIMEOUT_S}
ACTIVE_STATUSES = ("queued", "running")
DEFAULT_DURATION_S = genproto.DEFAULT_DURATION_S  # a video with no `duration` from the model
MAX_DURATION_S = genproto.MAX_DURATION_S

# The running worker tasks of this process, by job id. Nothing outlives the
# process: a restart marks what was still going as lost (db.py).
_tasks: dict[str, asyncio.Task] = {}
_finished: dict[str, asyncio.Event] = {}


class GenerationError(Exception):
    """A submission that cannot be taken; the message goes back to the model."""


def service_available(card: dict) -> bool:
    """Whether a saved generation card can actually make a request.

    An address alone only means the card is filled in. OpenAI-compatible and
    Comfy Router services also need a saved key; a self-hosted ComfyUI service
    never sends one. Shared by the panel output and the tool assembly so the
    two can never disagree (spec 0117).
    """
    if not (card.get("base_url") or "").strip():
        return False
    if (card.get("protocol") or "openai") == "comfyui":
        return True
    return bool(card.get("api_key"))


def normalize_duration(raw: object) -> int:
    """Resolve a video's `duration` to whole seconds, or fail before submitting.

    The tool omits it most of the time; the default then is five seconds. A
    numeric string is accepted because callers sometimes send JSON as text;
    fractions, booleans, NaN/infinity and anything outside 1…20 are refused.
    """
    if raw is None:  # the model left the parameter out
        return DEFAULT_DURATION_S
    value: int
    if isinstance(raw, bool):
        raise GenerationError(
            f"`duration` must be a whole number of seconds from 1 to {MAX_DURATION_S}; "
            f"default {DEFAULT_DURATION_S}.")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            raise GenerationError(
                f"`duration` must be a whole number of seconds from 1 to {MAX_DURATION_S}; "
                f"default {DEFAULT_DURATION_S}.")
        value = int(raw)
    elif isinstance(raw, str) and raw.isdigit():
        value = int(raw)
    else:
        raise GenerationError(
            f"`duration` must be a whole number of seconds from 1 to {MAX_DURATION_S}; "
            f"default {DEFAULT_DURATION_S}.")
    if not 1 <= value <= MAX_DURATION_S:
        raise GenerationError(
            f"`duration` must be from 1 to {MAX_DURATION_S} whole seconds, got {value}.")
    return value


# -- submitting --------------------------------------------------------------
def submit(db: Database, session_id: str, kind: str, prompt: str, path: str,
           reference: bytes | str | None = None, cwd: str = "",
           duration: int | None = None) -> dict:
    """Take a job and start it. Returns {"id": "gen_…", "status": "queued"} now.

    `reference` is the image's bytes, handed to the adapter; only a short note
    about it goes into the job row, never the bytes themselves.
    """
    if kind not in KINDS:
        raise GenerationError(f"Unknown generation kind {kind!r}; it must be one of {', '.join(KINDS)}.")
    prompt = (prompt or "").strip()
    if not prompt:
        raise GenerationError("`prompt` must not be empty: say what to generate.")
    path = (path or "").strip()
    if not path:
        raise GenerationError("`path` must not be empty: it is the file to write the result to.")
    reference_note = ""
    if reference:
        if isinstance(reference, (bytes, bytearray)):
            try:
                ext, _width, _height = attachments.sniff(reference)
            except ImageError:
                ext = "image"
            reference_note = f"reference image ({ext}, {len(reference)} bytes)"
        else:  # callers that still pass the id/path as text
            reference_note = f"reference image: {str(reference).strip()[:120]}"
    service = db.get_generation_service(kind)
    if not (service.get("base_url") or "").strip():
        raise GenerationError(
            f"The {kind} generation service is not configured: fill in its address in the "
            f"settings' generation section first.")
    module = genproto.adapter(service.get("protocol") or "openai")  # fail now, not at work
    if reference_note and getattr(module, "SUPPORTS_REFERENCE", True) is False:
        raise GenerationError(
            "这条服务不支持参考图 (this generation service does not support reference images); "
            "submit with prompt and path only.")
    running = db.active_gen_jobs(session_id)
    if running >= MAX_PER_SESSION:
        raise GenerationError(
            f"This session already has {running} generation jobs running (the limit is "
            f"{MAX_PER_SESSION}). Wait for one of them and submit again; nothing was queued.")
    # Keep the whole path absolute: the worker re-resolves cwd/name when it
    # writes, and a relative cwd would otherwise be applied twice.
    target = Path(os.path.abspath(resolve_path(cwd, path)))
    # Resolved here, before the job exists: a bad duration never gets charged.
    seconds = normalize_duration(duration)
    job_id = "gen_" + secrets.token_hex(6)
    db.insert_gen_job(job_id, session_id, kind, service.get("protocol") or "openai",
                      service.get("model") or "", prompt, str(target), reference_note,
                      duration=seconds if kind == "video" else 0)
    timeout_s = _timeout(service, kind)
    task = asyncio.create_task(
        _run(db, job_id, service, prompt, reference, str(target.parent), target.name, timeout_s,
             seconds),
        name=f"gen:{job_id}")
    _tasks[job_id] = task
    return {"id": job_id, "status": "queued"}


def _timeout(service: dict, kind: str) -> float:
    """The card's own timeout when it has one, else the kind's constant."""
    try:
        own = float(service.get("timeout_s") or 0)
    except (TypeError, ValueError):
        own = 0.0
    return own if own > 0 else DEFAULT_TIMEOUT_S[kind]


# -- running -----------------------------------------------------------------
async def _run(db: Database, job_id: str, service: dict, prompt: str,
               reference: bytes | str | None, cwd: str, name: str, timeout_s: float,
               duration: int = DEFAULT_DURATION_S) -> None:
    db.update_gen_job(job_id, status="running", started_at=time.time())
    try:
        blobs = await asyncio.wait_for(
            genproto.generate(service, prompt, reference, timeout_s, duration), timeout_s)
        if not blobs:
            raise RuntimeError("the service returned no files")
        entries = await asyncio.to_thread(write_results, cwd, name, blobs)
        db.update_gen_job(job_id, status="done", results=json.dumps(entries, ensure_ascii=False),
                          ended_at=time.time())
    except (asyncio.TimeoutError, httpx.TimeoutException):
        _failed(db, job_id, f"timeout after {timeout_s:g}s")
    except NotImplementedError as e:
        # An adapter with no image-input branch says so instead of silently
        # running text-to-image; the model gets that in plain words.
        detail = str(e).strip() or type(e).__name__
        if reference:
            detail = (f"这条服务不支持参考图 (this generation service does not support "
                      f"reference images): {detail}")
        _failed(db, job_id, detail)
    except Exception as e:  # the adapter's own words, never retried (ADR 0091)
        _failed(db, job_id, str(e).strip() or type(e).__name__)
    finally:
        _tasks.pop(job_id, None)
        event = _finished.pop(job_id, None)
        if event is not None:
            event.set()


def _failed(db: Database, job_id: str, error: str) -> None:
    db.update_gen_job(job_id, status="failed", error=error, ended_at=time.time())


async def wait(db: Database, job_id: str, wait_s: float) -> dict | None:
    """The job row, waiting up to `wait_s` while it is still queued or running.
    Waits on the worker's own event when this process has one, and re-reads the
    row at least every quarter second so a job of another process (lost) or an
    already finished one never holds the call."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(wait_s, 0.0)
    job = db.get_gen_job(job_id)
    while job is not None and job["status"] in ACTIVE_STATUSES:
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        event = _finished.setdefault(job_id, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), min(remaining, 0.25))
        except asyncio.TimeoutError:
            pass
        job = db.get_gen_job(job_id)
    return job


async def cancel_all() -> None:
    """Forget the running workers: the service is stopping, or a test ends. The
    rows are left as they are; the next start marks them lost. No model can ask
    for this — a job has no cancel (ADR 0091)."""
    tasks = [t for t in _tasks.values() if not t.done()]
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass


def reset() -> None:
    """Forget the registry without waiting (tests that never started a loop)."""
    _tasks.clear()
    _finished.clear()


# -- landing the files -------------------------------------------------------
_EXT_ALIASES = {"png": {"png"}, "jpg": {"jpg", "jpeg"}, "webp": {"webp"}}


def _actual_ext(data: bytes) -> str | None:
    """The extension of the real format, read from the bytes themselves;
    None when `sniff` does not know them (a video, for instance), in which
    case the model's own extension stays."""
    try:
        ext, _width, _height = attachments.sniff(data)
    except ImageError:
        return None
    return ext


def _with_ext(target: Path, actual: str | None) -> tuple[Path, list[str]]:
    """The path with the real format's extension, and a note when that differed
    from what the model asked for."""
    if actual is None:
        return target, []
    given = target.suffix.lower().lstrip(".")
    if given in _EXT_ALIASES.get(actual, {actual}):
        return target, []
    fixed = target.with_suffix("." + actual)
    if given:
        note = f"扩展名由 .{given} 纠正为 .{actual}（服务返回的是 {actual.upper()}）"
    else:
        note = f"补上扩展名 .{actual}（服务返回的是 {actual.upper()}）"
    return fixed, [note]


def write_results(cwd: str, path: str, blobs: list[bytes]) -> list[dict]:
    """Write the generated bytes where the model asked.

    `path` is the model's complete path: a relative one resolves against `cwd`,
    an absolute one is taken as it is, and the parent directories are created
    (the same rule as `write`, ADR 0091). The extension follows the bytes' real
    format. One file keeps the path; several get `-1`, `-2`… before the
    extension, never `-0`. An existing file is overwritten and the note says so.

    Returns one entry per file: {"path": str, "bytes": int, "note": str}.
    """
    target = resolve_path(cwd, path)
    many = len(blobs) > 1
    entries: list[dict] = []
    for number, data in enumerate(blobs, 1):
        file, notes = _with_ext(target, _actual_ext(data))
        if many:
            file = file.with_name(f"{file.stem}-{number}{file.suffix}")
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            old = file.stat().st_size if file.is_file() else None
            file.write_bytes(data)
        except OSError as e:
            raise RuntimeError(f"cannot write {file}: {e}") from e
        if old is not None:
            notes.append(f"已覆盖原有文件（原 {old} 字节）")
        entries.append({"path": str(file), "bytes": len(data), "note": "；".join(notes)})
    return entries
