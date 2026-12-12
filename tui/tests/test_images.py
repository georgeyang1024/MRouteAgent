"""Images in the TUI (ADR 0053), the pure parts: shrinking, pasted paths, the
[图片 #n] tokens, reading the clipboard, the client calls and the rendering.
No terminal and no server needed."""

import asyncio
import base64
import io
import json
import subprocess

import httpx
import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from mrouteagent_tui import clipboard  # noqa: E402
from mrouteagent_tui.client import Service  # noqa: E402
from mrouteagent_tui.images import (ImageRefused, draft_message, fit_size, local_path,  # noqa: E402
                                next_number, pasted_file_paths, pasted_image_paths, placeholder,
                                prepare_image, present_numbers, read_image_file, token_after,
                                token_before)
from mrouteagent_tui.view import (SessionView, attachment_list, image_line, tool_title,  # noqa: E402
                              user_display)


def encode(img, fmt, **kw) -> bytes:
    out = io.BytesIO()
    img.save(out, format=fmt, **kw)
    return out.getvalue()


def noise(size, mode="RGB") -> Image.Image:
    """Random pixels: they do not compress, so the PNG comes out large."""
    import os
    channels = len(mode)
    return Image.frombytes(mode, size, os.urandom(size[0] * size[1] * channels))


def decoded(prepared):
    return Image.open(io.BytesIO(prepared.data))


# -- shrinking --------------------------------------------------------------------

def test_fit_size_keeps_the_ratio_and_never_enlarges():
    assert fit_size(2400, 1200) == (1200, 600)
    assert fit_size(1200, 3000) == (480, 1200)
    assert fit_size(800, 600) == (800, 600)  # small enough: as it is
    assert fit_size(1200, 1200) == (1200, 1200)
    assert fit_size(10000, 3) == (1200, 1)  # never below one pixel


def test_a_small_png_stays_png_at_its_size():
    prepared = prepare_image(encode(Image.new("RGBA", (300, 200), (10, 20, 30, 128)), "PNG"))
    assert prepared.mime == "image/png" and (prepared.width, prepared.height) == (300, 200)
    img = decoded(prepared)
    assert img.format == "PNG" and img.size == (300, 200) and img.mode == "RGBA"  # transparency kept
    assert prepared.filename == "image.png"


def test_a_large_image_is_shrunk_to_1200_without_cropping():
    prepared = prepare_image(encode(Image.new("RGB", (3000, 1500), "red"), "PNG"))
    assert (prepared.width, prepared.height) == (1200, 600)
    assert decoded(prepared).size == (1200, 600)


def test_a_png_over_1mb_goes_out_as_jpeg_flattened_on_white():
    prepared = prepare_image(encode(noise((1100, 1100)), "PNG"))
    assert prepared.mime == "image/jpeg" and prepared.filename == "image.jpg"
    assert decoded(prepared).format == "JPEG" and decoded(prepared).size == (1100, 1100)

    # transparency on a large noisy RGBA image: alpha flattened on white
    rgba = noise((1100, 1100), "RGBA")
    alpha = Image.new("L", rgba.size, 255)
    alpha.paste(0, (0, 0, 100, 100))  # a transparent corner
    rgba.putalpha(alpha)
    prepared = prepare_image(encode(rgba, "PNG"))
    flat = decoded(prepared)
    assert prepared.mime == "image/jpeg" and flat.mode == "RGB"
    assert all(c > 240 for c in flat.getpixel((50, 50)))  # white where it was transparent


def test_gif_bmp_and_webp_come_out_as_png():
    frames = [Image.new("P", (40, 30), i) for i in (1, 2)]
    gif = encode(frames[0], "GIF", save_all=True, append_images=frames[1:])
    for raw in (gif, encode(Image.new("RGB", (40, 30), "blue"), "BMP"),
                encode(Image.new("RGB", (40, 30), "green"), "WEBP")):
        prepared = prepare_image(raw)
        assert prepared.mime == "image/png" and (prepared.width, prepared.height) == (40, 30)
        assert decoded(prepared).format == "PNG"


