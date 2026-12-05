"""Comfy Router generation adapter (ADR 0091).

Supports both synchronous and queued delivery modes.
The queueing shape follows the official docs at docs.comfy.org/development/comfy-router/queue.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import httpx




_DEFAULT_BASE_URL = "https://api.comfy.org"
_JSON_CONTENT_TYPE = "application/json"
_NON_TERMINAL_STATUSES = {"IN_QUEUE", "IN_PROGRESS", "queued", "pending", "processing", "running", "submitted", "in_progress", "in-progress", "waiting", "created", "starting", "started"}
_TERMINAL_STATUSES = {"COMPLETED", "done", "completed", "complete", "succeeded", "success", "finished", "failed", "failure", "error", "cancelled", "canceled", "cancel", "ready"}
_JOB_ID_KEYS = {"id", "job_id", "jobid", "task_id", "taskid", "request_id", "prompt_id", "requestid"}
_STATUS_KEYS = {"status", "state"}


def _shown_addr(url: str) -> str:
    """Return a URL safe to include in an error (without userinfo/query)."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.split("@")[-1], parts.path, "", ""))


def _snippet(text: str, limit: int = 500) -> str:
    text = text.strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _response_error(resp: httpx.Response) -> str:
    """Keep the provider's error type and the response body verbatim."""
    error_type = resp.headers.get("X-Comfy-Error-Type", "").strip()
    body = resp.text
    detail = f"X-Comfy-Error-Type={error_type}; " if error_type else ""
    return f"the Comfy Router request failed with HTTP {resp.status_code}: {detail}{body}"


def _render_body(service: dict, prompt: str, reference: bytes | None) -> dict:
    template = service.get("body_template")
    if not isinstance(template, str) or not template.strip():
        raise RuntimeError("Comfy Router body_template is not configured")
    if "{{prompt}}" not in template:
        raise RuntimeError("Comfy Router body_template must contain the {{prompt}} placeholder")
    image = base64.b64encode(reference).decode("ascii") if reference is not None else ""
    rendered = template.replace("{{prompt}}", prompt).replace("{{image}}", image)
    try:
        return json.loads(rendered)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Comfy Router body_template is not valid JSON: {exc}") from None


def _urls(value, container: str | None = None) -> list[str]:
    """Find links in the documented/common result containers.

    Besides ``url`` fields, Router responses in the wild commonly use a list
    of strings under ``output`` or ``data``.  Recurse through other objects so
    ``result.url`` and equivalent nesting work too.
    """
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            key_lower = str(key).lower()
            if key_lower == "url" and isinstance(item, str) and item.strip():
                found.append(item.strip())
            elif key_lower in {"data", "output", "outputs", "result", "results"}:
                found.extend(_urls(item, key_lower))
            else:
                found.extend(_urls(item, container))
    elif isinstance(value, list):
        for item in value:
            found.extend(_urls(item, container))
    elif isinstance(value, str) and container in {"data", "output", "outputs", "result", "results"}:
        if value.strip():
            found.append(value.strip())
    return found


def _extract_terminal_result(data: dict) -> list[str]:
    """Extract URLs from a terminal (COMPLETED) Router response."""
    # First check for error_type at top level (failed completion)
    error_type = data.get("error_type")
    if error_type:
        # The error details should be in the response already handled by caller
        # but we surface it here for completeness
        raise RuntimeError(f"Comfy Router request completed with error: {error_type}")
    # Otherwise extract output URLs
    links = _urls(data)
    if not links:
        summary = _snippet(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        raise RuntimeError(f"the Comfy Router JSON result contained no output URL: {summary}")
    return links


def _non_terminal_job(value) -> tuple[str, str] | None:
    """Return an id/status pair when a response is a queued job (legacy sync path)."""
    if isinstance(value, dict):
        identifier = next(
            (item for key, item in value.items()
             if str(key).lower() in _JOB_ID_KEYS and isinstance(item, (str, int))),
            None,
        )
        status = next(
            (item for key, item in value.items()
             if str(key).lower() in _STATUS_KEYS and isinstance(item, str)),
            None,
        )
        if identifier is not None and status is not None:
            normalized = status.strip().lower().replace(" ", "_").upper()
            if normalized not in _TERMINAL_STATUSES:
                return str(identifier), status
        for item in value.values():
            queued = _non_terminal_job(item)
            if queued is not None:
                return queued
    elif isinstance(value, list):
        for item in value:
            queued = _non_terminal_job(item)
            if queued is not None:
                return queued
    return None


async def _download(client: httpx.AsyncClient, link: str, base: str) -> bytes:
    url = urljoin(base + "/", link)
    try:
        response = await client.get(url)
    except httpx.TimeoutException:
        raise
    except httpx.HTTPError as exc:
        raise RuntimeError(
            f"cannot download the Comfy Router result from {_shown_addr(url)}: {type(exc).__name__}"
        ) from exc
    if response.status_code >= 400:
        raise RuntimeError(_response_error(response))
    if not response.content:
        raise RuntimeError(f"the Comfy Router result at {_shown_addr(url)} is empty")
    return response.content


async def _poll_status(client: httpx.AsyncClient, status_url: str, deadline_s: float, headers: dict) -> dict:
    """Poll the status endpoint until terminal state or deadline."""
    while time.monotonic() < deadline_s:
        try:
            resp = await client.get(status_url, headers=headers)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"cannot poll Comfy Router status at {_shown_addr(status_url)}: {type(exc).__name__}"
            ) from exc
        if resp.status_code >= 400:
            raise RuntimeError(_response_error(resp))

        data = resp.json()
        status = str(data.get("status", "")).upper()
        if status in _TERMINAL_STATUSES:
            return data
        if status not in _NON_TERMINAL_STATUSES:
            # Unknown status, treat as non-terminal but continue
            pass

        # Honor Retry-After hint if present
        retry_after = resp.headers.get("Retry-After")
        if retry_after and retry_after.isdigit():
            wait = min(int(retry_after), max(1, deadline_s - time.monotonic()))
        else:
            wait = min(2, max(1, deadline_s - time.monotonic()))

        if time.monotonic() + wait >= deadline_s:
            raise RuntimeError("deadline exceeded while waiting for Comfy Router queue")
        await asyncio.sleep(wait)

    raise RuntimeError("deadline exceeded while waiting for Comfy Router queue")


