"""ADR 0143; spec §4: /shared sandboxed reads and shared-file uploads."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mrouteagent import shared
from mrouteagent.app import State, create_app


@pytest.fixture
def env(tmp_path):
    s = State(tmp_path / "data.db")
    sid = s.tasks.create_session(str(tmp_path), source="chat")
    sid_task = s.tasks.create_session(str(tmp_path), source="task", caller="panel")
    sid_team = s.tasks.create_session(str(tmp_path), source="team")
    share_id = shared.ensure_share_id(s.db, sid)
    d = shared.ensure_dir(s.db, sid)
    panel = {"Authorization": f"Bearer {s.db.new_default_token}"}
    return s, sid, sid_task, sid_team, share_id, d, panel


def test_ping_headers_and_safe_paths(env):
    s, sid, _, _, share_id, d, _ = env
    c = TestClient(create_app(s))
    r = c.get("/shared/-/ping")
    assert r.status_code == 200 and r.json() == {"mrouteagent": s.ping_id}
    assert r.headers["content-security-policy"] == shared.SHARED_HEADERS["Content-Security-Policy"]
    assert "allow-same-origin" not in r.headers["content-security-policy"]
    for key, value in shared.SHARED_HEADERS.items():
        assert r.headers[key] == value
    assert c.head("/shared/-/ping").status_code == 200
    assert c.post("/shared/-/ping").status_code == 405
    assert c.post(f"/shared/{share_id}/a.txt").status_code == 405
    (d / "hello.txt").write_text("abcdef", encoding="utf-8")
    (d / ".hidden").write_text("secret", encoding="utf-8")
    (d / "sub").mkdir()
    (d / "sub" / "note.md").write_text("# Note", encoding="utf-8")
    try:
        outside = d.parent / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        os.symlink(outside, d / "link.txt")
        good = c.get(f"/shared/{share_id}/hello.txt")
        assert good.status_code == 200 and good.text == "abcdef"
        assert good.headers["content-security-policy"] == shared.SHARED_HEADERS["Content-Security-Policy"]
        for bad in (".hidden", "sub", "link.txt", "C:hello.txt", "a\\b", "sub//note.md",
                    "a/%2e%2e/hello.txt"):
            resp = c.get(f"/shared/{share_id}/{bad}")
            assert resp.status_code == 404, bad
            assert resp.headers["x-content-type-options"] == "nosniff"
        # httpx normalizes literal `..` client-side; a raw ASGI scope must still reject it.
        scope = {"type": "http", "path": f"/shared/{share_id}/a/../hello.txt",
                 "raw_path": f"/shared/{share_id}/a/../hello.txt".encode(),
                 "method": "GET", "headers": [], "query_string": b"",
                 "scheme": "http", "server": ("test", 80)}
        sent = []
        import asyncio
        async def recv():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(msg):
            sent.append(msg)
        asyncio.run(shared.make_shared_app(s)(scope, recv, send))
        assert sent[0]["status"] == 404
        assert c.get(f"/shared/{share_id}/sub/note.md").status_code == 200
        assert c.get("/shared/" + "0" * 32 + "/hello.txt").status_code == 404
        # Range & download
        rng = c.get(f"/shared/{share_id}/hello.txt", headers={"Range": "bytes=1-3"})
        assert rng.status_code == 206 and rng.text == "bcd" and rng.headers["content-range"] == "bytes 1-3/6"
        dl = c.get(f"/shared/{share_id}/hello.txt?download=1")
        assert "attachment" in dl.headers["content-disposition"] and dl.text == "abcdef"
        # Page wrappers
        page = c.get(f"/shared/{share_id}/hello.txt", headers={"Sec-Fetch-Dest": "document"})
        assert page.status_code == 200 and "<pre>" in page.text and "abcdef" in page.text
        raw = c.get(f"/shared/{share_id}/hello.txt?raw=1", headers={"Sec-Fetch-Dest": "document"})
        assert raw.text == "abcdef"
        md = c.get(f"/shared/{share_id}/sub/note.md", headers={"Sec-Fetch-Dest": "document"})
        assert "<div id=\"md\">" in md.text
        # recycle bin 404, restore 200
        s.db.soft_delete_session(sid)
        assert c.get(f"/shared/{share_id}/hello.txt").status_code == 404
        s.db.restore_session(sid)
        assert c.get(f"/shared/{share_id}/hello.txt").status_code == 200
        s.db.purge_session(sid)
        assert not d.exists()
    finally:
        os.unlink(d / "link.txt") if (d / "link.txt").is_symlink() else None


def test_upload_rules_limit_and_collisions(env):
    s, sid, sid_task, sid_team, share_id, d, panel = env
    c = TestClient(create_app(s))
    up = lambda target, name, data: c.post(f"/api/sessions/{target}/shared-files",
                                           files={"file": (name, data, "application/octet-stream")},
                                           headers=panel)
    r = up(sid, "report.txt", b"first")
    assert r.status_code == 200 and r.json() == {"path": "report.txt", "size": 5}
    assert c.get(f"/shared/{share_id}/report.txt").text == "first"
    r2 = up(sid, "report.txt", b"second")
    assert r2.json()["path"] == "report-1.txt"
    # path traversal stripped to basename, bad names rejected
    assert up(sid, "../../evil.txt", b"x").json()["path"] == "evil.txt"
    assert up(sid, ".hidden", b"x").status_code == 400
    assert up(sid, "a:b.txt", b"x").json()["path"] == "ab.txt"
    # allowed team conversation; 409 for tasks / a2a / integration / team members
    assert up(sid_team, "t.txt", b"t").status_code == 200
    assert up(sid_task, "t.txt", b"t").status_code == 409
    a2a_sid = s.tasks.create_session(str(d.parent), source="chat", caller="a2a:2")
    assert up(a2a_sid, "t.txt", b"t").status_code == 409
    ext_sid = s.tasks.create_session(str(d.parent), source="chat")
    s.db.execute("UPDATE sessions SET ext_source = 'dingtalk' WHERE id = ?", (ext_sid,))
    assert up(ext_sid, "t.txt", b"t").status_code == 409
    member_sid = s.tasks.create_session(str(d.parent), source="chat")
    s.db.execute("UPDATE sessions SET team_id = 's_group' WHERE id = ?", (member_sid,))
    assert up(member_sid, "t.txt", b"t").status_code == 409
    # 413 when over limit (streaming stops early)
    s.db.set_setting("shared_upload_max_mb", 1)
    big = io.BytesIO(b"x" * (1024 * 1024 + 10))
    assert up(sid, "big.bin", big).status_code == 413
    assert shared.cleanup_orphans(s.db) == 0