def test_unsupported_images_are_refused_with_a_reason():
    with pytest.raises(ImageRefused, match="SVG"):
        prepare_image(b'<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg"></svg>')
    with pytest.raises(ImageRefused, match="HEIC"):
        prepare_image(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic")
    with pytest.raises(ImageRefused, match="无法识别"):
        prepare_image(b"not an image at all")
    with pytest.raises(ImageRefused, match="TIFF"):
        prepare_image(encode(Image.new("RGB", (10, 10)), "TIFF"))


def test_read_image_file(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    assert read_image_file(str(tmp_path / "a.png")) == b"x"
    (tmp_path / "b.heic").write_bytes(b"x")
    with pytest.raises(ImageRefused, match="HEIC"):
        read_image_file(str(tmp_path / "b.heic"))
    with pytest.raises(ImageRefused, match="读不了"):
        read_image_file(str(tmp_path / "gone.png"))


# -- pasted paths -------------------------------------------------------------------

def test_local_path_forms():
    assert local_path("'/tmp/a b.png'") == "/tmp/a b.png"
    assert local_path('"/tmp/a.png"') == "/tmp/a.png"
    assert local_path("file:///tmp/a%20b.png") == "/tmp/a b.png"
    assert local_path(r"C:\Users\me\Pictures\a.png", wsl=True) == "/mnt/c/Users/me/Pictures/a.png"
    assert local_path(r"\\wsl.localhost\Ubuntu\home\me\a.png", wsl=True) == "/home/me/a.png"
    assert local_path("file:///C:/Users/me/a.png", wsl=True) == "/mnt/c/Users/me/a.png"
    assert local_path(r"C:\x.png") == r"C:\x.png"  # not WSL: left as it is


def test_pasted_image_paths(tmp_path):
    one, two = tmp_path / "one.png", tmp_path / "my shot.JPG"
    one.write_bytes(b"x")
    two.write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    assert pasted_image_paths(str(one)) == [str(one)]
    assert pasted_image_paths(f"  '{two}'  ") == [str(two)]  # quoted, as GNOME Terminal drops it
    assert pasted_image_paths(str(two).replace(" ", "\\ ")) == [str(two)]  # escaped, as macOS does
    assert pasted_image_paths(f"file://{str(two).replace(' ', '%20')}") == [str(two)]
    assert pasted_image_paths(f"{one} '{two}'") == [str(one), str(two)]  # several files dropped
    # ordinary text stays text
    assert pasted_image_paths(f"look at {one}") == []
    assert pasted_image_paths(str(tmp_path / "notes.txt")) == []
    assert pasted_image_paths(str(tmp_path / "missing.png")) == []
    assert pasted_image_paths(f"{one}\n{one}") == []
    assert pasted_image_paths("") == []
    # a Windows path under WSL; existence checked on the mapped path
    seen = []
    exists = lambda p: seen.append(p) or True  # noqa: E731
    assert pasted_image_paths(r'"C:\Users\me\a b.png"', wsl=True, exists=exists) == ["/mnt/c/Users/me/a b.png"]


def test_pasted_file_paths(tmp_path):
    one, two = tmp_path / "notes.txt", tmp_path / "my shot.md"
    one.write_text("x")
    two.write_text("x")
    folder = tmp_path / "a folder"
    folder.mkdir()
    assert pasted_file_paths(str(one)) == [str(one)]  # a dragged non-image file
    assert pasted_file_paths(str(folder)) == [str(folder)]  # a folder counts too
    assert pasted_file_paths(f"'{two}'") == [str(two)]  # quoted, as GNOME Terminal drops it
    assert pasted_file_paths(str(two).replace(" ", "\\ ")) == [str(two)]  # escaped, as macOS does
    assert pasted_file_paths(f"{one} '{folder}'") == [str(one), str(folder)]
    assert pasted_file_paths(f"file://{str(two).replace(' ', '%20')}") == [str(two)]
    # ordinary text, or a paste naming something missing, stays unrecognised
    assert pasted_file_paths(f"look at {one}") == []
    assert pasted_file_paths(str(tmp_path / "missing.txt")) == []
    assert pasted_file_paths(f"{one} {tmp_path / 'missing.txt'}") == []
    assert pasted_file_paths("hello world") == []
    assert pasted_file_paths(f"{one}\n{one}") == []
    assert pasted_file_paths("") == [] and pasted_file_paths("   ") == []
    # a Windows path under WSL; existence checked on the mapped path
    seen = []
    exists = lambda p: seen.append(p) or True  # noqa: E731
    assert pasted_file_paths(r'"C:\Users\me\a b.txt"', wsl=True, exists=exists) == ["/mnt/c/Users/me/a b.txt"]


# -- the draft's tokens ----------------------------------------------------------------

def test_draft_message_takes_the_tokens_out():
    images = {1: {"id": "a.png"}, 2: {"id": "b.png"}, 3: {"id": "c.png"}}
    text, sent = draft_message("[图片 #2] [图片 #1] 这两张有什么不同？", images)
    assert text == "这两张有什么不同？"
    assert [i["id"] for i in sent] == ["b.png", "a.png"]  # in the order of the tokens
    # a deleted token drops its image; a token of no image stays as text
    text, sent = draft_message("看 [图片 #3] 和 [图片 #9]", images)
    assert text == "看 和 [图片 #9]" and [i["id"] for i in sent] == ["c.png"]
    # a token written twice sends its image once
    assert [i["id"] for i in draft_message("[图片 #1][图片 #1] x", images)[1]] == ["a.png"]
    assert draft_message("[图片 #1] ", images) == ("", [images[1]])
    assert draft_message("plain", {}) == ("plain", [])


def test_numbers_of_the_draft():
    known = {1: {}, 2: {}, 4: {}}
    assert present_numbers("[图片 #4] a [图片 #1] [图片 #7]", known) == [4, 1]
    assert next_number("[图片 #4] a [图片 #1]", known) == 5
    assert next_number("[图片 #1]", known) == 2  # #2 and #4 were deleted
    assert next_number("", known) == 1
    assert placeholder(3) == "[图片 #3]"


def test_a_token_is_deleted_whole():
    line = "看 [图片 #12] 这张"
    end = line.index("]") + 1
    assert token_before(line, end) == 2
    assert token_before(line, end - 1) is None
    assert token_after(line, 2) == end
    assert token_after(line, 3) is None


# -- reading the clipboard ----------------------------------------------------------------

def platform(monkeypatch, name, wsl=False, tools=(), env=None):
    monkeypatch.setattr(clipboard.sys, "platform", name)
    monkeypatch.setattr(clipboard, "in_wsl", lambda: wsl)
    monkeypatch.setattr(clipboard.shutil, "which", lambda tool: f"/bin/{tool}" if tool in tools else None)
    monkeypatch.setattr(clipboard.os.path, "exists", lambda p: False)
    for key in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(key, raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)


def test_image_command_per_platform(monkeypatch):
    platform(monkeypatch, "linux", wsl=True, tools=("powershell.exe",))
    command, output = clipboard.image_command("/tmp/x.png")
    assert command[0] == "/bin/powershell.exe" and "-STA" in command and output == "base64"
    assert "-EncodedCommand" not in command  # security policies commonly refuse it
    script = command[command.index("-Command") + 1]
    assert "[Windows.Forms.Clipboard]::GetImage()" in script and "ToBase64String" in script
    assert '"' not in script and "\n" not in script  # survives WSL's and Windows' argument quoting

    platform(monkeypatch, "win32", tools=("powershell",))
    assert clipboard.image_command("x")[0][0] == "/bin/powershell"
    platform(monkeypatch, "win32")
    assert clipboard.image_command("x") is None and clipboard.can_read_image() is False

    platform(monkeypatch, "darwin", tools=("osascript",))
    command, output = clipboard.image_command('/tmp/a "b".png')
    assert command[0] == "osascript" and output == "file"
    assert any("«class PNGf»" in arg for arg in command)
    assert any('POSIX file "/tmp/a \\"b\\".png"' in arg for arg in command)

    platform(monkeypatch, "linux", tools=("wl-paste", "xclip"), env={"WAYLAND_DISPLAY": "wayland-0"})
    assert clipboard.image_command("x") == (["wl-paste", "--no-newline", "--type", "image/png"], "raw")
    platform(monkeypatch, "linux", tools=("xclip",), env={"DISPLAY": ":0"})
    assert clipboard.image_command("x") == (["xclip", "-selection", "clipboard", "-t", "image/png", "-o"], "raw")
    # WSL without Windows interop falls back to WSLg's Linux clipboard
    platform(monkeypatch, "linux", wsl=True, tools=("wl-paste",), env={"WAYLAND_DISPLAY": "wayland-0"})
    assert clipboard.image_command("x")[0][0] == "wl-paste"
    platform(monkeypatch, "linux")
    assert clipboard.image_command("x") is None and clipboard.read_clipboard_image() is None


def fake_run(monkeypatch, returncode=0, stdout=b"", write=None, raises=None):
    def run(command, **kw):
        if raises:
            raise raises
        if write:
            with open(write["path"], "wb") as f:
                f.write(write["data"])
        return subprocess.CompletedProcess(command, returncode, stdout, b"")
    monkeypatch.setattr(clipboard.subprocess, "run", run)


def test_read_clipboard_image(monkeypatch):
    png = encode(Image.new("RGB", (2, 2)), "PNG")
    monkeypatch.setattr(clipboard, "image_command", lambda dest: (["ps"], "base64"))
    fake_run(monkeypatch, stdout=base64.b64encode(png)[:10] + b"\r\n" + base64.b64encode(png)[10:])
    assert clipboard.read_clipboard_image() == png  # line breaks in the output do not matter
    fake_run(monkeypatch, stdout=b"")
    assert clipboard.read_clipboard_image() is None  # no image on the clipboard
    fake_run(monkeypatch, stdout=b"!!not base64!!")
    assert clipboard.read_clipboard_image() is None

    monkeypatch.setattr(clipboard, "image_command", lambda dest: (["xclip"], "raw"))
    fake_run(monkeypatch, stdout=png)
    assert clipboard.read_clipboard_image() == png
    fake_run(monkeypatch, returncode=1, stdout=b"Error: target image/png not available")
    assert clipboard.read_clipboard_image() is None
    fake_run(monkeypatch, raises=subprocess.TimeoutExpired("xclip", 15))
    assert clipboard.read_clipboard_image() is None
    fake_run(monkeypatch, raises=FileNotFoundError())
    assert clipboard.read_clipboard_image() is None

    written = {}
    monkeypatch.setattr(clipboard, "image_command", lambda dest: written.update(path=dest) or (["osascript"], "file"))
    monkeypatch.setattr(clipboard.subprocess, "run", lambda command, **kw: (
        open(written["path"], "wb").write(png), subprocess.CompletedProcess(command, 0, b"", b""))[1])
    assert clipboard.read_clipboard_image() == png
    fake_run(monkeypatch, returncode=1)  # osascript fails when there is no image
    assert clipboard.read_clipboard_image() is None


# -- the client ------------------------------------------------------------------------------

def test_service_uploads_an_image_and_sends_its_id():
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.path == "/api/attachments":
            return httpx.Response(200, json={"id": "1200x675_3f9a1c0b7d2e4a51.png", "mime": "image/png",
                                             "width": 2, "height": 1, "bytes": 70})
        if request.method == "PUT":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"task_id": "t1", "waiting": False})

    async def check():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer nat_x"})
        svc = Service("http://x", client=client)
        info = await svc.upload_image(b"\x89PNG...", "image.png", "image/png")
        await svc.interject("s1", "这是什么", attachments=[info["id"]])
        await svc.set_vision("s1", True)
        return info

    assert asyncio.run(check())["id"] == "1200x675_3f9a1c0b7d2e4a51.png"
    upload, message, switch = seen
    assert upload.headers["authorization"] == "Bearer nat_x"
    assert upload.headers["content-type"].startswith("multipart/form-data")
    body = upload.content
    assert b'name="file"; filename="image.png"' in body and b"Content-Type: image/png" in body
    assert json.loads(message.content) == {"text": "这是什么", "caller": "tui", "interrupt": True,
                                           "attachments": ["1200x675_3f9a1c0b7d2e4a51.png"]}
    assert switch.url.path == "/api/sessions/s1" and json.loads(switch.content) == {"vision": True}


