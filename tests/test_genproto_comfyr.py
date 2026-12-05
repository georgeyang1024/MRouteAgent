"""External behavior of the Comfy Router generation adapter."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from mrouteagent.genproto.comfy_router import generate


BINARY = b"\x00router-image-bytes\xff"


class FakeComfyRouter(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: bytes, content_type: str = "application/json", extra_headers: dict = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        server = self.server
        server.post_count += 1
        server.headers_seen.append(dict(self.headers))
        length = int(self.headers.get("content-length") or 0)
        body_bytes = self.rfile.read(length)
        server.bodies.append(json.loads(body_bytes) if body_bytes else {})

        # print(f"POST {self.path}")

        # Queue submit endpoint: /v2/models/{provider}/{model}/requests
        if "/requests" in self.path and self.path.endswith("/requests"):
            if server.queue_status:
                extra = {}
                if server.queue_error_type:
                    extra["X-Comfy-Error-Type"] = server.queue_error_type
                self._send(server.queue_status, server.queue_error_body, extra_headers=extra)
                return
            if server.queue_submit_response:
                self._send(201, json.dumps(server.queue_submit_response).encode())
                return
            self._send(201, json.dumps({
                "request_id": "test-req-123",
                "status": "IN_QUEUE",
                "queue_position": 0,
                "status_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/test-req-123/status",
                "response_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/test-req-123",
                "cancel_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/test-req-123/cancel",
            }).encode())
            return

        # Synchronous endpoint: /v2/models/{provider}/{model} (no /requests)
        if self.path.startswith("/v2/models/") and "/requests" not in self.path:
            if server.sync_status:
                extra = {}
                if server.sync_error_type:
                    extra["X-Comfy-Error-Type"] = server.sync_error_type
                self._send(server.sync_status, server.sync_error_body, extra_headers=extra)
                return
            if server.result_kind == "binary":
                self._send(200, BINARY, "application/octet-stream")
            elif server.result_kind == "url":
                # If custom_response is set, use it; otherwise use default single URL
                if server.custom_response:
                    self._send(200, json.dumps(server.custom_response).encode())
                else:
                    body = {"data": [{"url": f"http://127.0.0.1:{server.server_port}/result"}]}
                    self._send(200, json.dumps(body).encode())
            elif server.result_kind == "queued":
                body = {"id": "job-123", "status": "processing", "result": {"url": "http://example.com/img.png"}}
                self._send(200, json.dumps(body).encode())
            else:
                self._send(200, json.dumps(server.custom_response).encode())
            return

        self._send(404, b"not found", "text/plain")

    def do_GET(self):
        server = self.server
        server.get_count += 1
        # print(f"GET {self.path}")

        # Status polling endpoint: /v2/models/{provider}/{model}/requests/{request_id}/status
        if "/status" in self.path and "/requests/" in self.path:
            if server.status_poll_responses:
                resp = server.status_poll_responses.pop(0)
                self._send(200, json.dumps(resp).encode())
            else:
                self._send(200, json.dumps({
                    "request_id": "test-req-123",
                    "status": "COMPLETED",
                    "queue_position": 0,
                    "status_url": "",
                    "response_url": "",
                    "cancel_url": "",
                }).encode())
            return

        # Result collection endpoint: /v2/models/{provider}/{model}/requests/{request_id}
        if "/requests/" in self.path and "/status" not in self.path and "/cancel" not in self.path:
            if server.collect_responses:
                resp = server.collect_responses.pop(0)
                if isinstance(resp, tuple):
                    status, body = resp
                    self._send(status, json.dumps(body).encode())
                else:
                    self._send(200, json.dumps(resp).encode())
            else:
                # Default: return the model's native output
                self._send(200, json.dumps({"result": {"sample": f"http://127.0.0.1:{server.server_port}/result"}}).encode())
            return

        # Direct result file
        if self.path in ("/result", "/result1", "/result2"):
            self._send(200, BINARY, "image/png")
        else:
            self._send(404, b"not found", "text/plain")

    def do_PUT(self):
        if "/cancel" in self.path:
            self._send(202, json.dumps({"status": "CANCELLATION_REQUESTED"}).encode())
        else:
            self._send(404, b"not found", "text/plain")


@pytest.fixture
def server():
    instance = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfyRouter)
    instance.post_count = 0
    instance.get_count = 0
    instance.headers_seen = []
    instance.bodies = []
    # Queue endpoint config
    instance.queue_status = 0
    instance.queue_error_type = ""
    instance.queue_error_body = b'{"error":"rate limited"}'
    instance.queue_submit_response = None
    # Sync endpoint config
    instance.sync_status = 0
    instance.sync_error_type = ""
    instance.sync_error_body = b'{"error":"rate limited"}'
    instance.result_kind = "binary"
    instance.custom_response = {}
    # Queue polling/collection
    instance.status_poll_responses = []
    instance.collect_responses = []
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.server_close()
    thread.join(timeout=5)


def card(server, **values):
    result = {
        "base_url": f"http://127.0.0.1:{server.server_port}",
        "api_key": "router-test-key",
        "model": "provider/model",
        "body_template": '{"prompt":"{{prompt}}","image":"{{image}}"}',
    }
    result.update(values)
    return result


@pytest.mark.asyncio
async def test_binary_result_is_returned_as_bytes_and_auth_and_template_are_sent(server):
    # Queue returns 404 to trigger sync fallback
    server.queue_status = 404
    # Sync returns binary directly
    server.result_kind = "binary"

    result = await generate(card(server), "a cat", b"reference", 5)

    assert result == [BINARY]
    assert server.post_count == 2  # queue + sync
    # The sync request should have the auth and body
    assert server.headers_seen[1]["X-API-Key"] == "router-test-key"
    assert server.bodies[1] == {"prompt": "a cat", "image": "cmVmZXJlbmNl"}


@pytest.mark.asyncio
async def test_json_url_result_is_downloaded(server):
    server.queue_status = 404
    server.result_kind = "url"

    result = await generate(card(server), "a cat", None, 5)

    assert result == [BINARY]
    assert server.post_count == 2


@pytest.mark.asyncio
async def test_invalid_template_is_configuration_error_without_post(server):
    with pytest.raises(RuntimeError, match="body_template.*valid JSON"):
        await generate(card(server, body_template='{"prompt":"{{prompt}}"'), "p", None, 5)

    assert server.post_count == 0


@pytest.mark.asyncio
async def test_template_without_prompt_is_configuration_error_without_post(server):
    with pytest.raises(RuntimeError, match=r"body_template.*\{\{prompt\}\}"):
        await generate(card(server, body_template='{"image":"{{image}}"}'), "p", None, 5)

    assert server.post_count == 0


@pytest.mark.asyncio
async def test_model_without_slash_is_configuration_error_without_post(server):
    with pytest.raises(RuntimeError, match="provider/model"):
        await generate(card(server, model="model-only"), "p", None, 5)

    assert server.post_count == 0


@pytest.mark.asyncio
async def test_429_on_queue_is_preserved(server):
    server.queue_status = 429
    server.queue_error_type = "rate_limit"
    server.queue_error_body = b"provider says slow down"

    with pytest.raises(RuntimeError, match=r"429.*rate_limit.*provider says slow down"):
        await generate(card(server), "p", None, 5)

    assert server.post_count == 1


@pytest.mark.asyncio
async def test_queue_submit_then_poll_and_collect(server):
    """Test the full queue flow: submit -> poll status -> collect result."""
    server.queue_submit_response = {
        "request_id": "req-456",
        "status": "IN_QUEUE",
        "queue_position": 2,
        "status_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-456/status",
        "response_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-456",
        "cancel_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-456/cancel",
    }
    server.status_poll_responses = [
        {"request_id": "req-456", "status": "IN_QUEUE", "queue_position": 2},
        {"request_id": "req-456", "status": "IN_PROGRESS", "queue_position": 0},
        {"request_id": "req-456", "status": "COMPLETED", "queue_position": 0},
    ]
    server.collect_responses = [
        {"result": {"sample": f"http://127.0.0.1:{server.server_port}/result"}}
    ]

    result = await generate(card(server), "a cat", None, 10)

    assert result == [BINARY]
    assert server.post_count == 1  # queue submit
    assert server.get_count >= 3  # status polls + result collect


@pytest.mark.asyncio
async def test_queue_submit_with_error_type_in_completed_status(server):
    """Test that error_type in COMPLETED status raises an error."""
    server.queue_submit_response = {
        "request_id": "req-err",
        "status": "IN_QUEUE",
        "queue_position": 0,
        "status_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-err/status",
        "response_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-err",
        "cancel_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-err/cancel",
    }
    server.status_poll_responses = [
        {"request_id": "req-err", "status": "COMPLETED", "error_type": "content_policy_violation", "queue_position": 0},
    ]

    with pytest.raises(RuntimeError, match="content_policy_violation"):
        await generate(card(server), "bad prompt", None, 10)


@pytest.mark.asyncio
async def test_queue_collect_returns_202_then_200(server):
    """Test that collect endpoint returns 202 while processing, then 200 with result."""
    server.queue_submit_response = {
        "request_id": "req-202",
        "status": "IN_QUEUE",
        "queue_position": 0,
        "status_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-202/status",
        "response_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-202",
        "cancel_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-202/cancel",
    }
    server.status_poll_responses = [
        {"request_id": "req-202", "status": "COMPLETED", "queue_position": 0},
    ]
    # First collect returns 202, second returns 200 with result
    server.collect_responses = [
        (202, {"request_id": "req-202", "status": "IN_PROGRESS"}),
        {"result": {"sample": f"http://127.0.0.1:{server.server_port}/result"}},
    ]

    result = await generate(card(server), "a cat", None, 10)
    assert result == [BINARY]


@pytest.mark.asyncio
async def test_sync_endpoint_legacy_queued_response_raises(server):
    """Test that legacy sync endpoint returning a queued job raises (not supported)."""
    server.queue_status = 404
    server.result_kind = "queued"

    with pytest.raises(RuntimeError, match="queueing is not supported in synchronous mode"):
        await generate(card(server), "a cat", None, 5)

    assert server.post_count == 2


@pytest.mark.asyncio
async def test_queue_submit_403_not_enabled_is_terminal(server):
    """Test that 403 not_enabled on queue submit is terminal (not fallback)."""
    server.queue_status = 403
    server.queue_error_type = "not_enabled"
    server.queue_error_body = b"queue not enabled for this key"

    with pytest.raises(RuntimeError, match=r"403.*not_enabled.*queue not enabled"):
        await generate(card(server), "a cat", None, 5)

    assert server.post_count == 1  # No fallback for not_enabled


@pytest.mark.asyncio
async def test_queue_submit_402_insufficient_credits(server):
    """Test that 402 insufficient_credits on queue submit is raised."""
    server.queue_status = 402
    server.queue_error_type = "insufficient_credits"
    server.queue_error_body = b"add credits"

    with pytest.raises(RuntimeError, match=r"402.*insufficient_credits.*add credits"):
        await generate(card(server), "a cat", None, 5)


@pytest.mark.asyncio
async def test_queue_submit_404_model_not_found(server):
    """Test that 404 model_not_found on queue submit is raised."""
    server.queue_status = 404
    server.queue_error_type = "model_not_found"
    server.queue_error_body = b"no such model"

    with pytest.raises(RuntimeError, match=r"404.*model_not_found.*no such model"):
        await generate(card(server), "a cat", None, 5)


@pytest.mark.asyncio
async def test_multiple_output_urls_are_all_downloaded(server):
    """Test that multiple URLs in result are all downloaded."""
    server.queue_status = 404
    server.result_kind = "url"  # Use 'url' kind which returns data with URLs
    server.custom_response = {
        "data": [
            {"url": f"http://127.0.0.1:{server.server_port}/result1"},
            {"url": f"http://127.0.0.1:{server.server_port}/result2"},
        ]
    }

    result = await generate(card(server), "a cat", None, 5)
    assert len(result) == 2
    assert result == [BINARY, BINARY]


@pytest.mark.asyncio
async def test_deadline_exceeded_during_queue_poll(server):
    """Test that deadline is enforced during queue polling."""
    server.queue_submit_response = {
        "request_id": "req-timeout",
        "status": "IN_QUEUE",
        "queue_position": 1,
        "status_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-timeout/status",
        "response_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-timeout",
        "cancel_url": f"http://127.0.0.1:{server.server_port}/v2/models/provider/model/requests/req-timeout/cancel",
    }
    # Always return IN_QUEUE - should eventually timeout
    server.status_poll_responses = [
        {"request_id": "req-timeout", "status": "IN_QUEUE", "queue_position": 1},
    ] * 100  # Many polls

    with pytest.raises(RuntimeError, match="deadline exceeded"):
        await generate(card(server), "a cat", None, 0.5)  # Very short deadline


@pytest.mark.asyncio
async def test_queue_submit_404_fallback_to_sync(server):
    """Test that 404 on queue falls back to synchronous endpoint."""
    server.queue_status = 404
    server.result_kind = "binary"

    result = await generate(card(server), "a cat", None, 5)

    assert result == [BINARY]
    assert server.post_count == 2  # Queue + sync


@pytest.mark.asyncio
async def test_queue_submit_403_not_enabled_no_fallback(server):
    """Test that 403 not_enabled on queue does NOT fall back to sync."""
    server.queue_status = 403
    server.queue_error_type = "not_enabled"
    server.queue_error_body = b"queue not enabled"

    with pytest.raises(RuntimeError, match=r"403.*not_enabled"):
        await generate(card(server), "a cat", None, 5)

    assert server.post_count == 1  # Only queue, no fallback


@pytest.mark.asyncio
async def test_sync_endpoint_returns_json_with_nested_result_url(server):
    """Test sync endpoint with nested result.url structure."""
    server.queue_status = 404
    server.custom_response = {
        "result": {
            "sample": f"http://127.0.0.1:{server.server_port}/result"
        }
    }

    result = await generate(card(server), "a cat", None, 5)
    assert result == [BINARY]
    assert server.post_count == 2


@pytest.mark.asyncio
async def test_queue_submit_403_other_error_fallbacks_to_sync(server):
    """Test that 403 with error_type != not_enabled falls back to sync."""
    server.queue_status = 403
    server.queue_error_type = "some_other_error"
    server.queue_error_body = b"other error"
    server.result_kind = "binary"

    result = await generate(card(server), "a cat", None, 5)
    assert result == [BINARY]
    assert server.post_count == 2


@pytest.mark.asyncio
async def test_429_on_sync_endpoint_preserves_error(server):
    """Test that 429 on sync endpoint (after queue fallback) is preserved."""
    server.queue_status = 404
    server.sync_status = 429
    server.sync_error_type = "rate_limit"
    server.sync_error_body = b"sync rate limited"

    with pytest.raises(RuntimeError, match=r"429.*rate_limit.*sync rate limited"):
        await generate(card(server), "p", None, 5)

    assert server.post_count == 2