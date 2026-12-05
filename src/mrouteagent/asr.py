"""语音输入的服务端本机识别（ADR 0060）。

文件说明：用 sherpa-onnx 运行 SenseVoice-Small（int8）把一段录音识别成文字。
负责录音的格式校验、模型文件的下载与校验、识别器的懒加载与常驻、全局同时只跑
一次识别。录音识别完就丢，不落盘；不调用任何模型供应商，不碰会话和提示词。
时间：2026-11-19
"""

from __future__ import annotations

import array
import asyncio
import hashlib
import importlib.util
import logging
import os
import struct
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

import httpx

log = logging.getLogger("mrouteagent.asr")

TIMEOUT_S = 60.0  # 单次识别的时限，超时就放弃（线程停不下来，跑完为止）
RATE = 16000  # 录音的采样率，面板按它重采样，识别引擎也要它
MAX_SECONDS = 30  # 一段录音的上限，SenseVoice 单段 30 秒内最稳
MAX_BYTES = 2 * 1024 * 1024  # 一段录音的文件上限，30 秒约 960KB

# 模型文件：名字 ->（字节数，SHA256）。int8 模型的哈希 ModelScope 与
# HuggingFace 的 LFS 记录一致；tokens.txt 取 ModelScope 的记录，下载后实测相符。
MODEL_FILES: dict[str, tuple[int, str]] = {
    "model.int8.onnx": (239_233_841, "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"),
    "tokens.txt": (315_894, "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc"),
}
_REPO = "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
# 下载来源按顺序尝试，每个文件下完都校验大小和 SHA256，所以来源是不是官方的不要紧。
# 前两个按文件下载（{name} 换成文件名），最后一个是包含两个文件的压缩包。
SOURCES: list[tuple[str, str]] = [
    ("ModelScope", f"https://modelscope.cn/models/gomodels/sherpa/resolve/master/{_REPO}/{{name}}"),
    ("HuggingFace", f"https://hf-mirror.com/csukuangfj/{_REPO}/resolve/main/{{name}}"),
    ("GitHub", "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
               "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"),
]
INSTALL_HINT = "pip install 'sherpa-onnx>=1.12'"
DOWNLOAD_HINT = "mrouteagent asr download"


class AsrError(Exception):
    """识别做不了；消息原样回给面板。"""


def sniff_wav(data: bytes) -> tuple[int, int, int, bytes]:
    """从文件头读出 WAV 的（采样率、声道数、位深、PCM 数据）。只认 RIFF/WAVE
    里的 PCM（格式 1）；不信上传时声明的类型。"""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise AsrError("only WAV audio is accepted")
    fmt = None
    pcm = None
    i = 12
    # 逐个 chunk 往后找 fmt 和 data；chunk 长度为奇数时后面补 1 字节对齐。
    while i + 8 <= len(data):
        cid = data[i:i + 4]
        size = struct.unpack("<I", data[i + 4:i + 8])[0]
        body = data[i + 8:i + 8 + size]
        if cid == b"fmt " and len(body) >= 16:
            fmt = struct.unpack("<HHIIHH", body[:16])
        elif cid == b"data":
            pcm = body
            break
        i += 8 + size + (size & 1)
    if fmt is None or pcm is None:
        raise AsrError("a WAV file without a readable format or data chunk")
    audio_format, channels, rate, _byte_rate, _align, bits = fmt
    if audio_format != 1:
        raise AsrError("only uncompressed PCM WAV audio is accepted")
    return rate, channels, bits, pcm


def check_recording(data: bytes) -> bytes:
    """一段录音能不能识别：PCM、16kHz、单声道、16bit，不超过 2MB、31 秒（给
    30 秒的上限留 1 秒余量）。返回 PCM 数据，不合格时抛 AsrError。"""
    if len(data) > MAX_BYTES:
        raise AsrError(f"a recording may be at most {MAX_BYTES // (1024 * 1024)} MB")
    rate, channels, bits, pcm = sniff_wav(data)
    if rate != RATE or channels != 1 or bits != 16:
        raise AsrError(f"a recording must be {RATE} Hz, mono, 16-bit PCM")
    seconds = len(pcm) / (RATE * 2)
    if seconds <= 0:
        raise AsrError("an empty recording")
    if seconds > MAX_SECONDS + 1:
        raise AsrError(f"a recording may be at most {MAX_SECONDS} seconds")
    return pcm


