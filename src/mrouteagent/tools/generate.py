"""generate_image / image_status and generate_video / video_status (ADR 0091).

Both pairs follow the background shell tools (ADR 0026): a submission returns
at once with an id, a query reports the state and the files, `wait_s` waits up
to the system's command-timeout settings (ADR 0091). A job belongs to the session, not to the turn: it runs on and
lands its file even after the turn ended. A failure is reported with the
service's own error and is never retried.
"""

from __future__ import annotations

import json

from .. import attachments, generation
from ..attachments import ID_RE, ImageError
from .base import Tool, ToolContext, ToolError
from .fs import resolve_path
from .shell import resolve_wait_s, shell_timeout_note

NAME = "generate_image"
STATUS_NAME = "image_status"
VIDEO_NAME = "generate_video"
VIDEO_STATUS_NAME = "video_status"
MAX_LISTED = 10  # jobs the listing shows, newest first

def _description(settings: dict | None = None) -> str:
    return (
        "Generate an image from a text prompt. It returns at once with a job id (gen_…) and does "
        "not wait: the picture is made in the background, in seconds or a minute, and the turn can "
        "go on meanwhile. `path` is the complete file to write it to — a relative path resolves "
        "against the working directory, an absolute one is taken as it is, missing parent "
        "directories are created, and an existing file is overwritten (the report tells you the old "
        "size). The extension follows the format the service really returned, so `out/cat.png` may "
        "end up as `out/cat.jpg`; one batch can produce several files, which get `-1`, `-2`… before "
        "the extension. Read the result with the image_status tool by that job id (`wait_s` there "
        f"{shell_timeout_note(settings)}); it then gives the paths of the files. A failure is reported with "
        "the service's own error and is never retried, so submit again only when you mean to. The "
        "file is an ordinary file of the working directory: open it with view_image by its path. "
        "`reference` is optional: give either an attachment id of this session (e.g. "
        "1200x675_3f9a1c0b7d2e4a51.png) or an image path of the working directory (relative paths "
        "resolve against it; PNG, JPEG or WebP up to 10 MB). A bad id or path fails before anything "
        "is submitted. An image you generated can be the reference of the next call by its path, so "
        "you can make one version, look at it and ask for another."
    )


def _status_description(settings: dict | None = None) -> str:
    return (
        "Report a generation job: its state (queued, running, done, failed, lost) and, once done, "
        "the files it wrote and whether one was overwritten. `wait_s` makes the call wait that long "
        f"first — {shell_timeout_note(settings)}. "
        "Without `id` it lists this session's last ten jobs, newest first. "
        "A job runs on its own even after the turn ended; 'lost' means the service restarted while "
        "it was running and it was not resumed — submit it again if you still want it."
    )


def _video_description(settings: dict | None = None) -> str:
    return (
        "Generate a video from a text prompt. Like generate_image it returns at once with a job id "
        "(gen_…) and does not wait, but a video is much slower: it usually takes minutes, with a "
        "20-minute limit (or the video service card's own timeout) before the job fails. There is no "
        "automatic retry. `path` is the complete mp4 file to write — a relative path resolves against "
        "the working directory, an absolute one is taken as it is, missing parent directories are "
        "created, and an existing file is overwritten (the report gives its old size). The file is "
        "an ordinary file of the working directory, not an attachment. `duration` is the clip length "
        f"in whole seconds (1–{generation.MAX_DURATION_S}, default {generation.DEFAULT_DURATION_S}); "
        "omit it for five seconds. Read the result with video_status by that job id (`wait_s` there "
        f"{shell_timeout_note(settings)}); it then gives the path "
        "and the duration that was used. A failure is "
        "reported with the service's own error, so submit again only when you mean to."
    )


def _video_status_description(settings: dict | None = None) -> str:
    return (
        "Report a video generation job: its state (queued, running, done, failed, lost) and, once "
        "done, the file it wrote and whether it overwrote an old one. `wait_s` makes the call wait "
        f"that long first — {shell_timeout_note(settings)} — "
        "useful because videos are slow and may take minutes. "
        "Without `id` it lists this session's last ten generation jobs, newest first. A job runs on "
        "its own even after the turn ended; 'lost' means the service restarted while it ran and it "
        "was not resumed — submit it again if you still want it."
    )


def _session_id(ctx: ToolContext) -> str:
    sid = (ctx.task or {}).get("session_id")
    if not sid:
        raise ToolError("Generation jobs belong to a session, but this turn has none.")
    return sid


def _db(ctx: ToolContext):
    if ctx.db is None:
        raise ToolError("Generation needs the service's database, but this turn has none.")
    return ctx.db


def _size(n: int) -> str:
    return f"{n / 1024:.1f}KB" if n >= 1024 else f"{n}B"


