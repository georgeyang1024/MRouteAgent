"""Historical cached-token backfill: dry-run, write, and repeatability."""
import json

from mrouteagent.backfill import backfill


def add_call(db, task_id, usage):
    db.add_event(task_id, "llm_call", {"usage": usage, "content": "reply"})


def test_backfill_is_read_only_then_repeatable(db, tmp_path):
    db.insert_task("t1", "one", str(tmp_path), "test")
    db.insert_task("early", "old", str(tmp_path), "test")
    add_call(db, "t1", {"prompt_tokens_details": {"cached_tokens": 8}})
    add_call(db, "t1", {"prompt_cache_hit_tokens": 5})
    db.log_model_usage(1, "t1", None, "m", 10, 2)
    db.log_model_usage(2, "t1", None, "m", 11, 3)
    add_call(db, "early", {"prompt_cache_hit_tokens": 7})

    dry = backfill(db.path)
    assert dry["write"] is False
    assert (dry["task_rows"], dry["usage_rows"], dry["unmatched_tasks"]) == (2, 2, 1)
    assert db.get_task("t1")["cached_tokens"] == 0
    assert db.one("SELECT cached_tokens FROM model_usage WHERE task_id = 't1'")["cached_tokens"] == 0
    assert dry["task_sample"][0]["event_values"] == [8, 5]
    assert dry["task_sample"][0]["new"] == 13

    written = backfill(db.path, write=True)
    assert (written["task_rows"], written["usage_rows"], written["unmatched_tasks"]) == (2, 2, 1)
    assert db.get_task("t1")["cached_tokens"] == 13
    assert db.get_task("early")["cached_tokens"] == 7
    assert db.all("SELECT cached_tokens, prompt_tokens, completion_tokens FROM model_usage ORDER BY id") == [
        {"cached_tokens": 8, "prompt_tokens": 10, "completion_tokens": 2},
        {"cached_tokens": 5, "prompt_tokens": 11, "completion_tokens": 3},
    ]
    again = backfill(db.path, write=True)
    assert (again["task_rows"], again["usage_rows"]) == (0, 0)


def test_backfill_uses_openai_precedence_and_missing_as_zero(db, tmp_path):
    db.insert_task("t", "one", str(tmp_path), "test")
    add_call(db, "t", {"prompt_tokens_details": {"cached_tokens": 4},
                        "prompt_cache_hit_tokens": 99})
    add_call(db, "t", {})
    db.log_model_usage(1, "t", None, "m", 1, 1)
    db.log_model_usage(2, "t", None, "m", 2, 2)
    result = backfill(db.path, write=True)
    assert result["task_sample"][0]["event_values"] == [4, 0]
    assert db.get_task("t")["cached_tokens"] == 4
