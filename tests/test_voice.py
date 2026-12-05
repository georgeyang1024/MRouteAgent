"""语音输入（ADR 0060）的测试：录音的格式校验、识别器、识别模型的下载、
识别接口，以及改写前留下的数据（模型的 audio 列、历史里的录音）的处理。

文件说明：覆盖服务端的 asr 模块和相关接口；不跑真实的识别模型。
时间：2026-11-19
"""

import hashlib
import io
import struct
import tarfile
import time
import wave

import httpx
import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import asr, attachments, skills
from mrouteagent.app import State, create_app
from mrouteagent.db import Database

from test_images import png


def wav(seconds: float = 2.0, rate: int = 16000, channels: int = 1, width: int = 2, tone: int = 1000) -> bytes:
    """一段真实的 WAV，用标准库生成；`tone` 让不同录音内容不同。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        frames = int(seconds * rate)
        sample = struct.pack("<h", tone) if width == 2 else bytes([128 + tone % 100])
        w.writeframes(sample * channels * frames)
    return buf.getvalue()


class FakeStream:
    def __init__(self, text: str):
        self.text = text
        self.samples: list[float] = []
        self.result = type("R", (), {"text": ""})()

    def accept_waveform(self, rate: int, samples: list[float]) -> None:
        assert rate == 16000
        self.samples = samples


class FakeRecognizer:
    """代替 sherpa-onnx 的识别器：记下收到的采样数，返回固定文字。"""

    def __init__(self, text: str = "你好，世界。"):
        self.text = text
        self.calls: list[int] = []

    def create_stream(self) -> FakeStream:
        return FakeStream(self.text)

    def decode_stream(self, stream: FakeStream) -> None:
        self.calls.append(len(stream.samples))
        stream.result.text = self.text


def ready_engine(engine: asr.Engine, monkeypatch, text: str = "你好，世界。") -> FakeRecognizer:
    fake = FakeRecognizer(text)
    monkeypatch.setattr(asr, "runtime_available", lambda: True)
    monkeypatch.setattr(engine, "model_ready", lambda: True)
    engine._rec = fake
    return fake


# -- 录音的格式 --------------------------------------------------------------------
def test_a_recording_must_be_16k_mono_16bit_and_at_most_30_seconds():
    assert len(asr.check_recording(wav(2.4))) == int(2.4 * 16000) * 2
    assert asr.check_recording(wav(0.2))  # 短的也收，丢弃不足 0.3 秒的是面板
    for bad in (wav(rate=44100), wav(channels=2), wav(width=1), wav(31.6), b"RIFF\x00\x00\x00\x00WEBPVP8X"):
        with pytest.raises(asr.AsrError):
            asr.check_recording(bad)
    # 压缩格式（非 PCM）的 WAV 不收
    data = bytearray(wav(1))
    data[20:22] = struct.pack("<H", 3)
    with pytest.raises(asr.AsrError):
        asr.check_recording(bytes(data))


# -- 识别器 ---------------------------------------------------------------------
async def test_transcribe_runs_the_recognizer_on_the_samples(db, monkeypatch):
    engine = asr.Engine(db.path)
    fake = ready_engine(engine, monkeypatch)
    assert await engine.transcribe(wav(1.5)) == "你好，世界。"
    assert fake.calls == [24000]
    with pytest.raises(asr.AsrError):
        await engine.transcribe(wav(rate=8000))


async def test_punctuation_alone_counts_as_nothing_recognized(db, monkeypatch):
    engine = asr.Engine(db.path)
    ready_engine(engine, monkeypatch, " 。")
    assert await engine.transcribe(wav(1)) == ""
    assert asr.meaningful("Hi.") == "Hi." and asr.meaningful("9点。") == "9点。" and asr.meaningful(".") == ""


async def test_transcribe_says_why_when_the_model_is_not_there(db, monkeypatch):
    engine = asr.Engine(db.path)
    monkeypatch.setattr(asr, "runtime_available", lambda: True)
    with pytest.raises(asr.AsrError) as e:
        await engine.transcribe(wav(1))
    assert asr.DOWNLOAD_HINT in str(e.value)
    monkeypatch.setattr(asr, "runtime_available", lambda: False)
    with pytest.raises(asr.AsrError) as e:
        await engine.transcribe(wav(1))
    assert "not installed" in str(e.value)


def small_model(monkeypatch) -> dict[str, bytes]:
    files = {"model.int8.onnx": b"model-bytes" * 100, "tokens.txt": b"tokens"}
    monkeypatch.setattr(asr, "MODEL_FILES", {n: (len(b), hashlib.sha256(b).hexdigest()) for n, b in files.items()})
    return files


def fake_http(monkeypatch, handler) -> None:
    real = httpx.Client

    def client(**kw):
        kw.pop("transport", None)
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(asr.httpx, "Client", client)


def test_download_tries_the_sources_in_order_and_checks_the_hashes(tmp_path, monkeypatch):
    files = small_model(monkeypatch)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:bz2") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"pkg/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(asr, "SOURCES", [("first", "http://a/{name}"), ("second", "http://b/{name}"),
                                         ("archive", "http://c/model.tar.bz2")])
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "a":
            return httpx.Response(500)
        if request.url.host == "b":
            return httpx.Response(200, content=b"wrong content")  # 哈希不对
        return httpx.Response(200, content=archive.getvalue())

    fake_http(monkeypatch, handler)
    engine = asr.Engine(str(tmp_path / "data.db"))
    assert engine.status()["state"] == "missing"
    engine.download()
    assert engine.model_ready() and engine.status()["state"] == "ready"
    assert seen[0] == "a" and "b" in seen and seen[-1] == "c"
    assert (engine.dir / "tokens.txt").read_bytes() == files["tokens.txt"]
    assert not list(engine.dir.glob("*.part"))


def test_a_failed_download_is_reported_and_can_be_retried(tmp_path, monkeypatch):
    files = small_model(monkeypatch)
    monkeypatch.setattr(asr, "SOURCES", [("only", "http://a/{name}")])
    fail = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if fail["on"]:
            return httpx.Response(404)
        return httpx.Response(200, content=files[request.url.path.rsplit("/", 1)[-1]])

    fake_http(monkeypatch, handler)
    engine = asr.Engine(str(tmp_path / "data.db"))
    assert engine.start_download() is True
    for _ in range(300):
        if engine.status()["state"] != "downloading":
            break
        time.sleep(0.01)
    state = engine.status()
    assert state["state"] == "failed" and "only" in state["error"]
    fail["on"] = False
    assert engine.start_download() is True
    for _ in range(300):
        if engine.status()["state"] == "ready":
            break
        time.sleep(0.01)
    assert engine.status()["state"] == "ready" and engine.start_download() is False


# -- 改写前留下的数据 ----------------------------------------------------------------
def test_the_audio_column_of_models_is_dropped(tmp_path):
    first = Database(tmp_path / "data.db")
    mid = add_model(first, "omni")
    first.execute("ALTER TABLE models ADD COLUMN audio INTEGER NOT NULL DEFAULT 0")
    first.execute("UPDATE models SET audio = 1 WHERE id = ?", (mid,))
    first.close()
    again = Database(tmp_path / "data.db")
    try:
        cols = [r["name"] for r in again.all("PRAGMA table_info(models)")]
        assert "audio" not in cols and again.get_model(mid)["model"] == "omni"
    finally:
        again.close()


def test_old_recordings_are_swept_with_their_transcripts(db, monkeypatch):
    store = attachments.Store(db)
    old = "2s_0123456789abcdef.wav"
    store.dir.mkdir(parents=True, exist_ok=True)
    store.path(old).write_bytes(wav(2))
    (store.dir / f"{old}.asr.txt").write_text("旧转写", encoding="utf-8")
    db.upsert_attachment(old, "audio/wav", 0, 0, 10)
    monkeypatch.setattr(attachments, "GRACE_S", 0)
    time.sleep(0.01)
    assert store.sweep() == 1
    assert not store.path(old).exists() and not (store.dir / f"{old}.asr.txt").exists()


# -- 接口 ---------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_api_asr_recognizes_or_says_why(client, monkeypatch):
    engine = client.state.asr
    monkeypatch.setattr(engine, "model_ready", lambda: False)
    monkeypatch.setattr(asr, "runtime_available", lambda: True)
    r = client.post("/api/asr", files={"file": ("v.wav", wav(1), "audio/wav")})
    assert r.status_code == 400 and asr.DOWNLOAD_HINT in r.json()["detail"]
    ready_engine(engine, monkeypatch, "识别结果。")
    r = client.post("/api/asr", files={"file": ("v.wav", wav(1), "audio/wav")})
    assert r.status_code == 200 and r.json() == {"text": "识别结果。"}
    r = client.post("/api/asr", files={"file": ("v.wav", wav(rate=44100), "audio/wav")})
    assert r.status_code == 400 and "16000 Hz" in r.json()["detail"]
    assert client.post("/api/asr/warm").status_code == 200
    anonymous = TestClient(client.app)
    assert anonymous.post("/api/asr", files={"file": ("v.wav", wav(1), "audio/wav")}).status_code == 401


def test_api_meta_reports_the_speech_model(client):
    state = client.get("/api/meta").json()["asr"]
    assert state["state"] in ("missing", "ready") and state["download"] == asr.DOWNLOAD_HINT


def test_a_recording_is_not_an_attachment_and_models_take_no_audio(client):
    r = client.post("/api/attachments", files={"file": ("voice.wav", wav(2), "audio/wav")})
    assert r.status_code == 415
    m = client.get("/api/models").json()[0]
    assert "audio" not in m
    assert client.put(f"/api/models/{m['id']}", json={**m, "audio": True}).status_code == 200  # 多给的字段不认
    assert "voice_ns" not in skills.options({"voice_ns": False})


def test_old_recordings_in_the_history_are_not_shown(client, tmp_path):
    image = client.post("/api/attachments", files={"file": ("x.png", png(), "image/png")}).json()["id"]
    old = "2s_0123456789abcdef.wav"
    db = client.state.db
    db.upsert_attachment(old, "audio/wav", 0, 0, 10)
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    db.insert_task("t_old", "听一下", str(tmp_path), "panel", sid, "chat", attachments=[image, old])
    assert [a["id"] for a in client.get("/api/tasks/t_old").json()["attachments"]] == [image]
    task = next(t for t in client.get(f"/api/sessions/{sid}").json()["tasks"] if t["id"] == "t_old")
    assert [a["id"] for a in task["attachments"]] == [image]
    assert db.one("SELECT id FROM attachments WHERE id = ?", (old,))  # 只是不显示，行还在，等清扫
