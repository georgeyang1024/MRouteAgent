"""The TUI against a real server on an ephemeral port: the panel API, the task
manager and a scripted provider, plus one headless run of the Textual app.

The pure parts of the TUI have their own tests in tui/tests/.
"""

import asyncio

import httpx
import pytest

pytest.importorskip("textual")
pytest.importorskip("mrouteagent_tui")

from conftest import FakeLLM, add_model, sse  # noqa: E402
from textual.containers import VerticalScroll  # noqa: E402
from mrouteagent.agent import Agent  # noqa: E402
from mrouteagent.app import State, create_app  # noqa: E402
from mrouteagent.mcp_server import McpFace  # noqa: E402
from mrouteagent.tasks import TaskManager  # noqa: E402
from mrouteagent_tui.app import ChatApp  # noqa: E402
from mrouteagent_tui.client import Service, _err  # noqa: E402
from mrouteagent_tui.view import SessionView  # noqa: E402


def kinds(view):
    return [b["kind"] for b in view.blocks]


def texts(view, kind):
    return [b["text"] for b in view.blocks if b["kind"] == kind]


def wire_state(state: State, fake: FakeLLM) -> State:
    """A State whose agent talks to a scripted provider instead of the network."""
    old_http = state.http
    state.http = fake.client()
    state.agent = Agent(state.db, state.scheduler, state.downstream, state.http)
    state.tasks = TaskManager(state.db, state.agent)
    state.mcp = McpFace(state.db, state.tasks)

    async def _close_old() -> None:
        await old_http.aclose()

    state._close_replaced_http = _close_old
    return state


async def serve(state: State):
    """Run the app on an ephemeral port; the lifespan starts the task manager."""
    import uvicorn

    closer = getattr(state, "_close_replaced_http", None)
    if closer:
        await closer()
    app = create_app(state, host="127.0.0.1")
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(500):
        if server.started:
            break
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, task, f"http://127.0.0.1:{port}"


async def collect(svc: Service, sid: str, final_status: str):
    events = []
    stream = svc.stream(sid, 0)
    try:
        async for e in stream:
            events.append(e)
            if e["type"] == "status" and e["data"].get("status") == final_status:
                break
    finally:
        await stream.aclose()  # release the SSE connection deterministically
    return events


