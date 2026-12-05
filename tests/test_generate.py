"""生图竖线（ADR 0091，票 02）：提交立即返回、查询等待、后台落盘。

工具入口对着一个真的本地 HTTP 服务（threading.HTTPServer），断言工具返回的
文字、任务记录和磁盘上的字节；不 mock 私有函数。每个用例的数据库是全新的，
超时和失败的后台任务在 fixture 结束时收走。
"""

from __future__ import annotations

import asyncio
import base64
import httpx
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

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">IIBBBBB", 13, 1, 1, 8, 2, 0, 0)
       + struct.pack(">I", 0x7753DE) + b"PNGDATA" * 4)
JPEG = (b"\xff\xd8\xff\xc0" + struct.pack(">H", 17) + b"\x08" + struct.pack(">HH", 1, 1)
        + b"\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00" + b"\xff\xd9" + b"JPEGDATA" * 3)


class FakeService(BaseHTTPRequestHandler):
    """One POST /images/generations, plus whatever the test asks to download."""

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
        if server.fail:
            self._send(server.fail, b'{"error":{"message":"quota exceeded, card 42"}}')
            return
        items = []
        for blob in server.blobs:
            if server.as_url:
                items.append({"url": f"http://127.0.0.1:{server.server_port}/file/{len(items)}"})
            else:
                items.append({"b64_json": base64.b64encode(blob).decode()})
        self._send(200, json.dumps({"data": items}).encode())

    def do_GET(self):
        index = int(self.path.rsplit("/", 1)[-1])
        self._send(200, self.server.blobs[index], "application/octet-stream")


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
    server.bodies, server.headers_seen = [], []
    server.blobs, server.as_url, server.fail, server.delay = [PNG], False, 0, 0
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