def asr_dir(db_path: str) -> Path:
    """`<数据目录>/asr`，和数据库放在一起；内存数据库（测试）用系统临时目录下的一个目录。"""
    if db_path and db_path != ":memory:":
        return Path(os.path.dirname(os.path.abspath(db_path))) / "asr"
    return Path(tempfile.gettempdir()) / "mrouteagent-asr"


def runtime_available() -> bool:
    """sherpa-onnx 装没装上（它是基础依赖，但 musl 系统上装不了）。"""
    try:
        return importlib.util.find_spec("sherpa_onnx") is not None
    except (ImportError, ValueError):
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def meaningful(text: str) -> str:
    """识别结果里有字才算数：没有语音的录音，SenseVoice 开着标点时会回一个孤零零的
    「.」或「。」（2026-11-19 实测），这种只有标点和空白的结果当作没识别出文字。"""
    text = (text or "").strip()
    return text if any(ch.isalnum() for ch in text) else ""


def pcm_to_samples(pcm: bytes) -> list[float]:
    """16bit 小端 PCM 转成 [-1, 1] 的浮点采样列表；sherpa-onnx 收 Python 列表，
    不需要 numpy（2026-11-19 实测）。"""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    return [x / 32768.0 for x in samples]


class Engine:
    """一个数据目录的识别器：模型文件的状态与下载、识别器的懒加载、识别本身。
    服务里只有一个（`State.asr`）；所有方法都可以从任意线程调用。"""

    def __init__(self, db_path: str):
        self.dir = asr_dir(db_path)
        self._lock = threading.Lock()  # 保护下面的状态字段
        self._run_lock = threading.Lock()  # 全局同时只跑一次加载或识别
        self._downloading = False
        self._downloaded = 0  # 当前来源已下载的字节数
        self._total = 0  # 当前来源要下载的总字节数，未知为 0
        self._source = ""  # 正在用的来源名
        self._error = ""  # 上一次下载失败的原因，成功或重新开始时清空
        self._rec: Any = None  # 加载好的识别器，常驻
        self._loading = False
        self._async_locks: dict[int, asyncio.Lock] = {}  # 每个事件循环一把，测试会建很多个

    # -- 模型文件 -----------------------------------------------------------------
    def model_ready(self) -> bool:
        """两个模型文件都在、大小都对。哈希在下载时校验过；手动放进来的只看大小。"""
        for name, (size, _sha) in MODEL_FILES.items():
            try:
                if (self.dir / name).stat().st_size != size:
                    return False
            except OSError:
                return False
        return True

    def status(self) -> dict:
        """给面板看的状态：`ready` 能用；`downloading` 下载中（带进度和来源）；
        `missing` 没有模型也没在下载；`failed` 下载失败（带原因）。"""
        with self._lock:
            downloading, error = self._downloading, self._error
            out = {"runtime": runtime_available(), "loaded": self._rec is not None,
                   "downloaded": self._downloaded, "total": self._total, "source": self._source,
                   "error": "", "install": INSTALL_HINT, "download": DOWNLOAD_HINT}
        if downloading:
            out["state"] = "downloading"
        elif self.model_ready():
            out["state"] = "ready"
        elif error:
            out["state"], out["error"] = "failed", error
        else:
            out["state"] = "missing"
        return out

    def start_download(self) -> bool:
        """模型不在、也没在下载时，在后台线程开始下载；返回是否真的开始了。"""
        with self._lock:
            if self._downloading or self.model_ready():
                return False
            self._downloading, self._error = True, ""
        threading.Thread(target=self._download_thread, name="mrouteagent-asr-download", daemon=True).start()
        return True

    def _download_thread(self) -> None:
        try:
            self.download(_started=True)
        except AsrError:
            pass  # 原因已记在 _error 里，面板会显示并给「重试」

    def download(self, on_progress: Callable[[str, int, int], None] | None = None, _started: bool = False) -> None:
        """同步下载模型（命令 `mrouteagent asr download` 和后台线程都走这里）：按顺序
        试每个来源，缺哪个文件下哪个；全部来源都失败时抛 AsrError，并记下原因。"""
        if not _started:
            with self._lock:
                if self._downloading:
                    raise AsrError("a download is already running")
                self._downloading, self._error = True, ""
        errors: list[str] = []
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            for name, url in SOURCES:
                if self.model_ready():
                    break
                with self._lock:
                    self._source, self._downloaded, self._total = name, 0, 0
                try:
                    if "{name}" in url:
                        self._fetch_files(url, on_progress)
                    else:
                        self._fetch_archive(url, on_progress)
                except Exception as e:  # noqa: BLE001 - 一个来源不行就换下一个
                    log.warning("ASR model download from %s failed: %s", name, e)
                    errors.append(f"{name}: {type(e).__name__}: {e}")
            if not self.model_ready():
                raise AsrError("the speech model could not be downloaded (" + "; ".join(errors) + ")")
        except AsrError as e:
            with self._lock:
                self._error = str(e)
            raise
        finally:
            with self._lock:
                self._downloading = False

    def _missing(self) -> list[str]:
        out = []
        for name, (size, _sha) in MODEL_FILES.items():
            p = self.dir / name
            if not p.is_file() or p.stat().st_size != size:
                out.append(name)
        return out

    def _progress(self, add: int, on_progress: Callable | None) -> None:
        with self._lock:
            self._downloaded += add
            source, done, total = self._source, self._downloaded, self._total
        if on_progress is not None:
            on_progress(source, done, total)

    def _commit(self, name: str, part: Path, digest: str) -> None:
        """校验一个下载好的临时文件，对了才改成正式文件名。"""
        size, sha = MODEL_FILES[name]
        if part.stat().st_size != size or digest != sha:
            part.unlink(missing_ok=True)
            raise AsrError(f"{name} did not match its size or SHA256")
        os.replace(part, self.dir / name)

    def _fetch_files(self, template: str, on_progress: Callable | None) -> None:
        missing = self._missing()
        with self._lock:
            self._total = sum(MODEL_FILES[n][0] for n in missing)
        timeout = httpx.Timeout(30.0, read=60.0)
        with httpx.Client(follow_redirects=True, timeout=timeout) as client:
            for name in missing:
                part = self.dir / f"{name}.part"
                h = hashlib.sha256()
                with client.stream("GET", template.format(name=name)) as resp:
                    resp.raise_for_status()
                    with open(part, "wb") as f:
                        for chunk in resp.iter_bytes(1 << 20):
                            f.write(chunk)
                            h.update(chunk)
                            self._progress(len(chunk), on_progress)
                self._commit(name, part, h.hexdigest())

    def _fetch_archive(self, url: str, on_progress: Callable | None) -> None:
        """从 tar.bz2 压缩包里边下边解出两个模型文件，不落整个压缩包。"""
        wanted = set(self._missing())
        timeout = httpx.Timeout(30.0, read=60.0)
        with httpx.Client(follow_redirects=True, timeout=timeout) as client:
            with client.stream("GET", url) as resp:
                resp.raise_for_status()
                with self._lock:
                    self._total = int(resp.headers.get("content-length") or 0)
                raw = _CountingReader(resp.iter_bytes(1 << 20), lambda n: self._progress(n, on_progress))
                with tarfile.open(fileobj=raw, mode="r|bz2") as archive:
                    for member in archive:
                        name = os.path.basename(member.name)
                        if name not in wanted or not member.isfile():
                            continue
                        src = archive.extractfile(member)
                        if src is None:
                            continue
                        part = self.dir / f"{name}.part"
                        h = hashlib.sha256()
                        with open(part, "wb") as f:
                            for chunk in iter(lambda: src.read(1 << 20), b""):
                                f.write(chunk)
                                h.update(chunk)
                        self._commit(name, part, h.hexdigest())
                        wanted.discard(name)
                        if not wanted:
                            break
        if wanted:
            raise AsrError(f"the archive did not contain {', '.join(sorted(wanted))}")

    # -- 识别器 -------------------------------------------------------------------
    def _load(self) -> Any:
        """识别器：第一次用时加载（实测约 8 秒），之后常驻。调用方持有 _run_lock。"""
        if self._rec is not None:
            return self._rec
        if not runtime_available():
            raise AsrError(f"speech recognition is not installed: {INSTALL_HINT}")
        if not self.model_ready():
            raise AsrError(self._not_ready_reason())
        import sherpa_onnx

        started = time.monotonic()
        rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(self.dir / "model.int8.onnx"), tokens=str(self.dir / "tokens.txt"),
            num_threads=max(1, min(4, os.cpu_count() or 1)), use_itn=True, language="auto")
        log.info("speech recognizer loaded in %.1f s", time.monotonic() - started)
        with self._lock:
            self._rec = rec
        return rec

    def _not_ready_reason(self) -> str:
        state = self.status()
        if state["state"] == "downloading":
            total = state["total"] or 1
            return f"the speech model is still downloading ({state['downloaded'] * 100 // total}%)"
        if state["state"] == "failed":
            return f"the speech model is not available: {state['error']}"
        return f"the speech model is not downloaded yet; run: {DOWNLOAD_HINT}"

    def warm(self) -> bool:
        """在后台把识别器加载好（录音一开始面板就请求它，把加载时间藏在说话的
        那几秒里）。已加载、正在加载或模型没就绪时什么都不做；返回是否开始了加载。"""
        with self._lock:
            if self._rec is not None or self._loading or not runtime_available() or not self.model_ready():
                return False
            self._loading = True

        def run() -> None:
            try:
                with self._run_lock:
                    self._load()
            except Exception:  # noqa: BLE001 - 预热失败不要紧，真正识别时会报出原因
                log.exception("warming the speech recognizer failed")
            finally:
                with self._lock:
                    self._loading = False

        threading.Thread(target=run, name="mrouteagent-asr-warm", daemon=True).start()
        return True

    def recognize(self, pcm: bytes) -> str:
        """同步识别一段 16kHz 单声道 16bit PCM，返回带标点的文字；全局一次一段。"""
        samples = pcm_to_samples(pcm)
        with self._run_lock:
            rec = self._load()
            stream = rec.create_stream()
            stream.accept_waveform(RATE, samples)
            rec.decode_stream(stream)
            return meaningful(str(stream.result.text or ""))

    async def transcribe(self, data: bytes) -> str:
        """识别一段上传的录音（WAV）；最多等 60 秒。做不了时抛 AsrError。"""
        pcm = check_recording(data)
        if not runtime_available():
            raise AsrError(f"speech recognition is not installed: {INSTALL_HINT}")
        if not self.model_ready():
            raise AsrError(self._not_ready_reason())
        loop = asyncio.get_running_loop()
        lock = self._async_locks.setdefault(id(loop), asyncio.Lock())
        async with lock:
            work = asyncio.ensure_future(asyncio.to_thread(self.recognize, pcm))
            try:
                return await asyncio.wait_for(asyncio.shield(work), TIMEOUT_S)
            except asyncio.TimeoutError:
                raise AsrError(f"speech recognition took longer than {TIMEOUT_S:g} seconds and was given up") from None
            except AsrError:
                raise
            except Exception as e:  # noqa: BLE001 - 识别器内部错误原样报给面板
                log.exception("speech recognition failed")
                raise AsrError(f"speech recognition failed: {type(e).__name__}: {e}") from e


class _CountingReader:
    """把字节块的迭代器包成 tarfile 能读的文件对象，并报告读了多少字节。"""

    def __init__(self, chunks: Any, on_read: Callable[[int], None]):
        self._chunks = iter(chunks)
        self._buf = b""
        self._on_read = on_read

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self._buf) < size:
            try:
                chunk = next(self._chunks)
            except StopIteration:
                break
            self._on_read(len(chunk))
            self._buf += chunk
        if size < 0:
            out, self._buf = self._buf, b""
        else:
            out, self._buf = self._buf[:size], self._buf[size:]
        return out
