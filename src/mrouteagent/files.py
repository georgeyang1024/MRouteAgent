"""浏览器 tab 拖入的文件（spec 0103）：内容寻址的上传文件，不进图片附件。

一份内容在 `<data dir>/files` 里只有一个文件，名字是 `<sha256 前 16 位><原扩展名>`；
原名、字节数和它所属的会话记在数据库里。拿到本地路径的桌面窗口和终端直接用
原路径引用，只有拿不到路径的浏览器才上传到这里；没有下载或预览接口。
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

MAX_BYTES = 10 * 1024 * 1024  # 一个上传文件的上限，写死在代码里，不随配置改动
ID_RE = re.compile(r"^[0-9a-f]{16}(?:\.[a-z0-9]{1,10})?$")


class FileError(Exception):
    """一个收不下或找不到的上传文件；`status` 是回给 HTTP 的状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def files_dir(db_path: str) -> Path:
    """`<data dir>/files`，挨着数据库；内存数据库的测试放到系统临时目录，
    不去碰真实数据目录。"""
    if db_path and db_path != ":memory:":
        return Path(os.path.dirname(os.path.abspath(db_path))) / "files"
    return Path(tempfile.gettempdir()) / "mrouteagent-files"


def extension(name: str) -> str:
    """取原扩展名做存储 id 的后缀：保留 `.py`、`.pdf` 这类类型，但只认
    简单的字母数字后缀，免得客户端给的名字把存储路径带跑偏。"""
    ext = Path(name or "").suffix.lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,10}", ext) else ""


def remove_files(db_path: str, file_ids: list[str]) -> None:
    """删掉共享文件；调用方只在没有会话还引用它时把 id 传进来。"""
    root = files_dir(db_path)
    for file_id in file_ids:
        if not ID_RE.fullmatch(file_id):
            continue
        try:
            (root / file_id).unlink()
        except OSError:
            pass


class Store:
    """上传文件与它们的行。"""

    def __init__(self, db: Any):
        self.db = db
        self.dir = files_dir(db.path)

    def path(self, file_id: str) -> Path:
        if not ID_RE.fullmatch(file_id):
            raise FileError("bad file id")
        return self.dir / file_id

    def save(self, data: bytes, name: str, session_id: str) -> dict:
        """收下一个文件，同样内容只写一份；每个会话各有自己的行记原名。"""
        if len(data) > MAX_BYTES:
            raise FileError(f"a file may be at most {MAX_BYTES // (1024 * 1024)} MB", 413)
        file_id = hashlib.sha256(data).hexdigest()[:16] + extension(name)
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.path(file_id)
        if not target.exists():
            tmp = target.with_name(target.name + f".{os.getpid()}.part")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        return self.db.upsert_file(file_id, name, len(data), session_id)

    def sweep(self) -> int:
        """清掉没有行指向的残留文件（例如删行之后、删文件之前进程退出）。
        正常的会话删除与保留期清理已经在 db 的挂钩里删过了。"""
        if not self.dir.is_dir():
            return 0
        known = set(self.db.file_ids())
        gone = 0
        for entry in self.dir.iterdir():
            if entry.is_file() and ID_RE.fullmatch(entry.name) and entry.name not in known:
                try:
                    entry.unlink()
                    gone += 1
                except OSError:
                    pass
        return gone
