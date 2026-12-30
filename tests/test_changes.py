"""改动抽屉的后端（spec 0113 / ADR 0113）：重放、逐条/整文件撤回、应用编辑、
命令产物启发式、仓库改动与动作记录。"""

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from conftest import add_model
from mrouteagent.app import State, create_app
from mrouteagent.db import Database


@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def new_session(client, cwd) -> str:
    r = client.post("/api/sessions", json={"cwd": str(cwd)})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def emit_edit(db, sid, cwd, path, old, new, edits=None):
    """给会话造一个带 edit 调用的 llm_call 事件（兼容 edits 数组形态）。"""
    task_id = "t_" + Path(cwd).name + "_" + (old or "edits")[:4] + str(len(str(old)))
    db.insert_task(task_id, "任务", str(cwd), "", session_id=sid)
    args = {"path": path}
    if edits is not None:
        args["edits"] = edits
    else:
        args.update({"oldText": old, "newText": new})
    db.add_event(task_id, "llm_call", {"tool_calls": [
        {"id": "c1", "name": "edit", "arguments": json.dumps(args)}]})


def emit_write(db, sid, cwd, path, content):
    task_id = "t_" + Path(cwd).name + "_w" + path.replace("/", "_")
    db.insert_task(task_id, "任务", str(cwd), "", session_id=sid)
    db.add_event(task_id, "llm_call", {"tool_calls": [
        {"id": "c1", "name": "write", "arguments": json.dumps({"path": path, "content": content})}]})


def emit_shell(db, sid, cwd, command):
    task_id = "t_" + Path(cwd).name + "_sh" + command[:6]
    db.insert_task(task_id, "任务", str(cwd), "", session_id=sid)
    db.add_event(task_id, "llm_call", {"tool_calls": [
        {"id": "c1", "name": "bash", "arguments": json.dumps({"command": command})}]})


# -- 重放与状态 ---------------------------------------------------------------

def test_replay_groups_records_and_reports_original(client, tmp_path):
    sid = new_session(client, tmp_path)
    (tmp_path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    db = client.state.db
    emit_edit(db, sid, tmp_path, "a.txt", "two", "TWO")
    emit_edit(db, sid, tmp_path, "a.txt", "TWO", "2")
    (tmp_path / "a.txt").write_text("one\n2\nthree\n", encoding="utf-8")  # 模型实际改完的盘面
    out = client.get(f"/api/sessions/{sid}/changes/session").json()
    assert len(out["files"]) == 1
    f = out["files"][0]
    assert f["path"] == str(tmp_path / "a.txt")
    assert f["status"] == "ok" and f["isNew"] is False
    assert f["original"] == "one\ntwo\nthree\n"
    assert [r["index"] for r in f["records"]] == [0, 1]
    assert f["records"][1]["newText"] == "2"


def test_edit_call_with_edits_array_becomes_one_record_each(client, tmp_path):
    sid = new_session(client, tmp_path)
    (tmp_path / "b.txt").write_text("x\ny\n", encoding="utf-8")
    emit_edit(client.state.db, sid, tmp_path, "b.txt", None, None,
              edits=[{"oldText": "x", "newText": "X"}, {"oldText": "y", "newText": "Y"}])
    (tmp_path / "b.txt").write_text("X\nY\n", encoding="utf-8")
    f = client.get(f"/api/sessions/{sid}/changes/session").json()["files"][0]
    assert len(f["records"]) == 2


def test_records_carry_start_lines_from_tool_results(client, tmp_path):
    """edit 的起始行号来自 tool_result 结果尾句（与前端 DiffModal 同源）；
    write 从第 1 行起；结果不在（老会话）时为 None，前端不展示行号。"""
    sid = new_session(client, tmp_path)
    db = client.state.db
    (tmp_path / "c.txt").write_text("a\nb\nc\n", encoding="utf-8")
    emit_edit(db, sid, tmp_path, "c.txt", "b", "B")
    db.add_event(list(db.all("SELECT id FROM tasks WHERE session_id = ?", (sid,)))[-1]["id"],
                 "tool_result", {"id": "c1", "output": "Successfully replaced 1 block(s) in x (line 2)."})
    emit_shell(db, sid, tmp_path, "true")  # 无关调用，不产生记录
    out = client.get(f"/api/sessions/{sid}/changes/session").json()
    by_name = {Path(f["path"]).name: f for f in out["files"]}
    assert by_name["c.txt"]["records"][0]["line"] == 2
    assert out["shell_files"] == []
    # 老会话：edit 结果事件不在，line 为 None
    sid2 = new_session(client, tmp_path)
    emit_edit(client.state.db, sid2, tmp_path, "c.txt", "a", "A")
    f2 = client.get(f"/api/sessions/{sid2}/changes/session").json()["files"][0]
    assert f2["records"][0]["line"] is None


# -- 逐条撤回 -----------------------------------------------------------------

def test_revert_record_reverses_only_that_record(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    db = client.state.db
    emit_edit(db, sid, tmp_path, "a.txt", "two", "TWO")
    emit_edit(db, sid, tmp_path, "a.txt", "TWO", "2")
    target.write_text("one\n2\nthree\n", encoding="utf-8")  # 模型实际改完的盘面
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 1})
    assert r.status_code == 200, r.text
    assert target.read_text(encoding="utf-8") == "one\nTWO\nthree\n"
    f = client.get(f"/api/sessions/{sid}/changes/session").json()["files"][0]
    assert f["records"][1]["reverted"] is True and f["records"][0]["reverted"] is False
    # 已撤回的条目再撤 → 409
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 1})
    assert r.status_code == 409


