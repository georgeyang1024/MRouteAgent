from __future__ import annotations

import itertools
import json
import time

import httpx
import pytest

from mrouteagent.db import Database


def sse(content: str = "", tool_calls: list[dict] | None = None, usage: dict | None = None,
        response_id: str = "") -> httpx.Response:
    """An OpenAI-style streaming response; `response_id` puts the completion id on every chunk."""
    chunks = []
    if content:
        for piece in (content[: len(content) // 2], content[len(content) // 2:]):
            if piece:
                chunks.append({"choices": [{"delta": {"content": piece}}]})
    for i, tc in enumerate(tool_calls or []):
        args = json.dumps(tc["arguments"])
        chunks.append({"choices": [{"delta": {"tool_calls": [
            {"index": i, "id": tc.get("id", f"c{i}"), "function": {"name": tc["name"], "arguments": args[:3]}}]}}]})
        chunks.append({"choices": [{"delta": {"tool_calls": [{"index": i, "function": {"arguments": args[3:]}}]}}]})
    chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if tool_calls else "stop"}]})
    if usage:
        chunks.append({"choices": [], "usage": usage})
    if response_id:
        chunks = [{"id": response_id, **c} for c in chunks]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})


class FakeLLM:
    """Scripted provider. `scripts[model_name]` is a list of steps consumed in
    order; a step is an httpx.Response, an exception to raise, or a callable
    taking the request body. The last step repeats."""

    def __init__(self, scripts: dict[str, list]):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.requests: list[dict] = []
        self.headers: list[dict] = []  # the request headers, one per entry of `requests`

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.headers.append(dict(request.headers))
        steps = self.scripts[body["model"]]
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        if callable(step):
            step = step(body)
        if isinstance(step, Exception):
            raise step
        return step

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture(autouse=True)
def isolated_system_instructions(tmp_path, monkeypatch):
    """The system instruction file lives in the real data directory by default;
    tests must neither read nor write it (ADR 0030)."""
    import mrouteagent.agent as agent
    monkeypatch.setattr(agent, "SYSTEM_INSTRUCTIONS_FILE", str(tmp_path / "system" / "AGENTS.md"))


@pytest.fixture(autouse=True)
def isolated_temp_dir(tmp_path_factory, monkeypatch):
    """Every turn that can write creates its scratchpad under the system temp
    directory (ADR 0045); tests keep theirs, and any other temp file, in a
    directory of their own instead of the real one (not inside tmp_path,
    which some tests list)."""
    import tempfile
    temp = str(tmp_path_factory.mktemp("temp"))
    monkeypatch.setattr(tempfile, "tempdir", temp)
    monkeypatch.setenv("TEMP", temp)  # what the scratchpad reads on Windows
    monkeypatch.setenv("TMPDIR", temp)  # and elsewhere


@pytest.fixture(autouse=True)
def no_retry_wait(monkeypatch):
    """Production waits 5s before an automatic same-model retry, then 5/10/15s
    on a pinned model; every test keeps those waits at zero."""
    monkeypatch.setattr("mrouteagent.agent.RETRY_DELAY_S", 0)


@pytest.fixture(autouse=True)
def isolated_computer_backends(monkeypatch):
    """Keep node backend discovery independent of the developer's installed CLIs."""
    monkeypatch.setenv("MROUTEAGENT_COMPUTER_BACKENDS", "mrouteagent")


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "data.db")
    # Most tests pin the tier order (low tier first): they exercise the fixed
    # same-model retry, cooldown and failover, and in-place compaction, not
    # sorting. The out-of-the-box defaults (tasks fastest first, chat high tier
    # first) have their own test in test_agent.py, which removes these pins.
    d.set_setting("model_sort_task", "low")
    d.set_setting("model_sort_chat", "low")
    yield d
    d.close()


def add_model(db: Database, name: str, tier: int = 1, context_window: int = 100_000,
              enabled: bool = True, concurrency: int = 0, effort_param: str = "", effort_value: str = "") -> int:
    provider = db.one("SELECT id FROM providers LIMIT 1")
    if provider is None:
        pid = db.execute("INSERT INTO providers(name, base_url, api_key) VALUES('fake', 'http://fake/v1', 'k')").lastrowid
    else:
        pid = provider["id"]
    return db.execute(
        "INSERT INTO models(provider_id, model, tier, context_window, enabled, concurrency, effort_param, effort_value) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (pid, name, tier, context_window, int(enabled), concurrency, effort_param, effort_value),
    ).lastrowid


_exchange_ids = itertools.count(1)


def add_exchange(db: Database, model: str, n: int = 1, created_at: float | None = None) -> None:
    """直接写入 n 轮已打沟通标记的对话轮（ADR 0063），记给 `model`（"provider/model" 标签），
    按 `created_at` 归日，不给就是现在。"""
    for _ in range(n):
        tid = f"rcpt_x{next(_exchange_ids)}"
        db.insert_task(tid, "hi", "/tmp", "panel", mode="chat")
        db.update_task(tid, status="succeeded", models=json.dumps([model]), exchange=1,
                       created_at=time.time() if created_at is None else created_at)
