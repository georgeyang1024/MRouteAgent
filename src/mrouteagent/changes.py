"""改动抽屉的后端（spec 0113 / ADR 0113）：会话改动重放、逐条/整文件撤回、
应用编辑、命令产物启发式、仓库改动（git）与动作记录。

- 重放：会话各任务的 events（type=llm_call）里 edit/write 工具调用的参数，
  按 path 分组、按 events.id 升序得每个文件的改动记录；edit 的一次调用可含
  edits 数组（fs.py 的 _coerce_edits），每个元素算一条记录；配套 tool_result
  事件解析各处编辑的起始行，给前端 diff 块展示行号。
- 状态：从当前磁盘内容反向应用未撤回的记录；edit 要求 newText 唯一出现，
  write 要求磁盘内容与记录内容一致。全部成功且首条是 write → 会话新建文件；
  中途遇到对既有文件的整体重写 → 原始内容不可重建（unknown）；任何一步对不上
  → conflict（文件被外部改过）。整体语义见 ADR 0113。
- 写盘与 edit 工具同口径：保留 BOM 与 CRLF，按 LF 归一后的文本做替换。
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .tools.fs import resolve_path
from .winproc import hidden_creationflags

# 超过这个字节数的文件/记录内容不再预览、不允许操作（代码常量，spec 0113）。
OVERSIZED_BYTES = 200 * 1024

# shell 里改文件的原语，用于命令产物启发式（尽力而为，漏检可接受）。
_SHELL_TOOLS = {"bash", "powershell", "bash_background", "powershell_background"}


# ---------------------------------------------------------------------------
# 重放：会话 → 每个文件的改动记录
# ---------------------------------------------------------------------------

def _calls_of(data: dict) -> list[dict]:
    calls = data.get("tool_calls")
    return calls if isinstance(calls, list) else []


def _args_of(call: dict) -> dict:
    args = call.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return {}
    return args if isinstance(args, dict) else {}


def _result_starts(output: Any) -> list[int] | None:
    """edit 工具结果尾句的各处编辑起始行：'(lines 3, 7).' / '(line 3).'；
    结果不在（老会话、出错）或解析不出时 None。与前端 util.js 的 editStartLines 同源。"""
    if not isinstance(output, str):
        return None
    m = re.search(r"\((?:lines? )([\d,\s]+)\)\.$", output)
    if not m:
        return None
    nums = [int(x) for x in m.group(1).replace(" ", "").split(",") if x]
    return nums or None


def _edit_records(args: dict, starts: list[int] | None = None) -> list[dict]:
    """edit 调用的参数 → 每个元素一条记录；兼容 edits 数组与顶层 oldText/newText。
    starts 是工具结果报告的各处编辑起始行（老会话没有结果时为 None，行号不展示）。"""
    edits = args.get("edits")
    if isinstance(edits, dict):
        edits = [edits]
    if not isinstance(edits, list) and isinstance(args.get("oldText"), str) and isinstance(args.get("newText"), str):
        edits = [{"oldText": args["oldText"], "newText": args["newText"]}]
    if not isinstance(edits, list):
        return []
    return [{"tool": "edit", "oldText": e.get("oldText") or "", "newText": e.get("newText") or "", "content": None,
             "line": starts[i] if starts and i < len(starts) else None}
            for i, e in enumerate(edits) if isinstance(e, dict) and isinstance(e.get("oldText"), str)]


def session_records(db, session_id: str) -> dict[str, list[dict]]:
    """重放会话全部任务的 llm_call 事件，返回 {绝对路径: [记录]}。

    记录按 (events.id, tool_calls 下标, edits 下标) 排序，即模型实际执行的顺序；
    首条是 write 的文件视为会话内新建（isNew）。
    """
    tasks = db.all("SELECT id, cwd FROM tasks WHERE session_id = ? ORDER BY created_at, id", (session_id,))
    per_path: dict[str, list[dict]] = {}
    for task in tasks:
        events = db.all(
            "SELECT id, ts, type, data FROM events WHERE task_id = ? AND type IN ('llm_call', 'tool_result') ORDER BY id",
            (task["id"],))
        results: dict[str, str] = {}  # 工具调用 id → 结果输出，供 edit 解析起始行
        parsed = []
        for ev in events:
            try:
                data = json.loads(ev["data"])
            except ValueError:
                continue
            if ev["type"] == "tool_result":
                if isinstance(data.get("id"), str) and isinstance(data.get("output"), str):
                    results[data["id"]] = data["output"]
                continue
            parsed.append((ev, data))
        # 两遍：结果事件总在后头，先收齐再处理调用
        for ev, data in parsed:
            for call in _calls_of(data):
                name = (call.get("name") or "").strip()
                args = _args_of(call)
                path_arg = args.get("path")
                if not isinstance(path_arg, str) or not path_arg:
                    continue
                path = str(resolve_path(task["cwd"], path_arg))
                recs = _edit_records(args, _result_starts(results.get(call.get("id")))) if name == "edit" else (
                    [{"tool": "write", "oldText": None, "newText": None, "line": 1,
                      "content": args.get("content") if isinstance(args.get("content"), str) else None}]
                    if name == "write" else [])
                for rec in recs:
                    per_path.setdefault(path, []).append({"ts": ev["ts"], **rec})
    for records in per_path.values():
        is_new = records[0]["tool"] == "write"
        for rec in records:
            rec["isNew"] = is_new
    return per_path


# ---------------------------------------------------------------------------
# 与 edit 工具同口径的读写（保留 BOM / CRLF，替换在 LF 归一文本上做）
# ---------------------------------------------------------------------------

def _read_like_edit(path: Path) -> tuple[str, bool, bool] | None:
    """返回 (LF 归一文本, bom, crlf)；不是可读 UTF-8 文本时返回 None。"""
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = raw[len(b"\xef\xbb\xbf") if bom else 0:].decode("utf-8")
    except UnicodeDecodeError:
        return None
    crlf = "\r\n" in text
    return text.replace("\r\n", "\n"), bom, crlf


def _write_like_edit(path: Path, text: str, bom: bool, crlf: bool) -> None:
    data = text.replace("\n", "\r\n") if crlf else text
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data.encode("utf-8"))


# ---------------------------------------------------------------------------
# 状态：反向应用未撤回的记录
# ---------------------------------------------------------------------------

def _reverse_state(records: list[dict], reverted: set[int], disk_text: str) -> dict:
    """判定文件状态，返回 {"status": "ok"|"conflict"|"unknown", "original": str|None, "isNew": bool}。

    - 会话新建（首条是 write）：从创建内容正向重放未撤回的记录，磁盘不一致即 conflict；
      ok 时 original 为 None，整文件撤回=删除文件。
    - 既有文件（首条是 edit）：从磁盘反向回退未撤回的记录，edit 要求 newText 唯一出现；
      中途遇到对既有文件的整体重写 → 记录仍能解释磁盘现状，但改动前内容不可重建（unknown）。
    - 任何一步对不上 → conflict（文件在改动之后又被外部修改）。
    """
    if records[0]["tool"] == "write":  # 会话内新建：正向重放
        content = records[0]["content"]
        for i in range(1, len(records)):
            if i in reverted:
                continue
            rec = records[i]
            if rec["tool"] == "edit":
                if content.count(rec["oldText"]) != 1:
                    return {"status": "conflict", "original": None, "isNew": True}
                content = content.replace(rec["oldText"], rec["newText"], 1)
            else:
                content = rec["content"]
        if disk_text != content:
            return {"status": "conflict", "original": None, "isNew": True}
        return {"status": "ok", "original": None, "isNew": True}
    current = disk_text
    for i in range(len(records) - 1, -1, -1):
        if i in reverted:
            continue
        rec = records[i]
        if rec["tool"] == "edit":
            count = current.count(rec["newText"])
            if count != 1:
                return {"status": "conflict", "original": None, "isNew": False}
            current = current.replace(rec["newText"], rec["oldText"], 1)
        else:  # 对既有文件的整体重写：磁盘一致则继续，但改动前内容不可重建
            if current != rec["content"]:
                return {"status": "conflict", "original": None, "isNew": False}
            return {"status": "unknown", "original": None, "isNew": False}
    return {"status": "ok", "original": current, "isNew": False}


def _file_view(db, session_id: str, path: str, actions: list[dict]) -> dict:
    """一个文件的完整视图：记录（含 reverted 标记）+ 状态 + 原始内容。"""
    records = session_records(db, session_id).get(path, [])
    last_apply = _last_apply_ts(actions, path)
    reverted = _effective_reverted(actions, path, records)
    view_records = []
    live = False
    for i, rec in enumerate(records):
        text_len = max(len(rec.get("oldText") or ""), len(rec.get("newText") or ""),
                       len(rec.get("content") or ""))
        oversized = text_len > OVERSIZED_BYTES
        absorbed = last_apply is not None and rec["ts"] < last_apply
        is_rev = i in reverted
        if not is_rev and not absorbed:
            live = True
        view_records.append({
            "index": i, "tool": rec["tool"], "ts": rec["ts"], "isNew": rec["isNew"],
            "reverted": is_rev, "absorbed": absorbed, "oversized": oversized,
            # diff 块首行在文件里的起始行号（write 从 1 起；edit 来自工具结果），缺失时前端不展示
            "line": rec.get("line"),
            # 超大的记录不给内容，前端只显示「无法预览」。
            **({} if oversized else {k: rec[k] for k in ("oldText", "newText", "content")}),
        })
    read = _read_like_edit(Path(path))
    current = None
    if read is None:
        state = {"status": "gone", "original": None, "isNew": records[0]["isNew"] if records else False}
    else:
        text, _bom, _crlf = read
        # 编辑全文需要磁盘现状；超大文件不给内容，前端只显示「无法预览」。
        if len(text.encode("utf-8")) <= OVERSIZED_BYTES:
            current = text
        if not live:
            # 全部记录都已撤回或被应用编辑吸收：状态以磁盘为准。
            if last_apply is not None:
                state = {"status": "applied", "original": None, "isNew": records[0]["isNew"]}
            else:
                state = {"status": "ok", "original": text, "isNew": records[0]["isNew"]}
        else:
            state = _reverse_state(records, reverted, text)
    return {"path": path, "isNew": state["isNew"], "status": state["status"],
            "original": state["original"], "current": current, "records": view_records}


# ---------------------------------------------------------------------------
# 动作记录（changes_actions 表）：抽屉收起时合并记一条
# ---------------------------------------------------------------------------

def log_action(db, session_id: str, data: dict) -> None:
    db.execute("INSERT INTO changes_actions(session_id, ts, data) VALUES(?, ?, ?)",
               (session_id, time.time(), json.dumps(data, ensure_ascii=False)))


def get_actions(db, session_id: str) -> list[dict]:
    out = []
    for row in db.all("SELECT data FROM changes_actions WHERE session_id = ? ORDER BY id", (session_id,)):
        try:
            item = json.loads(row["data"])
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _reverted_indexes(actions: list[dict], path: str) -> set[int]:
    """动作记录里把这个文件撤到第几条：{记录序号}。"""
    out: set[int] = set()
    for action in actions:
        for rev in action.get("reverts") or []:
            if isinstance(rev, dict) and rev.get("path") == path and isinstance(rev.get("index"), int):
                out.add(rev["index"])
    return out


def _last_apply_ts(actions: list[dict], path: str) -> float | None:
    """这个文件最近一次被「应用编辑」的时间；没有则 None。"""
    out = None
    for action in actions:
        for app in action.get("applies") or []:
            if isinstance(app, dict) and app.get("path") == path and isinstance(app.get("ts"), (int, float)):
                out = max(out or 0, app["ts"])
    return out


def _effective_reverted(actions: list[dict], path: str, records: list[dict]) -> set[int]:
    """对状态计算而言「已不存在」的记录序号：显式撤回的，加上被后来某次
    应用编辑吸收的（时间早于最近一次应用的记录——那次写入以磁盘为准）。"""
    out = _reverted_indexes(actions, path)
    last_apply = _last_apply_ts(actions, path)
    if last_apply is not None:
        for i, rec in enumerate(records):
            if rec["ts"] < last_apply:
                out.add(i)
    return out


# ---------------------------------------------------------------------------
# 会话改动总览
# ---------------------------------------------------------------------------

def session_changes(db, session_id: str) -> dict:
    files = [ _file_view(db, session_id, path, get_actions(db, session_id))
              for path in sorted(session_records(db, session_id)) ]
    known = {f["path"] for f in files}
    return {"files": files, "shell_files": shell_products(db, session_id, known)}


# ---------------------------------------------------------------------------
# 撤回 / 应用
# ---------------------------------------------------------------------------

def revert_record(db, session_id: str, path: str, index: int) -> tuple[bool, str, int]:
    """逐条撤回：edit 记录要求 newText 在当前磁盘内容中唯一出现；write 记录
    只允许会话新建文件的那条（=删除文件）。成功返回 (True, "")。"""
    actions = get_actions(db, session_id)
    records = session_records(db, session_id).get(path, [])
    if index < 0 or index >= len(records):
        return False, "record index out of range", 404
    if index in _effective_reverted(actions, path, records):
        return False, "该条已撤回过", 409
    rec = records[index]
    read = _read_like_edit(Path(path))
    if read is None:
        if rec["tool"] == "write" and rec["isNew"]:
            return True, "", 200  # 文件已经不在，视为已撤回
        return False, "文件不在磁盘上或不是可编辑文本", 409
    text, bom, crlf = read
    if rec["tool"] == "edit":
        if text.count(rec["newText"]) != 1:
            return False, "文件内容与该条改动对不上（可能被外部修改），已拒绝撤回", 409
        _write_like_edit(Path(path), text.replace(rec["newText"], rec["oldText"], 1), bom, crlf)
        log_action(db, session_id, {"reverts": [{"path": path, "index": index}], "applies": []})
        return True, "", 200
    if rec["isNew"]:
        if text != rec["content"]:
            return False, "文件内容与该条改动对不上（可能被外部修改），已拒绝撤回", 409
        Path(path).unlink(missing_ok=True)
        log_action(db, session_id, {"reverts": [{"path": path, "index": index}], "applies": []})
        return True, "", 200
    return False, "模型对既有文件整体重写过，无法单条撤回；请整文件撤回或直接编辑", 409


def revert_file(db, session_id: str, path: str) -> tuple[bool, str, int]:
    """整文件撤回：反向应用全部未撤回记录；会话新建的文件直接删除。"""
    actions = get_actions(db, session_id)
    records = session_records(db, session_id).get(path, [])
    if not records:
        return False, "该文件没有本会话的改动记录", 404
    read = _read_like_edit(Path(path))
    if read is None:
        return False, "文件不在磁盘上或不是可编辑文本", 409
    text, bom, crlf = read
    effective = _effective_reverted(actions, path, records)
    if not [i for i in range(len(records)) if i not in effective]:
        return False, "没有可撤回的改动", 409
    state = _reverse_state(records, effective, text)
    if state["status"] == "conflict":
        return False, "文件在改动之后又被外部修改过，已拒绝撤回", 409
    if state["status"] == "unknown":
        return False, "模型对该文件整体重写过，会话改动前的内容不可重建", 409
    if state["isNew"]:
        Path(path).unlink(missing_ok=True)
    else:
        _write_like_edit(Path(path), state["original"], bom, crlf)
    # 整文件撤回 = 把全部未撤记录都记为已撤，重放从此把它们当作已不存在。
    log_action(db, session_id, {"reverts": [{"path": path, "index": i} for i in range(len(records)) if i not in effective],
                                "applies": []})
    return True, "", 200


def apply_edit(db, session_id: str, path: str, content: str, base: str | None = None) -> tuple[bool, str, int]:
    """应用编辑：把提交的内容写回。仅接受会话记录里或仓库改动里的路径；
    会话路径写回前校验磁盘仍与重放状态一致（否则外部改过，409）；
    记录已被吸收（applied 状态）的文件没有重放基线，改用 base 比对
    （编辑器打开时看到的磁盘内容）。"""
    if base is not None:
        read0 = _read_like_edit(Path(path))
        if read0 is not None and read0[0] != base:
            return False, "文件在打开之后又被外部修改过，已拒绝应用编辑", 409
    known = set(session_records(db, session_id))
    if path not in known:  # 仓库改动里的路径也接受，见 git_changes
        git = git_changes(db, session_id)
        if not git.get("repo") or path not in {f["path"] for f in git["files"]}:
            return False, "该路径不在本会话的改动或仓库改动里", 400
    records = session_records(db, session_id)
    p = Path(path)
    if path in known:
        read = _read_like_edit(p)
        if read is None:
            return False, "文件不在磁盘上或不是可编辑文本", 409
        text, _bom, _crlf = read
        effective = _effective_reverted(get_actions(db, session_id), path, records[path])
        live = [i for i in range(len(records[path])) if i not in effective]
        if live:  # 没有未吸收的记录时（状态 applied）没有基线可比，直接接受编辑
            state = _reverse_state(records[path], effective, text)
            if state["status"] == "conflict":
                return False, "文件在改动之后又被外部修改过，已拒绝应用编辑", 409
    try:
        read = _read_like_edit(p)
        if read is None:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8", newline="")
        else:
            _write_like_edit(p, content.replace("\r\n", "\n"), *read[1:])
    except OSError as e:
        return False, f"写回失败：{e}", 409
    # 应用编辑立即记一条：此后这个文件的状态以磁盘为准（记录成历史，状态 applied）。
    log_action(db, session_id, {"reverts": [], "applies": [{"path": path, "ts": time.time()}]})
    return True, "", 200


# ---------------------------------------------------------------------------
# 命令产物启发式：shell 命令里改文件的路径（不可重建）
# ---------------------------------------------------------------------------

# 设备/伪文件系统下的路径不是命令产物（echo x > /dev/null 之类不进抽屉）。
_PSEUDO_PREFIXES = ("/dev", "/proc", "/sys")


def shell_products(db, session_id: str, known: set[str]) -> list[str]:
    """从 shell 类工具调用的 command 里提取候选路径：重定向、tee、cp/mv 的目标、
    rm 的目标。只报磁盘上存在的常规文件（/dev/null 这类设备不算；rm 报已不存在），
    且不在会话记录里、不在 /dev /proc /sys 下；尽力而为。"""
    out: list[str] = []
    seen: set[str] = set()
    tasks = db.all("SELECT id, cwd FROM tasks WHERE session_id = ?", (session_id,))
    for task in tasks:
        events = db.all(
            "SELECT data FROM events WHERE task_id = ? AND type = 'llm_call' ORDER BY id", (task["id"],))
        for ev in events:
            try:
                data = json.loads(ev["data"])
            except ValueError:
                continue
            for call in _calls_of(data):
                if (call.get("name") or "").strip() not in _SHELL_TOOLS:
                    continue
                command = _args_of(call).get("command")
                if not isinstance(command, str):
                    continue
                for raw in _command_targets(command):
                    path = str(resolve_path(task["cwd"], raw))
                    if path in known or path in seen or path.startswith(_PSEUDO_PREFIXES):
                        continue
                    exists = Path(path).is_file()
                    if exists or _kind_of(command, raw) == "rm":
                        seen.add(path)
                        out.append(path)
    return out


def _kind_of(command: str, raw: str) -> str:
    i = command.rfind(raw)
    head = command[:i].rsplit(maxsplit=1)
    return head[-1] if head else ""


def _command_targets(command: str) -> list[str]:
    """一条命令里的候选目标路径（去引号；顺序保持，供 _kind_of 找上下文）。"""
    out: list[tuple[str, str]] = []  # (kind, raw)
    for m in re.finditer(r'(?:>>?|tee)\s*(?:&\d\s*)?[\'"]?([^\s\'";|&]+)[\'"]?', command):
        out.append(("redir", m.group(1)))
    for verb in ("cp", "mv"):
        for m in re.finditer(rf'(?:^|;|&&|\|\|)\s*{verb}\s+(?:-\S+\s+)*(\S+)\s+(\S+)', command):
            out.append((verb, m.group(2)))
    for m in re.finditer(r'(?:^|;|&&|\|\|)\s*rm\s+(?:-\S+\s+)*(\S+)', command):
        out.append(("rm", m.group(1)))
    return [raw for _kind, raw in out]


# ---------------------------------------------------------------------------
# 仓库改动（git）
# ---------------------------------------------------------------------------

IS_WINDOWS = sys.platform == "win32"
GIT_TIMEOUT_S = 30  # ADR 0147: git status 等子进程时限放宽到 30 秒
GIT_CACHE_TTL_S = 2.0
_GIT_CACHE: dict[str, tuple[float, dict]] = {}
_GIT_CACHE_LOCK = threading.Lock()
_GIT_LOCKS: dict[str, threading.Lock] = {}


def _git(root: str, *args: str, timeout: int = GIT_TIMEOUT_S, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", root, *args], capture_output=True, timeout=timeout, input=stdin,
                          **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {}))


def _git_in(probe: dict, *args: str, timeout: int = GIT_TIMEOUT_S,
            stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """Run git through the probed repo (normal `-C root` or rescued `--git-dir`/`--work-tree`)."""
    if probe.get("git_dir"):
        cmd = ["git", "--git-dir", probe["git_dir"], "--work-tree", probe["root"], *args]
        return subprocess.run(cmd, capture_output=True, timeout=timeout, input=stdin, cwd=probe["root"],
                              **({"creationflags": hidden_creationflags()} if IS_WINDOWS else {}))
    return _git(probe["root"], *args, timeout=timeout, stdin=stdin)


def _proc_error(proc: subprocess.CompletedProcess) -> str:
    raw = proc.stderr or proc.stdout or b""
    return raw.decode("utf-8", "replace").strip() or f"git exited with {proc.returncode}"


def _find_dotgit(cwd: str) -> Path | None:
    p = Path(cwd).resolve()
    for d in (p, *p.parents):
        cand = d / ".git"
        if cand.exists():
            return cand
    return None


def _rescue_worktree(dotgit: Path) -> tuple[str, str] | None:
    """`.git` 是文件且 gitdir 不存在（另一环境建的 worktree）：沿工作目录往上找
    `.git/worktrees/<名字>`，核对它记录的 worktree 路径一致后返回 (gitdir, work_tree)。"""
    try:
        text = dotgit.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    m = re.match(r"gitdir:\s*(.+)", text)
    if not m:
        return None
    raw = m.group(1).strip().strip('"')
    name = Path(raw.replace("\\", "/").rstrip("/")).name
    if not name:
        return None
    wt_root = str(dotgit.parent)
    for anc in (dotgit.parent, *dotgit.parent.parents):
        cand = anc / ".git" / "worktrees" / name
        if not cand.is_dir():
            continue
        rec = cand / "gitdir"
        try:
            recorded = rec.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        rp = Path(recorded.strip().strip('"'))
        # 核对记录的就是这个 worktree：绝对路径可以直接相等；路径整体迁移/换环境时按目录名与 .git 文件名核对。
        if os.path.normpath(str(rp)) == os.path.normpath(str(dotgit)) or (
                rp.name == dotgit.name and rp.parent.name == dotgit.parent.name):
            return str(cand), wt_root
    return None


def git_probe(cwd: str) -> dict:
    """Resolve cwd → git repo context {is_git, root, git_dir, git_error}.

    No `.git` anywhere above → is_git False. `.git` exists but git cannot read it →
    is_git True + git_error (Git 报错原话). Abnormal worktrees are rescued via
    `.git/worktrees/<name>` with `--git-dir`/`--work-tree` (ADR 0147 修订)."""
    try:
        cwd = str(Path(cwd).resolve())
    except OSError:
        pass
    dotgit = _find_dotgit(cwd)
    if dotgit is None:
        return {"is_git": False, "root": None, "git_dir": None, "git_error": ""}
    try:
        proc = _git(cwd, "rev-parse", "--show-toplevel", timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"is_git": True, "root": str(dotgit.parent), "git_dir": None,
                "git_error": f"git rev-parse timed out after {GIT_TIMEOUT_S}s"}
    except OSError as e:
        return {"is_git": True, "root": str(dotgit.parent), "git_dir": None, "git_error": str(e)}
    if proc.returncode == 0:
        root = proc.stdout.decode("utf-8", "replace").strip() or str(dotgit.parent)
        return {"is_git": True, "root": root, "git_dir": None, "git_error": ""}
    err = _proc_error(proc)
    if dotgit.is_file():
        rescued = _rescue_worktree(dotgit)
        if rescued:
            git_dir, wt_root = rescued
            probe = {"is_git": True, "root": wt_root, "git_dir": git_dir, "git_error": ""}
            try:
                check = _git_in(probe, "rev-parse", "--show-toplevel", timeout=GIT_TIMEOUT_S)
                if check.returncode == 0:
                    probe["root"] = check.stdout.decode("utf-8", "replace").strip() or wt_root
                    return probe
                err = _proc_error(check) or err
            except subprocess.TimeoutExpired:
                err = f"git rev-parse timed out after {GIT_TIMEOUT_S}s"
            except OSError as e:
                err = str(e)
    return {"is_git": True, "root": str(dotgit.parent), "git_dir": None, "git_error": err}


def repo_root(cwd: str) -> str | None:
    probe = git_probe(cwd)
    return probe["root"] if probe["is_git"] and not probe["git_error"] else None


def _content_changed_paths(root: str, probe: dict | None = None) -> set[str] | None:
    """相对 HEAD 有内容改动的路径（忽略 CR 行尾差异）；一次 git 调用取齐。
    跨 WSL/Windows checkout 的文件会整篇变成 CRLF，git 认作改动但内容没变，
    这类文件不该出现在仓库改动抽屉里。查询失败返回 None（不过滤，保持原样）。"""
    try:
        proc = _git_in(probe, "diff", "HEAD", "--ignore-cr-at-eol", "--name-only", "-z") if probe else _git(
            root, "diff", "HEAD", "--ignore-cr-at-eol", "--name-only", "-z")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return {p for p in proc.stdout.decode("utf-8", "replace").split("\0") if p}


def git_changes(db, session_id: str) -> dict:
    """工作区全部未忽略改动：已跟踪（暂存/未暂存）与未跟踪文件，含 diff 文本。"""
    session = db.get_session(session_id)
    if not session:
        return {"repo": False, "root": None, "files": []}
    root = repo_root(session["cwd"])
    if not root:
        return {"repo": False, "root": None, "files": []}
    try:
        status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    except (OSError, subprocess.TimeoutExpired):
        return {"repo": False, "root": root, "files": []}
    files: list[dict] = []
    changed = _content_changed_paths(root)
    tokens = status.stdout.decode("utf-8", "replace").split("\0")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if not token:
            i += 1
            continue
        xy, path = token[:2], token[3:]
        if xy[0] in "RC":  # 重命名在 -z 输出里跟一个原始路径
            i += 2
        else:
            i += 1
        untracked = xy == "??"
        # 未跟踪文件没有 HEAD 基线可比，照列；已跟踪文件只有 CR 行尾差异时不列。
        if not untracked and changed is not None and path not in changed:
            continue
        if "R" in xy or "C" in xy:
            staged = True
        else:
            staged = xy[0] not in " ?!"
        files.append(_git_file_view(root, path, staged=staged, untracked=untracked))
    return {"repo": True, "root": root, "files": files}


def _cache_lock(root_key: str) -> threading.Lock:
    with _GIT_CACHE_LOCK:
        return _GIT_LOCKS.setdefault(root_key, threading.Lock())


def _git_file_view_summary(probe: dict, path: str, xy: str, status: str, blocks: int,
                           binary: bool, oversized: bool, actions: list[dict]) -> dict:
    full = str(Path(probe["root"]) / path)
    return {
        "path": full,
        "rel": path,
        "status": status,
        "staged": xy != "??" and xy[0] not in " ?!" and xy[0] != " ",
        "unstaged": xy != "??" and xy[1] not in " ?!",
        "untracked": xy == "??",
        "binary": binary,
        "oversized": oversized,
        "blocks": blocks,
        "conflicts": xy in ("DD", "AU", "UD", "UA", "DU", "AA", "UU"),
        "actions": actions,
    }


def _parse_repo_status(probe: dict) -> list[tuple[str, str]]:
    proc = _git_in(probe, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if proc.returncode != 0:
        raise RuntimeError(_proc_error(proc))
    tokens = proc.stdout.decode("utf-8", "replace").split("\0")
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if not token:
            i += 1
            continue
        xy, path = token[:2], token[3:]
        if xy[0] in "RC":
            i += 2
        else:
            i += 1
        out.append((xy, path))
    return out


def _diff_hunk_count(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.startswith("@@"))


def _split_diff_sections(diff: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)\n?$", line)
            current = m.group(2).strip() if m else None
            if current is not None:
                sections[current] = [line]
        elif current is not None:
            sections[current].append(line)
    return {k: "".join(v) for k, v in sections.items()}


def _compute_git_summary(db, session_id: str, probe: dict) -> dict:
    root = probe["root"]
    actions = get_actions(db, session_id)
    entries = _parse_repo_status(probe)
    changed = _content_changed_paths(root, probe)
    try:
        full_diff = _git_in(probe, "diff", "HEAD").stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        full_diff = ""
    sections = _split_diff_sections(full_diff)
    files: list[dict] = []
    for xy, rel in entries:
        untracked = xy == "??"
        if not untracked and changed is not None and rel not in changed:
            continue
        full = Path(root) / rel
        binary = oversized = False
        blocks = 0
        if untracked:
            try:
                raw = full.read_bytes() if full.is_file() else b""
            except OSError:
                raw = b""
            binary = b"\x00" in raw[:8192]
            oversized = len(raw) > OVERSIZED_BYTES or not full.is_file()
            if not binary and not oversized:
                blocks = 1 if raw.strip() else 0
        else:
            sec = sections.get(rel, "")
            binary = "Binary files " in sec or "GIT binary patch" in sec
            oversized = len(sec.encode("utf-8")) > OVERSIZED_BYTES
            blocks = 0 if binary or oversized else _diff_hunk_count(sec)
        file_actions = [a for a in actions
                        if any(x.get("path") == str(full) for x in (a.get("reverts") or []) + (a.get("applies") or [])
                               if isinstance(x, dict))]
        status = "??" if untracked else xy.strip()
        files.append(_git_file_view_summary(probe, rel, xy, status, blocks, binary, oversized, file_actions))
    return {"is_git": True, "root": root, "git_error": "", "files": files}


def git_changes_summary(db, session_id: str, refresh: bool = False) -> dict:
    """仓库改动清单（无 diff）：一次 git status + 一次全仓 git diff HEAD；同根 2 秒缓存。"""
    session = db.get_session(session_id)
    if not session:
        return {"is_git": False, "root": None, "git_error": "", "files": []}
    probe = git_probe(session["cwd"])
    if not probe["is_git"]:
        return {"is_git": False, "root": None, "git_error": "", "files": []}
    if probe["git_error"]:
        return {"is_git": True, "root": probe["root"], "git_error": probe["git_error"], "files": []}
    key = os.path.realpath(probe["root"])
    now = time.monotonic()
    if not refresh:
        with _GIT_CACHE_LOCK:
            hit = _GIT_CACHE.get(key)
            if hit and now - hit[0] < GIT_CACHE_TTL_S:
                return copy.deepcopy(hit[1])
    lock = _cache_lock(key)
    with lock:
        if not refresh:
            with _GIT_CACHE_LOCK:
                hit = _GIT_CACHE.get(key)
                if hit and time.monotonic() - hit[0] < GIT_CACHE_TTL_S:
                    return copy.deepcopy(hit[1])
        try:
            result = _compute_git_summary(db, session_id, probe)
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as e:
            result = {"is_git": True, "root": probe["root"], "git_error": str(e), "files": []}
        with _GIT_CACHE_LOCK:
            _GIT_CACHE[key] = (time.monotonic(), copy.deepcopy(result))
        return result


def clear_git_cache() -> None:
    with _GIT_CACHE_LOCK:
        _GIT_CACHE.clear()


def git_file_diff(db, session_id: str, path: str) -> dict:
    """单个仓库文件的 diff 与磁盘现状（选中时才取，ADR 0147）。"""
    session = db.get_session(session_id)
    if not session:
        return {"error": "session not found"}
    probe = git_probe(session["cwd"])
    if not probe["is_git"] or probe["git_error"]:
        return {"error": probe["git_error"] or "不是 git 仓库"}
    rel = _repo_rel(probe["root"], path)
    if rel is None:
        return {"error": "路径不在仓库里"}
    full = Path(probe["root"]) / rel
    try:
        status = _git_in(probe, "status", "--porcelain=v1", "-z", "--", str(rel))
    except (OSError, subprocess.TimeoutExpired):
        return {"error": "git 查询失败"}
    token = status.stdout.decode("utf-8", "replace").split("\0")[0]
    if not token:
        return {"path": str(full), "staged": False, "untracked": False, "binary": False,
                "oversized": False, "diff": "", "current": None}
    untracked = token[:2] == "??"
    staged = token[:2] != "??" and token[0] not in " ?!"
    view = _git_file_view(probe["root"], rel.as_posix(), staged=staged, untracked=untracked, probe=probe)
    view["path"] = str(full)
    return view


def _git_file_view(root: str, path: str, staged: bool, untracked: bool, probe: dict | None = None) -> dict:
    full = Path(root) / path
    view = {"path": str(full), "staged": staged, "untracked": untracked,
            "binary": False, "oversized": False, "diff": ""}
    if untracked:
        size = full.stat().st_size if full.is_file() else 0
        if size > OVERSIZED_BYTES:
            view["oversized"] = True
            return view
        raw = full.read_bytes() if full.is_file() else b""
        if b"\x00" in raw[:8192]:
            view["binary"] = True
            return view
        text = raw.decode("utf-8", "replace")
        view["current"] = text
        view["diff"] = "".join(f"+{line}\n" for line in text.split("\n") if line != "")
        return view
    try:
        run_git = (lambda *args: _git_in(probe, *args)) if probe else (lambda *args: _git(root, *args))
        proc = run_git("diff", "HEAD", "--numstat", "--", path)
        line = proc.stdout.decode("utf-8", "replace").strip().split("\t")
        if proc.returncode == 0 and line and line[0] == "-":  # numstat 的 - 表示二进制
            view["binary"] = True
            return view
        proc = run_git("diff", "HEAD", "--", path)
    except (OSError, subprocess.TimeoutExpired):
        return view
    diff = proc.stdout.decode("utf-8", "replace")
    if len(diff.encode("utf-8")) > OVERSIZED_BYTES:
        view["oversized"] = True
        return view
    view["diff"] = diff
    # 编辑全文需要磁盘现状（超大/二进制不给）。
    read = _read_like_edit(full)
    if read is not None and len(read[0].encode("utf-8")) <= OVERSIZED_BYTES:
        view["current"] = read[0]
    return view


def _repo_rel(root: str, path: str) -> Path | None:
    """仓库内文件的相对路径；路径不是绝对路径或不在仓库里时 None。"""
    full = Path(path)
    if not full.is_absolute() or Path(root).resolve() not in full.resolve().parents:
        return None
    return full.relative_to(Path(root))


def git_discard(db, session_id: str, path: str) -> tuple[bool, str, int]:
    """丢弃一个文件的工作区改动：已跟踪恢复到 HEAD（含暂存区），未跟踪删除。"""
    session = db.get_session(session_id)
    if not session:
        return False, "session not found", 404
    probe = git_probe(session["cwd"])
    if not probe["is_git"] or probe["git_error"]:
        return False, probe["git_error"] or "不是 git 仓库", 400
    root = probe["root"]
    rel = _repo_rel(root, path)
    if rel is None:
        return False, "路径不在仓库里", 400
    full = Path(path)
    try:
        proc = _git_in(probe, "status", "--porcelain=v1", "-z", "--", str(rel))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False, "git 查询失败", 409
    token = proc.stdout.decode("utf-8", "replace").split("\0")[0]
    if not token:
        return False, "该文件没有未提交改动", 409
    if token[:2] == "??":
        try:
            full.unlink(missing_ok=True)
        except OSError as e:
            return False, f"删除失败：{e}", 409
        return True, "", 200
    try:
        proc = _git_in(probe, "restore", "--source=HEAD", "--staged", "--worktree", "--", str(rel))
    except (OSError, subprocess.TimeoutExpired):
        return False, "git restore 失败", 409
    if proc.returncode != 0:
        return False, proc.stderr.decode("utf-8", "replace").strip() or "git restore 失败", 409
    return True, "", 200


# 反向应用时不接的改动形态：新增/删除文件、改名、改权限——它们没有「这一块」可言，
# 只能整文件丢弃（head 里带这些行会把整文件的形态一并反向掉）。
_NOT_A_PLAIN_EDIT = ("new file mode", "deleted file mode", "old mode", "new mode",
                     "rename ", "similarity index", "copy ")


def _split_hunks(diff: str) -> tuple[list[str], list[list[str]]]:
    """unified diff → (头部行, 各 hunk 行)：头部是第一个 @@ 之前的行，每个 hunk 含自己的 @@ 行。
    只按 \\n 拆，内容里的 \\r、换页符之类原样留在行内（反向应用要逐字节对得上）。"""
    lines = diff.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    head: list[str] = []
    hunks: list[list[str]] = []
    for line in lines:
        if line.startswith("@@"):
            hunks.append([line])
        elif hunks:
            hunks[-1].append(line)
        else:
            head.append(line)
    return head, hunks


def git_discard_hunk(db, session_id: str, path: str, index: int, header: str | None = None,
                     body: list[str] | None = None) -> tuple[bool, str, int]:
    """丢弃一个文件 diff 里的第 index 个 hunk：服务端重新取 diff，只把这一块反向应用到
    工作区（不动暂存区），其余改动保留。diff 与盘面对不上时拒绝（409）。

    header（@@ 行）与 body（这一块的逐行内容，带 +/- 前缀）是前端看到的那一块：两个都
    要与当前 diff 一致。只比 @@ 头不够——外部改动叠进同一块后头不变，内容却变了。"""
    session = db.get_session(session_id)
    if not session:
        return False, "session not found", 404
    probe = git_probe(session["cwd"])
    if not probe["is_git"] or probe["git_error"]:
        return False, probe["git_error"] or "不是 git 仓库", 400
    root = probe["root"]
    rel = _repo_rel(root, path)
    if rel is None:
        return False, "路径不在仓库里", 400
    try:
        proc = _git_in(probe, "diff", "HEAD", "--", str(rel))
    except (OSError, subprocess.TimeoutExpired):
        return False, "git 查询失败", 409
    if proc.returncode != 0:
        return False, proc.stderr.decode("utf-8", "replace").strip() or "git 查询失败", 409
    head, hunks = _split_hunks(proc.stdout.decode("utf-8", "replace"))
    stale = "diff 已经变了（文件在看过之后又被改过），请刷新后重试"
    if index < 0 or index >= len(hunks):
        return False, stale, 409
    if header is not None and hunks[index][0] != header:
        return False, stale, 409
    if body is not None and [line for line in hunks[index][1:] if line[:1] in ("+", "-", " ")] != body:
        return False, stale, 409
    if any(line.startswith(_NOT_A_PLAIN_EDIT) for line in head):
        return False, "这个文件是新增、删除、改名或改了权限，没有可单独丢弃的改动块；请整文件丢弃", 409
    patch = ("\n".join(head + hunks[index]) + "\n").encode("utf-8")
    try:
        proc = _git_in(probe, "apply", "--reverse", "-", stdin=patch)
    except (OSError, subprocess.TimeoutExpired):
        return False, "git apply 失败", 409
    if proc.returncode != 0:
        return False, ("这一块改动已经撤不回去（文件与 diff 对不上）："
                       + (proc.stderr.decode("utf-8", "replace").strip() or "git apply 失败")), 409
    return True, "", 200


def git_apply(db, session_id: str, path: str, content: str) -> tuple[bool, str, int]:
    """仓库侧的文档编辑：把内容写回工作区文件（不动暂存区）。"""
    session = db.get_session(session_id)
    if not session:
        return False, "session not found", 404
    probe = git_probe(session["cwd"])
    if not probe["is_git"] or probe["git_error"]:
        return False, probe["git_error"] or "不是 git 仓库", 400
    root = probe["root"]
    rel = _repo_rel(root, path)
    if rel is None:
        return False, "路径不在仓库里", 400
    full = Path(path)
    try:
        proc = _git_in(probe, "status", "--porcelain=v1", "-z", "--", str(rel))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False, "git 查询失败", 409
    if not proc.stdout.decode("utf-8", "replace").split("\0")[0]:
        return False, "该文件没有未提交改动", 409
    read = _read_like_edit(full)
    try:
        if read is None:
            full.write_text(content, encoding="utf-8", newline="")
        else:
            _write_like_edit(full, content.replace("\r\n", "\n"), *read[1:])
    except OSError as e:
        return False, f"写回失败：{e}", 409
    return True, "", 200