async def test_client_sees_a_whole_turn(tmp_path):
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "read", "arguments": {"path": "x.txt"}}]),
        sse("读到了一行。"),
    ]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    try:
        svc = Service(base, token=state.db.new_default_token, token_source="arg")
        session = await svc.create_session(str(tmp_path))
        assert session["source"] == "chat" and session["tasks"] == []
        await svc.send(session["id"], "读一下 x.txt")
        events = await collect(svc, session["id"], "succeeded")

        view = SessionView()
        detail = await svc.session(session["id"])
        view.preload(detail["tasks"])
        for e in events:
            view.ensure_user(e["task_id"])
            view.apply(e)
        assert kinds(view) == ["user", "tool", "assistant"]
        assert "读一下 x.txt" in texts(view, "user")[0]
        tool = view.blocks[1]
        assert tool["name"] == "read"
        assert tool["input"] == '{"path": "x.txt"}'  # arguments from the llm_call event
        assert "读到了一行。" in texts(view, "assistant")[0]
        assert view.model == "fake/m"
        assert detail["tasks"][0]["caller"] == "tui"  # the TUI's sends are recorded under their own entry
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_session_model_command_flow(tmp_path):
    """PUT /sessions/{id} with a model_id or auto_order body, exactly what /model does."""
    fake = FakeLLM({"m": [sse("好。")], "n": [sse("n 的回答。")]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m", tier=1)
    add_model(state.db, "n", tier=2, context_window=50_000)
    server, task, base = await serve(state)
    try:
        svc = Service(base, token=state.db.new_default_token)
        models = await svc.models()
        by_label = {f"{m['provider_name']}/{m['model']}": m for m in models}
        assert set(by_label) == {"fake/m", "fake/n"}

        session = await svc.create_session(str(tmp_path))
        # /model 2 → the session pins fake/n
        await svc.set_session_model(session["id"], {"model_id": by_label["fake/n"]["id"]})
        detail = await svc.session(session["id"])
        assert detail["model_id"] == by_label["fake/n"]["id"]
        assert detail["auto_order"] is None
        # /model auto → automatic again, following the system's model_sort_chat ("high")
        await svc.set_session_model(session["id"], {"auto_order": "auto"})
        detail = await svc.session(session["id"])
        assert detail["model_id"] is None
        assert detail["auto_order"] is None
        # automatic selection draws the high tier first: n has tier 2
        await svc.send(session["id"], "hi")
        await collect(svc, session["id"], "succeeded")
        assert "n" in [r["model"] for r in fake.requests]
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_write_without_token_is_refused(tmp_path):
    fake = FakeLLM({"m": [sse("好。")]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    try:
        svc = Service(base)
        with pytest.raises(httpx.HTTPStatusError) as e:
            await svc.create_session(str(tmp_path))
        assert e.value.response.status_code == 401
        assert "访问令牌" in _err(e.value)
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_tool_expansion_shows_input_and_output(tmp_path):
    """Expanding a tool call reveals its arguments and its output, the
    collapsible grows, and it does not overlap what follows it."""
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "bash", "arguments": {"command": "echo 42"}}]),
        sse("42。"),
    ]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    svc = Service(base, token=state.db.new_default_token)
    app = ChatApp(base, str(tmp_path), service=svc)
    try:
        async with app.run_test() as pilot:
            from mrouteagent_tui.app import Editor

            editor = app.query_one("#editor", Editor)
            for _ in range(100):
                if app.session_id:
                    break
                await pilot.pause(0.05)
            editor.load_text("run")
            await pilot.press("enter")
            for _ in range(100):
                if any(b["kind"] == "assistant" for b in app.view.blocks):
                    break
                await pilot.pause(0.05)

            coll = app.query_one("Collapsible.tool")
            labels = [str(w.content) for w in coll.query(".tool-label")]
            assert labels == ["输入", "输出"]
            outs = [str(w.content) for w in coll.query(".toolout")]
            assert '"command"' in outs[0] and "echo 42" in outs[0]  # the arguments
            assert "42" in outs[1]  # the output

            for _ in range(50):  # the title only becomes clickable once layout has given it a region
                if coll.query("CollapsibleTitle").first().region.width:
                    break
                await pilot.pause(0.05)
            before = coll.region.height
            await pilot.click("CollapsibleTitle")
            await pilot.pause()
            assert coll.collapsed is False
            assert coll.region.height > before  # the expansion actually takes room

            stream = app.query_one("#transcript", VerticalScroll)
            kids = list(stream.children)
            following = kids[kids.index(coll) + 1]
            assert following.region.y >= coll.region.y + coll.region.height  # nothing painted over
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_focus_stays_with_the_editor(tmp_path):
    """The caret belongs to the editor: expanding a tool call, clicking the
    transcript, and the end of a turn must not take it away."""
    fake = FakeLLM({"m": [
        sse(tool_calls=[{"name": "read", "arguments": {"path": "x.txt"}}]),
        sse("读完了。"),
    ]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    svc = Service(base, token=state.db.new_default_token)
    app = ChatApp(base, str(tmp_path), service=svc)
    try:
        async with app.run_test() as pilot:
            from mrouteagent_tui.app import Editor

            editor = app.query_one("#editor", Editor)
            for _ in range(100):
                if app.session_id:
                    break
                await pilot.pause(0.05)
            editor.load_text("hi")
            await pilot.press("enter")

            async def done():
                return any(b["kind"] == "assistant" and "读完了。" in b["text"] for b in app.view.blocks)

            for _ in range(100):
                if await done():
                    break
                await pilot.pause(0.05)
            assert await done()
            assert app.focused is editor  # the turn ended; the caret is back

            await pilot.click("Collapsible")  # expand a tool call row
            await pilot.pause()
            assert app.focused is editor
            await pilot.click("#transcript")
            await pilot.pause()
            assert app.focused is editor
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_the_service_hands_no_token_to_a_caller_without_one(tmp_path):
    """Nothing discovers a token over the API: the TUI has to be given one
    (--token, MROUTEAGENT_TOKEN or its token file), and then its writes work."""
    fake = FakeLLM({"m": [sse("带令牌才行。")]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    try:
        async with httpx.AsyncClient(trust_env=False) as c:
            listed = await c.get(base + "/api/tokens")
        assert listed.status_code == 401  # not even the list without an administrator token (ADR 0061)

        svc = Service(base, token=state.db.new_default_token)
        session = await svc.create_session(str(tmp_path))  # a write; no 401
        await svc.send(session["id"], "hi")
        events = await collect(svc, session["id"], "succeeded")
        assert events[-1]["data"]["status"] == "succeeded"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)


async def test_chat_app_end_to_end(tmp_path):
    fake = FakeLLM({"m": [sse("终端里也收到了。")]})
    state = wire_state(State(tmp_path / "data.db"), fake)
    add_model(state.db, "m")
    server, task, base = await serve(state)
    svc = Service(base, token=state.db.new_default_token)
    app = ChatApp(base, str(tmp_path), service=svc)
    try:
        async with app.run_test() as pilot:
            from mrouteagent_tui.app import Editor

            assert app.query_one("#editor", Editor) is not None

            async def has_reply():
                return any(b["kind"] == "assistant" and "终端里也收到了。" in b["text"] for b in app.view.blocks)

            editor = app.query_one("#editor", Editor)
            for _ in range(100):
                if app.session_id:
                    break
                await pilot.pause(0.05)
            assert app.session_id

            await pilot.press("h", "i")
            assert editor.text == "hi"
            await pilot.press("enter")
            for _ in range(100):
                if await has_reply():
                    break
                await pilot.pause(0.05)
            assert await has_reply()
            assert editor.text == ""  # the editor was cleared on submit

            # the assistant reply is markdown on the panel color, the user message on surface
            md = app.query_one("Markdown.assistant")
            variables = app.get_css_variables()
            assert md.styles.background.hex == variables["panel"]
            assert app.query_one(".user").styles.background.hex == variables["surface"]

            # /model lists what the scheduler can use
            editor.load_text("/model")
            await pilot.press("enter")
            await pilot.pause()
            joined = " ".join(b["text"] for b in app.view.blocks if b["kind"] == "system")
            assert "会话模型" in joined and "fake/m" in joined
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
