"""参考图 / 图生图（ADR 0091，票 03）：工具入口对着一个真的本地 HTTP 服务，
用附件 id 和工作目录里的文件路径各提交一次，断言请求是 multipart 的
/images/edits、带图，且错误输入在建任务和发请求之前就被拦住。

写法照 tests/test_generate.py：ThreadingHTTPServer、临时目录、真数据库，
后台任务在 fixture 结束时收走。
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import threading
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import mrouteagent.generation as generation
from mrouteagent import attachments
from mrouteagent.db import Database
from mrouteagent.tools import ToolContext, ToolError
from mrouteagent.tools import generate as tools


def _png(tag: bytes) -> bytes:
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR"
            + struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
            + struct.pack(">I", 0x7753DE) + b"IDAT" + tag * 4)


REF = _png(b"REF")
OUT_V1 = _png(b"VONE")
OUT_V2 = _png(b"VTWO")


def _form(content_type: str, raw: bytes) -> dict[str, tuple[str, bytes]]:
    """The multipart fields, as {name: (filename, bytes)}."""
    headers = ("MIME-Version: 1.0\r\nContent-Type: " + content_type + "\r\n\r\n").encode()
    message = BytesParser(policy=policy.default).parsebytes(headers + raw)
    fields = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        fields[name] = (part.get_filename() or "", part.get_payload(decode=True) or b"")
    return fields


class FakeService(BaseHTTPRequestHandler):
    """POST /images/generations (plain JSON) and /images/edits (multipart)."""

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
            pass

    def do_POST(self):
        server = self.server
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length)
        server.requests.append(self.path)
        if self.path == "/images/edits":
            server.edits.append(_form(self.headers.get("content-type") or "", raw))
            if server.edits_status:
                self._send(server.edits_status,
                           b'{"error":{"message":"this endpoint is not supported"}}')
                return
        elif self.path == "/images/generations":
            server.generations.append(json.loads(raw or b"{}"))
        else:
            server.unexpected.append(self.path)
        self._send(200, json.dumps({"data": [
            {"b64_json": base64.b64encode(server.output).decode()},
        ]}).encode())


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeService)
    server.requests, server.edits, server.generations, server.unexpected = [], [], [], []
    server.output, server.edits_status = OUT_V1, 0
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
    store = attachments.Store(db)
    ctx = ToolContext(cwd=str(tmp_path), settings={}, task={"session_id": "s_1"}, db=db)
    ctx.images = attachments.TurnImages(store, True)
    yield db, ctx, tmp_path, store
    db.close()


@pytest.fixture(autouse=True)
async def clean_generation_jobs():
    yield
    await generation.cancel_all()


async def _submit(ctx, reference=None, path="out/cat.png", prompt="a cat"):
    args = {"prompt": prompt, "path": path}
    if reference is not None:
        args["reference"] = reference
    answer = await tools.generate_image(args, ctx)
    job_id = answer.split()[0].rstrip("—")
    assert answer.startswith("gen_") and len(job_id) == 16
    return job_id


async def _wait_done(db, job_id, seconds=5):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        row = db.get_gen_job(job_id)
        if row and row["status"] not in ("queued", "running"):
            return row
        await asyncio.sleep(0.02)
    return db.get_gen_job(job_id)


# -- the two ways to name a reference ----------------------------------------
async def test_attachment_id_is_uploaded_as_multipart_edit(env, service):
    db, ctx, tmp_path, store = env
    row = store.save(REF)
    job_id = await _submit(ctx, reference=row["id"], path="v2/cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)

    assert "done" in status
    assert service.requests == ["/images/edits"] and service.generations == []
    assert service.unexpected == [] and len(service.edits) == 1
    form = service.edits[0]
    assert set(form) == {"image", "prompt", "model", "size", "n"}
    assert form["image"][1] == REF and form["image"][0].startswith("reference.")
    assert form["prompt"][1] == b"a cat" and form["model"][1] == b"test-image"
    assert form["size"][1] == b"1024x1024" and form["n"][1] == b"1"
    assert (tmp_path / "v2" / "cat.png").read_bytes() == OUT_V1
    record = db.get_gen_job(job_id)["reference"]
    assert "reference image" in record and "png" in record and len(record) < 100
    assert base64.b64encode(REF).decode()[:20] not in record


@pytest.mark.parametrize("as_absolute", [False, True])
async def test_working_directory_path_is_uploaded_as_multipart_edit(env, service, as_absolute):
    db, ctx, tmp_path, _store = env
    source = tmp_path / "inputs" / "mood.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(REF)
    reference = str(source) if as_absolute else "inputs/mood.png"

    job_id = await _submit(ctx, reference=reference, path="v2/cat.png")
    status = await tools.image_status({"id": job_id, "wait_s": 5}, ctx)

    assert "done" in status
    assert service.requests == ["/images/edits"] and service.generations == []
    assert len(service.edits) == 1 and service.edits[0]["image"][1] == REF
    assert service.edits[0]["prompt"][1] == b"a cat"
    assert (tmp_path / "v2" / "cat.png").read_bytes() == OUT_V1
    assert "png" in db.get_gen_job(job_id)["reference"]


# -- bad references fail before any job or request ---------------------------
@pytest.mark.parametrize("case,reference,error", [
    ("missing-id", "1x1_aaaaaaaaaaaaaaaa.png", "no longer exists"),
    ("missing-path", "inputs/no-such.png", "not a file"),
    ("not-image", "inputs/fake.png", "not an image"),
])
async def test_bad_reference_sends_no_request_and_creates_no_job(env, service, case, reference, error):
    db, ctx, tmp_path, _store = env
    if case == "not-image":
        source = tmp_path / "inputs" / "fake.png"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"this is not a picture")

    with pytest.raises(ToolError, match=error):
        await tools.generate_image({"prompt": "a cat", "path": "out/cat.png",
                                    "reference": reference}, ctx)
    assert service.requests == []
    assert service.edits == [] and service.generations == [] and service.unexpected == []
    assert db.list_gen_jobs("s_1") == []


async def test_oversized_reference_is_refused_before_the_read(env, service, tmp_path):
    db, ctx, _tmp, _store = env
    big = tmp_path / "big.png"
    big.write_bytes(b"x" * (attachments.MAX_BYTES + 1))
    with pytest.raises(ToolError, match="10MB"):
        await tools.generate_image({"prompt": "a cat", "path": "out/cat.png",
                                    "reference": "big.png"}, ctx)
    assert service.requests == [] and db.list_gen_jobs("s_1") == []


# -- a generated file can be the next reference ------------------------------
async def test_generated_path_is_a_valid_reference_for_the_next_version(env, service):
    db, ctx, tmp_path, _store = env
    first = await _submit(ctx, path="v1.png", prompt="draw a cat")
    assert "done" in await tools.image_status({"id": first, "wait_s": 5}, ctx)
    assert (tmp_path / "v1.png").read_bytes() == OUT_V1
    assert len(service.generations) == 1 and service.edits == []

    service.output = OUT_V2  # the second service answer is a different picture
    second = await _submit(ctx, reference="v1.png", path="v2.png", prompt="make it blue")
    assert "done" in await tools.image_status({"id": second, "wait_s": 5}, ctx)

    assert service.requests == ["/images/generations", "/images/edits"]
    assert len(service.edits) == 1 and service.edits[0]["image"][1] == OUT_V1
    assert service.edits[0]["prompt"][1] == b"make it blue"
    assert (tmp_path / "v1.png").read_bytes() == OUT_V1
    assert (tmp_path / "v2.png").read_bytes() == OUT_V2
    assert db.get_gen_job(first)["reference"] == ""
    assert "reference image" in db.get_gen_job(second)["reference"]


# -- when the service has no image-input capability --------------------------
async def test_edits_endpoint_missing_says_reference_is_unsupported(env, service):
    db, ctx, _tmp, _store = env
    service.edits_status = 404
    source = _tmp / "ref.png"
    source.write_bytes(REF)
    job_id = await _submit(ctx, reference=str(source))
    row = await _wait_done(db, job_id)
    assert row["status"] == "failed" and "不支持参考图" in row["error"]
    assert "不支持参考图" in await tools.image_status({"id": job_id}, ctx)
    assert row["results"] == "[]"


async def test_adapter_without_image_capability_refuses_at_submission(env, service, monkeypatch):
    db, ctx, _tmp, _store = env
    monkeypatch.setattr(generation.genproto.openai, "SUPPORTS_REFERENCE", False)
    source = _tmp / "ref.png"
    source.write_bytes(REF)
    with pytest.raises(ToolError, match="不支持参考图"):
        await tools.generate_image({"prompt": "a cat", "path": "out/cat.png",
                                    "reference": str(source)}, ctx)
    assert service.requests == [] and db.list_gen_jobs("s_1") == []
