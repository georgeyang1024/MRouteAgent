"""The scratchpad (ADR 0045): `%TEMP%/mrouteagent`, shared by every session, or
`<data dir>/tmp` when that cannot be written to; named in the prompt of
every turn that can create files and created when such a turn starts."""
import os
import random

from conftest import FakeLLM, add_model, sse
from mrouteagent import scratch
from mrouteagent.agent import Agent, system_prompt
from mrouteagent.db import default_data_dir
from mrouteagent.defaults import DEFAULT_SYSTEM_PROMPT
from mrouteagent.scheduler import Scheduler
from mrouteagent.tasks import TaskManager


def manager(db, fake):
    return TaskManager(db, Agent(db, Scheduler(db, random.Random(0)), None, fake.client()))


def blocked(tmp_path):
    """A temp directory nothing can be created in: it lies under a file."""
    (tmp_path / "a-file").write_text("x")
    return str(tmp_path / "a-file" / "temp")


def test_the_path_is_temp_mrouteagent(db):
    temp = os.environ["TEMP"]  # conftest: the same for TEMP and TMPDIR, off the real one
    assert scratch.temp_dir() == temp
    assert not os.path.exists(os.path.join(temp, "mrouteagent"))
    assert scratch.path(db.path) == os.path.join(temp, "mrouteagent")
    assert os.path.isdir(scratch.path(db.path))  # created when it was checked
    assert os.listdir(scratch.path(db.path)) == []  # and the probe file is gone


def test_the_temp_directory_comes_from_the_environment_never_the_current_one(monkeypatch):
    monkeypatch.setattr(scratch, "IS_WINDOWS", True)
    monkeypatch.setenv("TEMP", "E:\\Temp")
    monkeypatch.setenv("TMP", "F:\\Tmp")
    assert scratch.temp_dir() == "E:\\Temp"
    monkeypatch.delenv("TEMP")
    assert scratch.temp_dir() == "F:\\Tmp"
    monkeypatch.delenv("TMP")
    assert scratch.temp_dir() == "" and scratch.preferred() == ""  # no guess, straight to the fallback
    monkeypatch.setattr(scratch, "IS_WINDOWS", False)
    monkeypatch.setenv("TEMP", "E:\\Temp")  # means nothing here
    monkeypatch.setenv("TMPDIR", "/var/tmp/x")
    assert scratch.temp_dir() == "/var/tmp/x"
    monkeypatch.delenv("TMPDIR")
    assert scratch.temp_dir() == "/tmp"


def test_an_unwritable_temp_falls_back_to_the_data_directory_and_stays(db, tmp_path, monkeypatch):
    monkeypatch.setenv("TEMP", blocked(tmp_path))
    monkeypatch.setenv("TMPDIR", blocked(tmp_path))
    data_tmp = os.path.join(os.path.dirname(os.path.abspath(db.path)), "tmp")
    assert scratch.path(db.path) == data_tmp and os.path.isdir(data_tmp)
    text = system_prompt(db, "task", str(tmp_path), ["read", "bash"])
    assert f"Scratchpad directory: {data_tmp}" in text
    # decided once: the path in the prompt does not move between turns
    os.remove(tmp_path / "a-file")
    assert scratch.path(db.path) == data_tmp


def test_in_memory_database_falls_back_to_the_default_data_directory():
    assert scratch.fallback(":memory:") == os.path.join(str(default_data_dir()), "tmp")


async def test_nothing_writable_means_no_scratchpad_at_all(db, tmp_path, monkeypatch):
    monkeypatch.setattr(scratch, "_writable", lambda where: False)
    assert scratch.path(db.path) == "" and scratch.ensure(db.path) == ""
    assert "<scratchpad>" not in system_prompt(db, "task", str(tmp_path), ["read", "bash"])
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    tm = manager(db, fake)
    await tm.start()
    assert (await tm.wait(tm.submit("go", str(tmp_path)), 5))["status"] == "succeeded"  # the turn runs anyway
    assert "<scratchpad>" not in fake.requests[0]["messages"][0]["content"]
    await tm.stop()


def test_only_a_turn_that_can_create_files_is_told(db, tmp_path):
    where = scratch.path(db.path)
    for names in (["read", "bash"], ["read", "write"], ["read", "powershell"], ["read", "bash_background"]):
        text = system_prompt(db, "task", str(tmp_path), names)
        assert f"<scratchpad>\nScratchpad directory: {where}. Put temporary files" in text and "{scratch}" not in text
        assert text.index("<scratchpad>") < text.index("</scratchpad>") < text.index("</environment>")
        # what it asks: temp files there, shared so leave others' alone, bash scripts and
        # output there, downloads isolated, full paths
        assert "not in the project or system temp directory" in text and "leave other sessions' files alone" in text
        assert "scripts longer than a couple of lines" in text and "as untrusted" in text and "-I" in text
        assert "complete absolute path" in text
    text = system_prompt(db, "task", str(tmp_path), ["read", "glob", "edit"])
    assert "<scratchpad>" not in text and "{scratch}" not in text
    assert "\n\n</environment>" not in text  # the variable went with its line break


