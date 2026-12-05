"""OpenAI-compatible generation (ADR 0091): `POST {base}/images/generations`,
or `POST {base}/images/edits` as multipart when there is a reference image.

The answer carries the image itself (`b64_json`) or a link to it (`url`); both
are turned into bytes here, so what comes out is always the file's content and
nothing downstream downloads anything. A service with no edits endpoint says
so in plain words rather than quietly running text-to-image.

Video uses the official submit / poll / download shape; see generate_video.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx

from ..attachments import EXT_MIME, ImageError, sniff
from . import DEFAULT_DURATION_S

SUPPORTS_REFERENCE = True


def shown_addr(url: str) -> str:
    """The address as it may be shown in an error: no userinfo, no query
    string, so a token embedded in either never comes back to the model."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.split("@")[-1], parts.path, "", ""))


def _snippet(resp: httpx.Response, limit: int = 500) -> str:
    text = resp.text.strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _count(service: dict) -> int:
    try:
        n = int(service.get("batch_size") or 1)
    except (TypeError, ValueError):
        n = 1
    return min(max(n, 1), 100)


def _b64(raw: str) -> bytes:
    text = raw.strip()
    if text.startswith("data:"):  # some gateways wrap it as a data URL
        text = text.split(",", 1)[-1]
    try:
        data = base64.b64decode(text)
    except (binascii.Error, ValueError) as e:
        raise RuntimeError(f"the service returned b64_json that is not valid base64: {e}") from e
    if not data:
        raise RuntimeError("the service returned an empty image")
    return data


async def _download(client: httpx.AsyncClient, link: str, base: str,
                    headers: dict | None = None) -> bytes:
    url = urljoin(base + "/", link)
    try:
        resp = await client.get(url, headers=headers or {})
    except httpx.TimeoutException:
        raise
    except httpx.HTTPError as e:
        raise RuntimeError(f"cannot download the result from {shown_addr(url)}: "
                           f"{type(e).__name__}") from e
    if resp.status_code >= 400:
        raise RuntimeError(f"downloading the result from {shown_addr(url)} answered "
                           f"HTTP {resp.status_code}: {_snippet(resp)}")
    if not resp.content:
        raise RuntimeError(f"the file at {shown_addr(url)} is empty")
    return resp.content


def _reference_file(reference: bytes) -> tuple[str, str]:
    """The multipart filename and MIME type of the reference bytes."""
    try:
        ext, _width, _height = sniff(reference)
    except ImageError:
        ext = "png"
    return "reference." + ext, EXT_MIME.get(ext, "application/octet-stream")


