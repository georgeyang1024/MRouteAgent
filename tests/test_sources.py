"""System and project sources: skills and MCP servers.

System skills come from the service's own skills directory (never the home
one); project skills and MCP servers come from files in the working folder
(``.mcp.json`` at the repository root). A new conversation reads them once;
the refresh endpoint re-reads them.
"""

import json

import pytest

from conftest import add_model, sse, FakeLLM
from mrouteagent.agent import Agent
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager


def _skill(root, name, description, where=".claude/skills", body="Do the thing."):
    d = root / where / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8")
    return d / "SKILL.md"


# -- project .mcp.json ---------------------------------------------------------

def test_mcp_json_is_read_from_the_repository_root_only(tmp_path):
    from mrouteagent import project_mcp

    repo = tmp_path / "repo"
    work = repo / "pkg"
    work.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9000/mcp"},
        "run": {"command": "npx", "args": ["-y", "x"]},
    }}), encoding="utf-8")
    # a .mcp.json deeper down is not a source: only the repository root counts
    (work / ".mcp.json").write_text(json.dumps({"mcpServers": {"noise": {"url": "http://x"}}}), encoding="utf-8")

    cfg = project_mcp.load(str(work))
    assert sorted(cfg) == ["docs", "run"]
    assert cfg["docs"]["type"] == "http" and cfg["run"]["type"] == "stdio"
    assert project_mcp.repo_root(str(work)) == str(repo)
    assert project_mcp.mcp_path(str(work)) == str(repo / ".mcp.json")
    # outside a repository the directory itself is the root
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / ".mcp.json").write_text(json.dumps({"mcpServers": {"solo": {"url": "http://x"}}}), encoding="utf-8")
    assert sorted(project_mcp.load(str(loose))) == ["solo"]
    # a broken file yields nothing rather than raising
    (repo / ".mcp.json").write_text("{oops", encoding="utf-8")
    assert project_mcp.load(str(work)) == {}


class StubProjectMcp:
    """Stands in for the connection pool: one connected project server."""

    def __init__(self):
        self.tool = ("mcp__docs__search", {
            "type": "function",
            "function": {"name": "mcp__docs__search", "description": "Search docs.",
                         "parameters": {"type": "object", "properties": {}}},
        }, None, "search")
        self.calls = []

    async def ensure(self, cwd):
        pass

    def tools_for(self, cwd):
        return [self.tool]

    async def call(self, conn, tool, arguments):
        self.calls.append((tool, arguments))
        return "found it", False


async def test_project_mcp_tools_follow_their_own_switch(db, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / ".git").mkdir()
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9000/mcp"}}}), encoding="utf-8")
    stub = StubProjectMcp()
    agent = Agent(db, Scheduler(db), None, None, stub)
    settings = {"tavily_api_key": "", "firecrawl_api_key": ""}
    tm = TaskManager(db, agent)
    sid = tm.create_session(str(tmp_path))
    session = db.get_session(sid)

    from mrouteagent.agent import session_options
    from mrouteagent.tools import ToolContext
    ctx = ToolContext(cwd=str(tmp_path), settings=settings)

    # created with the switches on: the project tool is injected
    handlers, _ = agent.toolset(session, settings, ctx)
    assert "mcp__docs__search" in handlers
    # project switch off: gone, and the system side is unaffected
    db.update_session(sid, options=json.dumps({"project_mcp": False}))
    session = db.get_session(sid)
    handlers, _ = agent.toolset(session, settings, ctx)
    assert "mcp__docs__search" not in handlers
    # system switch off: project tools stay, and so do the task tools, which
    # follow the sub-agents switch alone (ADR 0014, revised)
    db.update_session(sid, options=json.dumps({"system_mcp": False}))
    session = db.get_session(sid)
    handlers, _ = agent.toolset(session, settings, ctx)
    assert "mcp__docs__search" in handlers
    assert "mcp__mrouteagent__submit_tasks" in handlers
    # sub-agents off: the task tools go, the MCP tools stay
    db.update_session(sid, options=json.dumps({"tasks": False}))
    handlers, _ = agent.toolset(db.get_session(sid), settings, ctx)
    assert "mcp__docs__search" in handlers and "mcp__mrouteagent__submit_tasks" not in handlers
    await tm.stop()


# -- read once at creation, refresh by hand ------------------------------------

