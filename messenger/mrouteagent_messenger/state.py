"""文件说明：本程序落盘的状态：事件编号、每个会话当天是否发过「处理中」。

回到哪段对话、用哪个 sessionWebhook 都放在附加字段里交给 mrouteagent 保存，事件里原样带回（ADR 0057），
所以这里不记「哪一轮回哪条消息」。重启后带着这个编号重连，mrouteagent 把之后的事件补发过来。

还没有编号（第一次启动，或文件丢了、坏了）时是 -1：mrouteagent 不补发旧事件，只推以后的，免得把 7 天内的
回复全部重发一遍；连上时 mrouteagent 先推一个 ready 事件告诉起点，由调用方记下。

「处理中」按会话和本地日期记一份，跨重启每个会话每天最多发一条；日期变了自动清空。
时间：2026-11-23
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

NONE = -1  # 还没有编号：只收以后的事件


class LastEventStore:
    """一个来源的事件编号文件。只在事件循环线程里用，不加锁。"""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._value = self._load()

    @property
    def value(self) -> int:
        """处理完的最大编号；没有时为 -1。"""
        return self._value

    def _load(self) -> int:
        """读文件；不存在、读不了或内容不是整数都当没有编号。"""
        try:
            text = self._path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return NONE
        except OSError:
            log.warning("读不了事件编号文件 %s，只收以后的事件", self._path, exc_info=True)
            return NONE
        try:
            return max(0, int(text))
        except ValueError:
            log.warning("事件编号文件 %s 内容不是整数（%r），只收以后的事件", self._path, text[:40])
            return NONE

    def save(self, value: int) -> None:
        """只往大了写；先写临时文件再替换，写到一半断电也不会留下半个数字。"""
        if value <= self._value:
            return
        self._value = value
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_text(str(value), encoding="utf-8")
        os.replace(tmp, self._path)


class DailyProgressStore:
    """每个会话当天是否发过「处理中」；按本地日期，落盘跨重启。只在事件循环线程里用，不加锁。"""

    def __init__(self, path: Path, *, today: Callable[[], date] = date.today):
        self._path = Path(path)
        self._today = today
        self._date, self._sent = self._load()

    def _load(self) -> tuple[date, set[str]]:
        """读文件；不存在当空的，坏了也当空的（宁可多提示一次，不要卡住不发）。"""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("sent"), list):
                raise ValueError("格式不对")
            sent = set(data["sent"])
            if not all(isinstance(key, str) for key in sent):
                raise ValueError("会话标识不是字符串")
            return date.fromisoformat(data["date"]), sent
        except FileNotFoundError:
            return self._today(), set()
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("读不了「处理中」记录 %s，今天重新计：%s", self._path, e)
            return self._today(), set()

    def claim(self, conversation: str) -> bool:
        """当天第一次返回 True 并记下；已经发过返回 False。"""
        today = self._today()
        if today != self._date:
            self._date, self._sent = today, set()
        if conversation in self._sent:
            return False
        self._sent.add(conversation)
        self._save()
        return True

    def release(self, conversation: str) -> None:
        """发送失败时撤回记录，后面同一天还可以再试。"""
        if conversation not in self._sent:
            return
        self._sent.remove(conversation)
        self._save()

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        payload = {"date": self._date.isoformat(), "sent": sorted(self._sent)}
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)