async def _collect_result(client: httpx.AsyncClient, response_url: str, deadline_s: float, headers: dict) -> dict:
    """Collect the final result from the response URL."""
    while time.monotonic() < deadline_s:
        try:
            resp = await client.get(response_url, headers=headers)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"cannot collect Comfy Router result from {_shown_addr(response_url)}: {type(exc).__name__}"
            ) from exc

        if resp.status_code == 200:
            content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != _JSON_CONTENT_TYPE:
                if not resp.content:
                    raise RuntimeError("the Comfy Router returned an empty binary result")
                return {"_binary": resp.content}
            try:
                return resp.json()
            except ValueError:
                raise RuntimeError(
                    "the Comfy Router declared JSON but returned invalid JSON: "
                    + _snippet(resp.text)
                ) from None
        elif resp.status_code == 202:
            # Still processing, wait and retry
            retry_after = resp.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                wait = min(int(retry_after), max(1, deadline_s - time.monotonic()))
            else:
                wait = min(2, max(1, deadline_s - time.monotonic()))
            if time.monotonic() + wait >= deadline_s:
                raise RuntimeError("deadline exceeded while waiting for Comfy Router result")
            await asyncio.sleep(wait)
        else:
            raise RuntimeError(_response_error(resp))

    raise RuntimeError("deadline exceeded while collecting Comfy Router result")