async def generate(service: dict, prompt: str, reference: bytes | None,
                   deadline_s: float, duration: int = DEFAULT_DURATION_S) -> list[bytes]:
    if (service.get("kind") or "image") != "image":
        if reference is not None:
            raise NotImplementedError("the video endpoint has no reference image input")
        return await generate_video(service, prompt, deadline_s, duration)
    base = (service.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("the service has no address: fill in the generation card's base_url")
    model = (service.get("model") or "").strip()
    if not model:
        raise RuntimeError("the OpenAI-compatible service needs a model name: "
                           "fill it in on the generation card")
    headers = {}
    key = (service.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    size = (service.get("size") or "").strip()
    if reference is None:
        url = base + "/images/generations"
        body: dict = {"model": model, "prompt": prompt, "n": _count(service)}
        if size:
            body["size"] = size
    else:
        url = base + "/images/edits"
        filename, mime = _reference_file(reference)
        # multipart: the image is a real upload field with a filename; the
        # prompt and the card's defaults ride along as form fields.
        body = {"prompt": prompt, "model": model, "n": str(_count(service))}
        if size:
            body["size"] = size
    # No proxy and no environment trust: the card names the service directly,
    # and a system proxy would make a self-hosted address unreachable.
    async with httpx.AsyncClient(timeout=deadline_s, trust_env=False) as client:
        try:
            if reference is None:
                resp = await client.post(url, json=body, headers=headers)
            else:
                resp = await client.post(
                    url, data=body,
                    files={"image": (filename, reference, mime)}, headers=headers)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as e:
            raise RuntimeError(f"cannot reach the generation service at {shown_addr(url)}: "
                               f"{type(e).__name__}") from e
        if resp.status_code >= 400:
            detail = _snippet(resp)
            if reference is not None and (resp.status_code in (404, 405, 501) or any(
                    word in detail.lower() for word in ("not support", "unsupported",
                                                        "not implemented", "no such endpoint"))):
                raise NotImplementedError(
                    f"这条服务不支持参考图 (this service does not support reference images): "
                    f"HTTP {resp.status_code}: {detail}")
            raise RuntimeError(f"the service answered HTTP {resp.status_code}: {detail}")
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError(f"the service answered HTTP {resp.status_code}, but not with JSON: "
                               f"{_snippet(resp)}") from None
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            raise RuntimeError(f"the service returned no images: {_snippet(resp)}")
        blobs: list[bytes] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            inline = item.get("b64_json") or item.get("b64")
            if isinstance(inline, str) and inline.strip():
                blobs.append(_b64(inline))
                continue
            link = item.get("url")
            if isinstance(link, str) and link.strip():
                blobs.append(await _download(client, link.strip(), base))
        if not blobs:
            raise RuntimeError("the service answered without b64_json or url: " + _snippet(resp))
        return blobs


# 按 OpenAI 官方异步形态实现，接真服务时需复核（ADR 0091 未验证）。
VIDEO_POLL_S = 0.5  # a status call every half a second while the job is queued/running
VIDEO_DONE = {"completed", "succeeded"}
VIDEO_FAILED = {"failed", "cancelled", "canceled", "error"}


def _video_body(service: dict, prompt: str, duration: int) -> dict:
    body: dict = {"model": service["model"].strip(), "prompt": prompt}
    size = (service.get("size") or "").strip()
    if size:
        body["size"] = size
    # The model asked for `duration` whole seconds; the API field is `seconds`
    # and takes a string. There is no hidden card field to fall back to.
    body["seconds"] = str(duration)
    return body


async def generate_video(service: dict, prompt: str, deadline_s: float,
                         duration: int = DEFAULT_DURATION_S) -> list[bytes]:
    """POST /videos -> GET /videos/{id} until it ends -> GET .../content.

    Everything the service says on a failure is passed back verbatim (as the
    snippet of its own response); there is no retry. The overall deadline is
    enforced by generation.py, which also writes the file.
    """
    base = (service.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("the service has no address: fill in the generation card's base_url")
    if not (service.get("model") or "").strip():
        raise RuntimeError("the video service needs a model name: fill it in on the generation card")
    headers = {}
    key = (service.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    submit_url = base + "/videos"
    # No proxy and no environment trust, as for the image endpoint: the card
    # names the service, and a system proxy would hide a self-hosted address.
    async with httpx.AsyncClient(timeout=deadline_s, trust_env=False) as client:
        try:
            resp = await client.post(submit_url, json=_video_body(service, prompt, duration),
                                     headers=headers)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as e:
            raise RuntimeError(f"cannot reach the video service at {shown_addr(submit_url)}: "
                               f"{type(e).__name__}") from e
        if resp.status_code >= 400:
            raise RuntimeError(f"the video service answered HTTP {resp.status_code}: "
                               f"{_snippet(resp)}")
        try:
            data = resp.json()
        except ValueError:
            raise RuntimeError(f"the video service answered HTTP {resp.status_code}, but not "
                               f"with JSON: {_snippet(resp)}") from None
        job = data.get("id") if isinstance(data, dict) else None
        if not isinstance(job, str) or not job.strip():
            raise RuntimeError("the video service answered without a job id: " + _snippet(resp))
        status_url = "{}/videos/{}".format(base, quote(job.strip(), safe=""))
        while True:
            try:
                poll = await client.get(status_url, headers=headers)
            except httpx.TimeoutException:
                raise
            except httpx.HTTPError as e:
                raise RuntimeError(f"cannot poll the video job at {shown_addr(status_url)}: "
                                   f"{type(e).__name__}") from e
            if poll.status_code >= 400:
                raise RuntimeError(f"polling the video job answered HTTP {poll.status_code}: "
                                   f"{_snippet(poll)}")
            try:
                info = poll.json()
            except ValueError:
                raise RuntimeError("polling the video job did not answer with JSON: "
                                   + _snippet(poll)) from None
            state = str(info.get("status") or "").lower() if isinstance(info, dict) else ""
            if state in VIDEO_FAILED:
                raise RuntimeError(f"the video service reported failure: {_snippet(poll)}")
            if state in VIDEO_DONE:
                break
            # queued / in_progress (and any new state) are not results yet.
            await asyncio.sleep(VIDEO_POLL_S)
        content_url = status_url + "/content"
        return [await _download(client, content_url, base, headers)]