def test_revert_record_refused_when_newtext_not_unique(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    db = client.state.db
    emit_edit(db, sid, tmp_path, "a.txt", "two", "same")
    emit_edit(db, sid, tmp_path, "a.txt", "three", "same")
    assert target.read_text(encoding="utf-8").count("same") == 0  # 只是记录，未真改盘
    # 造盘面：把第二处改成 same，使 same 出现两次的逆向条件成立
    target.write_text("one\nsame\nsame\n", encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 1})
    assert r.status_code == 409


def test_revert_record_of_new_file_write_deletes_it(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "new.txt"
    emit_write(client.state.db, sid, tmp_path, "new.txt", "hello\n")
    target.write_text("hello\n", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "hello\n"
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 0})
    assert r.status_code == 200
    assert not target.exists()


def test_write_first_record_is_treated_as_session_created(client, tmp_path):
    """首条是 write 的文件无法从事件里区分"会话新建"和"覆写既有文件"，
    按 spec 0113 一律按会话新建处理：整文件撤回=删除（盘面一致才删）。"""
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    emit_write(client.state.db, sid, tmp_path, "a.txt", "after\n")
    target.write_text("after\n", encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 0})
    assert r.status_code == 200
    assert not target.exists()


# -- 整文件撤回 ---------------------------------------------------------------

