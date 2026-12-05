"""The web terminal (ADR 0062): one shared shell on the service, reached over
a WebSocket by tokens ticked for the terminal (ADR 0061)."""
import asyncio
import json
import sys

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from mrouteagent.app import State, create_app
from mrouteagent.terminal import TerminalHub, available_shells

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the pty half; ConPTY is tried by hand")


class FakeSocket:
    """What TerminalHub.serve needs of a Starlette WebSocket."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: asyncio.Queue = asyncio.Queue()
        self.output = ""

    async def receive(self):
        return await self.inbox.get()

    async def send_text(self, text):
        await self.sent.put(json.loads(text))

    async def close(self, code=1000):
        await self.sent.put({"type": "closed", "code": code})

    def push(self, **msg):
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(msg)})

    def hang_up(self):
        self.inbox.put_nowait({"type": "websocket.disconnect"})

    async def until(self, pred, timeout=10):
        """Read what the hub sent until `pred(message)` holds; output piles up in `self.output`."""
        async def read():
            while True:
                msg = await self.sent.get()
                if msg["type"] == "output":
                    self.output += msg["data"]
                if pred(msg):
                    return msg
        return await asyncio.wait_for(read(), timeout)

    async def until_output(self, text, timeout=10):
        if text in self.output:
            return
        await self.until(lambda m: text in self.output, timeout)


def connect(hub, token_id=1, allowed=lambda: True, **size):
    ws = FakeSocket()
    task = asyncio.ensure_future(hub.serve(ws, token_id, {"type": "auth", **size}, allowed))
    return ws, task


async def finish(*pairs):
    for ws, task in pairs:
        ws.hang_up()
    await asyncio.wait_for(asyncio.gather(*(task for _, task in pairs)), 5)


def test_shells_are_found():
    shells = available_shells()
    assert shells and all(s.argv for s in shells)
    assert len({s.id for s in shells}) == len(shells)


async def test_entering_starts_a_shell_that_runs_commands(tmp_path):
    hub = TerminalHub(cwd=tmp_path)
    ws, task = connect(hub, cols=120, rows=40)
    hello = await ws.until(lambda m: m["type"] == "hello")
    assert hello["shells"] and hello["default"] == hello["shells"][0]["id"]
    started = await ws.until(lambda m: m["type"] == "state")
    assert started["running"] and started["reset"] and started["shell"] == hello["default"]
    assert hub.size == (120, 40)
    ws.push(type="input", data="echo nl$((40+2))ok; pwd\r")
    await ws.until_output("nl42ok")
    await ws.until_output(str(tmp_path))  # starts in the directory it was given
    await finish((ws, task))
    assert hub.running  # nobody watching, still there
    await hub.close()
    assert not hub.running


async def test_a_viewer_coming_back_gets_the_recent_output_and_viewers_share_one_shell(tmp_path):
    hub = TerminalHub(cwd=tmp_path)
    first, t1 = connect(hub)
    await first.until(lambda m: m["type"] == "state" and m["running"])
    first.push(type="input", data="echo before$((1+1))\r")
    await first.until_output("before2")
    await finish((first, t1))
    again, t2 = connect(hub, token_id=2)
    hello = await again.until(lambda m: m["type"] == "hello")
    assert hello["running"]
    await again.until_output("before2")  # replayed
    other, t3 = connect(hub, token_id=3)
    await other.until(lambda m: m["type"] == "hello")
    again.push(type="input", data="echo shared$((2+3))\r")
    await again.until_output("shared5")
    await other.until_output("shared5")  # the same shell
    await finish((again, t2), (other, t3))
    await hub.close()


async def test_exit_stop_and_restart(tmp_path):
    hub = TerminalHub(cwd=tmp_path)
    ws, task = connect(hub)
    await ws.until(lambda m: m["type"] == "state" and m["running"])
    ws.push(type="input", data="exit 3\r")
    exited = await ws.until(lambda m: m["type"] == "state" and not m["running"])
    assert exited["exit_code"] == 3 and not hub.running
    # restart with a chosen shell
    shells = available_shells()
    ws.push(type="start", shell=shells[-1].id)
    restarted = await ws.until(lambda m: m["type"] == "state" and m["running"])
    assert restarted["reset"] and restarted["shell"] == shells[-1].id and restarted["exit_code"] is None
    ws.push(type="stop")
    stopped = await ws.until(lambda m: m["type"] == "state" and m.get("stopped"))
    assert not stopped["running"] and not hub.running
    # a new viewer finds no shell and starts the one chosen last
    await finish((ws, task))
    ws2, t2 = connect(hub)
    again = await ws2.until(lambda m: m["type"] == "state" and m["running"])
    assert again["shell"] == shells[-1].id
    await finish((ws2, t2))
    await hub.close()


async def test_losing_the_terminal_drops_only_that_token(tmp_path):
    hub = TerminalHub(cwd=tmp_path)
    allowed = {1: True, 2: True}
    mine, t1 = connect(hub, token_id=1, allowed=lambda: allowed[1])
    theirs, t2 = connect(hub, token_id=2, allowed=lambda: allowed[2])
    await mine.until(lambda m: m["type"] == "state" and m["running"])
    await theirs.until(lambda m: m["type"] == "hello")
    hub.revoke(1)  # what the token API does
    assert (await mine.until(lambda m: m["type"] == "closed"))["code"] == 4403
    await asyncio.wait_for(t1, 5)
    assert hub.running and len(hub.viewers) == 1
    # and the check on every message, for changes the API did not see
    allowed[2] = False
    theirs.push(type="input", data="echo should-not-run\r")
    assert (await theirs.until(lambda m: m["type"] == "closed"))["code"] == 4403
    await asyncio.wait_for(t2, 5)
    assert "should-not-run" not in theirs.output and hub.running
    await hub.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="holds the terminal through /proc")
async def test_something_holding_the_terminal_open_does_not_hang_the_stop(tmp_path):
    """No end of file comes while a process outside the shell's group (here:
    this test) still has the terminal open; the stop lets go after the grace."""
    import os

    hub = TerminalHub(cwd=tmp_path)
    ws, task = connect(hub)
    await ws.until(lambda m: m["type"] == "state" and m["running"])
    held = os.open(f"/proc/{hub._pty.pid}/fd/0", os.O_RDWR | os.O_NOCTTY)
    try:
        ws.push(type="stop")
        await ws.until(lambda m: m["type"] == "state" and m.get("stopped"), timeout=15)
        assert not hub.running
    finally:
        os.close(held)
    await finish((ws, task))
    await hub.close()


async def test_only_one_viewer_answers_the_shell_and_the_replay_is_marked(tmp_path):
    """Every xterm answers the shell's queries; the page drops its answers to
    the replay and marks the rest `auto`, and only the viewer that acted last
    gets those through."""
    from mrouteagent.terminal import Viewer

    hub = TerminalHub(cwd=tmp_path)
    first, t1 = connect(hub, token_id=1)
    await first.until(lambda m: m["type"] == "state" and m["running"])
    first.push(type="input", data="echo mark$((5*5))\r")
    await first.until_output("mark25")
    second, t2 = connect(hub, token_id=2)
    replay = await second.until(lambda m: m["type"] == "output")
    assert replay.get("replay") is True and "mark25" in replay["data"]
    # both xterms answer the same query: only the lead's answer counts
    second.push(type="input", data="echo from-second$((1+1))\r", auto=True)
    first.push(type="input", data="echo from-first$((2+2))\r", auto=True)
    await first.until_output("from-first4")
    assert "from-second2" not in first.output
    # typing makes a viewer the lead
    second.push(type="input", data="echo typed$((3+3))\r")
    await second.until_output("typed6")
    first.push(type="input", data="echo late-first$((4+4))\r", auto=True)
    second.push(type="input", data="echo late-second$((5+5))\r", auto=True)
    await second.until_output("late-second10")
    assert "late-first8" not in second.output
    await finish((first, t1), (second, t2))
    await hub.close()
    # a waiting replay never takes live output in
    v = Viewer(1)
    v.put({"type": "output", "data": "old", "replay": True})
    v.put({"type": "output", "data": "new"})
    v.put({"type": "output", "data": "er"})
    assert [i["data"] for i in v.items] == ["old", "newer"]


def test_the_socket_wants_a_token_ticked_for_the_terminal(tmp_path):
    state = State(tmp_path / "data.db")
    state.terminal.cwd = str(tmp_path)
    admin = state.db.list_tokens()[0]
    plain = state.db.create_token("plain")["token"]
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {admin['token']}"}) as c:
        def closed_with(first):
            with c.websocket_connect("/api/terminal") as ws:
                if isinstance(first, str):
                    ws.send_text(first)
                else:
                    ws.send_json(first)
                with pytest.raises(WebSocketDisconnect) as e:
                    ws.receive_json()
                return e.value.code

        assert closed_with({"type": "auth", "token": "nat_wrong"}) == 4401
        assert closed_with({"type": "auth", "token": plain}) == 4403
        assert closed_with("not json") == 4400
        assert closed_with({"type": "input", "data": "ls\r"}) == 4400
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/api/terminal", headers={"origin": "http://evil.example"}) as ws:
                ws.receive_json()

        with c.websocket_connect("/api/terminal") as ws:
            ws.send_json({"type": "auth", "token": admin["token"], "cols": 90, "rows": 20})
            assert ws.receive_json()["type"] == "hello"
            assert ws.receive_json() == {"type": "state", "shell": state.terminal.shells[0].id,
                                         "running": True, "exit_code": None, "reset": True}
            # the administrator takes the terminal from the very token this socket uses
            assert c.put(f"/api/tokens/{admin['id']}", json={"terminal": False}).status_code == 200
            with pytest.raises(WebSocketDisconnect) as e:
                while True:
                    ws.receive_json()
            assert e.value.code == 4403
        assert state.terminal.running  # the shell stays for everyone else
    assert not state.terminal.running  # the service stopped: so did the shell
