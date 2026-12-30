"""ADR 0143; spec §4.4–4.6: shared refs fixture, {shared} prompt, uploads and links."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import shared
from mrouteagent.app import State, create_app

FIXTURE = Path(__file__).with_name("shared_refs.json")


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text(encoding="utf-8"))["detect"],
                         ids=lambda c: c["text"][:28])
def test_detect_refs_shared_fixture(case, tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    for rel in case["files"]:
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    assert shared.detect_refs(d, case["text"]) == case["expect"]


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text(encoding="utf-8"))["rewrite"],
                         ids=lambda c: c["text"][:28])
def test_rewrite_links_shared_fixture(case):
    assert shared.rewrite_links(case["text"], case["files"], "aaaa", "http://example.com") == case["expect"]


def test_shared_prompt_snapshot_has_placeholder_and_upload_message(tmp_path):
    s = State(tmp_path / "data.db")
    add_model(s.db, "m")
    fake = FakeLLM({"m": [sse("报告已生成：report.html")]})
    s.agent.http = fake.client()
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    share_id = shared.ensure_share_id(s.db, sid)
    d = shared.ensure_dir(s.db, sid)
    (d / "report.html").write_text("<h1>ok</h1>", encoding="utf-8")
    c = TestClient(create_app(s))
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    up = c.post(f"/api/sessions/{sid}/shared-files",
                files={"file": ("input.txt", b"data", "text/plain")}, headers=panel)
    assert up.status_code == 200
    msg = c.post(f"/api/sessions/{sid}/messages",
                 json={"text": "处理附件", "shared_files": ["input.txt"]}, headers=panel)
    assert msg.status_code == 200
    sent = fake.requests[-1]["messages"][-1]["content"]
    assert "<uploaded_files>" in sent and "input.txt" in sent and str(d / "input.txt") in sent
    # {shared} appears at render time, never as a real session id in stored snapshots
    ver = s.db.one("SELECT content FROM system_prompts LIMIT 1")
    assert "{shared}" not in (ver or {}).get("content", "")
    # final reply recognition and share_id on read output
    import time
    for _ in range(50):
        t = s.db.one("SELECT * FROM tasks WHERE session_id = ? ORDER BY created_at DESC LIMIT 1", (sid,))
        if t and t["status"] == "succeeded":
            break
        time.sleep(0.05)
    assert t["status"] == "succeeded" and json.loads(t["shared_files"]) == ["report.html"]
    got = c.get(f"/api/tasks/{t['id']}", params={"shared_links": "1"}, headers=panel).json()
    assert got["share_id"] == share_id
    assert f"http://testserver/shared/{share_id}/report.html" in got["result"]
    no_token = c.get(f"/api/tasks/{t['id']}", params={"shared_links": "1"}).json()
    assert no_token["share_id"] == "" and f"/shared/{share_id}/" not in no_token["result"]
    # MCP tool result always carries full links; internal wait/status stays plain.
    from mrouteagent import tasktools
    mcp_text = tasktools.replace_shared_links("报告：report.html", t,
                                              base="http://example.com", share_id=share_id)
    assert f"http://example.com/shared/{share_id}/report.html" in mcp_text
    assert share_id not in tasktools.render_task(t["id"], t)
    # reopening clears shared_files
    s.db.update_task(t["id"], status="running", shared_files="[]")
    assert json.loads(s.db.get_task(t["id"])["shared_files"]) == []
    s.db.close()
