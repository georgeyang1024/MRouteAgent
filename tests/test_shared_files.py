"""ADR 0143; spec §4: /shared sandboxed reads and shared-file uploads."""

from __future__ import annotations

import io
import json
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
    assert not (d / "big.bin").exists()  # L-02: 413 leaves no half-written file
    assert shared.cleanup_orphans(s.db) == 0


def test_head_headers_match_get_and_streaming_range(env):
    s, sid, _, _, share_id, d, _ = env
    c = TestClient(create_app(s))
    (d / "hello.txt").write_bytes(b"abcdef")
    get = c.get(f"/shared/{share_id}/hello.txt")
    head = c.head(f"/shared/{share_id}/hello.txt")
    assert get.status_code == 200 and head.status_code == 200
    assert head.content == b"" and head.headers["content-length"] == get.headers["content-length"] == "6"
    assert head.headers["content-type"] == get.headers["content-type"]
    # Range: GET returns just the slice; HEAD carries the same length/range headers.
    rng = c.get(f"/shared/{share_id}/hello.txt", headers={"Range": "bytes=1-3"})
    assert rng.status_code == 206 and rng.content == b"bcd"
    assert rng.headers["content-length"] == "3" and rng.headers["content-range"] == "bytes 1-3/6"
    rhead = c.head(f"/shared/{share_id}/hello.txt", headers={"Range": "bytes=1-3"})
    assert rhead.status_code == 206 and rhead.headers["content-length"] == "3"
    assert rhead.headers["content-range"] == "bytes 1-3/6" and rhead.content == b""
    # Wrapped markdown: HEAD has the same length/type as the GET page.
    (d / "note.md").write_text("# Title\n\nA < b & c > d\n", encoding="utf-8")
    page = c.get(f"/shared/{share_id}/note.md", headers={"Sec-Fetch-Dest": "document"})
    phead = c.head(f"/shared/{share_id}/note.md", headers={"Sec-Fetch-Dest": "document"})
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert phead.headers["content-length"] == page.headers["content-length"]
    assert phead.content == b""
    # A large file streams and ranges read only the requested slice.
    payload = b"0123456789" * 100_000
    (d / "big.bin").write_bytes(payload)
    whole = c.get(f"/shared/{share_id}/big.bin")
    assert whole.status_code == 200 and len(whole.content) == len(payload)
    assert whole.headers["content-length"] == str(len(payload))
    mid = c.get(f"/shared/{share_id}/big.bin", headers={"Range": "bytes=100-199"})
    assert mid.status_code == 206 and mid.content == payload[100:200]
    assert mid.headers["content-length"] == "100"


def test_markdown_wrapper_does_not_double_escape(env):
    s, sid, _, _, share_id, d, _ = env
    c = TestClient(create_app(s))
    source = '# Title\n\nA < b & c > d "q" `x`\n'
    (d / "doc.md").write_bytes(source.encode("utf-8"))
    page = c.get(f"/shared/{share_id}/doc.md", headers={"Sec-Fetch-Dest": "document"})
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    html = page.text
    start = html.index('<script id="src" type="text/plain">') + len('<script id="src" type="text/plain">')
    end = html.index("</script>", start)
    payload = html[start:end]
    assert json.loads(payload) == source
    assert "&lt;" not in payload and "&amp;" not in payload and "&quot;" not in payload
    assert "JSON.parse(document.getElementById('src').textContent)" in html
    assert "</script>" not in payload


def test_upload_eexist_retry_next_sequence_and_partial_cleanup(env, monkeypatch):
    s, sid, _, _, _, d, _ = env
    calls = {"n": 0}
    real_open = shared.os.open

    def flaky_open(path, flags, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise FileExistsError(path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(shared.os, "open", flaky_open)
    source = io.BytesIO(b"hello")
    out = shared.save_upload(s.db, sid, "note.txt", source.read, 50)
    assert out == {"path": "note-1.txt", "size": 5}
    assert (d / "note-1.txt").read_bytes() == b"hello"


def test_open_checked_posix_closes_every_fd(monkeypatch):
    import stat as stat_mod
    from types import SimpleNamespace

    def run(parts, final_mode, dir_mode=stat_mod.S_IFDIR | 0o755):
        opened, closed = [], []
        counter = iter(range(3, 50))

        def fake_open(path, flags, *args, **kwargs):
            fd = next(counter)
            opened.append(fd)
            return fd

        def fake_close(fd):
            closed.append(fd)

        def fake_fstat(fd):
            mode = dir_mode if fd == opened[1] or len(opened) == 2 and fd == opened[0] else stat_mod.S_IFREG | 0o644
            return SimpleNamespace(st_mode=mode)

        def fake_stat(path, dir_fd=None, follow_symlinks=False):
            return SimpleNamespace(st_mode=final_mode)

        monkeypatch.setattr(shared.os, "open", fake_open)
        monkeypatch.setattr(shared.os, "close", fake_close)
        monkeypatch.setattr(shared.os, "fstat", fake_fstat)
        monkeypatch.setattr(shared.os, "stat", fake_stat)
        result = shared._open_checked_posix(Path("/base"), parts)
        return result, opened, closed

    # success: directories 3/4 closed; the returned file fd (5) stays open for the caller
    result, opened, closed = run(["d", "f"], stat_mod.S_IFREG | 0o644)
    assert result is not None and result[0] == 5
    assert 3 in closed and 4 in closed and 5 not in closed
    # final path is a directory: base fd is closed and None returned
    result, opened, closed = run(["d"], stat_mod.S_IFDIR | 0o755)
    assert result is None and closed == opened
    # an intermediate segment is not a directory: every opened fd closed
    def run_bad(monkeypatch):
        opened, closed = [], []
        counter = iter(range(10, 50))

        def fake_open(path, flags, *args, **kwargs):
            fd = next(counter)
            opened.append(fd)
            return fd

        monkeypatch.setattr(shared.os, "open", fake_open)
        monkeypatch.setattr(shared.os, "close", lambda fd: closed.append(fd))
        monkeypatch.setattr(shared.os, "fstat", lambda fd: SimpleNamespace(st_mode=stat_mod.S_IFREG | 0o644))
        monkeypatch.setattr(shared.os, "stat", lambda *a, **k: SimpleNamespace(st_mode=stat_mod.S_IFREG | 0o644))
        res = shared._open_checked_posix(Path("/base"), ["d", "f"])
        return res, opened, closed

    res, opened, closed = run_bad(monkeypatch)
    assert res is None and closed == opened


def test_purge_once_removes_orphan_shared_dirs(env):
    import asyncio
    s, sid, _, _, _, d, _ = env
    orphan = d.parent / "s_orphan_without_session"
    orphan.mkdir(parents=True)
    (orphan / "x.txt").write_text("x", encoding="utf-8")
    asyncio.run(s.tasks._purge_once())
    assert not orphan.exists()
    assert d.exists()