@pytest.fixture
def env(tmp_path, service):
    db = Database(tmp_path / "data.db")
    db.save_generation_service("image", {
        "protocol": "openai", "base_url": f"http://127.0.0.1:{service.server_port}",
        "api_key": "sk-fake", "model": "test-image", "size": "1024x1024", "batch_size": 1,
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


async def _submit(ctx, prompt="a cat", path="out/cat.png", **extra):
    args = {"prompt": prompt, "path": path, **extra}
    answer = await tools.generate_image(args, ctx)
    assert answer.startswith("gen_")
    job_id = answer.split()[0].rstrip("—")
    assert job_id.startswith("gen_") and len(job_id) == 16
    return job_id, answer


async def _wait_done(db, job_id, seconds=5):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        row = db.get_gen_job(job_id)
        if row and row["status"] != "queued" and row["status"] != "running":
            return row
        await asyncio.sleep(0.02)
    return db.get_gen_job(job_id)


def test_status_wait_rules():
    """wait_s: omitted takes the state; a positive value is capped by settings."""
    for name, description in (("image", tools._description()), ("video", tools._video_description())):
        assert "omit it to take the current state" in description and "max 600s" in description, name
    for description in (tools._status_description(), tools._video_status_description()):
        assert "omit it to take the current state" in description and "max 600s" in description
    for params in (tools._status_params(settings={}), tools._status_params(tools.VIDEO_NAME, {})):
        desc = params["properties"]["wait_s"]["description"]
        assert "omit it to take the current state" in desc and "max 600s" in desc
    custom = {"command_timeout_max_s": 900}
    assert "max 900s" in tools._status_description(custom)
    assert "max 900s" in tools._status_params(settings=custom)["properties"]["wait_s"]["description"]


async def test_status_without_wait_s_takes_state_and_zero_is_an_error(env, service):
    db, ctx, _ = env
    service.delay = 1
    job_id, _ = await _submit(ctx)
    # no wait_s: current state at once, the job is still queued/running
    now = await tools.image_status({"id": job_id}, ctx)
    assert "queued" in now or "running" in now
    with pytest.raises(ToolError, match="positive number"):
        await tools.image_status({"id": job_id, "wait_s": 0}, ctx)
    # an explicit positive wait gets the result
    later = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "done" in later


# -- the happy paths ---------------------------------------------------------
async def test_b64_result_lands_and_status_reports_it(env, service):
    db, ctx, tmp_path = env
    job_id, answer = await _submit(ctx)
    assert status_word(answer) == "queued"
    assert "image_status" in answer and job_id in answer
    assert db.get_gen_job(job_id)["status"] in ("queued", "running")

    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "done" in status and "out/cat.png" in status
    row = db.get_gen_job(job_id)
    assert row["status"] == "done" and row["model"] == "test-image"
    assert row["prompt"] == "a cat" and row["kind"] == "image"
    assert row["started_at"] and row["ended_at"] and not row["error"]
    assert (tmp_path / "out" / "cat.png").read_bytes() == PNG
    assert service.bodies == [{"model": "test-image", "prompt": "a cat",
                               "n": 1, "size": "1024x1024"}]
    assert service.headers_seen[0]["Authorization"] == "Bearer sk-fake"
    path = json.loads(row["results"])[0]["path"]
    assert path == str(tmp_path / "out" / "cat.png")


def status_word(text):
    return text.split("—", 1)[1].strip().split()[0].rstrip(",")


async def test_url_result_is_downloaded_and_written_locally(env, service):
    db, ctx, tmp_path = env
    service.as_url = True
    job_id, _ = await _submit(ctx, path="downloads/cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "done" in status
    assert (tmp_path / "downloads" / "cat.png").read_bytes() == PNG
    assert service.bodies and len(service.bodies) == 1


# -- failures ----------------------------------------------------------------
async def test_server_error_is_not_retried_and_the_words_are_kept(env, service):
    db, ctx, _ = env
    service.fail = 500
    job_id, _ = await _submit(ctx)
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "failed" in status and "quota exceeded, card 42" in status
    row = db.get_gen_job(job_id)
    assert row["status"] == "failed" and "500" in row["error"]
    assert "quota exceeded, card 42" in row["error"] and "retry" not in row["error"].lower()
    assert len(service.bodies) == 1  # no retry, so no second charge
    assert row["results"] == "[]"


async def test_timeout_fails_with_a_readable_error(env, service):
    db, ctx, _ = env
    db.save_generation_service("image", {"timeout_s": 1})
    service.delay = 5
    job_id, _ = await _submit(ctx)
    row = await _wait_done(db, job_id, 8)
    assert row["status"] == "failed" and "timeout after 1s" in row["error"]
    status = await tools.image_status({"id": job_id}, ctx)
    assert "timeout after 1s" in status and "failed" in status


async def test_missing_session_and_references_are_readable(env, service):
    _, ctx, _ = env
    ctx.task = {}
    with pytest.raises(ToolError, match="session"):
        await tools.generate_image({"prompt": "p", "path": "x.png"}, ctx)
    with pytest.raises(ToolError, match="session"):
        await tools.image_status({"id": "gen_nope"}, ctx)
    ctx.task = {"session_id": "s_1"}
    with pytest.raises(ToolError, match="尚未支持"):
        await tools.generate_image({"prompt": "p", "path": "x.png",
                                            "reference": "1x1_aaaaaaaaaaaaaaaa.png"}, ctx)
    with pytest.raises(ToolError, match="not configured|base_url"):
        ctx.db.save_generation_service("image", {"base_url": ""})
        await tools.generate_image({"prompt": "p", "path": "x.png"}, ctx)


# -- landing the files -------------------------------------------------------
async def test_overwrite_reports_the_old_size(env, service):
    db, ctx, tmp_path = env
    target = tmp_path / "keep" / "cat.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old" * 100)
    job_id, _ = await _submit(ctx, path="keep/cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "done" in status and "已覆盖原有文件（原 300 字节）" in status
    assert target.read_bytes() == PNG


async def test_extension_follows_the_real_bytes(env, service):
    db, ctx, tmp_path = env
    service.blobs = [JPEG]
    job_id, _ = await _submit(ctx, path="cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "cat.jpg" in status and "纠正" in status
    assert not (tmp_path / "cat.png").exists()
    assert (tmp_path / "cat.jpg").read_bytes() == JPEG
    entry = json.loads(db.get_gen_job(job_id)["results"])[0]
    assert entry["path"] == str(tmp_path / "cat.jpg") and entry["bytes"] == len(JPEG)


async def test_two_results_get_dash_one_and_dash_two(env, service):
    db, ctx, tmp_path = env
    service.blobs = [PNG, JPEG]
    job_id, _ = await _submit(ctx, path="pics/cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)
    assert "pics/cat-1.png" in status and "pics/cat-2.jpg" in status
    assert (tmp_path / "pics" / "cat-1.png").read_bytes() == PNG
    assert (tmp_path / "pics" / "cat-2.jpg").read_bytes() == JPEG
    assert not (tmp_path / "pics" / "cat-3.png").exists()
    assert not (tmp_path / "pics" / "cat-0.png").exists()
    assert len(json.loads(db.get_gen_job(job_id)["results"])) == 2


def test_absolute_path_and_sniffed_extension_in_write_results(tmp_path):
    target = tmp_path / "abs" / "cat.png"
    entries = generation.write_results("/nonexistent", str(target), [JPEG])
    assert entries[0]["path"] == str(tmp_path / "abs" / "cat.jpg")
    assert (tmp_path / "abs" / "cat.jpg").read_bytes() == JPEG


# -- the queue, the turn, and the restart ------------------------------------
async def test_fifth_job_in_one_session_is_refused(env, service):
    db, ctx, _ = env
    service.delay = 20  # keep all four occupied
    ids = []
    for _ in range(generation.MAX_PER_SESSION):
        job_id, _ = await _submit(ctx)
        ids.append(job_id)
    with pytest.raises(ToolError, match="4 generation jobs"):
        await tools.generate_image({"prompt": "p", "path": "x.png"}, ctx)
    assert db.active_gen_jobs("s_1") == 4
    # 另一个会话不受影响，也不共享名额。
    other, _ = await _submit(_ctx(db, ctx.cwd, "s_2"), path="other.png")
    assert other.startswith("gen_")


async def test_job_outlives_the_turn_and_a_deleted_session(env, service):
    db, ctx, tmp_path = env
    service.delay = 0.3
    db.insert_session("s_1", str(tmp_path), "chat")
    db.soft_delete_session("s_1")  # no cancellation: the file still lands
    ctx.task = {}  # the turn ends: its context has no session any more
    job_id = generation.submit(db, "s_1", "image", "a cat", "out/late.png", cwd=str(tmp_path))["id"]
    await asyncio.sleep(0.5)  # the turn would already be over
    assert (tmp_path / "out" / "late.png").read_bytes() == PNG
    assert db.get_gen_job(job_id)["status"] == "done"
    ctx.task = {"session_id": "s_1"}
    assert "done" in await tools.image_status({"id": job_id}, ctx)


async def test_status_without_an_id_lists_at_most_ten(env, service):
    db, ctx, _ = env
    for n in range(12):
        job_id = f"gen_{n:012x}"
        db.insert_gen_job(job_id, "s_1", "image", "openai", "m", f"cat {n}", f"c{n}.png")
        db.update_gen_job(job_id, status="done", created_at=time.time() + n * 0.01,
                          results=json.dumps([{"path": f"c{n}.png", "bytes": 10, "note": ""}]))
    text = await tools.image_status({}, ctx)
    assert "newest first (10 shown)" in text and "c11.png" in text and "c1.png" not in text
    assert "gen_" in text
    with pytest.raises(ToolError, match="No generation job"):
        await tools.image_status({"id": "gen_ffffffffffff"}, ctx)


def test_restart_marks_running_as_lost_once(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **kw: pytest.fail("no work on start"))
    path = tmp_path / "data.db"
    db = Database(path)
    db.insert_gen_job("gen_running", "s_1", "image", "openai", "m", "p", "/tmp/x.png")
    db.insert_gen_job("gen_done", "s_1", "image", "openai", "m", "p", "/tmp/y.png")
    db.update_gen_job("gen_running", status="running", started_at=time.time())
    db.update_gen_job("gen_done", status="done", results="[]", ended_at=time.time())
    db.close()
    restarted = Database(path)  # the startup hook lives in Database.__init__
    assert restarted.gen_jobs_lost == 1
    row = restarted.get_gen_job("gen_running")
    assert row["status"] == "lost" and "restarted" in row["error"] and row["ended_at"]
    assert restarted.get_gen_job("gen_done")["status"] == "done"
    assert restarted.lose_unfinished_gen_jobs() == 0  # idempotent
    restarted.close()


def test_toolset_and_prompt_offer_the_pair_only_when_the_card_is_filled(env, tmp_path):
    from conftest import FakeLLM
    from mrouteagent.agent import Agent, system_prompt
    from mrouteagent.defaults import DEFAULT_SETTINGS
    from mrouteagent.scheduler import Scheduler

    db, ctx, _ = env
    agent = Agent(db, Scheduler(db), None, FakeLLM({}).client())
    session = {"source": "mcp", "cwd": str(tmp_path), "options": "{}"}
    settings = dict(DEFAULT_SETTINGS)

    handlers, schemas = agent.toolset(session, settings, ctx)
    assert {"generate_image", "image_status"} <= set(handlers)
    names = [schema["function"]["name"] for schema in schemas]
    assert "generate_image" in names and "image_status" in names
    prompt = system_prompt(db, "task", str(tmp_path), list(handlers), None, "s_1")
    assert "generate_image" in prompt and "image_status" in prompt  # the Available-tools line

    db.save_generation_service("image", {"base_url": ""})
    handlers, schemas = agent.toolset(session, settings, ctx)
    names = [schema["function"]["name"] for schema in schemas]
    assert "generate_image" not in handlers and "generate_image" not in names
    assert "image_status" not in handlers and "image_status" not in names
