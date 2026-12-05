"""文件说明：钉钉 Stream 连接：SDK 跑在独立子进程里，父进程收消息并看护，卡住就重建客户端（ADR 0071）。

为什么是子进程（ADR 0071）：SDK 的 start() 自带无限重连循环、吞掉取消，外层线程拿不回控制权；它建连接时
用的同步 requests.post 又没有超时，TCP 连上但服务端不回响应时会永久挂住整个循环。只有独立进程能强杀这种
卡死的客户端，保证同一个机器人始终只有一个 Stream 连接。子进程在 SDK 的事件循环里每 15 秒报活，父进程
5 分钟收不到报活、或 5 分钟没收到「连上」状态，就结束旧进程并重建。

SDK 自己的日志里带 ticket 的连接地址换成固定文案；其余 INFO 以下的丢掉，WARNING 以上照常输出。
时间：2026-11-23
"""
from __future__ import annotations

import asyncio
import json
import logging
import multiprocessing
import threading
import time
from typing import Callable

import dingtalk_stream

log = logging.getLogger(__name__)

RESTART_DELAY = 10.0        # 重建客户端前的退避
STALE_AFTER = 300.0         # 5 分钟没有连上/没有心跳就重建
HEARTBEAT_INTERVAL = 15.0   # 子进程报活间隔（跑在 SDK 的事件循环里）
POLL_INTERVAL = 1.0         # 父进程读管道的间隔
TERMINATE_TIMEOUT = 5.0     # 等子进程退出多久，超时就 kill
STATUS_ERRORS = ("network exception", "open connection failed", "unknown exception")


class _SdkLogFilter(logging.Filter):
    """把 SDK 的连接日志换成状态回调；ticket 不写进任何日志。"""

    def __init__(self, label: str, on_status: Callable[[bool], None] | None = None):
        super().__init__()
        self._label = label
        self._on_status = on_status

    def filter(self, record: logging.LogRecord) -> bool:
        msg = str(record.msg)
        if msg.startswith("endpoint is"):
            if self._on_status:
                self._on_status(True)
            return False
        if self._on_status and record.levelno >= logging.ERROR and any(s in msg for s in STATUS_ERRORS):
            self._on_status(False)
        return record.levelno >= logging.WARNING


class _ChatbotHandler(dingtalk_stream.CallbackHandler):
    """机器人消息回调：取出 data 交给 on_payload，立即 ack，不等处理。"""

    def __init__(self, on_payload: Callable[[dict], None]):
        super().__init__()
        self._on_payload = on_payload

    async def process(self, message):
        data = message.data
        if not isinstance(data, dict):
            try:
                data = json.loads(data)
            except (TypeError, ValueError):
                data = None
        if isinstance(data, dict):
            try:
                self._on_payload(data)
            except Exception:  # 交接失败也要 ack，否则钉钉会重推
                log.exception("交接机器人消息失败")
        else:
            log.error("机器人消息回调的 data 不是 JSON 对象，丢弃")
        return dingtalk_stream.AckMessage.STATUS_OK, "OK"


class _Watchdog:
    """按心跳和连上状态判断客户端是否卡住；只比较时间戳，不碰子进程。"""

    def __init__(self, stale_after: float = STALE_AFTER, clock: Callable[[], float] = time.monotonic):
        self._stale_after = stale_after
        self._clock = clock
        now = clock()
        self.last_heartbeat = now
        self.last_connected = now

    def observe(self, kind: str, value=None) -> None:
        now = self._clock()
        if kind == "connected":
            self.last_connected = now
            self.last_heartbeat = now
        elif kind == "heartbeat":
            self.last_heartbeat = now
            if value:
                self.last_connected = now
        elif kind == "payload":
            self.last_heartbeat = now

    def reason(self, now: float | None = None) -> str | None:
        """返回需要重建的原因；正常时 None。"""
        now = self._clock() if now is None else now
        if now - self.last_heartbeat > self._stale_after:
            return "钉钉 Stream 没有心跳（SDK 事件循环可能卡在同步建连）"
        if now - self.last_connected > self._stale_after:
            return "钉钉 Stream 5 分钟没有连上"
        return None


