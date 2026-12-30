"""票 06 后端：改动抽屉读接口拆分（summary 缓存 / 单文件 diff / 异常 worktree 自救）。"""
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conftest import add_model
from mrouteagent import changes
from mrouteagent.app import State, create_app


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout


def make_repo(path):
    path.mkdir()
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    git(path, "add", "a.txt")
    git(path, "commit", "-qm", "init")
    return path


def session_in(client, cwd):
    r = client.post("/api/sessions", json={"cwd": str(cwd)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_summary_lists_files_with_blocks_but_no_diff_and_diff_endpoint_returns_one(client, tmp_path):
    repo = make_repo(tmp_path / "repo")
    sid = session_in(client, repo)
    (repo / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (repo / "new.txt").write_text("hello\n", encoding="utf-8")
    (repo / "staged.txt").write_text("s\n", encoding="utf-8")
    git(repo, "add", "staged.txt")
    changes.clear_git_cache()
    out = changes.git_changes_summary(client.state.db, sid)
    assert out["is_git"] is True and out["git_error"] == ""
    by_rel = {f["rel"]: f for f in out["files"]}
    assert set(by_rel) == {"a.txt", "new.txt", "staged.txt"}
    assert by_rel["a.txt"]["blocks"] == 1 and by_rel["a.txt"]["staged"] is False and by_rel["a.txt"]["unstaged"] is True
    assert by_rel["new.txt"]["untracked"] is True and by_rel["new.txt"]["blocks"] == 1
    assert by_rel["staged.txt"]["staged"] is True and by_rel["staged.txt"]["unstaged"] is False
    for f in out["files"]:
        assert "diff" not in f and "current" not in f
        assert set(("path", "status", "staged", "unstaged", "untracked", "actions", "conflicts", "blocks")) <= set(f)

    diff = changes.git_file_diff(client.state.db, sid, str(repo / "a.txt"))
    assert "+three" in diff["diff"] and diff["binary"] is False
    # untracked single-file diff carries synthesised + lines and current content
    udiff = changes.git_file_diff(client.state.db, sid, str(repo / "new.txt"))
    assert "+hello" in udiff["diff"] and udiff["current"] == "hello\n"
    assert "error" in changes.git_file_diff(client.state.db, sid, "/etc/hostname")


def test_summary_cache_2s_and_refresh_recomputes(client, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    sid = session_in(client, repo)
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    changes.clear_git_cache()
    calls = {"n": 0}
    real = changes._compute_git_summary

    def counted(db, session_id, probe):
        calls["n"] += 1
        return real(db, session_id, probe)

    monkeypatch.setattr(changes, "_compute_git_summary", counted)
    a = changes.git_changes_summary(client.state.db, sid)
    b = changes.git_changes_summary(client.state.db, sid)
    assert calls["n"] == 1 and a == b
    c = changes.git_changes_summary(client.state.db, sid, refresh=True)
    assert calls["n"] == 2 and c == a


def test_broken_worktree_is_rescued_via_git_dir_and_work_tree(client, tmp_path):
    repo = make_repo(tmp_path / "main")
    wt = repo / "wt"
    git(repo, "worktree", "add", "-q", str(wt), "-b", "wtbr")
    # simulate a worktree made in another environment: the absolute gitdir does not exist here
    (wt / ".git").write_text("gitdir: /nonexistent/elsewhere/.git/worktrees/wt\n", encoding="utf-8")
    (wt / "a.txt").write_text("one\ntwo\nwt\n", encoding="utf-8")
    changes.clear_git_cache()
    probe = changes.git_probe(str(wt))
    assert probe["is_git"] is True and probe["git_error"] == ""
    assert probe["git_dir"].endswith(".git/worktrees/wt")
    sid = session_in(client, wt)
    out = changes.git_changes_summary(client.state.db, sid)
    assert out["is_git"] is True and out["git_error"] == ""
    assert [f["rel"] for f in out["files"]] == ["a.txt"]
    diff = changes.git_file_diff(client.state.db, sid, str(wt / "a.txt"))
    assert "+wt" in diff["diff"]


def test_broken_git_repo_reports_git_error_original_text(client, tmp_path):
    repo = make_repo(tmp_path / "repo")
    (repo / ".git" / "HEAD").write_text("garbage\n", encoding="utf-8")
    (repo / ".git" / "objects").rename(repo / ".git" / "objects-gone")
    sid = session_in(client, repo)
    changes.clear_git_cache()
    out = changes.git_changes_summary(client.state.db, sid)
    assert out["is_git"] is True
    assert out["git_error"] and out["files"] == []