def test_a_new_conversation_caches_the_scan(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent import skills
    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    (tmp_path / ".git").mkdir()
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9000/mcp"}}}), encoding="utf-8")
    _skill(tmp_path, "release", "how to cut a release")
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
        opts = client.get(f"/api/sessions/{sid}").json()["options"]
        assert [s["name"] for s in opts["_skills"]] == ["release"]
        assert list(opts["_project_mcp"]) == ["docs"]

        # a skill added after the conversation was created is invisible until
        # the refresh button re-reads the folder
        _skill(tmp_path, "lint", "how to lint")
        assert [s["name"] for s in client.get(f"/api/sessions/{sid}/skills").json()] == ["release"]
        r = client.post(f"/api/sessions/{sid}/refresh")
        assert r.status_code == 200
        names = [s["name"] for s in client.get(f"/api/sessions/{sid}/skills").json()]
        assert names == ["lint", "release"]
        # the cache followed, and the switches were not touched
        opts = client.get(f"/api/sessions/{sid}").json()["options"]
        assert [s["name"] for s in opts["_skills"]] == ["lint", "release"]
        assert opts["skills"] is True


# -- system skills: imported, never the home directory -------------------------

def test_system_skills_come_from_the_service_directory_not_the_home(tmp_path, monkeypatch):
    from mrouteagent import skills

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    _skill(home, "personal", "never read")
    assert skills.system_skills() == []
    assert skills.discover(str(tmp_path)) == []

    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    _skill(tmp_path / "system", "greet", "how to greet", where="")
    assert [s["name"] for s in skills.system_skills()] == ["greet"]
    # the home skill is still never picked up
    assert "personal" not in [s["name"] for s in skills.discover(str(tmp_path))]


def test_system_skill_import_from_a_local_directory(db, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent import skills
    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    src = tmp_path / "src"
    _skill(src, "greet", "how to greet", where="")
    _skill(src, "lint", "how to lint")  # under .claude/skills: found too

    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        assert client.get("/api/system-skills").json() == []
        r = client.post("/api/system-skills/import", json={"source": "dir", "value": str(src)})
        assert r.status_code == 200 and sorted(r.json()["installed"]) == ["greet", "lint"]
        listed = {s["name"]: s for s in client.get("/api/system-skills").json()}
        assert sorted(listed) == ["greet", "lint"]
        assert listed["greet"]["system"] is True

        # an imported skill follows into every conversation as a system skill
        sid = client.post("/api/sessions", json={"cwd": str(tmp_path)}).json()["id"]
        names = [s["name"] for s in client.get(f"/api/sessions/{sid}/skills").json()]
        assert sorted(names) == ["greet", "lint"]

        # a name conflict is overwritten by a new import
        _skill(src, "greet", "how to greet, the second edition", where="")
        client.post("/api/system-skills/import", json={"source": "dir", "value": str(src)})
        listed = {s["name"]: s for s in client.get("/api/system-skills").json()}
        assert listed["greet"]["description"] == "how to greet, the second edition"

        # deleting removes it from the directory and from the listing
        assert client.delete("/api/system-skills/greet").status_code == 200
        assert client.delete("/api/system-skills/greet").status_code == 404
        assert [s["name"] for s in client.get("/api/system-skills").json()] == ["lint"]

        # a bad source is an error, not a crash
        assert client.post("/api/system-skills/import", json={"source": "dir", "value": "/no/such/dir"}).status_code == 400


def test_system_skill_import_from_a_git_url(tmp_path, monkeypatch):
    from mrouteagent import skills

    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    # a local path works as a git "remote": git clone accepts it
    repo = tmp_path / "remote-repo"
    repo.mkdir()
    _skill(repo, "cloned", "how to clone", where="")
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"],
                   cwd=repo, check=True)
    installed = skills.install_system_skill("git", str(repo))
    assert installed == ["cloned"]
    assert [s["name"] for s in skills.system_skills()] == ["cloned"]


def test_system_skill_import_from_a_zip_url(tmp_path, monkeypatch):
    from mrouteagent import skills

    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    # build a zip with a skill inside and serve it over a local file URL
    import zipfile
    src = tmp_path / "pack"
    _skill(src, "zipped", "how to zip", where="")
    archive = tmp_path / "pack.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for f in src.rglob("*"):
            z.write(f, f.relative_to(src.parent))
    installed = skills.install_system_skill("zip", archive.as_uri())
    assert installed == ["zipped"]
    assert [s["name"] for s in skills.system_skills()] == ["zipped"]


def test_system_skill_import_from_a_local_zip_file(tmp_path, monkeypatch):
    from mrouteagent import skills

    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    # a plain path to a zip on disk, no URL scheme
    import zipfile
    src = tmp_path / "pack"
    _skill(src, "localzip", "how to zip locally", where="")
    archive = tmp_path / "local.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for f in src.rglob("*"):
            z.write(f, f.relative_to(src.parent))
    installed = skills.install_system_skill("zip", str(archive))
    assert installed == ["localzip"]
    assert [s["name"] for s in skills.system_skills()] == ["localzip"]

    # a path that is not a zip, or does not exist, is an error not a crash
    with pytest.raises(ValueError):
        skills.install_system_skill("zip", str(tmp_path / "nope.zip"))
    plain = tmp_path / "plain.zip"
    plain.write_text("not a zip", encoding="utf-8")
    with pytest.raises(ValueError):
        skills.install_system_skill("zip", str(plain))


# -- the connection pool: shared, refcounted ------------------------------------

async def test_project_connections_are_shared_and_released(tmp_path, monkeypatch):
    import asyncio

    from mrouteagent import project_mcp
    from mrouteagent.downstream import Connection

    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9000/mcp"}}}), encoding="utf-8")

    async def fake_run(conn: Connection):
        conn.tools = [{"name": "search", "description": "Search.", "input_schema": {"type": "object", "properties": {}}}]
        conn.state = "connected"
        conn.ready.set()
        await conn.stop.wait()

    monkeypatch.setattr(project_mcp, "run_connection", fake_run)
    pool = project_mcp.ProjectMcpManager()
    await pool.ensure(str(repo))
    for c in pool.roots[str(repo)].values():
        await asyncio.wait_for(c.ready.wait(), 1)
    assert [c["name"] for c in pool.status(str(repo))] == ["docs"]
    tools = pool.tools_for(str(repo))
    assert [t[0] for t in tools] == ["mcp__docs__search"]

    # a config change reconnects: the old connection is told to stop
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9001/mcp"}}}), encoding="utf-8")
    await pool.ensure(str(repo))
    conns = list(pool.roots[str(repo)].values())
    assert len(conns) == 1 and conns[0].config["url"] == "http://127.0.0.1:9001/mcp"

    # releasing the root closes every connection of the repository
    await pool.release(project_mcp.repo_root(str(repo)))
    assert pool.roots.get(str(repo), {}) == {}
    assert pool.tools_for(str(repo)) == []


async def test_deleting_the_last_conversation_releases_the_connections(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / ".mcp.json").write_text(json.dumps({"mcpServers": {
        "docs": {"type": "http", "url": "http://127.0.0.1:9/mcp"}}}), encoding="utf-8")  # unreachable on purpose
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        sid = client.post("/api/sessions", json={"cwd": str(repo)}).json()["id"]
        await state.project_mcp.ensure(str(repo))  # the first turn would do this
        assert [c["name"] for c in state.project_mcp.status(str(repo))] == ["docs"]
        client.delete(f"/api/sessions/{sid}")
        # the only conversation of the repository is gone: nothing keeps the
        # servers alive, so their connections close
        assert state.project_mcp.roots.get(str(repo), {}) == {}
        assert state.project_mcp.status(str(repo)) == []


def test_the_settings_dialog_gets_the_source_paths(tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from mrouteagent import skills
    from mrouteagent.app import State, create_app

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(skills, "SYSTEM_SKILLS_ROOT", str(tmp_path / "system"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    state = State(tmp_path / "panel.db")
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        sid = client.post("/api/sessions", json={"cwd": str(repo)}).json()["id"]
        paths = client.get(f"/api/sessions/{sid}/paths").json()
        assert paths["system_skills_dir"] == str(tmp_path / "system")
        assert paths["project_root"] == str(repo)
        assert paths["mcp_json"] == str(repo / ".mcp.json") and paths["mcp_json_exists"] is False
        (repo / ".mcp.json").write_text("{}", encoding="utf-8")
        paths = client.get(f"/api/sessions/{sid}/paths").json()
        assert paths["mcp_json_exists"] is True


def test_a_system_mcp_server_can_be_edited_without_retyping_its_secrets(tmp_path):
    """The System MCP page edits one server in place: name and config. Values of
    env and headers come back masked from the list, and a masked value keeps
    the stored secret."""
    from starlette.testclient import TestClient

    from mrouteagent.app import State, create_app

    state = State(tmp_path / "panel.db")
    secret = "tvly-dev-0123456789abcdefSECRET"
    state.db.execute("INSERT INTO downstream(name, config, enabled) VALUES(?, ?, 0)", ("tavily", json.dumps(
        {"type": "stdio", "command": "cmd", "args": ["/c", "npx", "-y", "tavily-mcp@latest"],
         "env": {"TAVILY_API_KEY": secret}})))
    state.db.execute("INSERT INTO downstream(name, config, enabled) VALUES(?, ?, 0)", ("docs", json.dumps(
        {"type": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {}})))
    stored = lambda name: json.loads(state.db.one("SELECT config FROM downstream WHERE name = ?", (name,))["config"])
    token = state.db.new_default_token
    with TestClient(create_app(state), headers={"Authorization": f"Bearer {token}"}) as client:
        row = next(s for s in client.get("/api/downstream").json() if s["name"] == "tavily")
        shown = row["config"]
        assert shown["env"]["TAVILY_API_KEY"] != secret  # masked in the list

        # fix the command, send the masked key back as it was shown
        edited = {**shown, "command": "npx", "args": ["-y", "tavily-mcp@latest"]}
        assert client.put(f"/api/downstream/{row['id']}", json={"name": "tavily", "config": edited}).status_code == 200
        cfg = stored("tavily")
        assert cfg["command"] == "npx" and cfg["args"] == ["-y", "tavily-mcp@latest"]
        assert cfg["env"] == {"TAVILY_API_KEY": secret}

        # a value typed in replaces the secret; a new key is added as typed
        edited["env"] = {"TAVILY_API_KEY": "tvly-new", "DEBUG": "1"}
        assert client.put(f"/api/downstream/{row['id']}", json={"name": "search", "config": edited}).status_code == 200
        assert stored("search")["env"] == {"TAVILY_API_KEY": "tvly-new", "DEBUG": "1"}
        assert state.db.one("SELECT id FROM downstream WHERE name = 'tavily'") is None  # renamed, not copied

        # what the import refuses, the edit refuses too; names stay unique
        r = client.put(f"/api/downstream/{row['id']}", json={"name": "search", "config": {"type": "stdio"}})
        assert r.status_code == 400 and "command" in r.json()["detail"]
        assert client.put(f"/api/downstream/{row['id']}", json={"name": " ", "config": edited}).status_code == 400
        assert client.put(f"/api/downstream/{row['id']}", json={"name": "docs", "config": edited}).status_code == 409
        assert client.put("/api/downstream/999", json={"name": "x", "config": edited}).status_code == 404
        r = client.put(f"/api/downstream/{row['id']}", json={"name": "x", "config": edited},
                       headers={"Authorization": "Bearer nat_wrong"})
        assert r.status_code == 401  # a write: it needs a valid access token
        assert stored("search")["command"] == "npx"  # none of the refused edits changed it


async def test_a_connection_keeps_what_the_server_says_about_itself(tmp_path):
    """serverInfo (title, version, description) and the instructions of the
    handshake are kept on the connection, for the System MCP page to show."""
    import asyncio
    import sys

    from mrouteagent.downstream import Connection, run_connection, server_about

    script = tmp_path / "about_server.py"
    script.write_text(
        "from mcp.server.mcpserver import MCPServer\n"
        "app = MCPServer('about-demo', title='About Demo', version='1.2.3',\n"
        "                description='Answers questions about demos.',\n"
        "                instructions='Call echo first.\\nThen ask again.')\n"
        "@app.tool()\n"
        "def echo(text: str) -> str:\n"
        "    '''Say it back.'''\n"
        "    return text\n"
        "app.run()\n", encoding="utf-8")
    conn = Connection(id=1, name="about", config={"type": "stdio", "command": sys.executable,
                                                  "args": [str(script)], "env": {}})
    runner = asyncio.create_task(run_connection(conn))
    try:
        await asyncio.wait_for(conn.ready.wait(), 30)
        assert conn.state == "connected", conn.error
        assert conn.info == {"title": "About Demo", "version": "1.2.3", "description": "Answers questions about demos."}
        assert conn.instructions == "Call echo first.\nThen ask again."
        assert [t["name"] for t in conn.tools] == ["echo"]
    finally:
        conn.stop.set()
        await asyncio.wait_for(runner, 10)
    assert server_about(None) == {}  # a server that did not identify itself


def test_the_system_mcp_list_carries_the_servers_own_description(tmp_path):
    from starlette.testclient import TestClient

    from mrouteagent.app import State, create_app

    state = State(tmp_path / "panel.db")
    state.db.execute("INSERT INTO downstream(name, config, enabled) VALUES('docs', ?, 0)",
                     (json.dumps({"type": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {}}),))
    with TestClient(create_app(state)) as client:
        conn = next(iter(state.downstream.conns.values()))
        conn.info, conn.instructions = {"version": "2.0"}, "Search before you write."
        row = client.get("/api/downstream").json()[0]
        assert row["info"] == {"version": "2.0"} and row["instructions"] == "Search before you write."