def test_both_paths_when_bash_runs_in_wsl_beside_powershell(monkeypatch):
    monkeypatch.setattr(scratch, "path", lambda db_path: "C:\\Temp\\mrouteagent")  # a Windows service, wherever this runs
    text = scratch.prompt_section(["powershell", "bash"], "data.db")
    assert "Scratchpad directory: C:\\Temp\\mrouteagent (from bash: /mnt/c/Temp/mrouteagent). Put temporary files" in text
    assert "(from bash" not in scratch.prompt_section(["powershell"], "data.db")
    monkeypatch.setattr(scratch, "path", lambda db_path: "/tmp/mrouteagent")  # nothing to map
    assert "(from bash" not in scratch.prompt_section(["powershell", "bash"], "data.db")


def test_a_prompt_saved_before_the_variable_gets_it(db, tmp_path):
    old = DEFAULT_SYSTEM_PROMPT.replace("\n{scratch}", "")
    assert "{scratch}" not in old
    db.set_setting("system_prompt", old)
    text = system_prompt(db, "task", str(tmp_path), ["read", "bash", "bash_background", "bash_output", "bash_kill"])
    assert text.index("</background_shells>") < text.index("<scratchpad>") < text.index("</environment>")
    # older still: neither {shell} nor {background_funs}
    db.set_setting("system_prompt", "OLD {mode} {tools}")
    text = system_prompt(db, "task", str(tmp_path), ["read", "bash"])
    assert text.startswith("OLD ") and "<scratchpad>" in text and "{scratch}" not in text


async def test_every_session_gets_the_same_one_recreated_at_turn_start(db, tmp_path):
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    tm = manager(db, fake)
    await tm.start()
    where = scratch.path(db.path)
    os.rmdir(where)  # cleared away by something else since it was chosen
    assert (await tm.wait(tm.submit("go", str(tmp_path)), 5))["status"] == "succeeded"
    assert os.path.isdir(where)
    chat = tm.create_session(str(tmp_path))
    await tm.wait(tm.send(chat, "one"), 5)
    await tm.wait(tm.send(chat, "two"), 5)
    prompts = [r["messages"][0]["content"] for r in fake.requests]
    assert len(prompts) == 3 and all(f"Scratchpad directory: {where}" in p for p in prompts)
    await tm.stop()


async def test_a_turn_that_cannot_write_is_not_told(db, tmp_path):
    db.set_setting("task_modify_exec", False)
    db.set_setting("task_bash_background", False)
    add_model(db, "m")
    fake = FakeLLM({"m": [sse("done")]})
    tm = manager(db, fake)
    await tm.start()
    assert (await tm.wait(tm.submit("go", str(tmp_path)), 5))["status"] == "succeeded"
    assert "<scratchpad>" not in fake.requests[0]["messages"][0]["content"]
    await tm.stop()



def test_the_retention_sweeps_the_scratchpad(tmp_path, monkeypatch):
    """Files untouched for the retention go, then the directories left empty;
    the scratchpad stays, new files stay, links are not followed (ADR 0106)."""
    import os
    import time
    pad = tmp_path / "pad"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("not the scratchpad's")
    (pad / "old" / "deep").mkdir(parents=True)
    (pad / "mixed").mkdir()
    (pad / "fresh-empty").mkdir()
    files = {"old/deep/a.txt": True, "old/b.txt": True, "mixed/c.txt": True, "mixed/new.txt": False, "top.txt": True}
    for name in files:
        (pad / name).write_text("x")
    os.symlink(outside, pad / "link-out")
    long_ago = time.time() - 40 * 86400
    for name, old in files.items():
        if old:
            os.utime(pad / name, (long_ago, long_ago))
    os.utime(pad / "link-out", (long_ago, long_ago), follow_symlinks=False)
    monkeypatch.setattr(scratch, "path", lambda db_path: str(pad))
    gone = scratch.sweep("data.db", 30)
    left = sorted(str(p.relative_to(pad)) for p in pad.rglob("*"))
    assert left == ["fresh-empty", "mixed", "mixed/new.txt"]  # a new empty directory is someone's, just made
    assert gone == 4 + 1 + 2  # four old files, the link, and the directories old/deep and old
    assert (outside / "keep.txt").exists() and pad.exists()
    assert scratch.sweep("data.db", 30) == 0


def test_the_six_hourly_pass_sweeps_the_scratchpad(tmp_path, monkeypatch):
    import os
    import time
    from starlette.testclient import TestClient
    from mrouteagent.app import State, create_app
    pad = tmp_path / "pad"
    pad.mkdir()
    (pad / "stale.txt").write_text("x")
    long_ago = time.time() - 40 * 86400
    os.utime(pad / "stale.txt", (long_ago, long_ago))
    monkeypatch.setattr(scratch, "path", lambda db_path: str(pad))
    state = State(tmp_path / "data.db")
    with TestClient(create_app(state)):
        for _ in range(100):
            if not (pad / "stale.txt").exists():
                break
            time.sleep(0.05)
    assert not (pad / "stale.txt").exists() and pad.exists()
