"""The first-install copy from the home: skills and MCP servers.

The seed runs once, copies into the system skills directory and the
`downstream` table, and never overwrites what the system config already has.
Nothing reads the home afterwards.
"""

import json

from mrouteagent import seed


def _skill(root, name, description, where=".claude/skills", body="Do the thing."):
    d = root / where / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n", encoding="utf-8")
    return d


def _home(tmp_path, **servers):
    """A home with one skill in each of the two folders and MCP servers in
    ~/.mcp.json, plus the unrelated keys a real ~/.claude.json has."""
    home = tmp_path / "home"
    _skill(home, "greet", "how to greet")
    _skill(home, "lint", "how to lint", where=".agents/skills")
    (home / ".mcp.json").write_text(json.dumps({"mcpServers": servers or {"docs": {"url": "http://127.0.0.1:9000/mcp"}}}),
                                    encoding="utf-8")
    (home / ".claude.json").write_text(json.dumps({"numStartups": 12, "theme": "dark", "mcpServers": {
        "run": {"command": "npx", "args": ["-y", "x"], "env": {"K": "V"}},
        "weird": {"type": "sse", "url": "http://127.0.0.1:1"},
    }}), encoding="utf-8")
    return home


def _system_dir(tmp_path, monkeypatch):
    root = tmp_path / "data" / "skills"
    monkeypatch.setattr(seed, "marker_path", lambda: root.parent / seed.MARKER)
    monkeypatch.setattr("mrouteagent.skills.SYSTEM_SKILLS_ROOT", str(root))
    return root


def test_first_start_copies_the_home_skills_and_servers(db, tmp_path, monkeypatch):
    from mrouteagent import skills

    home = _home(tmp_path)
    root = _system_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(seed, "home_candidates", lambda: [home])

    got = seed.seed_once(db, background=False)
    assert sorted(got["skills"]) == ["greet", "lint"]
    assert sorted(got["mcp"]) == ["docs", "run"]  # the unsupported sse server is skipped, not fatal
    assert [s["name"] for s in skills.system_skills()] == ["greet", "lint"]
    rows = {r["name"]: json.loads(r["config"]) for r in db.all("SELECT name, config FROM downstream")}
    assert rows["docs"] == {"type": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {}}
    assert rows["run"] == {"type": "stdio", "command": "npx", "args": ["-y", "x"], "env": {"K": "V"}}
    assert all(r["enabled"] == 1 for r in db.all("SELECT enabled FROM downstream"))
    # the copy is a copy: the system directory stands on its own, and no
    # staging directory is left behind
    assert (root / "greet" / "SKILL.md").is_file()
    assert sorted(p.name for p in root.iterdir()) == ["greet", "lint"]
    assert json.loads(seed.marker_path().read_text(encoding="utf-8"))["homes"] == [str(home)]

    # it runs exactly once: a skill added to the home later is not picked up
    _skill(home, "release", "how to release")
    assert seed.seed_once(db) == {"homes": [], "skills": [], "mcp": [], "skipped": True}
    assert [s["name"] for s in skills.system_skills()] == ["greet", "lint"]


def test_the_copy_never_replaces_what_the_system_config_already_has(db, tmp_path, monkeypatch):
    from mrouteagent import skills

    home = _home(tmp_path)
    root = _system_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(seed, "home_candidates", lambda: [home])
    _skill(root, "greet", "the system's own version", where="")
    db.execute("INSERT INTO downstream(name, config) VALUES('docs', ?)",
               ('{"type":"http","url":"http://keep","headers":{}}',))

    got = seed.seed_once(db, background=False)
    assert got["skills"] == ["lint"] and got["mcp"] == ["run"]
    listed = {s["name"]: s for s in skills.system_skills()}
    assert listed["greet"]["description"] == "the system's own version"
    rows = {r["name"]: json.loads(r["config"]) for r in db.all("SELECT name, config FROM downstream")}
    assert rows["docs"]["url"] == "http://keep"


def test_an_empty_or_broken_home_is_silent(db, tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    root = _system_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(seed, "home_candidates", lambda: [empty])
    assert seed.seed_once(db, background=False) == {"homes": [str(empty)], "skills": [], "mcp": [], "instructions": False, "running": False}
    assert not root.exists()
    assert db.all("SELECT * FROM downstream") == []
    assert seed.marker_path().exists()  # the scan does not repeat on every start

    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".mcp.json").write_text("{not json", encoding="utf-8")
    _skill(broken, "escape", "x")
    (broken / ".claude" / "skills" / "escape" / "SKILL.md").write_text("---\nname: ../evil\n---\nx\n", encoding="utf-8")
    monkeypatch.setattr(seed, "home_candidates", lambda: [broken])
    seed.marker_path().unlink()
    got = seed.seed_once(db, background=False)
    assert got["skills"] == [] and got["mcp"] == []
    assert not root.exists()  # a front matter that names a path is dropped, not followed


def test_the_skills_copy_runs_behind_the_starting_service(db, tmp_path, monkeypatch):
    """The CLI starts the copy on a thread and reports through `on_done`, so a
    slow home never holds up the panel or the MCP endpoint."""
    import time

    from mrouteagent import skills

    home = _home(tmp_path)
    root = _system_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(seed, "home_candidates", lambda: [home])
    results: list[dict] = []

    got = seed.seed_once(db, on_done=results.append)
    assert got["running"] is True
    assert got["mcp"] == ["docs", "run"]  # the rows are in before the caller starts
    deadline = time.time() + 5
    while not results and time.time() < deadline:
        time.sleep(0.02)
    assert results and sorted(results[0]["skills"]) == ["greet", "lint"]
    assert [s["name"] for s in skills.system_skills()] == ["greet", "lint"]
    assert seed.marker_path().exists()


def test_named_home_override(tmp_path, monkeypatch):
    home = _home(tmp_path)
    monkeypatch.setenv("MROUTEAGENT_SEED_HOME", str(home))
    assert seed.home_candidates() == [home]


def test_windows_homes_are_scanned_only_where_a_source_lives(tmp_path):
    mnt = tmp_path / "mnt"
    real = mnt / "c" / "Users" / "alice"
    _skill(real, "glab", "how to use glab")
    (real / ".claude.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    other = mnt / "d" / "Users" / "someone"
    (other / ".claude").mkdir(parents=True)  # no skills, no mcp file: not a source
    for name in ("Public", "Default", "All Users"):
        (mnt / "c" / "Users" / name).mkdir(parents=True)
    assert seed.windows_homes(mnt) == [real]


def test_serving_prints_the_copy_and_only_once(db, tmp_path, monkeypatch, capsys):
    from mrouteagent import cli

    home = _home(tmp_path)
    _system_dir(tmp_path, monkeypatch)
    monkeypatch.setattr(seed, "home_candidates", lambda: [home])
    cli.print_seed(seed.seed_once(db, background=False))
    out = capsys.readouterr().out
    assert "greet, lint" in out and "docs, run" in out and str(home) in out

    cli.print_seed(seed.seed_once(db))
    assert capsys.readouterr().out == ""  # a later start says nothing about it

    # a home with nothing in it is silent too
    empty = tmp_path / "empty"
    empty.mkdir()
    seed.marker_path().unlink()
    monkeypatch.setattr(seed, "home_candidates", lambda: [empty])
    cli.print_seed(seed.seed_once(db, background=False))
    assert capsys.readouterr().out == ""