def test_revert_file_restores_original(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    db = client.state.db
    emit_edit(db, sid, tmp_path, "a.txt", "two", "TWO")
    emit_edit(db, sid, tmp_path, "a.txt", "TWO", "2")
    target.write_text("one\n2\nthree\n", encoding="utf-8")  # 模型实际改完的盘面
    r = client.post(f"/api/sessions/{sid}/changes/revert-file", json={"path": str(target)})
    assert r.status_code == 200
    assert target.read_text(encoding="utf-8") == "one\ntwo\nthree\n"


def test_revert_file_deletes_session_created_file(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "new.txt"
    emit_write(client.state.db, sid, tmp_path, "new.txt", "hello\n")
    target.write_text("hello\n", encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/changes/revert-file", json={"path": str(target)})
    assert r.status_code == 200
    assert not target.exists()


def test_revert_file_refused_after_external_change(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    emit_edit(client.state.db, sid, tmp_path, "a.txt", "two", "TWO")
    (tmp_path / "a.txt").write_text("one\nTWO\nthree\n", encoding="utf-8")  # 先一致
    (tmp_path / "a.txt").write_text("外部改动\n", encoding="utf-8")  # 再被外部改：newText 消失
    r = client.post(f"/api/sessions/{sid}/changes/revert-file", json={"path": str(target)})
    assert r.status_code == 409


def test_revert_file_refused_when_original_unrebuildable(client, tmp_path):
    """既有文件先被 edit、又被模型整体重写：重写之后改动前内容不可重建。"""
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("x\n", encoding="utf-8")
    db = client.state.db
    emit_edit(db, sid, tmp_path, "a.txt", "x", "y")
    emit_write(db, sid, tmp_path, "a.txt", "after\n")
    target.write_text("after\n", encoding="utf-8")
    f = client.get(f"/api/sessions/{sid}/changes/session").json()["files"][0]
    assert f["status"] == "unknown"
    r = client.post(f"/api/sessions/{sid}/changes/revert-file", json={"path": str(target)})
    assert r.status_code == 409


def test_bom_and_crlf_are_preserved(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "c.txt"
    emit_edit(client.state.db, sid, tmp_path, "c.txt", "two", "2")
    target.write_bytes(b"\xef\xbb\xbf" + "one\r\n2\r\n".encode("utf-8"))  # 模型改完的盘面
    r = client.post(f"/api/sessions/{sid}/changes/revert-file", json={"path": str(target)})
    assert r.status_code == 200
    assert target.read_bytes() == b"\xef\xbb\xbf" + "one\r\ntwo\r\n".encode("utf-8")


# -- 应用编辑 -----------------------------------------------------------------

def test_apply_writes_content_and_checks_conflict(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    emit_edit(client.state.db, sid, tmp_path, "a.txt", "two", "TWO")
    target.write_text("one\nTWO\nthree\n", encoding="utf-8")  # 与记录一致
    r = client.post(f"/api/sessions/{sid}/changes/apply",
                    json={"path": str(target), "content": "one\nTWO!\nthree\n"})
    assert r.status_code == 200
    assert target.read_text(encoding="utf-8") == "one\nTWO!\nthree\n"
    # 应用之后文件状态是 applied：记录成历史，可以继续编辑
    f = client.get(f"/api/sessions/{sid}/changes/session").json()["files"][0]
    assert f["status"] == "applied"
    r = client.post(f"/api/sessions/{sid}/changes/apply",
                    json={"path": str(target), "content": "one\nTWO!\nthree\n and more\n"})
    assert r.status_code == 200
    # 外部改过之后，凭编辑器打开时看到的 base 检测 → 409
    target.write_text("外部改动\n", encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/changes/apply",
                    json={"path": str(target), "content": "one\nTWO!\nthree\n", "base": "one\nTWO!\nthree\n"})
    assert r.status_code == 409


def test_apply_rejects_unknown_path(client, tmp_path):
    sid = new_session(client, tmp_path)
    r = client.post(f"/api/sessions/{sid}/changes/apply",
                    json={"path": str(tmp_path / "other.txt"), "content": "x"})
    assert r.status_code == 400


# -- 动作记录 -----------------------------------------------------------------

def test_revert_persists_immediately_and_close_logs_summary(client, tmp_path):
    sid = new_session(client, tmp_path)
    target = tmp_path / "a.txt"
    target.write_text("one\ntwo\nthree\n", encoding="utf-8")
    emit_edit(client.state.db, sid, tmp_path, "a.txt", "two", "TWO")
    target.write_text("one\nTWO\nthree\n", encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/changes/revert-record", json={"path": str(target), "index": 0})
    assert r.status_code == 200
    # 撤回立即入库：不收起抽屉、另起请求也看得见（跨进程状态正确）
    f = client.get(f"/api/sessions/{sid}/changes/session").json()["files"][0]
    assert f["records"][0]["reverted"] is True
    r = client.post(f"/api/sessions/{sid}/changes/close", json={"reverts": [], "applies": []})
    assert r.status_code == 200
    db = client.state.db
    assert db.one("SELECT COUNT(*) c FROM changes_actions WHERE session_id = ?", (sid,))["c"] == 2
    # 会话删除（软删→彻底删）后级联清理
    client.delete(f"/api/sessions/{sid}")
    r = client.delete(f"/api/trash/{sid}")
    assert r.status_code == 200, r.text
    assert db.one("SELECT COUNT(*) c FROM changes_actions WHERE session_id = ?", (sid,))["c"] == 0


# -- 命令产物启发式 -----------------------------------------------------------

def test_shell_products_are_listed_but_unreconstructable(client, tmp_path):
    sid = new_session(client, tmp_path)
    (tmp_path / "out.txt").write_text("hi\n", encoding="utf-8")
    (tmp_path / "gone.txt").write_text("x\n", encoding="utf-8")
    emit_shell(client.state.db, sid, tmp_path, "echo hi > out.txt")
    # /dev/null 是设备不是产物：重定向与 rm 都不进列表（会话其实未改动）
    emit_shell(client.state.db, sid, tmp_path, "true > /dev/null 2>&1")
    emit_shell(client.state.db, sid, tmp_path, "rm gone.txt")
    (tmp_path / "gone.txt").unlink()
    out = client.get(f"/api/sessions/{sid}/changes/session").json()
    assert out["files"] == []
    assert set(out["shell_files"]) == {str(tmp_path / "out.txt"), str(tmp_path / "gone.txt")}


# -- 仓库改动 -----------------------------------------------------------------

def git(tmp_path, *args):
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   check=True, capture_output=True)


def test_git_changes_lists_staged_unstaged_untracked(client, tmp_path):
    git(tmp_path, "init")
    (tmp_path / "tracked.txt").write_text("v1\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    (tmp_path / "tracked.txt").write_text("v2\n", encoding="utf-8")
    (tmp_path / "staged.txt").write_text("s\n", encoding="utf-8")
    git(tmp_path, "add", "staged.txt")
    (tmp_path / "untracked.txt").write_text("u\n", encoding="utf-8")
    sid = new_session(client, tmp_path)
    out = client.get(f"/api/sessions/{sid}/changes/repository").json()
    assert out["is_git"] is True
    by_name = {Path(f["path"]).name: f for f in out["files"]}
    diffs = {name: client.get(f"/api/sessions/{sid}/changes/repository/diff",
                              params={"path": f["path"]}).json()["diff"]
             for name, f in by_name.items()}
    assert by_name["tracked.txt"]["staged"] is False and diffs["tracked.txt"].count("+v2")
    assert by_name["staged.txt"]["staged"] is True
    assert by_name["untracked.txt"]["untracked"] is True and diffs["untracked.txt"].startswith("+u")


def test_git_changes_reports_no_repo(client, tmp_path):
    sid = new_session(client, tmp_path)
    out = client.get(f"/api/sessions/{sid}/changes/repository").json()
    assert out == {"is_git": False, "root": None, "git_error": "", "files": []}


def test_git_changes_skips_line_ending_only_edits(client, tmp_path):
    """CRLF/LF 只是行尾不同、内容没变时，仓库改动抽屉不列出这个文件；
    另有真实内容改动与未跟踪文件照列（WSL/Windows 混用 checkout 的噪声）。"""
    git(tmp_path, "init")
    (tmp_path / "images.py").write_bytes(b"a = 1\nb = 2\n")
    (tmp_path / "real.py").write_bytes(b"x = 1\n")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    (tmp_path / "images.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    (tmp_path / "real.py").write_bytes(b"x = 1\r\ny = 2\r\n")
    (tmp_path / "new.py").write_bytes(b"z = 3\r\n")
    sid = new_session(client, tmp_path)
    out = client.get(f"/api/sessions/{sid}/changes/repository").json()
    names = {Path(f["path"]).name for f in out["files"]}
    assert "images.py" not in names
    assert {"real.py", "new.py"} <= names


def test_git_discard_restores_and_deletes_untracked(client, tmp_path):
    git(tmp_path, "init")
    (tmp_path / "tracked.txt").write_text("v1\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    (tmp_path / "tracked.txt").write_text("v2\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("u\n", encoding="utf-8")
    sid = new_session(client, tmp_path)
    r = client.post(f"/api/sessions/{sid}/git-changes/discard",
                    json={"path": str(tmp_path / "tracked.txt")})
    assert r.status_code == 200
    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "v1\n"
    r = client.post(f"/api/sessions/{sid}/git-changes/discard",
                    json={"path": str(tmp_path / "untracked.txt")})
    assert r.status_code == 200
    assert not (tmp_path / "untracked.txt").exists()


def test_git_discard_refuses_outside_repo(client, tmp_path):
    git(tmp_path, "init")
    (tmp_path / "f.txt").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    sid = new_session(client, tmp_path)
    r = client.post(f"/api/sessions/{sid}/git-changes/discard", json={"path": "/etc/hostname"})
    assert r.status_code == 400


def two_hunk_repo(tmp_path) -> Path:
    """一个文件里隔开的两处改动（两个 hunk）：第 2 行和第 26 行。"""
    git(tmp_path, "init")
    lines = [f"line{i}" for i in range(1, 31)]
    (tmp_path / "f.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    lines[1], lines[25] = "CHANGED1", "CHANGED2"
    (tmp_path / "f.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tmp_path / "f.txt"


def hunk_headers(diff: str) -> list[str]:
    return [line for line in diff.split("\n") if line.startswith("@@")]


def hunk_body(diff: str, index: int) -> list[str]:
    """前端会回传的那一块内容：@@ 行之后到下一块之前，带 +/- 前缀的行。"""
    lines = diff.split("\n")
    starts = [i for i, line in enumerate(lines) if line.startswith("@@")]
    end = starts[index + 1] if index + 1 < len(starts) else len(lines)
    return [line for line in lines[starts[index] + 1:end] if line[:1] in ("+", "-", " ")]


def git_file(client, sid: str, name: str) -> dict:
    out = client.get(f"/api/sessions/{sid}/changes/repository").json()
    f = next(f for f in out["files"] if Path(f["path"]).name == name)
    d = client.get(f"/api/sessions/{sid}/changes/repository/diff", params={"path": f["path"]}).json()
    return {**f, "diff": d.get("diff", "")}


def test_git_discard_hunk_reverts_only_that_hunk(client, tmp_path):
    target = two_hunk_repo(tmp_path)
    sid = new_session(client, tmp_path)
    diff = git_file(client, sid, "f.txt")["diff"]
    headers = hunk_headers(diff)
    assert len(headers) == 2
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 1, "header": headers[1], "body": hunk_body(diff, 1)})
    assert r.status_code == 200, r.text
    text = target.read_text(encoding="utf-8")
    assert "CHANGED1" in text and "CHANGED2" not in text  # 另一处改动留着
    assert text.splitlines()[25] == "line26"
    # 剩下的 diff 只剩一块
    assert len(hunk_headers(git_file(client, sid, "f.txt")["diff"])) == 1
    # 再撤一次同一块（序号已越界）→ 409
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 1, "header": headers[1]})
    assert r.status_code == 409


def test_git_discard_hunk_refuses_when_the_diff_moved(client, tmp_path):
    target = two_hunk_repo(tmp_path)
    sid = new_session(client, tmp_path)
    # 前端看到的是旧 diff：@@ 头对不上、或序号越界都拒绝
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 0, "header": "@@ -1,1 +1,1 @@"})
    assert r.status_code == 409
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 7})
    assert r.status_code == 409
    assert "CHANGED1" in target.read_text(encoding="utf-8")


def test_git_discard_hunk_refuses_when_hunk_content_changed(client, tmp_path):
    """@@ 头没变、内容变了（外部改动叠进同一块）：按前端看到的那一块拒绝，不会撤掉没看过的东西。"""
    target = two_hunk_repo(tmp_path)
    sid = new_session(client, tmp_path)
    diff = git_file(client, sid, "f.txt")["diff"]
    header, body = hunk_headers(diff)[0], hunk_body(diff, 0)
    lines = target.read_text(encoding="utf-8").split("\n")
    lines[0] = "EXTERNAL"
    target.write_text("\n".join(lines), encoding="utf-8")
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 0, "header": header, "body": body})
    assert r.status_code == 409
    text = target.read_text(encoding="utf-8")
    assert "EXTERNAL" in text and "CHANGED1" in text


def test_git_discard_hunk_refuses_untracked_file(client, tmp_path):
    git(tmp_path, "init")
    (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    (tmp_path / "new.txt").write_text("u\n", encoding="utf-8")
    sid = new_session(client, tmp_path)
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(tmp_path / "new.txt"), "index": 0})
    assert r.status_code == 409
    assert (tmp_path / "new.txt").exists()