async def generate(service: dict, prompt: str, reference: bytes | None,
                   deadline_s: float) -> list[bytes]:
    # deadline_s is a relative timeout in seconds; convert to absolute deadline
    absolute_deadline = time.monotonic() + deadline_s

    base = (service.get("base_url") or _DEFAULT_BASE_URL).strip().rstrip("/")
    if not base:
        base = _DEFAULT_BASE_URL
    model = (service.get("model") or "").strip()
    if "/" not in model:
        raise RuntimeError("Comfy Router model must be provider/model (missing '/')")
    provider, model_name = model.split("/", 1)
    if not provider or not model_name:
        raise RuntimeError("Comfy Router model must be provider/model (both parts are required)")
    body = _render_body(service, prompt, reference)

    # Queue submit endpoint
    queue_url = (f"{base}/v2/models/{quote(provider, safe='')}/"
                 f"{quote(model_name, safe='/')}/requests")
    # Synchronous endpoint (fallback / compatibility)
    sync_url = (f"{base}/v2/models/{quote(provider, safe='')}/"
                f"{quote(model_name, safe='/')}")

    headers = {}
    api_key = (service.get("api_key") or "").strip()
    if api_key:
        headers["X-API-Key"] = api_key

    # Use a single client for the whole flow
    timeout = httpx.Timeout(deadline_s, connect=10.0)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        # Try queue submit first (preferred for long-running generations)
        try:
            resp = await client.post(queue_url, json=body, headers=headers)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"cannot reach the Comfy Router queue at {_shown_addr(queue_url)}: {type(exc).__name__}"
            ) from exc

        if resp.status_code == 201:
            # Queued submission accepted - poll status then collect result
            try:
                submit_data = resp.json()
            except ValueError:
                raise RuntimeError(
                    "the Comfy Router queue submit returned invalid JSON: "
                    + _snippet(resp.text)
                ) from None

            request_id = submit_data.get("request_id")
            status_url = submit_data.get("status_url")
            response_url = submit_data.get("response_url")

            if not request_id or not status_url or not response_url:
                raise RuntimeError(f"invalid queue submit response: missing required fields")

            # Poll status until COMPLETED
            status_data = await _poll_status(client, status_url, absolute_deadline, headers)

            # Check for error in completed status
            error_type = status_data.get("error_type")
            if error_type:
                raise RuntimeError(f"Comfy Router request {request_id} failed with error: {error_type}")

            # Collect the final result
            result_data = await _collect_result(client, response_url, absolute_deadline, headers)

        elif resp.status_code == 200:
            # Queue can also return 200 with the result directly (some models)
            content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != _JSON_CONTENT_TYPE:
                if not resp.content:
                    raise RuntimeError("the Comfy Router returned an empty binary result")
                return [resp.content]

            try:
                data = resp.json()
            except ValueError:
                raise RuntimeError(
                    "the Comfy Router declared JSON but returned invalid JSON: "
                    + _snippet(resp.text)
                ) from None

            # Check for legacy non-terminal job in sync response
            queued = _non_terminal_job(data)
            if queued is not None:
                job_id, status = queued
                raise RuntimeError(
                    f"the Comfy Router returned queued job {job_id!r} with status {status!r}; "
                    "queueing is not supported in synchronous mode"
                )

            # Extract URLs from sync response
            links = _urls(data)
            if not links:
                summary = _snippet(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                raise RuntimeError(f"the Comfy Router JSON result contained no output URL: {summary}")

            result_data = {"_urls": links}

        elif resp.status_code == 404:
            # Queue endpoint not found - check error_type
            error_type = resp.headers.get("X-Comfy-Error-Type", "").strip()
            if error_type == "model_not_found":
                raise RuntimeError(_response_error(resp))
            # Other 404s fall back to synchronous endpoint
            try:
                resp = await client.post(sync_url, json=body, headers=headers)
            except httpx.TimeoutException:
                raise
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"cannot reach the Comfy Router at {_shown_addr(sync_url)}: {type(exc).__name__}"
                ) from exc

            if resp.status_code == 200:
                content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != _JSON_CONTENT_TYPE:
                    if not resp.content:
                        raise RuntimeError("the Comfy Router returned an empty binary result")
                    return [resp.content]

                try:
                    data = resp.json()
                except ValueError:
                    raise RuntimeError(
                        "the Comfy Router declared JSON but returned invalid JSON: "
                        + _snippet(resp.text)
                    ) from None

                queued = _non_terminal_job(data)
                if queued is not None:
                    job_id, status = queued
                    raise RuntimeError(
                        f"the Comfy Router returned queued job {job_id!r} with status {status!r}; "
                        "queueing is not supported in synchronous mode"
                    )

                links = _urls(data)
                if not links:
                    summary = _snippet(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                    raise RuntimeError(f"the Comfy Router JSON result contained no output URL: {summary}")

                result_data = {"_urls": links}
            elif resp.status_code >= 400:
                raise RuntimeError(_response_error(resp))
            else:
                raise RuntimeError(f"unexpected Comfy Router response: HTTP {resp.status_code}")
        elif resp.status_code == 403:
            # 403 on queue - check if it's not_enabled (terminal) or other (fallback)
            error_type = resp.headers.get("X-Comfy-Error-Type", "").strip()
            if error_type == "not_enabled":
                raise RuntimeError(_response_error(resp))
            # Other 403 errors fall back to sync
            try:
                resp = await client.post(sync_url, json=body, headers=headers)
            except httpx.TimeoutException:
                raise
            except httpx.HTTPError as exc:
                raise RuntimeError(
                    f"cannot reach the Comfy Router at {_shown_addr(sync_url)}: {type(exc).__name__}"
                ) from exc

            if resp.status_code == 200:
                content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != _JSON_CONTENT_TYPE:
                    if not resp.content:
                        raise RuntimeError("the Comfy Router returned an empty binary result")
                    return [resp.content]

                try:
                    data = resp.json()
                except ValueError:
                    raise RuntimeError(
                        "the Comfy Router declared JSON but returned invalid JSON: "
                        + _snippet(resp.text)
                    ) from None

                queued = _non_terminal_job(data)
                if queued is not None:
                    job_id, status = queued
                    raise RuntimeError(
                        f"the Comfy Router returned queued job {job_id!r} with status {status!r}; "
                        "queueing is not supported in synchronous mode"
                    )

                links = _urls(data)
                if not links:
                    summary = _snippet(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                    raise RuntimeError(f"the Comfy Router JSON result contained no output URL: {summary}")

                result_data = {"_urls": links}
            elif resp.status_code >= 400:
                raise RuntimeError(_response_error(resp))
            else:
                raise RuntimeError(f"unexpected Comfy Router response: HTTP {resp.status_code}")

        elif resp.status_code >= 400:
            raise RuntimeError(_response_error(resp))
        else:
            raise RuntimeError(f"unexpected Comfy Router response: HTTP {resp.status_code}")

    # Download results
    if "_binary" in result_data:
        return [result_data["_binary"]]

    if "_urls" in result_data:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            return [await _download(client, link, base) for link in result_data["_urls"]]

    # For queue-collected results, extract URLs from the model's native output
    links = _extract_terminal_result(result_data)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        return [await _download(client, link, base) for link in links]