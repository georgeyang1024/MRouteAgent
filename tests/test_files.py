"""浏览器 tab 上传的文件引用（spec 0103）：接口、内容寻址、上限与会话清理。"""

import hashlib
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import files as uploaded_files
from mrouteagent.app import State, create_app


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def new_session(client, tmp_path) -> str:
    r = client.post("/api/sessions", json={"cwd": str(tmp_path)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def upload(client, sid, name, data, where="form"):
    file = {"file": (name, data, "application/octet-stream")}
    if where == "query":
        return client.post(f"/api/files?session_id={sid}", files=file)
    return client.post("/api/files", data={"session_id": sid}, files=file)


def test_upload_returns_absolute_path_name_and_bytes_for_any_type(client, tmp_path):
    sid = new_session(client, tmp_path)
    for name, data in (("notes", b"no extension here"), ("script.py", b"print('hi')\n"),
                       ("report.pdf", b"%PDF-1.7\n1 0 obj\n")):
        r = upload(client, sid, name, data)
        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["name"], out["bytes"], out["session_id"]) == (name, len(data), sid)
        path = Path(out["path"])
        assert path.is_absolute() and path.parent == tmp_path / "files" and path.read_bytes() == data
        suffix = Path(name).suffix
        assert path.name == hashlib.sha256(data).hexdigest()[:16] + suffix


def test_session_id_comes_from_the_form_or_the_query(client, tmp_path):
    sid = new_session(client, tmp_path)
    assert upload(client, sid, "a.txt", b"a", where="query").status_code == 200
    assert upload(client, sid, "b.txt", b"b", where="form").status_code == 200


def test_same_content_is_stored_once_for_each_session(client, tmp_path):
    db = client.state.db
    first, second = new_session(client, tmp_path), new_session(client, tmp_path)
    a = upload(client, first, "one.pdf", b"same content").json()
    b = upload(client, second, "two.pdf", b"same content").json()
    again = upload(client, first, "one.pdf", b"same content").json()
    assert a["id"] == b["id"] == again["id"] and a["path"] == b["path"]
    assert len(list((tmp_path / "files").iterdir())) == 1
    # 同内容的两会话各留一行，但共享一份文件，各自的名字跟着各自的会话走。
    assert db.get_file(a["id"], first)["name"] == "one.pdf"
    assert db.get_file(a["id"], second)["name"] == "two.pdf"
    assert len(db.all("SELECT * FROM files")) == 2


def test_upload_over_ten_megabytes_is_rejected(client, tmp_path):
    sid = new_session(client, tmp_path)
    assert uploaded_files.MAX_BYTES == 10 * 1024 * 1024  # 写死的代码常量
    r = upload(client, sid, "huge.bin", b"x" * (uploaded_files.MAX_BYTES + 1))
    assert r.status_code == 413 and "10 MB" in r.json()["detail"]
    assert not (tmp_path / "files").exists() or not list((tmp_path / "files").iterdir())


def test_upload_needs_the_same_write_token_as_attachments(client, tmp_path):
    sid = new_session(client, tmp_path)
    anonymous = TestClient(client.app)
    assert anonymous.post("/api/files", data={"session_id": sid},
                          files={"file": ("x.txt", b"x")}).status_code == 401
    bad = {"Authorization": "Bearer wrong"}
    assert client.post("/api/files", headers=bad, data={"session_id": sid},
                       files={"file": ("x.txt", b"x")}).status_code == 401
    assert anonymous.post("/api/attachments", files={"file": ("x.png", b"not a png")}).status_code == 401
    # 写令牌过了还得有会话，回收站里的会话也不算。
    assert upload(client, "no-such-session", "x.txt", b"x").status_code == 404
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert upload(client, sid, "x.txt", b"x").status_code == 404


def test_purge_from_the_recycle_bin_deletes_the_upload(client, tmp_path):
    sid = new_session(client, tmp_path)
    out = upload(client, sid, "draft.py", b"not sent yet").json()
    path = Path(out["path"])
    assert path.is_file()
    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert path.is_file()  # 回收站里还能恢复，文件先留着
    assert client.delete(f"/api/trash/{sid}").status_code == 200
    assert not path.exists()
    assert client.state.db.get_file(out["id"], sid) is None


def test_retention_purge_deletes_the_upload(client, tmp_path):
    sid = new_session(client, tmp_path)
    out = upload(client, sid, "old.pdf", b"old data").json()
    path = Path(out["path"])
    db = client.state.db
    db.execute("UPDATE sessions SET updated_at = 0 WHERE id = ?", (sid,))
    assert db.purge_older_than(1) == 1
    assert not path.exists() and db.get_file(out["id"], sid) is None


def test_deleting_one_session_keeps_a_file_another_session_still_uses(client, tmp_path):
    db = client.state.db
    first, second = new_session(client, tmp_path), new_session(client, tmp_path)
    out = upload(client, first, "shared.txt", b"shared bytes").json()
    upload(client, second, "shared.txt", b"shared bytes")
    path = Path(out["path"])
    db.purge_session(first)
    assert path.is_file() and db.get_file(out["id"], second) is not None
    db.purge_session(second)
    assert not path.exists()


def test_sweep_removes_files_with_no_row(client, tmp_path):
    sid = new_session(client, tmp_path)
    out = upload(client, sid, "x.txt", b"a leftover").json()
    path = Path(out["path"])
    client.state.db.execute("DELETE FROM files WHERE id = ?", (out["id"],))
    assert uploaded_files.Store(client.state.db).sweep() == 1
    assert not path.exists()
