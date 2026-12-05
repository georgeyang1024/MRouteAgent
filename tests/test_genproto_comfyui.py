"""The ComfyUI adapter against a small real HTTP server, not mocked methods."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from mrouteagent.genproto.comfyui import generate


class FakeComfyUI(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status, body, content_type="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length)
        if self.path == "/upload/image":
            self.server.uploads.append((dict(self.headers), body))
            self._send(200, {"name": "uploaded.png", "subfolder": "refs", "type": "input"})
            return
        if self.path == "/prompt":
            self.server.prompts.append(json.loads(body))
            if self.server.validation_error:
                self._send(200, self.server.validation_error)
                return
            self._send(200, {"prompt_id": "prompt-1", "number": 1})
            return
        self._send(404, "not found", "text/plain")

    def do_GET(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/history/prompt-1":
            self.server.history_calls += 1
            if self.server.history_delay:
                time.sleep(self.server.history_delay)
            if self.server.history_calls < self.server.ready_after:
                self._send(200, {})
            else:
                self._send(200, {"prompt-1": {"outputs": self.server.outputs}})
            return
        if parsed.path == "/view":
            query = parse_qs(parsed.query)
            self.server.views.append(query)
            filename = query.get("filename", [""])[0]
            self._send(200, self.server.files[filename], "application/octet-stream")
            return
        self._send(404, "not found", "text/plain")


@pytest.fixture
def comfy():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeComfyUI)
    server.prompts = []
    server.uploads = []
    server.views = []
    server.history_calls = 0
    server.ready_after = 2
    server.history_delay = 0
    server.validation_error = None
    server.outputs = {
        "node": {
            "images": [{"filename": "one.png", "subfolder": "", "type": "output"},
                       {"filename": "two.png", "subfolder": "clips", "type": "output"}],
        }
    }
    server.files = {"one.png": b"first", "two.png": b"second"}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def service(server, template):
    return {
        "base_url": f"http://127.0.0.1:{server.server_port}",
        "workflow_template": template,
        "api_key": "",
    }


@pytest.mark.asyncio
async def test_submit_poll_and_download_all_outputs_in_order(comfy):
    template = '{"1":{"inputs":{"text":"{{prompt}}"}}}'
    result = await generate(service(comfy, template), "a cat", None, 5)

    assert result == [b"first", b"second"]
    assert comfy.history_calls == 2
    assert len(comfy.views) == 2
    assert comfy.views[0]["filename"] == ["one.png"]
    assert comfy.views[1]["filename"] == ["two.png"]
    assert comfy.views[1]["subfolder"] == ["clips"]
    assert comfy.prompts[0]["prompt"]["1"]["inputs"]["text"] == "a cat"
    assert "client_id" in comfy.prompts[0]


@pytest.mark.asyncio
async def test_video_outputs_are_downloaded_in_server_order(comfy):
    comfy.outputs = {
        "node": {
            "gifs": [{"filename": "clip.gif", "subfolder": "videos", "type": "output"}],
            "videos": [{"filename": "clip.mp4", "subfolder": "videos", "type": "output"}],
        }
    }
    comfy.files = {"clip.gif": b"gif-bytes", "clip.mp4": b"video-bytes"}

    result = await generate(service(comfy, '{"1":{"text":"{{prompt}}"}}'), "a cat", None, 5)

    assert result == [b"gif-bytes", b"video-bytes"]
    assert [view["filename"] for view in comfy.views] == [["clip.gif"], ["clip.mp4"]]


@pytest.mark.asyncio
async def test_reference_is_uploaded_before_it_is_put_in_the_workflow(comfy):
    template = '{"1":{"inputs":{"text":"{{prompt}}","image":"{{image}}"}}}'
    result = await generate(service(comfy, template), "a cat", b"reference-bytes", 5)

    assert result == [b"first", b"second"]
    assert len(comfy.uploads) == 1
    assert b"reference-bytes" in comfy.uploads[0][1]
    assert comfy.prompts[0]["prompt"]["1"]["inputs"]["image"] == "refs/uploaded.png"


@pytest.mark.asyncio
async def test_duration_and_image_placeholders_render_alongside_prompt(comfy):
    template = ('{"1":{"inputs":{"text":"{{prompt}}","image":"{{image}}",'
                '"duration":{{duration}}}}}')
    result = await generate(service(comfy, template), "a cat", b"reference-bytes", 5, 12)

    assert result == [b"first", b"second"]
    assert comfy.prompts[0]["prompt"]["1"]["inputs"] == {
        "text": "a cat", "image": "refs/uploaded.png", "duration": 12,
    }


@pytest.mark.asyncio
async def test_default_duration_renders_as_five_seconds(comfy):
    template = '{"1":{"inputs":{"text":"{{prompt}}","seconds":"{{duration}}"}}}'
    await generate(service(comfy, template), "a cat", None, 5)

    assert comfy.prompts[0]["prompt"]["1"]["inputs"]["seconds"] == "5"


@pytest.mark.asyncio
async def test_invalid_workflow_json_is_readable(comfy):
    with pytest.raises(RuntimeError, match="工作流模板不是合法 JSON"):
        await generate(service(comfy, '{"1":{"text":"{{prompt}}"}'), "cat", None, 5)
    assert comfy.prompts == []


@pytest.mark.asyncio
async def test_workflow_without_prompt_placeholder_is_rejected(comfy):
    with pytest.raises(RuntimeError, match=r"工作流模板.*\{\{prompt\}\}"):
        await generate(service(comfy, '{"1":{"text":"fixed"}}'), "cat", None, 5)
    assert comfy.prompts == []


@pytest.mark.asyncio
async def test_node_errors_expose_the_service_response_verbatim(comfy):
    raw = '{"error":"bad workflow","node_errors":{"7":{"errors":["missing input"]}}}'
    comfy.validation_error = raw

    with pytest.raises(RuntimeError) as caught:
        await generate(service(comfy, '{"1":{"text":"{{prompt}}"}}'), "cat", None, 5)
    assert raw in str(caught.value)


@pytest.mark.asyncio
async def test_deadline_times_out_history_polling(comfy):
    comfy.history_delay = 1
    with pytest.raises(asyncio.TimeoutError):
        await generate(service(comfy, '{"1":{"text":"{{prompt}}"}}'), "cat", None, 0.05)