def test_git_discard_hunk_keeps_other_hunks_of_a_staged_file(client, tmp_path):
    """暂存区里有内容时也能只撤一块：反向应用到工作区，其余改动（含暂存的）留着。"""
    target = two_hunk_repo(tmp_path)
    git(tmp_path, "add", "f.txt")
    lines = target.read_text(encoding="utf-8").split("\n")
    lines[10] = "CHANGED3"
    target.write_text("\n".join(lines), encoding="utf-8")
    sid = new_session(client, tmp_path)
    headers = hunk_headers(git_file(client, sid, "f.txt")["diff"])
    assert len(headers) == 3
    r = client.post(f"/api/sessions/{sid}/git-changes/discard-hunk",
                    json={"path": str(target), "index": 0, "header": headers[0]})
    assert r.status_code == 200, r.text
    text = target.read_text(encoding="utf-8")
    assert "CHANGED1" not in text and "CHANGED2" in text and "CHANGED3" in text


def test_git_apply_writes_back(client, tmp_path):
    git(tmp_path, "init")
    (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
    git(tmp_path, "add", "."), git(tmp_path, "commit", "-m", "init")
    (tmp_path / "f.txt").write_text("v2\n", encoding="utf-8")
    sid = new_session(client, tmp_path)
    r = client.post(f"/api/sessions/{sid}/git-changes/apply",
                    json={"path": str(tmp_path / "f.txt"), "content": "v3\n"})
    assert r.status_code == 200
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "v3\n"


def test_changes_actions_from_an_older_shape_is_kept_aside(tmp_path):
    """早期版本一行一动作的 changes_actions 没有 data 列：整表改名留底，新表由 SCHEMA 重建。"""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE changes_actions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          session_id TEXT NOT NULL,
          path TEXT NOT NULL,
          scope TEXT NOT NULL DEFAULT 'session',
          action TEXT NOT NULL,
          record TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL,
          detail TEXT NOT NULL DEFAULT '',
          base_hash TEXT NOT NULL DEFAULT '',
          result_hash TEXT NOT NULL DEFAULT '',
          ts REAL NOT NULL
        );
        INSERT INTO changes_actions(session_id, path, action, status, ts)
          VALUES ('s_old', '/tmp/f.txt', 'revert_record', 'applied', 1);
    """)
    conn.commit()
    conn.close()

    db = Database(path)
    assert db.all("SELECT * FROM changes_actions") == []
    assert db.one("SELECT path FROM changes_actions_legacy")["path"] == "/tmp/f.txt"
    db.close()
