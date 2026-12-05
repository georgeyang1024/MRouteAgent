"""Images in a session (ADR 0053): storage, the API, how they reach a model,
the vision-only rule for a turn that carries them, view_image and compaction."""

import json
import re
import random
import struct
import time
import zlib

import pytest
from starlette.testclient import TestClient

from conftest import FakeLLM, add_model, sse
from mrouteagent import attachments, llm, ocr
from mrouteagent.agent import Agent, TaskFailed, render_transcript, system_prompt
from mrouteagent.app import State, create_app
from mrouteagent.tools import ToolContext, ToolError
from mrouteagent.tools.base import ToolResult
from mrouteagent.tools.images import view_image
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager


def png(w: int = 4, h: int = 3, shade: int = 0) -> bytes:
    """A real (tiny) PNG, made with the standard library."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + bytes([shade, 0, 0]) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def jpeg_header(w: int, h: int) -> bytes:
    return (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", h, w) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
            + b"\xff\xd9")


def webp_vp8x(w: int, h: int) -> bytes:
    body = b"WEBP" + b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" \
        + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def vision_model(db, name: str, tier: int = 1, **kw) -> int:
    mid = add_model(db, name, tier, **kw)
    db.execute("UPDATE models SET vision = 1 WHERE id = ?", (mid,))
    return mid


def chat_session(db, tmp_path, vision: bool = True, model_id: int = 0) -> str:
    sid = "s_img"
    db.insert_session(sid, str(tmp_path), "chat", "chat", options=json.dumps({"vision": vision}))
    if model_id:
        db.update_session(sid, model_id=model_id)
    return sid


def make(db, fake):
    return Agent(db, Scheduler(db, random.Random(0)), None, fake.client())


async def run_turn(agent, task_id="t1"):
    events = []
    try:
        result = await agent.run(agent.db.get_task(task_id), lambda t, d: t != "delta" and events.append((t, d)))
    except TaskFailed as e:
        return e, events
    return result, events


# -- format, size, tokens ------------------------------------------------------
def test_the_header_tells_the_format_and_size():
    assert attachments.sniff(png(640, 480)) == ("png", 640, 480)
    assert attachments.sniff(jpeg_header(1200, 675)) == ("jpg", 1200, 675)
    assert attachments.sniff(webp_vp8x(300, 200)) == ("webp", 300, 200)
    for bad in (b"GIF89a" + b"\x00" * 20, b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"hello"):
        with pytest.raises(attachments.ImageError) as e:
            attachments.sniff(bad)
        assert e.value.status == 415


def test_image_tokens_follow_the_openai_tiles():
    assert attachments.image_tokens(1200, 675) == 85 + 170 * 6  # 3 x 2 tiles
    assert attachments.image_tokens(1536, 864) == 85 + 170 * 6  # shrunk to 1365x768 first
    assert attachments.image_tokens(512, 512) == 85 + 170
    assert attachments.image_tokens(100, 100) == 85 + 170  # never scaled up
    assert attachments.image_tokens(4096, 4096) == 85 + 170 * 4  # 2048 box, then 768x768


def test_the_store_keeps_one_file_per_content(db):
    store = attachments.Store(db)
    a = store.save(png(4, 3))
    b = store.save(png(4, 3))
    assert a["id"] == b["id"] and attachments.ID_RE.match(a["id"]) and a["id"].endswith(".png")
    # width_height_hash16.format, the file named the same (ADR 0053)
    assert re.fullmatch(r"4x3_[0-9a-f]{16}\.png", a["id"]) and store.path(a["id"]).name == a["id"]
    assert store.save(jpeg_header(1200, 675) + b"x")["id"].startswith("1200x675_")
    assert (a["width"], a["height"], a["mime"]) == (4, 3, "image/png")
    assert store.path(a["id"]).read_bytes() == png(4, 3)
    assert store.data_url(a["id"]).startswith("data:image/png;base64,")
    with pytest.raises(attachments.ImageError) as e:
        store.save(b"\x89PNG\r\n\x1a\n" + b"\x00" * (attachments.MAX_BYTES + 1))
    assert e.value.status == 413
    assert store.get("../data.db") is None and store.get("0123456789abcdef.gif") is None


def test_images_stored_with_the_older_id_still_work(db):
    """Ids without the size (hash16.format) were given before the size went
    into the name; those images keep working and their lines show the size."""
    store = attachments.Store(db)
    old = "41fe68100557a543.png"
    store.dir.mkdir(parents=True, exist_ok=True)
    store.path(old).write_bytes(png(1200, 617))
    db.upsert_attachment(old, "image/png", 1200, 617, 100)
    images = attachments.TurnImages(store, True)
    assert store.get(old) is not None and images.label(old) == f"Image #{old}:"
    sent = llm.wire_messages([{"role": "user", "content": "x", "_images": [old]}], {"id": 1, "vision": 1}, images)
    assert sent[0]["content"][1]["text"] == f"Image #{old}:"
    assert sent[0]["content"][2]["image_url"]["url"].startswith("data:image/png;base64,")
    new = store.save(png(1200, 617))["id"]
    assert new.startswith("1200x617_") and images.label(new) == f"Image #{new}:"


# -- who refers to an image, and when it goes ------------------------------------
async def test_task_ids_follow_messages_withdrawals_and_purges(db, tmp_path, monkeypatch):
    store = attachments.Store(db)
    image = store.save(png())["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "look", str(tmp_path), "panel", sid, "chat", attachments=[image])
    db.insert_task("t2", "again", str(tmp_path), "panel", sid, "chat", attachments=[image])
    assert db.get_attachment(image)["task_ids"] == ["t1", "t2"]
    assert json.loads(db.get_task("t1")["attachments"]) == [image]

    db.update_task("t1", status="succeeded")  # done; t2 still waits and is taken back
    tm = TaskManager(db, make(db, FakeLLM({})))
    assert tm.withdraw("t2") is not None
    assert db.get_attachment(image)["task_ids"] == ["t1"]

    db.soft_delete_session(sid)  # the recycle bin keeps references
    assert db.get_attachment(image)["task_ids"] == ["t1"]
    db.purge_session(sid)
    assert db.get_attachment(image)["task_ids"] == []

    assert store.sweep() == 0  # still within its day of grace
    monkeypatch.setattr(attachments, "GRACE_S", 0)
    store.ocr_path(image).write_text("cached")
    time.sleep(0.01)
    assert store.sweep() == 1
    assert not store.path(image).exists() and not store.ocr_path(image).exists()
    assert db.get_attachment(image) is None


def test_expired_sessions_release_their_images(db, tmp_path):
    store = attachments.Store(db)
    image = store.save(png())["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "look", str(tmp_path), "panel", sid, "chat", attachments=[image])
    db.update_task("t1", status="succeeded")
    db.execute("UPDATE sessions SET updated_at = 0 WHERE id = ?", (sid,))
    assert db.purge_older_than(1) == 1
    assert db.get_attachment(image)["task_ids"] == []


# -- what the model is sent ------------------------------------------------------------
def test_wire_expands_images_per_model(db):
    store = attachments.Store(db)
    image = store.save(png(1200, 675))["id"]
    msgs = [{"role": "user", "content": "what is this?", "_images": [image]}]
    seeing = {"id": 1, "vision": 1}
    blind = {"id": 2, "vision": 0}

    on = attachments.TurnImages(store, True)
    sent = llm.wire_messages(msgs, seeing, on)[0]
    assert sent["content"][0] == {"type": "text", "text": "what is this?"}
    # the image comes named, so the model can look at it again by id
    assert sent["content"][1] == {"type": "text", "text": f"Image #{image}:"}
    assert sent["content"][2]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "_images" not in sent

    text = llm.wire_messages(msgs, blind, on)[0]["content"]
    assert text.startswith("what is this?\n") and f"[image #{image} — you cannot see images" in text and "view_image" in text

    off = llm.wire_messages(msgs, seeing, attachments.TurnImages(store, False))[0]["content"]
    assert off == f"what is this?\n[image #{image}]"

    assert llm.wire_messages(msgs, 1)[0]["content"] == f"what is this?\n[image #{image}]"  # no turn: no images


def test_tool_images_follow_the_tool_results_in_one_user_message(db):
    store = attachments.Store(db)
    a = store.save(png(10, 10))["id"]
    b = store.save(png(20, 10, shade=9))["id"]
    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "mcp__pw__shot", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "saved", "_images": [a, b]},
        {"role": "tool", "tool_call_id": "c2", "content": "text"},
    ]
    sent = llm.wire_messages(msgs, {"id": 1, "vision": 1}, attachments.TurnImages(store, True))
    assert [m["role"] for m in sent] == ["assistant", "tool", "tool", "user"]
    assert "shown in the next message" in sent[1]["content"]
    parts = sent[3]["content"]
    assert parts[0]["text"] == "Images returned by the tool mcp__pw__shot:"
    assert [p["type"] for p in parts[1:]] == ["text", "image_url", "text", "image_url"]
    assert parts[1]["text"] == f"Image #{a}:" and parts[3]["text"] == f"Image #{b}:"

    blind = llm.wire_messages(msgs, {"id": 1, "vision": 0}, attachments.TurnImages(store, True))
    assert [m["role"] for m in blind] == ["assistant", "tool", "tool"] and "view_image" in blind[1]["content"]


async def test_a_missing_file_leaves_the_text_as_it_was(db, tmp_path):
    """The text sent never depends on whether the file is still there, so the
    prompt cache holds when an image is cleaned up: a vision model keeps the
    caption (only the picture is missing), anyone else the same placeholder.
    Only view_image, asked for it, says the file is gone."""
    store = attachments.Store(db)
    image = store.save(png())["id"]
    msgs = [{"role": "user", "content": "x", "_images": [image]}]
    on = attachments.TurnImages(store, True)
    blind_before = llm.wire_messages(msgs, {"id": 1, "vision": 0}, on)
    store.path(image).unlink()
    after = attachments.TurnImages(store, True)
    sent = llm.wire_messages(msgs, {"id": 1, "vision": 1}, after)[0]["content"]
    assert sent == [{"type": "text", "text": "x"}, {"type": "text", "text": f"Image #{image}:"}]
    assert llm.wire_messages(msgs, {"id": 1, "vision": 0}, after) == blind_before
    assert render_transcript(msgs, None) == f"[TASK INSTRUCTION]\nx\n[image #{image}]"

    add_model(db, "text")
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "look again", str(tmp_path), "panel", sid, "chat")
    fake = FakeLLM({"text": [sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]), sse("gone")]})
    _, events = await run_turn(make(db, fake))
    result = [d for t, d in events if t == "tool_result"][0]
    assert result["is_error"] and "no longer exists" in result["output"]


def test_token_estimate_counts_images_for_the_model_at_hand(db):
    store = attachments.Store(db)
    image = store.save(png(1200, 675))["id"]
    msgs = [{"role": "user", "content": "", "_images": [image]}]
    images = attachments.TurnImages(store, True)
    assert llm.estimate_message_tokens(msgs, images, vision=True) == 4 + 1105 + attachments.LABEL_TOKENS
    assert llm.estimate_message_tokens(msgs, images, vision=False) == 4 + 25
    assert llm.estimate_message_tokens(msgs) == 4 + 25


# -- a turn with images uses vision models only ---------------------------------------------
async def test_a_message_with_images_goes_to_a_vision_model(db, tmp_path):
    add_model(db, "text", tier=1)
    vision_model(db, "eyes", tier=2)
    store = attachments.Store(db)
    image = store.save(png())["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "what is on it?", str(tmp_path), "panel", sid, "chat", attachments=[image])
    fake = FakeLLM({"text": [sse("blind")], "eyes": [sse("a red dot")]})
    result, events = await run_turn(make(db, fake))
    assert result == "a red dot" and [r["model"] for r in fake.requests] == ["eyes"]
    user = fake.requests[0]["messages"][-1]
    assert user["content"][0]["text"] == "what is on it?" and user["content"][2]["type"] == "image_url"
    assert user["content"][1]["text"] == f"Image #{image}:"
    # the history keeps the id, not the picture
    history = json.loads(db.get_session(sid)["messages"])
    assert history[0]["_images"] == [image] and history[0]["content"] == "what is on it?"


async def test_a_vision_model_knows_the_id_of_an_image_the_user_sent(db, tmp_path):
    """rcpt_e536a6854c840ac4: a vision model saw the user's image but not its
    id, so asked to read it again with view_image it could only guess
    ("image", "att-1.png") and failed. The id now comes in a caption before
    the image, and view_image takes it."""
    vision_model(db, "eyes")
    store = attachments.Store(db)
    image = store.save(png(1200, 617))["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "read the picture", str(tmp_path), "panel", sid, "chat", attachments=[image])

    def look_again(body):
        captions = [p["text"] for m in body["messages"] if isinstance(m.get("content"), list)
                    for p in m["content"] if p.get("type") == "text" and p["text"].startswith("Image #")]
        image_id = captions[0][len("Image #"):].rstrip(":")  # what the model reads off the caption
        return sse(tool_calls=[{"name": "view_image", "arguments": {"id": image_id}}])

    fake = FakeLLM({"eyes": [look_again, sse("read it")]})
    result, events = await run_turn(make(db, fake))
    shown = [d for t, d in events if t == "tool_result"][0]
    assert result == "read it" and not shown["is_error"] and image in shown["output"]


async def test_view_image_does_not_send_an_image_already_in_view(db, tmp_path):
    """rcpt_50541c9a53045868: the message carried the image, the vision model
    called view_image on it anyway. The tool says it is already there instead
    of sending the image a second time."""
    vision_model(db, "eyes")
    store = attachments.Store(db)
    image = store.save(png(220, 138))["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "图片文字", str(tmp_path), "panel", sid, "chat", attachments=[image])
    fake = FakeLLM({"eyes": [sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]), sse("文字是……")]})
    result, events = await run_turn(make(db, fake))
    shown = [d for t, d in events if t == "tool_result"][0]
    assert not shown["is_error"] and "already in view" in shown["output"] and "images" not in shown
    second = fake.requests[1]["messages"]
    assert second[-1]["role"] == "tool"  # no second copy of the image after the tool result
    sent_images = [p for m in second if isinstance(m.get("content"), list) for p in m["content"]
                   if p.get("type") == "image_url"]
    assert len(sent_images) == 1
    # the prompt and the tool say so up front
    first = fake.requests[0]
    assert "Do not call view_image for it" in first["messages"][0]["content"]
    view = [t for t in first["tools"] if t["function"]["name"] == "view_image"][0]
    assert "Do not call it for an image you can already see" in view["function"]["description"]


async def test_failover_stays_among_vision_models(db, tmp_path):
    vision_model(db, "eyes1", tier=1)
    add_model(db, "text", tier=2)
    vision_model(db, "eyes2", tier=3)
    store = attachments.Store(db)
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "look", str(tmp_path), "panel", sid, "chat", attachments=[store.save(png())["id"]])
    import httpx
    fake = FakeLLM({"eyes1": [httpx.Response(500)], "text": [sse("blind")], "eyes2": [sse("seen")]})
    result, _ = await run_turn(make(db, fake))
    # the 500 is not retried: eyes1 cools at once and the turn rotates to the
    # other vision model
    assert result == "seen" and [r["model"] for r in fake.requests] == ["eyes1", "eyes2"]


async def test_later_turns_choose_models_as_usual(db, tmp_path):
    add_model(db, "text", tier=1)
    vision_model(db, "eyes", tier=2)
    store = attachments.Store(db)
    image = store.save(png())["id"]
    sid = chat_session(db, tmp_path)
    db.update_session(sid, messages=json.dumps([{"role": "user", "content": "look", "_images": [image]},
                                                {"role": "assistant", "content": "a dot"}]))
    db.insert_task("t1", "and now?", str(tmp_path), "panel", sid, "chat")
    fake = FakeLLM({"text": [sse("fine")], "eyes": [sse("x")]})
    result, _ = await run_turn(make(db, fake))
    assert result == "fine" and fake.requests[0]["model"] == "text"
    first = fake.requests[0]["messages"][1]["content"]
    assert first.startswith("look\n[image #") and "view_image" in first


async def test_a_pinned_model_that_cannot_see_refuses_the_turn(db, tmp_path):
    mid = add_model(db, "text")
    vision_model(db, "eyes")
    sid = chat_session(db, tmp_path, model_id=mid)
    db.insert_task("t1", "look", str(tmp_path), "panel", sid, "chat",
                   attachments=[attachments.Store(db).save(png())["id"]])
    fake = FakeLLM({"text": [sse("x")], "eyes": [sse("y")]})
    err, _ = await run_turn(make(db, fake))
    assert isinstance(err, TaskFailed) and "does not take images" in str(err) and fake.requests == []


async def test_no_vision_model_fails_the_turn_with_the_reason(db, tmp_path):
    add_model(db, "text")
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "look", str(tmp_path), "panel", sid, "chat",
                   attachments=[attachments.Store(db).save(png())["id"]])
    err, _ = await run_turn(make(db, FakeLLM({"text": [sse("x")]})))
    assert isinstance(err, TaskFailed) and "takes images" in str(err)


def test_pick_larger_helper_and_free_slots_stay_among_vision_models(db):
    add_model(db, "big-text", context_window=500_000)
    vision_model(db, "small-eyes", context_window=100_000)
    vision_model(db, "big-eyes", context_window=300_000)
    s = Scheduler(db, random.Random(0))
    assert s.pick_larger(100_000, vision=True)["model"] == "big-eyes"
    assert s.pick_larger(100_000)["model"] in ("big-text", "big-eyes")
    assert all(m["vision"] for m in s.available(vision=True)) and s.has_vision()


# -- view_image, tool images, the switch --------------------------------------------------------
async def test_view_image_shows_the_image_to_a_vision_model(db, tmp_path):
    vision_model(db, "eyes")
    store = attachments.Store(db)
    image = store.save(png(30, 20))["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "check the earlier screenshot", str(tmp_path), "panel", sid, "chat")
    fake = FakeLLM({"eyes": [sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]), sse("done")]})
    result, events = await run_turn(make(db, fake))
    assert result == "done"
    second = fake.requests[1]["messages"]
    assert second[-2]["role"] == "tool" and "shown in the next message" in second[-2]["content"]
    assert second[-1]["role"] == "user" and second[-1]["content"][2]["type"] == "image_url"
    assert second[-1]["content"][1]["text"] == f"Image #{image}:"
    shown = [d for t, d in events if t == "tool_result"][0]
    assert shown["images"] == [{"id": image, "width": 30, "height": 20}]
    assert "t1" in db.get_attachment(image)["task_ids"]


async def test_view_image_reads_text_for_a_model_that_cannot_see(db, tmp_path, monkeypatch):
    add_model(db, "text")
    store = attachments.Store(db)
    image = store.save(png(30, 20))["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "what does it say?", str(tmp_path), "panel", sid, "chat")
    monkeypatch.setattr(ocr, "available", lambda: True)
    calls = []
    monkeypatch.setattr(ocr, "recognise", lambda path: calls.append(path) or [
        (10, 10, 200, 30, "Error: connection refused"), (10, 100, 120, 120, "Retry")])
    fake = FakeLLM({"text": [sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]),
                             sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]),
                             sse("it says connection refused")]})
    result, events = await run_turn(make(db, fake))
    outputs = [d["output"] for t, d in events if t == "tool_result"]
    assert result == "it says connection refused"
    assert outputs[0].startswith(f"OCR text of image #{image}:\nError: connection refused")
    assert outputs[0].endswith("Error: connection refused\n\nRetry")
    assert outputs[1] == outputs[0] and len(calls) == 1  # the second look reads the cache
    assert store.ocr_path(image).read_text() == "Error: connection refused\n\nRetry"


async def test_view_image_without_ocr_says_how_to_install_it(db, tmp_path, monkeypatch):
    add_model(db, "text")
    image = attachments.Store(db).save(png())["id"]
    sid = chat_session(db, tmp_path)
    db.insert_task("t1", "read it", str(tmp_path), "panel", sid, "chat")
    monkeypatch.setattr(ocr, "available", lambda: False)
    fake = FakeLLM({"text": [sse(tool_calls=[{"name": "view_image", "arguments": {"id": image}}]), sse("ok")]})
    _, events = await run_turn(make(db, fake))
    result = [d for t, d in events if t == "tool_result"][0]
    assert result["is_error"] and "pip install 'mrouteagent[ocr]'" in result["output"]


async def test_the_switch_off_means_no_tool_no_section_and_placeholders(db, tmp_path):
    vision_model(db, "eyes")
    image = attachments.Store(db).save(png())["id"]
    sid = chat_session(db, tmp_path, vision=False)
    db.update_session(sid, messages=json.dumps([{"role": "user", "content": "old", "_images": [image]},
                                                {"role": "assistant", "content": "ok"}]))
    db.insert_task("t1", "go on", str(tmp_path), "panel", sid, "chat")
    fake = FakeLLM({"eyes": [sse("fine")]})
    await run_turn(make(db, fake))
    body = fake.requests[0]
    assert "view_image" not in [t["function"]["name"] for t in body["tools"]]
    assert "<images>" not in body["messages"][0]["content"]
    assert body["messages"][1]["content"] == f"old\n[image #{image}]"


async def test_tool_images_are_kept_only_with_the_switch_on(db, tmp_path):
    agent = make(db, FakeLLM({}))
    call = {"id": "c1", "function": {"name": "mcp__pw__shot", "arguments": "{}"}}

    async def shot(args):
        return "took a screenshot", False, [(png(8, 8), "image/png"), (b"GIF89a....", "image/gif")]

    events = []
    on = attachments.TurnImages(agent.store, True, "t9")
    db.insert_task("t9", "x", str(tmp_path), "test")
    text, ids = await agent._run_call(call, {"mcp__pw__shot": shot}, lambda t, d: events.append((t, d)), on)
    assert len(ids) == 1 and "was not kept" in text and db.get_attachment(ids[0])["task_ids"] == ["t9"]
    assert events[0][1]["images"][0]["width"] == 8

    off = attachments.TurnImages(agent.store, False, "t9")
    text, ids = await agent._run_call(call, {"mcp__pw__shot": shot}, lambda t, d: None, off)
    assert ids == [] and "images are off in this session" in text

    async def many(args):
        return "", False, [(png(i + 1, 1), "image/png") for i in range(7)]
    text, ids = await agent._run_call(call, {"mcp__pw__shot": many}, lambda t, d: None, on)
    assert len(ids) == attachments.MAX_PER_TOOL_CALL and "2 more image(s) were not kept" in text


# -- view_image by path (ADR 0091) ---------------------------------------------------------
def images_ctx(db, tmp_path, vision: bool = True, task_id: str | None = None):
    """A ToolContext whose turn is on and whose model does (or does not) see images."""
    store = attachments.Store(db)
    turn = attachments.TurnImages(store, True, task_id)
    turn.model = {"id": 1, "vision": 1 if vision else 0}
    return ToolContext(cwd=str(tmp_path), settings={}, images=turn), store


async def test_view_image_by_path_registers_the_file_as_an_attachment(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path, task_id="t1")
    db.insert_task("t1", "look", str(tmp_path), "panel", None, "chat")
    (tmp_path / "shot.png").write_bytes(png(40, 30))
    result = await view_image({"path": "shot.png"}, ctx)
    assert isinstance(result, ToolResult)
    image_id = result.images[0]
    assert result.text == f"Image #{image_id}:" and image_id.startswith("40x30_") and image_id.endswith(".png")
    assert store.path(image_id).read_bytes() == png(40, 30)
    assert store.get(image_id)["task_ids"] == ["t1"]  # linked to the task (ADR 0053)
    assert ctx.images.visible == set()  # the tool result carries it, not the history


async def test_view_image_by_path_takes_an_absolute_path(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path)
    target = tmp_path / "sub" / "abs.png"
    target.parent.mkdir()
    target.write_bytes(png(50, 40))
    result = await view_image({"path": str(target)}, ctx)
    assert isinstance(result, ToolResult) and store.get(result.images[0])["width"] == 50


async def test_view_image_by_path_stores_the_same_content_once(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path)
    (tmp_path / "a.png").write_bytes(png(60, 50))
    (tmp_path / "copy.png").write_bytes(png(60, 50))
    first = await view_image({"path": "a.png"}, ctx)
    second = await view_image({"path": "copy.png"}, ctx)
    assert first.images == second.images and len(list(store.dir.glob("60x50_*.png"))) == 1


async def test_view_image_by_path_reads_text_for_a_model_that_cannot_see(db, tmp_path, monkeypatch):
    ctx, store = images_ctx(db, tmp_path, vision=False)
    (tmp_path / "text.png").write_bytes(png(30, 20))
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "recognise", lambda path: [(10, 10, 100, 30, "hello from the file")])
    out = await view_image({"path": "text.png"}, ctx)
    image_id = next(iter(store.dir.glob("30x20_*.png"))).name
    assert out == f"OCR text of image #{image_id}:\nhello from the file"


async def test_view_image_by_path_says_when_the_image_is_already_in_view(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path)
    (tmp_path / "seen.png").write_bytes(png(30, 20))
    image_id = store.save(png(30, 20))["id"]
    ctx.images.visible.add(image_id)
    out = await view_image({"path": "seen.png"}, ctx)
    assert isinstance(out, str) and "already in view" in out


async def test_view_image_by_path_errors(db, tmp_path):
    ctx, _store = images_ctx(db, tmp_path)
    with pytest.raises(ToolError, match="File not found"):
        await view_image({"path": "nope.png"}, ctx)
    (tmp_path / "notes.txt").write_bytes(b"just text, not a picture")
    with pytest.raises(ToolError, match="only PNG, JPEG and WebP"):
        await view_image({"path": "notes.txt"}, ctx)
    (tmp_path / "huge.png").write_bytes(png(4, 3) + b"\0" * attachments.MAX_BYTES)
    with pytest.raises(ToolError, match="at most 10 MB"):
        await view_image({"path": "huge.png"}, ctx)
    (tmp_path / "adir").mkdir()
    with pytest.raises(ToolError, match="is a directory"):
        await view_image({"path": "adir"}, ctx)
    with pytest.raises(ToolError, match="Path must not be empty"):
        await view_image({"path": "   "}, ctx)


async def test_view_image_needs_exactly_one_of_id_and_path(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path)
    (tmp_path / "x.png").write_bytes(png())
    image = store.save(png(7, 5))["id"]
    for args in ({}, {"id": image, "path": "x.png"}):
        with pytest.raises(ToolError, match="exactly one of `id` or `path`"):
            await view_image(args, ctx)


async def test_view_image_by_id_is_unchanged(db, tmp_path):
    ctx, store = images_ctx(db, tmp_path, task_id="t1")
    db.insert_task("t1", "look", str(tmp_path), "panel", None, "chat")
    image = store.save(png(30, 20))["id"]
    result = await view_image({"id": image}, ctx)
    assert isinstance(result, ToolResult) and result.images == [image] and result.text == f"Image #{image}:"
    assert store.get(image)["task_ids"] == ["t1"]
    with pytest.raises(ToolError, match="no longer exists"):
        await view_image({"id": "0123456789abcdef.png"}, ctx)


def test_the_prompt_section_comes_with_the_tool(db, tmp_path):
    with_tool = system_prompt(db, "chat", str(tmp_path), ["read", "view_image"])
    without = system_prompt(db, "chat", str(tmp_path), ["read"])
    assert "<images>" in with_tool and "<images>" not in without and "{vision}" not in without
    db.set_setting("mode_prompt_vision", "<images>mine</images>")
    assert "<images>mine</images>" in system_prompt(db, "chat", str(tmp_path), ["view_image"])
    db.set_setting("system_prompt", "Old prompt.\n{mode}\n{scratch}")  # saved before {vision} existed
    assert "<images>mine</images>" in system_prompt(db, "chat", str(tmp_path), ["view_image"])


def test_compaction_keeps_image_ids(db):
    store = attachments.Store(db)
    image = store.save(png(5, 5))["id"]
    text = render_transcript([{"role": "user", "content": "look", "_images": [image]},
                              {"role": "tool", "tool_call_id": "c", "content": "shot", "_images": [image]}],
                             None)
    assert text.count(f"[image #{image}]") == 2


def test_ocr_layout_reads_lines_and_paragraphs():
    boxes = [(200, 12, 300, 32, "world"), (10, 10, 180, 30, "Hello"), (10, 40, 100, 60, "next line"),
             (10, 140, 100, 160, "new paragraph")]
    assert ocr.layout(boxes) == "Hello world\nnext line\n\nnew paragraph"
    assert ocr.layout([]) == ""


# -- the API ---------------------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path):
    state = State(tmp_path / "data.db")
    add_model(state.db, "m")
    state.agent.http = FakeLLM({"m": [sse("hi")], "eyes": [sse("seen")]}).client()
    headers = {"Authorization": f"Bearer {state.db.new_default_token}"}
    with TestClient(create_app(state), headers=headers) as c:
        c.state = state
        yield c


def test_api_upload_and_fetch(client):
    r = client.post("/api/attachments", files={"file": ("x.png", png(6, 5), "image/png")})
    assert r.status_code == 200 and r.json()["width"] == 6 and r.json()["mime"] == "image/png"
    image = r.json()["id"]
    got = client.get(f"/api/attachments/{image}")
    assert got.status_code == 200 and got.content == png(6, 5) and got.headers["content-type"] == "image/png"
    assert client.get("/api/attachments/0123456789abcdef.png").status_code == 404
    assert client.post("/api/attachments", files={"file": ("x.gif", b"GIF89a" + b"0" * 40, "image/gif")}).status_code == 415
    anonymous = TestClient(client.app)
    assert anonymous.post("/api/attachments", files={"file": ("x.png", png(), "image/png")}).status_code == 401
    assert anonymous.get(f"/api/attachments/{image}").status_code == 200  # a read


def test_api_message_with_images_rules(client, tmp_path):
    db = client.state.db
    image = client.post("/api/attachments", files={"file": ("x.png", png(), "image/png")}).json()["id"]
    sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
    send = lambda **body: client.post(f"/api/sessions/{sid}/messages", json=body)
    assert send(text="", attachments=[image]).status_code == 400  # text is required
    r = send(text="look", attachments=[image])
    assert r.status_code == 400 and "images are off" in r.json()["detail"]
    assert client.put(f"/api/sessions/{sid}", json={"vision": True}).status_code == 200
    assert client.get(f"/api/sessions/{sid}").json()["options"]["vision"] is True
    r = send(text="look", attachments=[image])
    assert r.status_code == 400 and "no enabled model takes images" in r.json()["detail"]
    eyes = vision_model(db, "eyes")
    assert send(text="look", attachments=["0123456789abcdef.png"]).status_code == 400
    assert send(text="look", attachments=[image] * 1 + [
        client.post("/api/attachments", files={"file": ("x.png", png(i + 2, 2), "image/png")}).json()["id"]
        for i in range(5)]).status_code == 400  # six images
    client.put(f"/api/sessions/{sid}", json={"model_id": 1})  # pinned to "m", which cannot see
    r = send(text="look", attachments=[image])
    assert r.status_code == 400 and "does not take images" in r.json()["detail"]
    client.put(f"/api/sessions/{sid}", json={"model_id": eyes})
    assert send(text="look", attachments=[image]).status_code == 200
    task = client.get(f"/api/sessions/{sid}").json()["tasks"][0]
    assert task["attachments"] == [{"id": image, "mime": "image/png", "width": 4, "height": 3, "missing": False}]


def test_api_model_and_settings_fields(client):
    m = client.get("/api/models").json()[0]
    assert m["vision"] is False
    assert client.put(f"/api/models/{m['id']}", json={**m, "vision": True}).status_code == 200
    assert client.get("/api/models").json()[0]["vision"] is True
    s = client.get("/api/settings").json()
    assert s["default_session_vision"] is False and s["task_vision"] is False and "<images>" in s["mode_prompts"]["vision"]
    client.put("/api/settings", json={"default_session_vision": True, "task_vision": True})
    s = client.get("/api/settings").json()
    assert s["default_session_vision"] is True and s["task_vision"] is True
    assert client.get("/api/sessions/defaults").json()["vision"] is True
    assert client.get("/api/meta").json()["ocr"]["install"] == "pip install 'mrouteagent[ocr]'"