def _reference_bytes(raw: object, ctx: ToolContext) -> bytes:
    """Resolve a reference to image bytes: an attachment id of this session or
    a file path (relative to the working directory). All checks happen here, so
    a bad reference never becomes a job and never reaches the service."""
    value = str(raw or "").strip().lstrip("#").strip()
    if not value:
        raise ToolError("`reference` must be an attachment id or an image path.")
    store = getattr(ctx.images, "store", None)
    if ID_RE.match(value):
        if store is None:
            raise ToolError(
                f"Image #{value} is an attachment id, but this turn has no attachment store: "
                f"attachment references are not supported here (参考图尚未支持). Give a file "
                f"path of the working directory instead.")
        if store.get(value) is None:
            raise ToolError(
                f"Image #{value} no longer exists in this session; upload it again or use an "
                f"image file path of the working directory.")
        path = store.path(value)
        source = f"attachment #{value}"
    else:
        path = resolve_path(ctx.cwd, value)
        source = str(path)
    try:
        if not path.is_file():
            raise ToolError(f"Reference image {source} is not a file: upload the attachment again "
                            f"or check the path.")
        size = path.stat().st_size
        if size > attachments.MAX_BYTES:
            raise ToolError(f"Reference image {source} is {_size(size)}, over the "
                            f"{attachments.MAX_BYTES // (1024 * 1024)}MB image limit.")
        data = path.read_bytes()
    except OSError as e:
        raise ToolError(f"Cannot read reference image {source}: {e}") from None
    if len(data) > attachments.MAX_BYTES:
        raise ToolError(f"Reference image {source} is {_size(len(data))}, over the "
                        f"{attachments.MAX_BYTES // (1024 * 1024)}MB image limit.")
    try:
        attachments.sniff(data)
    except ImageError as e:
        raise ToolError(f"Reference image {source} is not an image: {e}") from None
    return data


def _entries(job: dict) -> list[dict]:
    """The files a finished job wrote. Older rows kept plain paths."""
    try:
        raw = json.loads(job.get("results") or "[]")
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        if isinstance(item, dict) and item.get("path"):
            out.append(item)
        elif isinstance(item, str) and item:
            out.append({"path": item, "bytes": 0, "note": ""})
    return out


def _state(job: dict) -> str:
    return {
        "queued": "queued (not started yet)",
        "running": "running",
        "done": "done",
        "failed": "failed",
        "lost": "lost (the service restarted while it ran; it was not resumed and nothing was written)",
    }.get(job["status"], job["status"])


def _describe(job: dict, status_name: str = STATUS_NAME, settings: dict | None = None) -> str:
    prompt = " ".join((job.get("prompt") or "").split())
    lines = [
        f"{job['id']} — {_state(job)}",
        f"{job['kind']} · {job.get('model') or 'no model on the card'}",
        f"prompt: {prompt[:200]}{'…' if len(prompt) > 200 else ''}",
        *( [f"duration: {job['duration']} seconds"]
           if job["kind"] == "video" and job.get("duration") else [] ),
        f"asked for: {job.get('path') or '(no path)'}",
    ]
    if job["status"] == "done":
        entries = _entries(job)
        lines.append(f"files ({len(entries)}):")
        for entry in entries:
            row = f"  {entry['path']}"
            if entry.get("bytes"):
                row += f" — {_size(int(entry['bytes']))}"
            if entry.get("note"):
                row += f"; {entry['note']}"
            lines.append(row)
        if job["kind"] == "image" and entries:
            lines.append("Open one with view_image by its path.")
    elif job["status"] == "failed":
        lines.append(f"Error: {job.get('error') or '(the service gave no further detail)'}")
        lines.append("Nothing was written. A failure is not retried: fix the prompt or the "
                     "service and submit again only if you mean to.")
    else:
        lines.append(f"It keeps running even if this turn ends. Ask again with {status_name} "
                     f"for {job['id']} (wait_s: {shell_timeout_note(settings)}).")
    return "\n".join(lines)


def _list(db, session_id: str, submit_name: str = NAME,
          status_name: str = STATUS_NAME, settings: dict | None = None) -> str:
    jobs = db.list_gen_jobs(session_id, limit=MAX_LISTED)
    if not jobs:
        return f"This session has no generation jobs yet. Submit one with {submit_name}."
    lines = [f"This session's generation jobs, newest first ({len(jobs)} shown):"]
    for job in jobs:
        where = job.get("path") or ""
        if job["status"] == "done":
            entries = _entries(job)
            if entries:
                where = f"{len(entries)} file(s): " + ", ".join(e["path"] for e in entries)
        elif job["status"] == "failed" and job.get("error"):
            where += f" — {job['error'][:120]}"
        length = (f" [{job['duration']}s]" if job["kind"] == "video"
                  and job.get("duration") else "")
        lines.append(f"{job['id']}  {job['status']:<7}  {job['kind']:<5}{length}  {where}")
    lines.append(f"{status_name} with an id reports one of them; wait_s: {shell_timeout_note(settings)}.")
    return "\n".join(lines)


# -- the tools ---------------------------------------------------------------
async def generate_image(args: dict, ctx: ToolContext) -> str:
    db = _db(ctx)
    session_id = _session_id(ctx)
    reference = _reference_bytes(args.get("reference"), ctx) if args.get("reference") else None
    path = str(args.get("path") or "")
    try:
        job = generation.submit(db, session_id, "image", str(args.get("prompt") or ""), path,
                                reference, cwd=ctx.cwd)
    except generation.GenerationError as e:
        raise ToolError(str(e)) from None
    target = resolve_path(ctx.cwd, path)
    return (f"{job['id']} — queued, the image is being generated in the background.\n"
            f"This call does not wait. Ask {STATUS_NAME} with id \"{job['id']}\" (wait_s: "
            f"{shell_timeout_note(ctx.settings)}) for the state and the file paths; the picture goes to "
            f"{target} (the real format may change the extension, and several results get "
            f"-1, -2 before it).")


