"""Images in the editor, headless (ADR 0053): pasting a path or an empty
paste, Alt+V, the [图片 #n] tokens, sending and the /image switch. The
service is a fake object; no terminal and no server needed."""

import asyncio
import io

import httpx
import pytest

pytest.importorskip("PIL")
pytest.importorskip("textual")
from PIL import Image  # noqa: E402
from textual import events  # noqa: E402

from mrouteagent_tui import app as app_module  # noqa: E402
from mrouteagent_tui.app import ChatApp, Editor  # noqa: E402


def png(size=(40, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, format="PNG")
    return out.getvalue()


class FakeService:
    """What ChatApp asks of the service, recorded."""

    def __init__(self, vision=False, refuse=None):
        self.vision = vision
        self.refuse = refuse  # a detail to answer the next message with, as HTTP 400
        self.uploads: list[dict] = []
        self.sent: list[dict] = []

    def _detail(self):
        return {"id": "s1", "cwd": "/w", "options": {"vision": self.vision}, "tasks": []}

    async def meta(self):
        return {"version": "test"}

    async def create_session(self, cwd, title=""):
        return self._detail()

    async def session(self, session_id):
        return self._detail()

    async def stream(self, session_id, after=0):
        await asyncio.Event().wait()  # no events; lives until the app closes
        yield {}

    async def activity(self, session_id):
        return {"items": [], "count": 0}

    async def skills(self, session_id):
        return []

    async def upload_image(self, data, filename, mime):
        img = Image.open(io.BytesIO(data))
        self.uploads.append({"filename": filename, "mime": mime, "size": img.size})
        return {"id": f"{len(self.uploads):016x}.png", "mime": mime, "width": img.size[0],
                "height": img.size[1], "bytes": len(data)}

    async def interject(self, session_id, text, caller="tui", attachments=None):
        if self.refuse:
            request = httpx.Request("POST", "http://x/api/sessions/s1/messages")
            response = httpx.Response(400, json={"detail": self.refuse}, request=request)
            raise httpx.HTTPStatusError("400", request=request, response=response)
        self.sent.append({"text": text, "attachments": list(attachments or [])})
        return {"task_id": f"t{len(self.sent)}", "waiting": False}

    async def set_vision(self, session_id, on):
        self.vision = on

    async def aclose(self):
        pass


async def started(app, pilot):
    for _ in range(100):
        if app.session_id:
            break
        await pilot.pause(0.02)
    assert app.session_id
    notes: list[str] = []
    app.notify = lambda message, **kw: notes.append(message)
    return app.query_one("#editor", Editor), notes


async def settle(app, pilot):
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def system_lines(app):
    return [b["text"] for b in app.view.blocks if b["kind"] == "system"]


async def test_image_paths_become_tokens_and_go_out_with_the_text(tmp_path):
    first, second = tmp_path / "a.png", tmp_path / "big shot.png"
    first.write_bytes(png())
    second.write_bytes(png((2400, 1600)))
    svc = FakeService(vision=True)
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        assert "图片 开" in str(app.query_one("#statusbar").content)

        app.post_message(events.Paste(str(first)))
        await settle(app, pilot)
        app.post_message(events.Paste(f"'{second}'"))  # dragged: quoted
        await settle(app, pilot)
        assert editor.text == "[图片 #1] [图片 #2] "
        assert [u["size"] for u in svc.uploads] == [(40, 30), (1200, 800)]  # shrunk before upload
        assert any("已添加图片 #2（1200×800" in n for n in notes)

        await pilot.press("enter")  # images without text
        assert "发图必须配文字" in system_lines(app)
        assert svc.sent == [] and editor.text == "[图片 #1] [图片 #2] "  # the draft stays

        await pilot.press(*"diff")
        await pilot.press("enter")
        assert svc.sent == [{"text": "diff", "attachments": ["0000000000000001.png", "0000000000000002.png"]}]
        assert editor.text == ""
        user = app.view.blocks[[b["kind"] for b in app.view.blocks].index("user")]
        assert [i["id"] for i in user["images"]] == ["0000000000000001.png", "0000000000000002.png"]
        shown = str(app.query_one(".user").content)
        assert shown == "diff\n[图片 #1 40×30]\n[图片 #2 1200×800]"

        # a new message numbers its images from 1 again
        app.post_message(events.Paste(str(first)))
        await settle(app, pilot)
        assert editor.text == "[图片 #1] "


async def test_backspace_removes_a_token_and_its_image(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: png())
    svc = FakeService(vision=True)
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        await pilot.press("alt+v")
        await settle(app, pilot)
        app.post_message(events.Paste(""))  # the terminal had no text to paste: read the image
        await settle(app, pilot)
        assert editor.text == "[图片 #1] [图片 #2] "
        await pilot.press("backspace")  # the space after #2
        await pilot.press("backspace")  # the token as a whole
        assert editor.text == "[图片 #1] "
        await pilot.press(*"what")
        await pilot.press("enter")
        assert svc.sent == [{"text": "what", "attachments": ["0000000000000001.png"]}]


async def test_at_most_five_images(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: png())
    app = ChatApp("http://x", str(tmp_path), service=FakeService(vision=True))
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        for _ in range(6):
            await pilot.press("alt+v")
            await settle(app, pilot)
        assert editor.text.count("[图片 #") == 5
        assert "每条消息最多 5 张图片" in notes


async def test_with_the_switch_off_nothing_is_attached(tmp_path, monkeypatch):
    image = tmp_path / "a.png"
    image.write_bytes(png())
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: pytest.fail("must not read the clipboard"))
    svc = FakeService(vision=False)
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        assert "图片 关" in str(app.query_one("#statusbar").content)
        await pilot.press("alt+v")
        app.post_message(events.Paste(""))
        app.post_message(events.Paste(str(image)))
        await settle(app, pilot)
        assert editor.text == str(image)  # the path stays text, as before images existed
        assert svc.uploads == []
        assert all("/image on" in n for n in notes) and len(notes) == 3

        editor.load_text("/image on")
        await pilot.press("enter")
        assert svc.vision is True and app.view.vision is True
        assert "图片 开" in str(app.query_one("#statusbar").content)
        editor.load_text("/image")
        await pilot.press("enter")
        assert system_lines(app)[-1].startswith("图片：开")
        editor.load_text("/image off")
        await pilot.press("enter")
        assert svc.vision is False and "图片 关" in str(app.query_one("#statusbar").content)