def _child_main(client_id: str, client_secret: str, label: str, conn) -> None:
    """子进程主体：跑真正的 SDK，消息和心跳经管道回父进程。"""
    state = {"connected": False}
    lock = threading.Lock()

    def send(kind: str, value=None) -> None:
        with lock:
            try:
                conn.send((kind, value))
            except (BrokenPipeError, EOFError, OSError):
                pass  # 父进程已退出，不必再报

    def on_status(connected: bool) -> None:
        state["connected"] = connected
        if connected:
            send("connected")

    sdk_log = logging.getLogger(f"{__name__}.sdk.{label}")
    sdk_log.setLevel(logging.INFO)
    sdk_log.addFilter(_SdkLogFilter(label, on_status))
    client = dingtalk_stream.DingTalkStreamClient(
        dingtalk_stream.Credential(client_id, client_secret), logger=sdk_log)
    client.register_callback_handler(dingtalk_stream.ChatbotMessage.TOPIC,
                                     _ChatbotHandler(lambda data: send("payload", data)))

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL)
            send("heartbeat", state["connected"])

    async def run() -> None:
        asyncio.create_task(heartbeat())
        await client.start()  # 正常不返回；返回即子进程退出，由父进程重建

    asyncio.run(run())


class StreamThread:
    """一个钉钉应用的 Stream：子进程跑 SDK，本进程看护并把消息交回调用方的事件循环。"""

    def __init__(self, client_id: str, client_secret: str, on_payload: Callable[[dict], None], *, label: str,
                 context=None, stale_after: float = STALE_AFTER, clock: Callable[[], float] = time.monotonic):
        self._client_id = client_id
        self._client_secret = client_secret
        self._on_payload = on_payload
        self._label = label
        self._ctx = context or multiprocessing.get_context("spawn")
        self._stale_after = stale_after
        self._clock = clock
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        """启动看护线程；重复调用无效。"""
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name=f"dingtalk-stream:{self._label}", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """停掉看护和它管的子进程；可重复调用。"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=TERMINATE_TIMEOUT * 2 + POLL_INTERVAL + 1)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            read_conn, write_conn = self._ctx.Pipe(duplex=False)
            proc = self._ctx.Process(
                target=_child_main,
                args=(self._client_id, self._client_secret, self._label, write_conn),
                daemon=True,
            )
            proc.start()
            write_conn.close()  # 父进程不留写端；子进程死了才能读到 EOF
            log.info("[%s] 钉钉 Stream 子进程已启动（pid=%s）", self._label, proc.pid)
            watchdog = _Watchdog(self._stale_after, self._clock)
            reason = self._supervise(proc, read_conn, watchdog)
            read_conn.close()
            self._stop_child(proc)
            if self._stop.is_set():
                return
            log.warning("[%s] %s，%ss 后重建客户端", self._label, reason, RESTART_DELAY)
            self._stop.wait(RESTART_DELAY)

    def _supervise(self, proc, conn, watchdog: _Watchdog) -> str:
        """读管道、交消息、判活；返回退出原因（正常停止也会返回）。"""
        while not self._stop.is_set():
            try:
                if conn.poll(POLL_INTERVAL):
                    kind, value = conn.recv()
                    watchdog.observe(kind, value)
                    if kind == "payload":
                        try:
                            self._on_payload(value)
                        except Exception:
                            log.exception("交接机器人消息失败")
                    elif kind == "connected":
                        log.info("[%s] 钉钉 Stream 已连上", self._label)
            except (EOFError, OSError):
                return "钉钉 Stream 子进程已退出"
            reason = watchdog.reason()
            if reason:
                return reason
            if not proc.is_alive():
                return "钉钉 Stream 子进程已退出"
        return "正在停止"

    @staticmethod
    def _stop_child(proc) -> None:
        """先 terminate，必要时 kill；确保旧客户端已死才起新的。"""
        try:
            if proc.is_alive():
                proc.terminate()
                proc.join(TERMINATE_TIMEOUT)
                if proc.is_alive():
                    proc.kill()
                    proc.join(TERMINATE_TIMEOUT)
        finally:
            try:
                proc.close()
            except (ValueError, OSError):
                pass