# -- rendering ---------------------------------------------------------------------------------

def test_user_message_shows_its_images():
    images = [{"id": "a.png", "mime": "image/png", "width": 1200, "height": 800, "missing": False},
              {"id": "b.png", "mime": "", "width": 0, "height": 0, "missing": True}]
    v = SessionView()
    v.preload([{"id": "t1", "instruction": "两张图", "status": "succeeded", "attachments": images}])
    v.ensure_user("t1")
    assert user_display(v.blocks[0]) == "两张图\n[图片 #1 1200×800]\n[图片 #2 已不存在]"
    assert user_display({"kind": "user", "text": "只有字"}) == "只有字"
    assert image_line(3, {"id": "c.png"}) == "[图片 #3]"  # size unknown


def test_attachment_list_takes_either_shape():
    assert attachment_list('["a.png", "b.jpg"]') == [{"id": "a.png"}, {"id": "b.jpg"}]  # a task fetched alone
    assert attachment_list([{"id": "a.png", "width": 1}]) == [{"id": "a.png", "width": 1}]
    assert attachment_list(None) == [] and attachment_list("not json") == []


def test_add_user_fills_in_the_images_later():
    v = SessionView()
    v.add_user("t1", "看图", [{"id": "a.png"}])  # the event handler's fetch: ids only
    actions = v.add_user("t1", "看图", [{"id": "a.png", "width": 10, "height": 5}])
    assert actions == []  # images already known: the first answer stands
    v2 = SessionView()
    v2.add_user("t2", "看图")
    actions = v2.add_user("t2", "看图", [{"id": "a.png", "width": 10, "height": 5}])
    assert actions[0][0] == "update" and user_display(v2.blocks[0]) == "看图\n[图片 #1 10×5]"


def test_tool_result_with_images():
    v = SessionView()
    v.add_user("t1", "截个图")
    v.apply({"id": 1, "task_id": "t1", "type": "tool_result",
             "data": {"id": "c1", "name": "mcp__shot__take", "output": "ok", "is_error": False, "duration_ms": 1500,
                      "images": [{"id": "a.png", "width": 800, "height": 600}, {"id": "b.png", "width": 1, "height": 1}]}})
    tool = v.blocks[1]
    assert tool["images"][0]["id"] == "a.png"
    assert tool_title(tool) == "mcp__shot__take · 1.5s · 返回 2 张图片"
    assert tool_title({"name": "read", "duration_ms": 5, "is_error": True}) == "read · 5ms ✗"


def test_status_bar_shows_the_image_switch():
    v = SessionView()
    assert "图片 关" in v.status_text(True)
    v.session = {"id": "s1", "options": {"vision": True}}
    assert "图片 开" in v.status_text(True)
    v.vision = False
    assert v.session["options"]["vision"] is False and "图片 关" in v.status_text(True)