async def test_a_non_image_drag_is_introduced_as_a_file_path(tmp_path):
    """Spec 0103: a dragged file or folder that is no image stays path text,
    with an information notice when the whole paste names existing paths."""
    doc = tmp_path / "notes.txt"
    doc.write_text("x")
    image = tmp_path / "a.png"
    image.write_bytes(png())
    folder = tmp_path / "a folder"
    folder.mkdir()
    app = ChatApp("http://x", str(tmp_path), service=FakeService(vision=True))
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)

        app.post_message(events.Paste(f"{doc} '{folder}'"))  # a file and a folder dropped together
        await settle(app, pilot)
        assert editor.text == f"{doc} '{folder}'"  # the paths are inserted as text, unstructured
        assert notes == ["已按文件路径引入"]

        notes.clear()
        app.post_message(events.Paste("hello world"))  # ordinary text: no notice
        await settle(app, pilot)
        assert editor.text == f"{doc} '{folder}'hello world"
        app.post_message(events.Paste(f"{doc} {tmp_path / 'missing.txt'}"))  # a missing path: no notice
        await settle(app, pilot)
        assert notes == []
        assert "missing.txt" in editor.text

        # an image drag with the switch on still goes out as an attachment, with no such notice
        notes.clear()
        editor.load_text("")
        app.post_message(events.Paste(str(image)))
        await settle(app, pilot)
        assert editor.text == "[图片 #1] "  # the image branch is untouched
        assert not any("已按文件路径引入" in n for n in notes)


async def test_an_image_drag_with_the_switch_off_says_it_is_a_file_path(tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(png())
    svc = FakeService(vision=False)
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        app.post_message(events.Paste(str(image)))
        await settle(app, pilot)
        assert editor.text == str(image)  # the path stays text
        assert svc.uploads == []
        assert any("已按文件路径引入" in n and "/image on" in n for n in notes)


async def test_a_refusal_keeps_the_draft(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: png())
    svc = FakeService(vision=True, refuse="the pinned model p/m does not take images")
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        await pilot.press("alt+v")
        await settle(app, pilot)
        await pilot.press(*"hi")
        await pilot.press("enter")
        assert "发送失败：HTTP 400：the pinned model p/m does not take images" in system_lines(app)
        assert editor.text == "[图片 #1] hi"

        editor.load_text("/compact [图片 #1]")
        await pilot.press("enter")
        assert "不能带图片" in system_lines(app)[-1] and editor.text == "/compact [图片 #1]"


async def test_an_empty_clipboard_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: None)
    monkeypatch.setattr(app_module, "can_read_image", lambda: True)
    app = ChatApp("http://x", str(tmp_path), service=FakeService(vision=True))
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        await pilot.press("alt+v")
        await settle(app, pilot)
        assert notes == ["剪贴板里没有图片"] and editor.text == ""
        await pilot.press("ctrl+v")  # the terminal let Ctrl+V through and the app has copied nothing
        await settle(app, pilot)
        assert notes == ["剪贴板里没有图片"] * 2 and editor.text == ""
        app.post_message(events.Paste("\n"))  # whitespace and no image: inserted after all
        await settle(app, pilot)
        assert editor.text == "\n"


async def test_an_upload_refusal_attaches_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "read_clipboard_image", lambda: png())
    svc = FakeService(vision=True)

    async def refuse(data, filename, mime):
        request = httpx.Request("POST", "http://x/api/attachments")
        response = httpx.Response(413, json={"detail": "image too large"}, request=request)
        raise httpx.HTTPStatusError("413", request=request, response=response)

    svc.upload_image = refuse
    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        editor, notes = await started(app, pilot)
        await pilot.press("alt+v")
        await settle(app, pilot)
        assert editor.text == "" and notes == ["剪贴板图片上传失败：HTTP 413：image too large"]


async def test_a_turn_from_the_panel_shows_its_images(tmp_path):
    """A task fetched alone has only the ids of its images; their sizes come
    from the session detail."""
    svc = FakeService(vision=True)

    async def task(task_id):
        return {"id": task_id, "instruction": "面板发的", "mode": "chat", "attachments": '["a.png", "b.png"]'}

    async def session(session_id):
        return {**svc._detail(), "tasks": [{"id": "tp", "attachments": [
            {"id": "a.png", "mime": "image/png", "width": 640, "height": 480, "missing": False},
            {"id": "b.png", "mime": "", "width": 0, "height": 0, "missing": True}]}]}

    app = ChatApp("http://x", str(tmp_path), service=svc)
    async with app.run_test() as pilot:
        await started(app, pilot)
        svc.task, svc.session = task, session
        await app._handle_event({"id": 1, "task_id": "tp", "type": "status", "data": {"status": "queued"}})
        await pilot.pause()
        assert str(app.query_one(".user").content) == "面板发的\n[图片 #1 640×480]\n[图片 #2 已不存在]"
