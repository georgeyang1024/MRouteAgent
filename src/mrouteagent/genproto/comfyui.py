"""ComfyUI self-hosted generation adapter (ADR 0091).

A workflow is kept as text until its two supported placeholders have been
replaced.  ComfyUI's API returns server-side output names, so this adapter
also downloads every image/video result and returns the bytes to generation.py.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Iterable

import httpx

from . import DEFAULT_DURATION_S


class _Deadline:
    """Keep one deadline for upload, submission, polling and downloads."""

    def __init__(self, seconds: float):
        self.when = asyncio.get_running_loop().time() + max(float(seconds), 0.0)

    def remaining(self) -> float:
        left = self.when - asyncio.get_running_loop().time()
        if left <= 0:
            raise asyncio.TimeoutError
        return left


async def _request(client: httpx.AsyncClient, deadline: _Deadline,
                   method: str, url: str, **kwargs) -> httpx.Response:
    """Make a request which cannot outlive the generation deadline."""
    return await asyncio.wait_for(
        client.request(method, url, timeout=deadline.remaining(), **kwargs),
        deadline.remaining(),
    )


def _headers(service: dict) -> dict[str, str]:
    key = str(service.get("api_key") or "").strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _raw(resp: httpx.Response) -> str:
    return resp.text


def _raise_http(resp: httpx.Response, action: str) -> None:
    if resp.status_code >= 400:
        raise RuntimeError(
            f"ComfyUI {action} failed with HTTP {resp.status_code}: {_raw(resp)}"
        )


def _json(resp: httpx.Response, action: str) -> dict:
    try:
        value = resp.json()
    except ValueError as exc:
        raise RuntimeError(
            f"ComfyUI {action} returned invalid JSON: {_raw(resp)}"
        ) from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"ComfyUI {action} returned JSON that is not an object: {_raw(resp)}")
    return value


def _workflow(service: dict, prompt: str, duration: int) -> str:
    template = service.get("workflow_template")
    if not isinstance(template, str) or not template:
        raise RuntimeError("工作流模板不能为空")
    if "{{prompt}}" not in template:
        raise RuntimeError("工作流模板必须包含 {{prompt}} 占位符")
    # This is deliberately a text replacement.  The configured template is
    # JSON, and parsing/serializing it first changes the user's workflow text.
    # {{duration}} is optional: a workflow may keep its own length hard-coded.
    replaced = template.replace("{{prompt}}", prompt).replace("{{duration}}", str(duration))
    try:
        json.loads(replaced)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"工作流模板不是合法 JSON: {exc}") from exc
    return replaced


def _image_name(upload: dict) -> str:
    name = upload.get("name")
    if not isinstance(name, str) or not name:
        raise RuntimeError(f"ComfyUI 上传参考图没有返回文件名: {json.dumps(upload, ensure_ascii=False)}")
    subfolder = upload.get("subfolder")
    if isinstance(subfolder, str) and subfolder:
        return f"{subfolder.rstrip('/')}/{name.lstrip('/')}"
    return name


def _output_files(entry: dict) -> Iterable[dict]:
    outputs = entry.get("outputs")
    if not isinstance(outputs, dict):
        return ()
    # Dict iteration is intentional: preserve the node and list order supplied
    # by ComfyUI rather than imposing an ordering of our own.
    files: list[dict] = []
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        for kind, values in output.items():
            if kind not in ("images", "gifs", "videos") or not isinstance(values, list):
                continue
            files.extend(item for item in values if isinstance(item, dict))
    return files


async def generate(service: dict, prompt: str, reference: bytes | None,
                   deadline_s: float, duration: int = DEFAULT_DURATION_S) -> list[bytes]:
    """Submit a workflow, wait for its history entry, and download all outputs."""
    deadline = _Deadline(deadline_s)
    template = _workflow(service, prompt, duration)
    base = str(service.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("ComfyUI 服务没有地址：请填写 generation card 的 base_url")
    headers = _headers(service)

    async with httpx.AsyncClient(trust_env=False) as client:
        if "{{image}}" in template:
            if reference is None:
                raise RuntimeError("工作流模板包含 {{image}}，但没有提供参考图")
            upload = await _request(
                client, deadline, "POST", base + "/upload/image", headers=headers,
                files={"image": ("reference.png", reference, "application/octet-stream")},
            )
            _raise_http(upload, "reference image upload")
            image_name = _image_name(_json(upload, "reference image upload"))
            template = template.replace("{{image}}", image_name)
            try:
                json.loads(template)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"工作流模板不是合法 JSON: {exc}") from exc

        try:
            workflow = json.loads(template)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            # This second check matters when {{image}} was replaced with a
            # server name containing characters significant to JSON.
            raise RuntimeError(f"工作流模板不是合法 JSON: {exc}") from exc

        submitted = await _request(
            client, deadline, "POST", base + "/prompt", headers=headers,
            json={"prompt": workflow, "client_id": uuid.uuid4().hex},
        )
        _raise_http(submitted, "workflow submission")
        data = _json(submitted, "workflow submission")
        if data.get("error") is not None or data.get("node_errors") is not None:
            raise RuntimeError(f"ComfyUI workflow validation failed: {_raw(submitted)}")
        prompt_id = data.get("prompt_id")
        if not isinstance(prompt_id, str) or not prompt_id:
            raise RuntimeError(f"ComfyUI workflow submission returned no prompt_id: {_raw(submitted)}")

        while True:
            history = await _request(
                client, deadline, "GET", f"{base}/history/{prompt_id}", headers=headers,
            )
            _raise_http(history, "history query")
            history_data = _json(history, "history query")
            if prompt_id in history_data:
                entry = history_data[prompt_id]
                if not isinstance(entry, dict):
                    raise RuntimeError(f"ComfyUI history entry is not an object: {_raw(history)}")
                break
            await asyncio.sleep(min(1.0, deadline.remaining()))

        blobs: list[bytes] = []
        for item in _output_files(entry):
            filename = item.get("filename")
            if not isinstance(filename, str) or not filename:
                continue
            params = {
                "filename": filename,
                "subfolder": str(item.get("subfolder") or ""),
                "type": "output",
            }
            view = await _request(
                client, deadline, "GET", base + "/view", headers=headers, params=params,
            )
            _raise_http(view, "output download")
            blobs.append(view.content)
        if not blobs:
            raise RuntimeError(f"ComfyUI history entry contained no output files: {_raw(history)}")
        return blobs
