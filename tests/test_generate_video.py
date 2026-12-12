"""生视频（ADR 0091，票 04）：提交拿 id、轮询到终态、下载 mp4 落盘。

照 tests/test_generate.py 的写法用本地 threading HTTP 服务扮演 OpenAI 视频
协议，调工具入口而不是私有函数；断言返回文字、任务记录和磁盘字节。失败与
超时的后台任务在 fixture 结束时收走。
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import mrouteagent.generation as generation
from mrouteagent.db import Database
from mrouteagent.tools import ToolContext, ToolError
from mrouteagent.tools import generate as tools

MP4 = (b"\x00\x00\x00\x18ftypisom" + b"\x00\x00\x00\x08moov" + b"MP4DATA" * 8)
PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">IIBBBBB", 13, 1, 1, 8, 2, 0, 0)
       + struct.pack(">I", 0x7753DE) + b"PNGDATA" * 4)


class FakeVideoService(BaseHTTPRequestHandler):
    """POST /videos, GET /videos/{id} and GET /videos/{id}/content."""

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # a cancelled job closed its connection first

    def do_POST(self):
        server = self.server
        length = int(self.headers.get("content-length") or 0)
        server.bodies.append(json.loads(self.rfile.read(length) or b"{}"))
        server.headers_seen.append(dict(self.headers))
        if server.delay:
            time.sleep(server.delay)
        if self.path == "/videos":
            self._send(200, json.dumps({"id": "video_123", "object": "video",
                                       "status": "queued"}).encode())
        elif self.path == "/images/generations":
            self._send(200, json.dumps({"data": [{"b64_json": base64.b64encode(PNG).decode()}]}).encode())
        else:
            self._send(404, b'{"error":{"message":"no such endpoint"}}')

    def do_GET(self):
        server = self.server
        server.gets.append(self.path)
        if self.path.endswith("/content"):
            self._send(200, server.mp4, "video/mp4")
            return
        if server.delay:
            time.sleep(server.delay)
        if server.fail_status:
            self._send(200, json.dumps({
                "id": "video_123", "status": "failed",
                "error": {"code": "content_policy", "message": "RAW: clip refused by provider"},
            }).encode())
            return
        seen = server.gets.count(server.status_path)
        state = "in_progress" if seen <= server.polls_before_done else "completed"
        self._send(200, json.dumps({"id": "video_123", "status": state, "progress": seen * 30}).encode())


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeVideoService)
    server.bodies, server.headers_seen, server.gets = [], [], []
    server.mp4, server.status_path = MP4, "/videos/video_123"
    server.fail_status, server.delay, server.polls_before_done = False, 0, 2
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def env(tmp_path, service):
    db = Database(tmp_path / "data.db")
    db.save_generation_service("video", {
        "protocol": "openai", "base_url": f"http://127.0.0.1:{service.server_port}",
        "api_key": "sk-fake", "model": "test-video", "size": "1280x720",
    })
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": "s_1"}, db=db)
    yield db, ctx, tmp_path
    db.close()


@pytest.fixture(autouse=True)
async def clean_generation_jobs():
    """收走故意留着的后台任务（超时和并发用例里它们还在等）。"""
    yield
    await generation.cancel_all()


def _ctx(db, cwd, session="s_1"):
    return ToolContext(cwd=str(cwd), settings={}, task={"session_id": session}, db=db)


async def _submit(ctx, prompt="a cat running", path="out/clip.mp4", **extra):
    args = {"prompt": prompt, "path": path, **extra}
    answer = await tools.generate_video(args, ctx)
    job_id = answer.split()[0]
    assert answer.startswith("gen_") and len(job_id) == 16
    assert "queued" in answer
    return job_id, answer


async def _wait_done(db, job_id, seconds=8):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        row = db.get_gen_job(job_id)
        if row and row["status"] not in ("queued", "running"):
            return row
        await asyncio.sleep(0.02)
    return db.get_gen_job(job_id)


# -- the happy path -----------------------------------------------------------
async def test_submit_polls_and_writes_mp4(env, service):
    db, ctx, tmp_path = env
    job_id, answer = await _submit(ctx)
    assert "video_status" in answer and job_id in answer
    assert "Duration: 5 seconds" in answer
    assert db.get_gen_job(job_id)["status"] in ("queued", "running")

    status = await tools.video_status({"id": job_id, "wait_s": 5}, ctx)
    assert "done" in status and "out/clip.mp4" in status
    assert "duration: 5 seconds" in status  # the query says what was really requested
    row = db.get_gen_job(job_id)
    assert row["status"] == "done" and row["kind"] == "video" and row["model"] == "test-video"
    assert row["prompt"] == "a cat running" and row["started_at"] and row["ended_at"]
    assert row["duration"] == 5  # the record keeps it too
    assert not row["error"]
    assert (tmp_path / "out" / "clip.mp4").read_bytes() == MP4
    assert json.loads(row["results"])[0]["path"] == str(tmp_path / "out" / "clip.mp4")
    assert service.bodies == [{"model": "test-video", "prompt": "a cat running",
                               "size": "1280x720", "seconds": "5"}]
    assert service.headers_seen[0]["Authorization"] == "Bearer sk-fake"
    assert service.gets == [service.status_path] * 3 + [service.status_path + "/content"]


async def test_model_duration_reaches_openai_seconds_and_the_record(env, service):
    db, ctx, tmp_path = env
    job_id, answer = await _submit(ctx, duration=12)
    assert "Duration: 12 seconds" in answer
    assert db.get_gen_job(job_id)["duration"] == 12
    status = await tools.video_status({"id": job_id, "wait_s": 5}, ctx)
    assert "duration: 12 seconds" in status
    assert "[12s]" in await tools.video_status({}, ctx)
    assert service.bodies == [{"model": "test-video", "prompt": "a cat running",
                               "size": "1280x720", "seconds": "12"}]
    assert (tmp_path / "out" / "clip.mp4").read_bytes() == MP4


async def test_a_stray_card_seconds_field_is_not_the_default(env, service):
    """The default lives in the tool/protocol, not in an unexposed card field."""
    from mrouteagent.genproto import openai as openai_video

    db, ctx, _ = env
    card = dict(db.get_generation_service("video"), seconds="4")
    blobs = await openai_video.generate_video(card, "a cat running", 5)
    assert blobs == [MP4]
    assert service.bodies == [{"model": "test-video", "prompt": "a cat running",
                               "size": "1280x720", "seconds": "5"}]


@pytest.mark.parametrize("bad", [0, -1, 21, 1000000, 5.5, float("nan"), float("inf"),
                                  True, "5.5", "abc", "", "2e1", [], {}])
async def test_bad_durations_are_refused_before_submitting(env, service, bad):
    db, ctx, _ = env
    with pytest.raises(ToolError, match="duration"):
        await tools.generate_video({"prompt": "a cat", "path": "bad.mp4",
                                   "duration": bad}, ctx)
    assert db.list_gen_jobs("s_1") == []
    assert service.bodies == []


def test_video_schema_exposes_duration_but_the_image_schema_does_not():
    video = tools.video_tools()[0]
    duration = video.parameters["properties"]["duration"]
    assert duration["type"] == "integer"
    assert duration["minimum"] == 1 and duration["maximum"] == 20
    assert duration["default"] == 5
    assert "seconds" in duration["description"]
    assert "duration" in video.description
    assert "duration" not in tools.image_tools()[0].parameters["properties"]


def test_old_job_table_gains_the_duration_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    db = Database(path)
    assert "duration" in [r["name"] for r in db.all("PRAGMA table_info(gen_jobs)")]
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE gen_jobs DROP COLUMN duration")
    conn.commit()
    conn.close()
    db = Database(path)
    assert "duration" in [r["name"] for r in db.all("PRAGMA table_info(gen_jobs)")]
    db.close()


# -- failures ----------------------------------------------------------------
async def test_failed_terminal_state_keeps_the_service_words(env, service):
    db, ctx, tmp_path = env
    service.fail_status = True
    job_id, _ = await _submit(ctx)
    status = await tools.video_status({"id": job_id, "wait_s": 5}, ctx)
    assert "failed" in status and "RAW: clip refused by provider" in status
    row = db.get_gen_job(job_id)
    assert row["status"] == "failed" and "RAW: clip refused by provider" in row["error"]
    assert row["results"] == "[]" and not (tmp_path / "out" / "clip.mp4").exists()
    assert len(service.bodies) == 1  # no retry, so no second charge
    assert service.status_path + "/content" not in service.gets


async def test_small_card_timeout_fails_with_a_readable_error(env, service):
    db, ctx, _ = env
    db.save_generation_service("video", {"timeout_s": 1})
    service.delay = 5  # the status call never answers before the deadline
    job_id, _ = await _submit(ctx)
    row = await _wait_done(db, job_id)
    assert row["status"] == "failed" and "timeout after 1s" in row["error"]
    status = await tools.video_status({"id": job_id}, ctx)
    assert "failed" in status and "timeout after 1s" in status


async def test_status_without_an_id_lists_this_sessions_jobs(env):
    db, ctx, _ = env
    assert "no generation jobs" in await tools.video_status({}, ctx)
    job_id, _ = await _submit(ctx)
    text = await tools.video_status({}, ctx)
    assert job_id in text and "video" in text and "video_status" in text
    with pytest.raises(ToolError, match="No generation job"):
        await tools.video_status({"id": "gen_ffffffffffff"}, ctx)


# -- the shared limit and the assembly ---------------------------------------
async def test_five_jobs_across_both_kinds_are_refused(env, service):
    db, ctx, _ = env
    db.save_generation_service("image", {
        "protocol": "openai", "base_url": f"http://127.0.0.1:{service.server_port}",
        "api_key": "sk-fake", "model": "test-image", "size": "1024x1024",
    })
    service.delay = 3  # keep the four slots occupied
    for _ in range(2):
        image = await tools.generate_image({"prompt": "cat", "path": "cat.png"}, ctx)
        video = await tools.generate_video({"prompt": "cat", "path": "cat.mp4"}, ctx)
        assert image.startswith("gen_") and video.startswith("gen_")
    with pytest.raises(ToolError, match="4 generation jobs"):
        await tools.generate_video({"prompt": "cat", "path": "fifth.mp4"}, ctx)
    assert db.active_gen_jobs("s_1") == generation.MAX_PER_SESSION
    other, _ = await _submit(_ctx(db, ctx.cwd, "s_2"))
    assert other.startswith("gen_")


def test_toolset_and_prompt_offer_video_only_when_its_card_is_filled(env, tmp_path):
    from conftest import FakeLLM
    from mrouteagent.agent import Agent, system_prompt
    from mrouteagent.defaults import DEFAULT_SETTINGS
    from mrouteagent.scheduler import Scheduler

    db, ctx, _ = env
    agent = Agent(db, Scheduler(db), None, FakeLLM({}).client())
    session = {"source": "mcp", "cwd": str(tmp_path), "options": "{}"}
    settings = dict(DEFAULT_SETTINGS)

    handlers, schemas = agent.toolset(session, settings, ctx)
    names = [schema["function"]["name"] for schema in schemas]
    assert {"generate_video", "video_status"} <= set(handlers)
    assert "generate_video" in names and "video_status" in names
    prompt = system_prompt(db, "task", str(tmp_path), list(handlers), None, "s_1")
    assert "generate_video" in prompt and "video_status" in prompt

    # A configured image card alone must not bring the video pair along.
    db.save_generation_service("video", {"base_url": ""})
    db.save_generation_service("image", {"base_url": f"http://127.0.0.1:1", "api_key": "sk-image-key"})
    handlers, schemas = agent.toolset(session, settings, ctx)
    names = [schema["function"]["name"] for schema in schemas]
    assert "generate_image" in names and "image_status" in names
    assert "generate_video" not in handlers and "generate_video" not in names
    assert "video_status" not in handlers and "video_status" not in names