async def image_status(args: dict, ctx: ToolContext) -> str:
    return await _status(args, ctx, NAME, STATUS_NAME)


async def _status(args: dict, ctx: ToolContext, submit_name: str, status_name: str) -> str:
    db = _db(ctx)
    session_id = _session_id(ctx)
    job_id = str(args.get("id") or "").strip()
    if not job_id:
        return _list(db, session_id, submit_name, status_name, ctx.settings)
    job = db.get_gen_job(job_id)
    if job is None or job["session_id"] != session_id:
        raise ToolError(
            f"No generation job {job_id!r} in this session. The id comes from {submit_name}'s "
            f"answer; a job of another session is not visible here. Without an id this tool "
            f"lists this session's jobs.")
    wait_s = resolve_wait_s(args.get("wait_s"), ctx.settings)
    job = await generation.wait(db, job_id, wait_s)
    if job is None:
        raise ToolError(f"Generation job {job_id!r} disappeared while it was being read.")
    return _describe(job, status_name, ctx.settings)


async def generate_video(args: dict, ctx: ToolContext) -> str:
    db = _db(ctx)
    session_id = _session_id(ctx)
    path = str(args.get("path") or "")
    try:
        seconds = generation.normalize_duration(args.get("duration"))
        job = generation.submit(db, session_id, "video", str(args.get("prompt") or ""), path,
                                cwd=ctx.cwd, duration=seconds)
    except generation.GenerationError as e:
        raise ToolError(str(e)) from None
    target = resolve_path(ctx.cwd, path)
    return (f"{job['id']} — queued, the video is being generated in the background.\n"
            f"Duration: {seconds} seconds.\n"
            f"This call does not wait. Videos are much slower than pictures: a job may take "
            f"minutes and fails after 20 minutes (or the service card's own timeout), with no "
            f"retry. Ask {VIDEO_STATUS_NAME} with id \"{job['id']}\" (wait_s: "
            f"{shell_timeout_note(ctx.settings)}) for the state and the file path; the mp4 goes to {target}.")


async def video_status(args: dict, ctx: ToolContext) -> str:
    return await _status(args, ctx, VIDEO_NAME, VIDEO_STATUS_NAME)


def _generate_params() -> dict:
    return {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "What to draw, in words"},
            "path": {"type": "string",
                     "description": "The complete file to write the image to, e.g. out/cat.png. A "
                                    "relative path resolves against the working directory; the "
                                    "extension follows the format the service returns"},
            "reference": {"type": "string",
                          "description": "Optional reference image: an attachment id of this "
                                         "session (e.g. 1200x675_3f9a1c0b7d2e4a51.png) or an "
                                         "image file path of the working directory (relative "
                                         "paths resolve against it), PNG/JPEG/WebP up to 10MB. "
                                         "A generated image's path can be used here for the next "
                                         "version."},
        },
        "required": ["prompt", "path"],
    }


def _video_generate_params() -> dict:
    return {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "What the video should show, in words"},
            "path": {"type": "string",
                     "description": "The complete mp4 file to write, e.g. out/clip.mp4. A relative "
                                    "path resolves against the working directory"},
            "duration": {"type": "integer", "minimum": 1, "maximum": generation.MAX_DURATION_S,
                          "default": generation.DEFAULT_DURATION_S,
                          "description": "Clip length in whole seconds, not milliseconds: "
                                         f"1–{generation.MAX_DURATION_S}, default "
                                         f"{generation.DEFAULT_DURATION_S}. Omit for "
                                         f"{generation.DEFAULT_DURATION_S} seconds"},
        },
        "required": ["prompt", "path"],
    }


def _status_params(name: str = NAME, settings: dict | None = None) -> dict:
    return {
        "type": "object",
        "properties": {
            "id": {"type": "string",
                   "description": f"The id {name} returned (gen_…); without it, the session's jobs are listed"},
            "wait_s": {"type": "number",
                       "description": "Wait up to this many seconds for the job to finish. "
                                      + shell_timeout_note(settings)},
        },
    }


def image_tools(settings: dict | None = None) -> list[Tool]:
    """The image pair, for turns where the image service is configured."""
    return [
        Tool(NAME, _description(settings), _generate_params(), generate_image),
        Tool(STATUS_NAME, _status_description(settings), _status_params(settings=settings), image_status),
    ]


def video_tools(settings: dict | None = None) -> list[Tool]:
    """The video pair, for turns where the video service is configured."""
    return [
        Tool(VIDEO_NAME, _video_description(settings), _video_generate_params(), generate_video),
        Tool(VIDEO_STATUS_NAME, _video_status_description(settings),
             _status_params(VIDEO_NAME, settings), video_status),
    ]
