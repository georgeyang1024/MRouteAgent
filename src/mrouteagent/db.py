"""SQLite storage for configuration, tasks and traces.

One connection guarded by a lock. Every call is short, so calling it straight
from the event loop is fine for a single-user local service.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import datetime
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import files
from .auth import hash_token, new_token
from .defaults import DEFAULT_SETTINGS, RETENTION_MAX, RETENTION_MIN

log = logging.getLogger(__name__)


class LastAdminError(ValueError):
    """A change that would leave no administrator token (ADR 0061)."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- Team messages (spec 0121): user messages and member replies in group chats.
-- Each row is one message in a group conversation; user messages have kind='user',
-- member replies have kind='reply' or kind='notice'. Speaker is the agent name.
CREATE TABLE IF NOT EXISTS team_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL DEFAULT 'user',  -- 'user' | 'reply' | 'notice'
  speaker TEXT NOT NULL DEFAULT '',   -- agent name (empty for user messages)
  task_id TEXT NOT NULL DEFAULT '',   -- task id if from a member turn, else ''
  text TEXT NOT NULL DEFAULT '',
  withdrawn INTEGER NOT NULL DEFAULT 0,  -- 列保留作历史兼容；撤回即删行，不再写 1（ADR 0129）
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS team_messages_group ON team_messages(group_id, created_at);
-- 接力队列（ADR 0121，票 04）：一条带有效点名的群消息一个 job，按 mentions 顺序
-- 逐个派给成员。position 是下一个要派的下标；receipts 按 position 记已派发轮次，
-- 监听用 task_id 反查它属于哪个 job（存库，可重启）。job 做完即删行。
CREATE TABLE IF NOT EXISTS team_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  message_id INTEGER NOT NULL,  -- 群时间线 user 行的 id
  mentions TEXT NOT NULL DEFAULT '[]',  -- JSON 列表，成员 agent 名（'' = 通用成员）
  position INTEGER NOT NULL DEFAULT 0,
  receipts TEXT NOT NULL DEFAULT '[]',  -- JSON 列表，与 mentions 同长的回执（未派为 ''）
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS team_jobs_group ON team_jobs(group_id, id);
-- 群聊摘要（ADR 0121，票 09）：一群一行。through_id 是已摘要到的时间线 id，
-- text 是注入成员用的摘要，count 是它覆盖的活跃行数（群视图据此提示）。
-- 摘要文本留在群上，不写回 team_messages。
CREATE TABLE IF NOT EXISTS team_summaries (
  group_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  through_id INTEGER NOT NULL DEFAULT 0,
  count INTEGER NOT NULL DEFAULT 0,
  text TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS providers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  base_url TEXT NOT NULL,
  api_key TEXT NOT NULL DEFAULT '',
  api_key_env TEXT NOT NULL DEFAULT '',
  api_protocol TEXT NOT NULL DEFAULT 'chat_completions',
  enabled INTEGER NOT NULL DEFAULT 1
);
-- Generation services (ADR 0091): one row per card, keyed by kind. The key is
-- plaintext here, deliberately outside `settings` (GET /api/settings is public).
-- Never hand this row to a client unchanged: the API replaces api_key with a set flag.
CREATE TABLE IF NOT EXISTS generation_services (
  kind TEXT PRIMARY KEY,
  protocol TEXT NOT NULL DEFAULT 'openai',
  base_url TEXT NOT NULL DEFAULT '',
  api_key TEXT NOT NULL DEFAULT '',
  timeout_s REAL NOT NULL DEFAULT 60,
  model TEXT NOT NULL DEFAULT '',
  size TEXT NOT NULL DEFAULT '',
  batch_size INTEGER NOT NULL DEFAULT 1,
  workflow_template TEXT NOT NULL DEFAULT '',
  body_template TEXT NOT NULL DEFAULT ''
);
-- Generation jobs (ADR 0091): one row per submission, the record of what was
-- asked and what came of it. The worker is generation.py. No foreign key to
-- sessions on purpose: deleting a session must not cancel or erase a job that
-- is already running. `results` is a JSON array of {path, bytes, note}.
CREATE TABLE IF NOT EXISTS gen_jobs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  protocol TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  prompt TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL DEFAULT '',
  reference TEXT NOT NULL DEFAULT '',
  -- Requested video length in whole seconds; 0 on image jobs (no such notion).
  duration INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'queued',
  error TEXT NOT NULL DEFAULT '',
  results TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL,
  started_at REAL,
  ended_at REAL
);
CREATE INDEX IF NOT EXISTS gen_jobs_session ON gen_jobs(session_id, created_at);
CREATE TABLE IF NOT EXISTS models (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
  model TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  tier INTEGER NOT NULL DEFAULT 1,
  context_window INTEGER NOT NULL,
  max_output_tokens INTEGER,
  concurrency INTEGER NOT NULL DEFAULT 0,
  effort_param TEXT NOT NULL DEFAULT '',
  effort_value TEXT NOT NULL DEFAULT '',
  vision INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1,
  cooldown_until REAL NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  -- yuan per million tokens (ADR 0105); NULL input/output: not billed
  price_input REAL,
  price_output REAL,
  price_cache REAL
);
CREATE TABLE IF NOT EXISTS downstream (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  config TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS projects (
  cwd TEXT PRIMARY KEY,
  options TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  cwd TEXT NOT NULL,
  source TEXT NOT NULL,
  caller TEXT NOT NULL DEFAULT '',
  agent TEXT NOT NULL DEFAULT '',
  model_id INTEGER,
  auto_order TEXT,
  last_model_id INTEGER,
  marker TEXT NOT NULL DEFAULT '',
  flag TEXT NOT NULL DEFAULT '',
  ext_source TEXT NOT NULL DEFAULT '',
  ext_conversation TEXT NOT NULL DEFAULT '',
  -- agent 团队（ADR 0121）：成员会话存群容器的 id；群容器自身为 ''。
  team_id TEXT NOT NULL DEFAULT '',
  team_seen INTEGER NOT NULL DEFAULT 0,
  options TEXT NOT NULL DEFAULT '{}',
  messages TEXT NOT NULL DEFAULT '[]',
  -- 共享文件的随机会话级 32 位 hex 标识（ADR 0143）；不是会话 id。
  share_id TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  deleted_at REAL
);
CREATE INDEX IF NOT EXISTS sessions_updated ON sessions(updated_at);
-- The system prompt versions (ADR 0110): every composition of the template,
-- the mode sections and the operation guidance of one configuration is stored
-- once, with the session-level variables ({session_id}, {cwd}, {tools}, {date})
-- still placeholders so sessions sharing a configuration share the row.
CREATE TABLE IF NOT EXISTS system_prompts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  hash TEXT NOT NULL UNIQUE,
  content TEXT NOT NULL,
  created_at REAL NOT NULL
);
-- The system prompt snapshots (ADR 0110): the version a session's turns use,
-- the moment it was composed (a snapshot from an earlier day refreshes: the
-- date line breaks the cache anyway) and the flag a switch change of the
-- session itself sets. No such columns on sessions: the snapshot lives
-- here, keyed by session.
CREATE TABLE IF NOT EXISTS system_prompt_snapshots (
  session_id TEXT PRIMARY KEY,
  prompt_id INTEGER NOT NULL,
  stale INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  agent_sig TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  mode TEXT NOT NULL DEFAULT 'task',
  instruction TEXT NOT NULL,
  cwd TEXT NOT NULL,
  caller TEXT NOT NULL DEFAULT '',
  agent TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  result TEXT,
  error TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  models TEXT NOT NULL DEFAULT '[]',
  rounds INTEGER NOT NULL DEFAULT 0,
  tool_calls INTEGER NOT NULL DEFAULT 0,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens INTEGER NOT NULL DEFAULT 0,
  timeout_s REAL,
  gen_ms REAL NOT NULL DEFAULT 0,
  context_tokens INTEGER NOT NULL DEFAULT 0,
  context_window INTEGER NOT NULL DEFAULT 0,
  depends_on TEXT NOT NULL DEFAULT '[]',
  attachments TEXT NOT NULL DEFAULT '[]',
  exchange INTEGER NOT NULL DEFAULT 0,
  meta TEXT NOT NULL DEFAULT '{}',
  -- 定稿回复里识别出的共享文件相对路径，JSON 数组（ADR 0143）。
  shared_files TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS tasks_created ON tasks(created_at);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  type TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  sender TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  created_at REAL NOT NULL,
  read_at REAL
);
CREATE INDEX IF NOT EXISTS task_messages_task ON task_messages(task_id, status);
CREATE TABLE IF NOT EXISTS tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  token TEXT NOT NULL DEFAULT '',
  token_hash TEXT NOT NULL UNIQUE,
  prefix TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_used_at REAL,
  external INTEGER NOT NULL DEFAULT 0,
  admin INTEGER NOT NULL DEFAULT 0,
  terminal INTEGER NOT NULL DEFAULT 0,
  webhook INTEGER NOT NULL DEFAULT 0,
  computer INTEGER NOT NULL DEFAULT 0,
  -- API 接入（三入口合一）与界面操作权限（ADR 0144/0145/0146）。
  -- 旧列 external/webhook/a2a 留表只为升级与退回旧版本，运行逻辑不再读写。
  api INTEGER NOT NULL DEFAULT 0,
  panel INTEGER NOT NULL DEFAULT 1
);
-- Computers (ADR 0130): remote MRouteAgent instances a turn can be dispatched to.
-- The token is stored in plain text like provider keys (never returned by the API).
CREATE TABLE IF NOT EXISTS computers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  backend TEXT NOT NULL DEFAULT 'mrouteagent',
  target TEXT NOT NULL DEFAULT 'remote',
  url TEXT NOT NULL,
  token TEXT NOT NULL DEFAULT '',
  workdir TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'unknown',
  status_error TEXT NOT NULL DEFAULT '',
  latency_ms REAL,
  remote_version TEXT NOT NULL DEFAULT '',
  remote_backends TEXT NOT NULL DEFAULT '[]',
  instance_id TEXT NOT NULL DEFAULT '',
  last_checked_at REAL,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id, id);
-- Action records for the "changes drawer" (spec 0113 / ADR 0113): one row per revert (per record, per file, or edit apply) performed on a session. ts = time, data = JSON text.
-- 远程 A2A 自定义 Agent（ADR 0149）：token 明文存库，接口只回 has_token。
CREATE TABLE IF NOT EXISTS remote_agents (
  name TEXT PRIMARY KEY,
  display_name TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  icon TEXT NOT NULL DEFAULT '🤖',
  url TEXT NOT NULL,
  protocol TEXT NOT NULL DEFAULT '1.0',
  token TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS changes_actions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  task_id TEXT,
  session_id TEXT,
  model TEXT NOT NULL,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens INTEGER NOT NULL DEFAULT 0,
  gen_ms REAL NOT NULL DEFAULT 0,
  response_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS model_usage_ts ON model_usage(ts);
CREATE INDEX IF NOT EXISTS model_usage_rid ON model_usage(response_id);
-- The cost of each call Magpie served, read from its request log (ADR 0105):
-- one row per Magpie request row (`id`), matched to model_usage by the
-- completion id Magpie answered with; in dollars, as Magpie tells it, turned
-- into yuan at the rate of the call's day when read.
CREATE TABLE IF NOT EXISTS provider_costs (
  id TEXT PRIMARY KEY,
  response_id TEXT NOT NULL,
  cost_usd REAL NOT NULL,
  ts REAL NOT NULL DEFAULT 0
);
-- The dollar rate each local day went by (ADR 0105), from the default price
-- table's usd_cny: a row is written on the day the table's rate changes.
CREATE TABLE IF NOT EXISTS fx_rates (
  day TEXT PRIMARY KEY,
  usd_cny REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS provider_costs_rid ON provider_costs(response_id);
-- The price each usage label ("provider/model") went by from a local day on
-- (ADR 0105); kept when the model is deleted, so its usage stays billed.
CREATE TABLE IF NOT EXISTS model_prices (
  model TEXT NOT NULL,
  day TEXT NOT NULL,
  input REAL,
  output REAL,
  cache REAL,
  PRIMARY KEY (model, day)
);
CREATE INDEX IF NOT EXISTS model_usage_model ON model_usage(model);
CREATE INDEX IF NOT EXISTS model_usage_task ON model_usage(task_id);
CREATE TABLE IF NOT EXISTS model_delivery (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  task_id TEXT,
  session_id TEXT,
  model TEXT NOT NULL,
  tool_calls INTEGER NOT NULL DEFAULT 0,
  ms REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS model_delivery_ts ON model_delivery(ts);
CREATE INDEX IF NOT EXISTS model_delivery_model ON model_delivery(model);
CREATE INDEX IF NOT EXISTS model_delivery_task ON model_delivery(task_id);
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  prompt TEXT NOT NULL,
  kind TEXT NOT NULL,
  cron TEXT NOT NULL DEFAULT '',
  at REAL,
  interval_s INTEGER,
  enabled INTEGER NOT NULL DEFAULT 1,
  next_run REAL NOT NULL,
  last_fired_at REAL,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS schedules_next ON schedules(enabled, next_run);
CREATE INDEX IF NOT EXISTS schedules_session ON schedules(session_id);
-- Integrations (ADR 0057): a conversation of an outside system, the turns it
-- sent in, and the numbered events its subscriber reads back.
CREATE TABLE IF NOT EXISTS integration_conversations (
  source TEXT NOT NULL,
  conversation TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  source_name TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'direct',
  cwd TEXT NOT NULL DEFAULT '',
  session_id TEXT,
  extra TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (source, conversation)
);
CREATE TABLE IF NOT EXISTS integration_turns (
  task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  session_id TEXT NOT NULL,
  source TEXT NOT NULL,
  conversation TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'chat',
  message_id TEXT NOT NULL DEFAULT '',
  sender_id TEXT NOT NULL DEFAULT '',
  sender_name TEXT NOT NULL DEFAULT '',
  extra TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS integration_turns_message ON integration_turns(source, message_id) WHERE message_id != '';
CREATE INDEX IF NOT EXISTS integration_turns_session ON integration_turns(session_id, created_at);
CREATE TABLE IF NOT EXISTS integration_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  source TEXT NOT NULL,
  conversation TEXT NOT NULL,
  session_id TEXT,
  task_id TEXT,
  type TEXT NOT NULL,
  data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS integration_events_source ON integration_events(source, id);
CREATE INDEX IF NOT EXISTS integration_events_ts ON integration_events(ts);
-- Archives (ADR 0067): a hard-deleted session keeps its conversation text.
-- The original records (tasks, events, schedules, ...) go; per turn the user
-- message and the final reply stay here, until the retention passes.
CREATE TABLE IF NOT EXISTS archived_sessions (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  cwd TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  caller TEXT NOT NULL DEFAULT '',
  ext_source TEXT NOT NULL DEFAULT '',
  ext_conversation TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  archived_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS archived_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES archived_sessions(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  user_text TEXT NOT NULL DEFAULT '',
  assistant_text TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS archived_messages_session ON archived_messages(session_id, id);
CREATE TABLE IF NOT EXISTS attachments (
  id TEXT PRIMARY KEY,
  mime TEXT NOT NULL,
  width INTEGER NOT NULL,
  height INTEGER NOT NULL,
  bytes INTEGER NOT NULL,
  created_at REAL NOT NULL,
  touched_at REAL NOT NULL,
  task_ids TEXT NOT NULL DEFAULT '[]'
);
-- 上传的文件（spec 0103）：一行是一次上传。同一内容多个会话共用 files/ 里的
-- 一个文件，但各记各的原名和会话 id，删会话时只删它的行，最后一行没了才删文件。
CREATE TABLE IF NOT EXISTS files (
  id TEXT NOT NULL,
  session_id TEXT NOT NULL,
  name TEXT NOT NULL,
  bytes INTEGER NOT NULL,
  created_at REAL NOT NULL,
  PRIMARY KEY (id, session_id)
);
CREATE INDEX IF NOT EXISTS files_id ON files(id);
"""

# `over_limit` is a turn that used up its steps or its time (ADR 0103); it
# replaced `timeout`, whose old rows are renamed on open.
FINAL_STATUSES = ("succeeded", "failed", "over_limit", "cancelled")

# A blank generation card: an unsaved kind still has a full shape for the panel.
GENERATION_SERVICE_DEFAULTS = {
    "protocol": "openai",
    "base_url": "",
    "api_key": "",
    "timeout_s": 300.0,
    "model": "",
    "size": "",
    "batch_size": 1,
    "workflow_template": "",
    "body_template": "",
}

# One generation kind owns one switch in each store (spec 0117).
GENERATION_SWITCH_KEYS = {
    "image": ("image_gen", "default_session_image_gen", "task_generate_image"),
    "video": ("video_gen", "default_session_video_gen", "task_generate_video"),
}


def voids_delivery(type_: str, data: dict) -> bool:
    """成功轮的一件处理过程事件，让它不进交付流水（ADR 0052）：等过槽位，或者
    并发让位换过模型。调用失败过、同模型重试过不再排除——只要最终交付仍由同一个
    模型完成，失败、退避和重试的时间都是人真实等过的，按墙钟计入。换过模型不在这里
    看，它写在任务行的 `models` 列上。"""
    return type_ in ("model_wait", "model_busy")


def voids_timed_out_delivery(type_: str, data: dict) -> bool:
    """超时收尾沿用更严的口径（ADR 0100）：共同排除之外，重试过、以及一次调用因
    超时以外的原因失败，仍然整轮不记。"""
    return (voids_delivery(type_, data) or type_ == "retry"
            or (type_ == "model_failed" and not data.get("timeout")))


def exchange_model(models: str | None) -> str | None:
    """一轮沟通记给哪个模型（ADR 0063）：任务表 `models` 列（JSON 数组）里唯一的
    那个模型标签。列表为空、多于一个或无法解析时返回 None，这一轮没有可记的模型。"""
    try:
        names = json.loads(models or "[]")
    except ValueError:
        return None
    return names[0] if isinstance(names, list) and len(names) == 1 and names[0] else None


def default_data_dir() -> Path:
    override = os.environ.get("MROUTEAGENT_HOME")
    return Path(override) if override else Path.home() / ".mrouteagent"


def run_schema(conn: sqlite3.Connection, script: str) -> None:
    """Run a schema script as one transaction. In autocommit every statement
    commits, and syncs the disk, by itself: the 45 of a new database took more
    than half a second that way, on every start of a fresh data directory and
    in nearly every test."""
    try:
        conn.executescript("BEGIN;\n" + script + "\nCOMMIT;")
    except sqlite3.Error:
        if conn.in_transaction:
            conn.rollback()
        raise


# 一条群时间线行连同它那一轮的概要（票 03 起就在用，票 05 的单行读取复用同一份）。
TEAM_MESSAGE_SELECT = (
    "SELECT tm.id, tm.kind, tm.speaker, tm.task_id, tm.text, tm.created_at, tm.withdrawn, "
    "t.started_at, t.finished_at, t.status AS task_status, t.models, t.tool_calls, "
    "t.meta AS task_meta "
    "FROM team_messages tm LEFT JOIN tasks t ON t.id = tm.task_id")


class Database:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._migrate()
        run_schema(self._conn, SCHEMA)
        self._conn.execute("CREATE INDEX IF NOT EXISTS tasks_session ON tasks(session_id, created_at)")
        # 远程 A2A Agent 名称不分大小写唯一（ADR 0149 §1）；旧库若已有重复行
        # 无法建索引时保留可用（应用层仍按不区分大小写查重）。
        try:
            self._conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS remote_agents_name_nocase ON remote_agents(name COLLATE NOCASE)")
        except sqlite3.IntegrityError:
            log.warning("remote_agents has duplicate names differing only by case; unique index skipped")
        # A settings store from the editable-guidance era (ADR 0110): the
        # section is gone — the lead is fixed text — so the saved section
        # setting goes. The template's {guidance} line stays: it is the
        # placeholder the standing_guidance section fills now.
        self.delete_setting("mode_prompt_guidance")
        # A database from the six-hour-timer era (ADR 0110): snapshots compare
        # no configuration stamp any more — the day rollover refreshes for
        # free — so the stamp setting and the snapshot column go.
        self.delete_setting("prompt_config_rev")
        cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(system_prompt_snapshots)")]
        if "config_rev" in cols:
            self._conn.execute("ALTER TABLE system_prompt_snapshots DROP COLUMN config_rev")
        # The selected agent's configuration fingerprint, so editing the agent
        # or one of its skills gives the session a new prompt version (ADR 0116).
        if cols and "agent_sig" not in cols:
            self._conn.execute("ALTER TABLE system_prompt_snapshots ADD COLUMN agent_sig TEXT NOT NULL DEFAULT ''")
        self.new_default_token: str | None = None  # plaintext of a token created right here, shown once
        if not self.one("SELECT id FROM tokens LIMIT 1"):
            self.new_default_token = self.create_token("default", admin=True)["token"]
        # The name of a token made administrator on this start because none was (ADR 0061).
        self.promoted_admin: str | None = self.ensure_admin()
        # Generation jobs still queued or running belong to a process that is
        # gone: mark them lost once, so nothing is resumed on a new start and
        # nobody is charged twice (ADR 0091). Idempotent: a second start finds
        # nothing left to mark.
        self.gen_jobs_lost: int = self.lose_unfinished_gen_jobs()

    def _migrate(self) -> None:
        """Databases from before sessions existed: give every task its own session."""
        cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(tasks)")]
        if cols and "timeout_s" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN timeout_s REAL")
        if cols and "gen_ms" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN gen_ms REAL NOT NULL DEFAULT 0")
        if cols and "context_tokens" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN context_tokens INTEGER NOT NULL DEFAULT 0")
            self._conn.execute("ALTER TABLE tasks ADD COLUMN context_window INTEGER NOT NULL DEFAULT 0")
        if cols and "cached_tokens" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0")
        # Tasks a task has to wait for, added with submit_tasks: [{"index": 0, "id": "rcpt_…"}].
        if cols and "depends_on" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN depends_on TEXT NOT NULL DEFAULT '[]'")
        # The images a message carries, by id, in the order they were added (ADR 0053).
        if cols and "attachments" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'")
        # 这一轮算不算一次沟通（ADR 0063）：1 算、0 不算。已有的行一律为 0，历史不回填。
        if cols and "exchange" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN exchange INTEGER NOT NULL DEFAULT 0")
        if cols and "meta" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN meta TEXT NOT NULL DEFAULT '{}'")
        # The agent a task actually ran under (spec 0116; '' = main agent).
        if cols and "agent" not in cols:
            self._conn.execute("ALTER TABLE tasks ADD COLUMN agent TEXT NOT NULL DEFAULT ''")
        # The session's auto-selection order for chat turns, added with the
        # pinned-or-auto choice (NULL follows the system's model_sort_chat).
        session_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")]
        if session_cols and "auto_order" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN auto_order TEXT")
        # The model the session's previous turn used, so the next turn follows
        # it (ADR: 对话轮沿用上一次用的模型). NULL falls back to auto selection.
        if session_cols and "last_model_id" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN last_model_id INTEGER")
        # The emoji marker the user picked for the session, shown in the list.
        session_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")]
        if session_cols and "marker" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN marker TEXT NOT NULL DEFAULT ''")
        # The session's own switches for MCP tools and skills.
        if session_cols and "options" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN options TEXT NOT NULL DEFAULT '{}'")
        # The recycle bin: when the session was deleted, NULL while it lives.
        if session_cols and "deleted_at" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN deleted_at REAL")
        # The mark status the user set by hand (ADR 0056): '', in_progress, follow_up, done, cancelled or cleared.
        if session_cols and "flag" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN flag TEXT NOT NULL DEFAULT ''")
        # agent 团队（ADR 0121）：成员会话指向群容器的 id。
        if session_cols and "team_id" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN team_id TEXT NOT NULL DEFAULT ''")
        # 成员会话的群时间线已见游标（票 04）：只注入 id 大于它的 user/reply 行。
        if session_cols and "team_seen" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN team_seen INTEGER NOT NULL DEFAULT 0")
        # The outside conversation an integration session belongs to (ADR 0057); '' for every other session.
        if session_cols and "ext_source" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN ext_source TEXT NOT NULL DEFAULT ''")
            self._conn.execute("ALTER TABLE sessions ADD COLUMN ext_conversation TEXT NOT NULL DEFAULT ''")
        # The agent selected for this conversation's next turn (spec 0116; '' = main agent).
        if session_cols and "agent" not in session_cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN agent TEXT NOT NULL DEFAULT ''")
        # Wire protocol per provider (ADR 0115): chat_completions | responses | anthropic.
        provider_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(providers)")]
        if provider_cols and "api_protocol" not in provider_cols:
            self._conn.execute(
                "ALTER TABLE providers ADD COLUMN api_protocol TEXT NOT NULL DEFAULT 'chat_completions'"
            )
        # The per-model cap on calls in flight, added after the first release.
        model_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(models)")]
        if model_cols and "concurrency" not in model_cols:
            self._conn.execute("ALTER TABLE models ADD COLUMN concurrency INTEGER NOT NULL DEFAULT 0")
        # The per-model thinking-strength parameter and its level, same story.
        if model_cols and "effort_param" not in model_cols:
            self._conn.execute("ALTER TABLE models ADD COLUMN effort_param TEXT NOT NULL DEFAULT ''")
            self._conn.execute("ALTER TABLE models ADD COLUMN effort_value TEXT NOT NULL DEFAULT ''")
        # A display label for the model picker, optional.
        if model_cols and "label" not in model_cols:
            self._conn.execute("ALTER TABLE models ADD COLUMN label TEXT NOT NULL DEFAULT ''")
        # Whether the model takes images, ticked by hand (ADR 0053); off for every existing model.
        if model_cols and "vision" not in model_cols:
            self._conn.execute("ALTER TABLE models ADD COLUMN vision INTEGER NOT NULL DEFAULT 0")
        # The model's prices for the estimated bill (ADR 0105); the default table fills them once at start.
        if model_cols and "price_input" not in model_cols:
            for col in ("price_input", "price_output", "price_cache"):
                self._conn.execute(f"ALTER TABLE models ADD COLUMN {col} REAL")
        # 改写前的语音输入（ADR 0060）给模型加过「能否直接收音频」的 audio 列，改写后删掉。
        # SQLite 3.35 起才有 DROP COLUMN；更老的留着它也无妨，代码不再读写。
        if model_cols and "audio" in model_cols:
            try:
                self._conn.execute("ALTER TABLE models DROP COLUMN audio")
            except sqlite3.OperationalError:
                pass
        # The column was called priority; now it is the tier number. Numbers
        # and the low/high direction are unchanged.
        if model_cols and "priority" in model_cols and "tier" not in model_cols:
            self._conn.execute("UPDATE models SET priority = 1 WHERE priority = 0")
            self._conn.execute("ALTER TABLE models RENAME COLUMN priority TO tier")
            # A database from the short-lived directionless build saved "tier":
            # it meant small-numbers-first, the same as "low".
            for key in ("model_sort_chat", "model_sort_task"):
                row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
                if row is not None and row["value"] == '"tier"':
                    self.execute("UPDATE settings SET value = ? WHERE key = ?", (json.dumps("low"), key))
        # A model's generation time, logged with every call so the auto-selection
        # can rank models by measured speed.
        usage_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(model_usage)")]
        if usage_cols and "gen_ms" not in usage_cols:
            self._conn.execute("ALTER TABLE model_usage ADD COLUMN gen_ms REAL NOT NULL DEFAULT 0")
        if usage_cols and "cached_tokens" not in usage_cols:
            self._conn.execute("ALTER TABLE model_usage ADD COLUMN cached_tokens INTEGER NOT NULL DEFAULT 0")
        # The completion id each call was answered with, to match Magpie's request log (ADR 0105).
        if usage_cols and "response_id" not in usage_cols:
            self._conn.execute("ALTER TABLE model_usage ADD COLUMN response_id TEXT NOT NULL DEFAULT ''")

        # 追加消息（ADR 0126）早期的表结构把字段叫 text / caller / state：
        # 改名留底并把已有行迁到当前结构（sender / content / status / read_at），
        # 否则 SCHEMA 里的 task_messages 索引会因缺少 status 列而失败。
        msg_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(task_messages)")]
        if msg_cols and "status" not in msg_cols:
            self._conn.execute("ALTER TABLE task_messages RENAME TO task_messages_legacy")
            self._conn.execute("""CREATE TABLE task_messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
              sender TEXT NOT NULL DEFAULT '',
              content TEXT NOT NULL,
              status TEXT NOT NULL DEFAULT 'queued',
              created_at REAL NOT NULL,
              read_at REAL
            )""")
            self._conn.execute("CREATE INDEX IF NOT EXISTS task_messages_task ON task_messages(task_id, status)")
            self._conn.execute(
                "INSERT INTO task_messages(id, task_id, sender, content, status, created_at, read_at) "
                "SELECT id, task_id, caller, text, "
                "CASE WHEN state IN ('queued', 'read', 'discarded') THEN state ELSE 'read' END, "
                "created_at, CASE WHEN state = 'queued' THEN NULL ELSE created_at END "
                "FROM task_messages_legacy WHERE task_id IN (SELECT id FROM tasks)")
        # Team messages table (spec 0121): add if missing for existing databases.
        tm_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(team_messages)")]
        if "id" not in tm_cols:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS team_messages (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              group_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
              kind TEXT NOT NULL DEFAULT 'user',
              speaker TEXT NOT NULL DEFAULT '',
              task_id TEXT NOT NULL DEFAULT '',
              text TEXT NOT NULL DEFAULT '',
              withdrawn INTEGER NOT NULL DEFAULT 0,
              created_at REAL NOT NULL
            )""")
            self._conn.execute("CREATE INDEX IF NOT EXISTS team_messages_group ON team_messages(group_id, created_at)")
        if tm_cols and "withdrawn" not in tm_cols:
            self._conn.execute("ALTER TABLE team_messages ADD COLUMN withdrawn INTEGER NOT NULL DEFAULT 0")
        # 群消息撤回统一为删行（ADR 0129，2026-12-19）：清掉旧库里标了 withdrawn=1
        # 的群消息及其直接派生的 reply/notice 行，并从成员历史的广播里移除对应段落。
        tables = {r[0] for r in self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
        task_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tasks)")}
        session_cols_now = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
        required = {"status", "meta"}
        if ({"tasks", "sessions", "team_messages"} <= tables
                and required <= task_cols and "team_id" in session_cols_now):
            stale = self._conn.execute(
                "SELECT id, group_id FROM team_messages WHERE kind = 'user' AND withdrawn = 1"
            ).fetchall()
            for stale_row in stale:
                mid, gid = int(stale_row["id"]), stale_row["group_id"]
                derived = [int(r["id"]) for r in self._conn.execute(
                    "SELECT tm.id FROM team_messages tm WHERE tm.group_id = ? "
                    "AND tm.kind IN ('reply', 'notice') AND tm.task_id IN ("
                    "  SELECT t.id FROM tasks t JOIN sessions s ON s.id = t.session_id "
                    "  WHERE s.team_id = ? AND json_valid(t.meta) "
                    "  AND CAST(json_extract(t.meta, '$.team_message_id') AS INTEGER) = ?)",
                    (gid, gid, mid))]
                for gone in (mid, *derived):
                    self._conn.execute(
                        "DELETE FROM team_messages WHERE group_id = ? AND id = ?", (gid, gone))
                if "messages" in session_cols_now:
                    for gone in (mid, *derived):
                        self.drop_team_broadcast(gid, gone)
        # 群会话的 updated_at 跟上群时间线（2026-12-27）：旧库里 source='team' 的
        # updated_at 一直停在建群时间，会话列表排不到前面。按最近一条群消息和最近
        # 一轮成员任务的动静补齐（只往后推，不往回改；重复启动幂等）。
        if {"sessions", "team_messages"} <= tables and "team_id" in session_cols_now:
            self._conn.execute(
                "UPDATE sessions SET updated_at = MAX(updated_at,"
                "  COALESCE((SELECT MAX(tm.created_at) FROM team_messages tm WHERE tm.group_id = sessions.id), 0))"
                " WHERE source = 'team'")
            task_cols_now = {r["name"] for r in self._conn.execute("PRAGMA table_info(tasks)")}
            if "tasks" in tables and {"session_id", "finished_at", "started_at", "created_at"} <= task_cols_now:
                self._conn.execute(
                    "UPDATE sessions SET updated_at = MAX(updated_at,"
                    "  COALESCE((SELECT MAX(COALESCE(t.finished_at, t.started_at, t.created_at)) FROM tasks t "
                    "            JOIN sessions ms ON ms.id = t.session_id WHERE ms.team_id = sessions.id), 0))"
                    " WHERE source = 'team'")
        tjob_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(team_jobs)")]
        if "id" not in tjob_cols:
            self._conn.execute("""CREATE TABLE IF NOT EXISTS team_jobs (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              group_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
              message_id INTEGER NOT NULL,
              mentions TEXT NOT NULL DEFAULT '[]',
              position INTEGER NOT NULL DEFAULT 0,
              receipts TEXT NOT NULL DEFAULT '[]',
              created_at REAL NOT NULL
            )""")
            self._conn.execute("CREATE INDEX IF NOT EXISTS team_jobs_group ON team_jobs(group_id, id)")
        # A delivered turn's wall-clock time, which the "delivery" order ranks
        # by (ADR 0052); rows written before it carry 0 and stay out.
        delivery_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(model_delivery)")]
        if delivery_cols and "ms" not in delivery_cols:
            self._conn.execute("ALTER TABLE model_delivery ADD COLUMN ms REAL NOT NULL DEFAULT 0")
        # Tokens first stored only a hash; the plaintext column lets the panel copy values.
        token_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(tokens)")]
        if token_cols and "token" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN token TEXT NOT NULL DEFAULT ''")
        # Whether the token may call the integration API (ADR 0057); off for every existing token.
        if token_cols and "external" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN external INTEGER NOT NULL DEFAULT 0")
        # Administrator and terminal permissions (ADR 0061); off for every existing token,
        # ensure_admin then promotes the oldest one.
        if token_cols and "admin" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN admin INTEGER NOT NULL DEFAULT 0")
        if token_cols and "terminal" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN terminal INTEGER NOT NULL DEFAULT 0")
        # Whether the token may call the assistant webhook (ADR 0073); off for every existing token.
        if token_cols and "webhook" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN webhook INTEGER NOT NULL DEFAULT 0")
        # Whether the token may call the computer transport endpoints (ADR 0130).
        if token_cols and "computer" not in token_cols:
            self._conn.execute("ALTER TABLE tokens ADD COLUMN computer INTEGER NOT NULL DEFAULT 0")
        # The model a computer's backend should run with (ADR 0135); '' leaves
        # the backend's own default in place.
        computer_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(computers)")]
        if computer_cols and "model" not in computer_cols:
            self._conn.execute("ALTER TABLE computers ADD COLUMN model TEXT NOT NULL DEFAULT ''")
        # Where the computer record points: 'self' uses this service (ADR 0135);
        # older rows keep their explicit URL.
        if computer_cols and "target" not in computer_cols:
            self._conn.execute("ALTER TABLE computers ADD COLUMN target TEXT NOT NULL DEFAULT 'remote'")
        # A video's requested clip length, stored on its job row; older rows had
        # no duration field and keep 0 (unknown, not five seconds).
        job_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(gen_jobs)")]
        if job_cols and "duration" not in job_cols:
            self._conn.execute(
                "ALTER TABLE gen_jobs ADD COLUMN duration INTEGER NOT NULL DEFAULT 0")
        # 改动抽屉的早期版本把动作记成一行一动作（path/scope/action/base_hash…），
        # 现在的代码只读 (session_id, ts, data)：旧表改名留底，新表由 SCHEMA 重建。
        changes_cols = [r["name"] for r in self._conn.execute("PRAGMA table_info(changes_actions)")]
        if changes_cols and "data" not in changes_cols:
            self._conn.execute("ALTER TABLE changes_actions RENAME TO changes_actions_legacy")
        # A turn that ran out of time is one kind of over-limit now (ADR 0103).
        if cols:
            self._conn.execute("UPDATE tasks SET status = 'over_limit' WHERE status = 'timeout'")
        if cols and "session_id" not in cols:
            # Databases from before sessions existed: give every task its own session.
            self._conn.executescript(SCHEMA.split("CREATE TABLE IF NOT EXISTS tasks")[0])
            self._conn.execute("ALTER TABLE tasks ADD COLUMN session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE")
            self._conn.execute("ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'task'")
            for t in self._conn.execute("SELECT * FROM tasks").fetchall():
                sid = "s_" + t["id"]
                self._conn.execute(
                    "INSERT INTO sessions(id, title, cwd, source, caller, created_at, updated_at) VALUES(?, ?, ?, 'mcp', ?, ?, ?)",
                    (sid, t["instruction"][:60], t["cwd"], t["caller"], t["created_at"], t["finished_at"] or t["created_at"]),
                )
                self._conn.execute("UPDATE tasks SET session_id = ? WHERE id = ?", (sid, t["id"]))
        self._migrate_a2a_shared_files()
        self._migrate_computer_into_api()

    def _migrate_computer_into_api(self) -> None:
        """One-shot migration (2026-12-31, ADR 0144/0146 revision): fold the old
        `computer` token bit into `api`. Existing computer tokens get api=1 (so
        remote computers keep working) and keep their panel value (legacy
        computer-only tokens still have panel=0); the old column stays in the
        table for downgrade and is no longer read or written."""
        token_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tokens)")}
        if not token_cols or "api" not in token_cols or "computer" not in token_cols:
            return
        settings_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(settings)")}
        if settings_cols and self._conn.execute(
                "SELECT 1 FROM settings WHERE key = 'computer_api_merged'").fetchone():
            return
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if settings_cols and self._conn.execute(
                    "SELECT 1 FROM settings WHERE key = 'computer_api_merged'").fetchone():
                self._conn.execute("COMMIT")
                return
            names = [r["name"] for r in self._conn.execute(
                "SELECT name FROM tokens WHERE computer = 1 AND api = 0 ORDER BY id")]
            if names:
                self._conn.execute("UPDATE tokens SET api = 1 WHERE computer = 1 AND api = 0")
                log.warning("旧「电脑」权限已并入「API 接入」：这些令牌现在可调接入、值守 webhook、A2A 与电脑传输：%s",
                            ", ".join(names))
            if settings_cols:
                self._conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES('computer_api_merged', '1')")
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def _migrate_a2a_shared_files(self) -> None:
        """One-shot migration for A2A / shared files / token api+panel (ADR 0144–0146).

        A single BEGIN IMMEDIATE covers identifying the old computer-only
        tokens before `panel` is added, adding the columns, folding the old
        external/webhook/a2a bits into `api`, clearing the api bit when the old
        master switch was off, and stamping `api_switch_retired`. Failure rolls
        everything back so the next start tries again. New databases get these
        columns from SCHEMA and only need the stamp.
        """
        from . import access

        # New databases get every column from SCHEMA and need only the stamp.
        token_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tokens)")}
        session_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
        task_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tasks)")}
        if not token_cols:
            return  # _migrate runs before run_schema(SCHEMA) on a fresh database
        if ({"api", "panel"} <= token_cols and "share_id" in session_cols
                and "shared_files" in task_cols):
            if {r["name"] for r in self._conn.execute("PRAGMA table_info(settings)")}:
                self._conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES('api_switch_retired', '1')")
                self._conn.execute("UPDATE tokens SET panel = 1 WHERE admin = 1 AND panel = 0")
            return

        old_computer_only = []
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            token_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(tokens)")}
            # Inside the transaction, before adding `panel`: old computer-only
            # tokens must stay computer-only or the migration would hand them
            # the whole panel (security-a2a-shared-files-design risk 1).
            if {"computer", "admin", "terminal"} <= token_cols and "panel" not in token_cols:
                api_bits = [k for k in ("external", "webhook", "a2a") if k in token_cols]
                cond = ["computer = 1", "admin = 0", "terminal = 0"]
                cond += [f"COALESCE({k}, 0) = 0" for k in api_bits]
                old_computer_only = [r["id"] for r in self._conn.execute(
                    f"SELECT id FROM tokens WHERE {' AND '.join(cond)} ORDER BY id")]
            if "api" not in token_cols:
                self._conn.execute("ALTER TABLE tokens ADD COLUMN api INTEGER NOT NULL DEFAULT 0")
            if "panel" not in token_cols:
                self._conn.execute("ALTER TABLE tokens ADD COLUMN panel INTEGER NOT NULL DEFAULT 1")
            if old_computer_only:
                ids = ", ".join(str(i) for i in old_computer_only)
                self._conn.execute(f"UPDATE tokens SET panel = 0 WHERE id IN ({ids})")
                log.warning("旧 computer-only 令牌升级后保持只限电脑接口：%s", ids)
            if session_cols and "share_id" not in session_cols:
                self._conn.execute("ALTER TABLE sessions ADD COLUMN share_id TEXT NOT NULL DEFAULT ''")
            if task_cols and "shared_files" not in task_cols:
                self._conn.execute("ALTER TABLE tasks ADD COLUMN shared_files TEXT NOT NULL DEFAULT '[]'")
            old_bits = [k for k in ("external", "webhook", "a2a") if k in token_cols]
            if old_bits:
                expr = " OR ".join(f"COALESCE({k}, 0)" for k in old_bits)
                self._conn.execute(f"UPDATE tokens SET api = CASE WHEN {expr} THEN 1 ELSE 0 END")
            else:
                self._conn.execute("UPDATE tokens SET api = 0")
            settings_cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(settings)")}
            if settings_cols:
                if not self._conn.execute("SELECT 1 FROM settings WHERE key = 'api_enabled'").fetchone():
                    self._conn.execute("INSERT INTO settings(key, value) VALUES('api_enabled', 'false')")
                retired = self._conn.execute("SELECT 1 FROM settings WHERE key = 'api_switch_retired'").fetchone()
            else:
                retired = True
            if not retired:
                old = self._conn.execute("SELECT value FROM settings WHERE key = 'api_enabled'").fetchone()
                if old is None:
                    # Legacy install with no master switch saved: old behaviour was off.
                    self._conn.execute("INSERT INTO settings(key, value) VALUES('api_enabled', 'false')")
                    old_value = False
                else:
                    try:
                        old_value = bool(json.loads(old["value"]))
                    except (ValueError, TypeError):
                        old_value = False
                if not old_value:
                    cleared = [r["name"] for r in self._conn.execute(
                        "SELECT name FROM tokens WHERE api = 1 ORDER BY id")]
                    if cleared:
                        self._conn.execute("UPDATE tokens SET api = 0")
                        log.warning("API 接入总开关原来关着，已取消这些令牌的 api 勾选：%s；要用的话去面板重新勾上",
                                    ", ".join(cleared))
                a2a_cwd = self._conn.execute("SELECT value FROM settings WHERE key = 'a2a_cwd'").fetchone()
                if a2a_cwd:
                    try:
                        cwd = json.loads(a2a_cwd["value"])
                    except (ValueError, TypeError):
                        cwd = a2a_cwd["value"]
                    if cwd:
                        log.warning("设置 a2a_cwd=%s 已失效：A2A 工作目录现在按令牌分在 <数据目录>/a2a/<令牌名>-<令牌编号>/", cwd)
                inherited = []
                for key in ("shared_public_url", "a2a_public_url"):
                    row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
                    if not row:
                        continue
                    try:
                        candidate = json.loads(row["value"])
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(candidate, str) or not candidate.strip():
                        continue
                    inherited.append((key, candidate))
                if inherited:
                    if len(inherited) > 1 and inherited[0][1] != inherited[1][1]:
                        log.warning("旧的对外地址 shared_public_url 与 a2a_public_url 不同，取前者：%s", inherited[0][1])
                    elif inherited[0][0] == "a2a_public_url":
                        log.warning("对外地址由 a2a_public_url 迁移而来，现在也用于共享文件链接与接入回复")
                    chosen = inherited[0][1]
                    try:
                        normalized = access.validate_public_url(chosen)
                    except access.PublicUrlError:
                        log.warning("旧的对外地址 %r 不合新格式，未迁移，请重新设置 public_url", chosen)
                    else:
                        if not self._conn.execute("SELECT 1 FROM settings WHERE key = 'public_url'").fetchone():
                            self._conn.execute("INSERT INTO settings(key, value) VALUES('public_url', ?)",
                                               (json.dumps(normalized, ensure_ascii=False),))
                if settings_cols:
                    self._conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('api_switch_retired', '1')")
            if settings_cols:
                self._conn.execute("UPDATE tokens SET panel = 1 WHERE admin = 1 AND panel = 0")
            self._conn.execute("COMMIT")
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- low level ---------------------------------------------------------
    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    @contextmanager
    def transaction(self):
        """Several writes as one commit, one sync of the disk instead of one
        each; rolled back as a whole when the block raises. Other threads wait
        until it ends. Not nestable, as SQLite transactions are not."""
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def executemany(self, sql: str, rows: list) -> None:
        """Many rows in one transaction: one commit for them all, not one each."""
        if not rows:
            return
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.executemany(sql, rows)
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def all(self, sql: str, params: tuple | list = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return dict(row) if row else None

    # -- remote A2A agents (ADR 0149) ---------------------------------------
    def list_remote_agents(self) -> list[dict]:
        return self.all("SELECT * FROM remote_agents ORDER BY name")

    def get_remote_agent(self, name: str) -> dict | None:
        return self.one("SELECT * FROM remote_agents WHERE name = ?", (name,))

    def create_remote_agent(self, name: str, url: str, protocol: str, token: str = "",
                            display_name: str = "", description: str = "", icon: str = "🤖") -> dict:
        now = time.time()
        self.execute(
            "INSERT INTO remote_agents(name, display_name, description, icon, url, protocol, token, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, display_name, description, icon, url, protocol, token, now, now))
        return self.get_remote_agent(name)

    def update_remote_agent(self, name: str, **fields: Any) -> dict | None:
        if fields:
            fields["updated_at"] = time.time()
            sets = ", ".join(f"{k} = ?" for k in fields)
            self.execute(f"UPDATE remote_agents SET {sets} WHERE name = ?", (*fields.values(), name))
        return self.get_remote_agent(name)

    def delete_remote_agent(self, name: str) -> bool:
        return self.execute("DELETE FROM remote_agents WHERE name = ?", (name,)).rowcount > 0

    # -- settings ----------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        if row is None:
            return DEFAULT_SETTINGS.get(key, default)
        return json.loads(row["value"])

    def has_setting(self, key: str) -> bool:
        """Whether the key was ever saved. Unlike `get_setting` this does not
        fall back to the built-in default, so callers can tell an unset key
        from one set to its default value."""
        return self.one("SELECT 1 AS one FROM settings WHERE key = ?", (key,)) is not None

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )

    def delete_setting(self, key: str) -> None:
        self.execute("DELETE FROM settings WHERE key = ?", (key,))

    # -- access tokens -------------------------------------------------------
    # The plaintext is stored, like provider API keys, so the panel can copy a
    # token again; rows from before the plaintext column have '' and still
    # authenticate through their hash.
    def list_tokens(self) -> list[dict]:
        return self.all("SELECT * FROM tokens ORDER BY id")

    def create_token(self, name: str, api: bool = False, admin: bool = False,
                     terminal: bool | None = None, panel: bool = True,
                     computer: bool = False, external: bool = False,
                     webhook: bool = False) -> dict:
        """A new token. `terminal` left out follows `admin`; `panel` is on by
        default (ADR 0144–0146). Old names — including `computer`, folded into
        `api` on 2026-12-31 — are accepted for callers and merged into `api`;
        the legacy `computer` column is no longer written."""
        value = new_token()
        now = time.time()
        name = name.strip()[:60] or "default"
        terminal = admin if terminal is None else terminal
        api = bool(api or external or webhook or computer)
        panel = True if admin else bool(panel)
        terminal = bool(terminal) if panel else False
        self.execute(
            "INSERT INTO tokens(name, token, token_hash, prefix, created_at, api, admin, terminal, panel) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, value, hash_token(value), value[:12], now, int(api), int(bool(admin)),
             int(terminal), int(panel)),
        )
        row = self.one("SELECT * FROM tokens WHERE token_hash = ?", (hash_token(value),))
        out = dict(row)
        out["token"] = value  # convenience for the one-time "copy it now" box
        return out

    def update_token(self, token_id: int, api: bool | None = None, admin: bool | None = None,
                     terminal: bool | None = None, panel: bool | None = None,
                     computer: bool | None = None, external: bool | None = None,
                     webhook: bool | None = None) -> dict | None:
        """Change the token's permissions; a value left out keeps its own. Ticking
        administrator ticks the terminal too unless `terminal` says otherwise.
        Returns the updated row, None when there is no such token, and raises
        LastAdminError when it would leave no administrator (ADR 0061)."""
        with self._lock:
            row = self.one("SELECT * FROM tokens WHERE id = ?", (token_id,))
            if row is None:
                return None
            if admin is False and row["admin"] and self._admin_count() <= 1:
                raise LastAdminError("the last administrator token must stay an administrator; "
                                     "make another token administrator first")
            if api is None and (external is not None or webhook is not None or computer is not None):
                # Legacy names (computer included, 2026-12-31) fold into `api`.
                api = bool((row.get("api") if external is None else external)
                           or (row.get("api") if webhook is None else webhook)
                           or (row.get("api") if computer is None else computer))
            changes = {k: int(bool(v)) for k, v in
                       (("api", api), ("admin", admin), ("terminal", terminal),
                        ("panel", panel)) if v is not None}
            if panel is False:
                changes["terminal"] = 0
            if admin:
                changes["panel"] = 1
                if terminal is None:
                    changes.setdefault("terminal", 1)
            if changes:
                sets = ", ".join(f"{k} = ?" for k in changes)
                self.execute(f"UPDATE tokens SET {sets} WHERE id = ?", (*changes.values(), token_id))
            return self.one("SELECT * FROM tokens WHERE id = ?", (token_id,))

    def delete_token(self, token_id: int) -> bool:
        """Raises LastAdminError for the last administrator token (ADR 0061)."""
        with self._lock:
            row = self.one("SELECT admin FROM tokens WHERE id = ?", (token_id,))
            if row is None:
                return False
            if row["admin"] and self._admin_count() <= 1:
                raise LastAdminError("the last administrator token cannot be deleted; "
                                     "make another token administrator first")
            return self.execute("DELETE FROM tokens WHERE id = ?", (token_id,)).rowcount > 0

    def _admin_count(self) -> int:
        return self.one("SELECT COUNT(*) AS n FROM tokens WHERE admin = 1")["n"]

    def ensure_admin(self) -> str | None:
        """Keep at least one administrator: when there is none (a database from
        before ADR 0061), the oldest token becomes one, with the terminal.
        Returns that token's name, or None when nothing changed."""
        with self._lock:
            if self._admin_count():
                return None
            row = self.one("SELECT id, name FROM tokens ORDER BY id LIMIT 1")
            if row is None:
                return None
            self.execute("UPDATE tokens SET admin = 1, terminal = 1 WHERE id = ?", (row["id"],))
            return row["name"]

    def find_token(self, provided: str) -> dict | None:
        """The token row for a value sent by a caller, or None."""
        if not provided:
            return None
        return self.one("SELECT * FROM tokens WHERE token = ? OR token_hash = ?",
                        (provided, hash_token(provided)))

    def touch_token(self, token_id: int) -> None:
        self.execute("UPDATE tokens SET last_used_at = ? WHERE id = ?", (time.time(), token_id))

    # -- computers (ADR 0130) -------------------------------------------------
    def list_computers(self) -> list[dict]:
        return self.all("SELECT * FROM computers ORDER BY created_at, id")

    def get_computer(self, computer_id: str) -> dict | None:
        return self.one("SELECT * FROM computers WHERE id = ?", (computer_id,))

    def insert_computer(self, fields: dict) -> dict:
        now = time.time()
        values = {"created_at": now, "updated_at": now, **fields}
        cols = list(values)
        self.execute(
            f"INSERT INTO computers({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
            tuple(values[c] for c in cols),
        )
        return self.get_computer(values["id"])

    def update_computer(self, computer_id: str, **fields) -> dict | None:
        if fields:
            fields["updated_at"] = time.time()
            cols = ", ".join(f"{k} = ?" for k in fields)
            self.execute(f"UPDATE computers SET {cols} WHERE id = ?", (*fields.values(), computer_id))
        return self.get_computer(computer_id)

    def delete_computer(self, computer_id: str) -> bool:
        return self.execute("DELETE FROM computers WHERE id = ?", (computer_id,)).rowcount > 0

    # -- providers and models ----------------------------------------------
    def list_providers(self) -> list[dict]:
        return self.all("SELECT * FROM providers ORDER BY id")

    # -- generation services (ADR 0091) -------------------------------------
    def get_generation_service(self, kind: str) -> dict:
        """One card with defaults for every field when it was never saved.

        The caller must strip `api_key` before showing this to a panel; it is
        kept here so the test-connection endpoint can use the saved secret.
        """
        out = {"kind": kind, **GENERATION_SERVICE_DEFAULTS,
               "timeout_s": 1200.0 if kind == "video" else 300.0}
        row = self.one("SELECT * FROM generation_services WHERE kind = ?", (kind,))
        if row:
            out.update({k: row[k] for k in GENERATION_SERVICE_DEFAULTS})
        return out

    def save_generation_service(self, kind: str, values: dict) -> dict:
        """Insert or replace one card. Only fields named in `values` change."""
        old = self.get_generation_service(kind)
        old.update({k: v for k, v in values.items() if k in GENERATION_SERVICE_DEFAULTS})
        cols = ["kind", *GENERATION_SERVICE_DEFAULTS]
        self.execute(
            f"INSERT INTO generation_services({', '.join(cols)}) "
            f"VALUES({', '.join('?' for _ in cols)}) "
            f"ON CONFLICT(kind) DO UPDATE SET {', '.join(k + ' = excluded.' + k for k in GENERATION_SERVICE_DEFAULTS)}",
            tuple(old[k] for k in cols),
        )
        return self.get_generation_service(kind)

    def reset_generation_service(self, kind: str) -> dict:
        """Forget one card and clear every switch that depends on it.

        A PUT cannot clear the key (a blank key means 'unchanged'), so the row
        itself goes. Sessions and projects keep their other switches; tasks
        read the global settings, which are written explicitly as false. All
        of it is one transaction, so no reader sees a half-reset world.
        """
        session_key, default_key, task_key = GENERATION_SWITCH_KEYS[kind]
        path = f"$.{session_key}"

        with self.transaction():
            self.execute("DELETE FROM generation_services WHERE kind = ?", (kind,))
            # One statement per store, not one per row. json('false') writes a
            # real JSON boolean; malformed or empty options are left alone.
            for table in ("sessions", "projects"):
                self.execute(
                    f"UPDATE {table} SET options = json_set(options, ?, json('false')) "
                    "WHERE CASE WHEN json_valid(options) THEN "
                    "json_type(options) = 'object' AND options NOT IN ('', '{}') "
                    "AND json_extract(options, ?) IS NOT false ELSE 0 END",
                    (path, path),
                )
            self.set_setting(default_key, False)
            self.set_setting(task_key, False)
        return self.get_generation_service(kind)

    # -- generation jobs (ADR 0091) ------------------------------------------
    # A job is not a turn: it outlives the turn and the session, and a restart
    # marks what was still running as lost instead of resuming it.
    def insert_gen_job(self, job_id: str, session_id: str, kind: str, protocol: str = "",
                       model: str = "", prompt: str = "", path: str = "",
                       reference: str = "", duration: int = 0) -> None:
        """A new job, queued. `path` is the absolute file the result goes to.

        `duration` is whole seconds for a video, 0 for an image.
        """
        self.execute(
            "INSERT INTO gen_jobs(id, session_id, kind, protocol, model, prompt, path, reference, "
            "duration, status, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
            (job_id, session_id, kind, protocol, model, prompt, path, reference, int(duration),
             time.time()),
        )

    def get_gen_job(self, job_id: str) -> dict | None:
        return self.one("SELECT * FROM gen_jobs WHERE id = ?", (job_id,))

    def list_gen_jobs(self, session_id: str, limit: int = 10) -> list[dict]:
        """A session's jobs, newest first."""
        return self.all(
            "SELECT * FROM gen_jobs WHERE session_id = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (session_id, int(limit)),
        )

    def update_gen_job(self, job_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.execute(f"UPDATE gen_jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))

    def active_gen_jobs(self, session_id: str) -> int:
        """How many of a session's jobs are queued or running: the concurrency
        limit counts against this."""
        row = self.one(
            "SELECT COUNT(*) AS n FROM gen_jobs WHERE session_id = ? "
            "AND status IN ('queued', 'running')",
            (session_id,),
        )
        return row["n"] if row else 0

    def lose_unfinished_gen_jobs(self) -> int:
        """Mark every job that did not end as lost: called once when the
        service starts, since no worker of the previous process is alive any
        more. Returns how many rows changed; a second call changes none."""
        cur = self.execute(
            "UPDATE gen_jobs SET status = 'lost', ended_at = ?, "
            "error = CASE WHEN error = '' THEN ? ELSE error END "
            "WHERE status IN ('queued', 'running')",
            (time.time(), "the service restarted while it was running; it was not resumed"),
        )
        return cur.rowcount

    def list_models(self) -> list[dict]:
        """Models joined with their provider, as the scheduler and the LLM client need them.

        Sorted by tier, best tier first: descending when the saved order
        mode is "high", ascending otherwise — the usage/speed/delivery modes
        rank models by their logged data instead, so the tier numbers stay
        neutral there.
        """
        saved = self.get_setting("model_sort_chat") if self.has_setting("model_sort_chat") else None
        if not (isinstance(saved, str) and saved in ("low", "high", "usage", "delivery", "speed")):
            saved = "high"
        order = "DESC" if saved == "high" else "ASC"
        return self.all(
            "SELECT m.*, p.name AS provider_name, p.base_url, p.api_key, p.api_key_env, "
            "p.api_protocol, p.enabled AS provider_enabled "
            f"FROM models m JOIN providers p ON p.id = m.provider_id ORDER BY m.tier {order}, m.id"
        )

    def get_model(self, model_id: int) -> dict | None:
        for m in self.list_models():
            if m["id"] == model_id:
                return m
        return None

    # -- tasks -------------------------------------------------------------
    # -- projects ------------------------------------------------------------
    # A working directory, kept as a row only. Its switches are no longer
    # written or read (ADR 0025): session switches live on the session alone.
    def get_project(self, cwd: str) -> dict | None:
        return self.one("SELECT * FROM projects WHERE cwd = ?", (cwd,))

    def set_project_options(self, cwd: str, options: str) -> None:
        self.execute(
            "INSERT INTO projects(cwd, options) VALUES(?, ?) "
            "ON CONFLICT(cwd) DO UPDATE SET options = excluded.options",
            (cwd, options),
        )

    def list_projects(self) -> list[dict]:
        return self.all("SELECT * FROM projects")

    # -- sessions ----------------------------------------------------------
    def insert_session(self, session_id: str, cwd: str, source: str, title: str = "", caller: str = "",
                       options: str = "{}", agent: str = "") -> None:
        now = time.time()
        self.execute(
            "INSERT INTO sessions(id, title, cwd, source, caller, agent, options, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, title, cwd, source, caller, agent, options, now, now),
        )

    def get_session(self, session_id: str) -> dict | None:
        return self.one("SELECT * FROM sessions WHERE id = ?", (session_id,))

    def update_session(self, session_id: str, **fields: Any) -> None:
        fields.setdefault("updated_at", time.time())
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.execute(f"UPDATE sessions SET {cols} WHERE id = ?", (*fields.values(), session_id))

    # -- agent 团队群聊（ADR 0121） -----------------------------------------
    # 群容器是一条 source='team' 的会话行；每个成员一条真实会话（ext_source='member'，
    # team_id 指向群容器）。群时间线只存用户消息与成员最终回复。
    def add_team_message(self, group_id: str, kind: str, speaker: str, task_id: str, text: str) -> int:
        """群里的一条消息：用户消息 kind='user'（speaker 空）、成员回复 kind='reply'、
        系统提示 kind='notice'。返回自增 id，供前端增量拉取。
        群会话的 updated_at 跟着群时间线走（2026-12-27）：群里有新消息就把群容器
        排到会话列表前面（列表按 updated_at 倒序；此前群容器一直停在建群时间）。"""
        now = time.time()
        row = self.one(
            "INSERT INTO team_messages (group_id, kind, speaker, task_id, text, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (group_id, kind, speaker, task_id, text, now))
        self.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, group_id))
        return int(row["id"])

    def _team_item(self, row: dict) -> dict:
        item = {k: row[k] for k in ("id", "kind", "speaker", "task_id", "text", "created_at")}
        item["withdrawn"] = int(row["withdrawn"] or 0)
        meta = {}
        try:
            meta = json.loads(row.get("task_meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        computer = None
        if row["task_id"] and meta:
            from . import computers as _computers
            computer = _computers.task_computer_view(self, meta)
        # status 供群视图把已取消的成员轮画成「已取消」标识（ADR 0123）；
        # 轮次行被清理时 task 仍为 None，前端按兜底文案识别旧取消行。
        item["task"] = ({"started_at": row["started_at"], "finished_at": row["finished_at"],
                         "status": row["task_status"] or "",
                         "models": row["models"], "tool_calls": row["tool_calls"],
                         "computer": computer}
                        if row["task_id"] else None)
        item["computer"] = computer
        return item

    def list_team_messages(self, group_id: str, after: int = 0, limit: int = 0) -> list[dict]:
        """群时间线；带 task_id 的行附上那一轮的 started_at/finished_at/models/tool_calls，
        供群视图画回复气泡下的一行信息（耗时/模型/工具数）。轮次已被清理时为 None。
        limit>0 时只取前 limit 行：群事件流的 backlog 按页拉（票 05）。"""
        sql = (TEAM_MESSAGE_SELECT +
               " WHERE tm.group_id = ? AND tm.id > ? ORDER BY tm.id")
        params: list = [group_id, max(0, int(after))]
        if limit:
            sql += " LIMIT ?"
            params.append(int(limit))
        return [self._team_item(row) for row in self.all(sql, params)]

    def team_message(self, group_id: str, message_id: int) -> dict | None:
        """一条群时间线行（带同一份一轮信息）：写完行就地取它推给实时流（票 05）。"""
        row = self.one(TEAM_MESSAGE_SELECT + " WHERE tm.group_id = ? AND tm.id = ?",
                       (group_id, message_id))
        return self._team_item(row) if row else None

    def team_active_tasks(self, group_id: str) -> list[dict]:
        """成员会话当前 queued/running 的轮：一个成员一条（有在跑的取在跑的，
        都在排队时取最早那条 = 下一个开跑的）。队列位由调用方按内存队列补。"""
        rows = self.all(
            "SELECT t.id, t.session_id, t.status, t.mode, t.started_at, t.created_at, t.meta "
            "FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.team_id = ? AND s.deleted_at IS NULL "
            "AND t.status IN ('queued', 'running') ORDER BY t.created_at, t.rowid",
            (group_id,))
        best: dict[str, dict] = {}
        for row in rows:
            current = best.get(row["session_id"])
            if current is None or (current["status"] != "running" and row["status"] == "running"):
                best[row["session_id"]] = row
        return list(best.values())

    def team_members(self, group_id: str, deleted: bool | None = None) -> list[dict]:
        """群里的成员会话（建群顺序即通用 agent 在前）；deleted=None 全部（级联删除用），
        False 只看在世的。"""
        sql = "SELECT id, agent, deleted_at, team_id, team_seen FROM sessions WHERE team_id = ?"
        if deleted is False:
            sql += " AND deleted_at IS NULL"
        return self.all(sql + " ORDER BY created_at, id", (group_id,))

    def purge_team_messages(self, group_id: str) -> None:
        self.execute("DELETE FROM team_messages WHERE group_id = ?", (group_id,))

    def add_team_job(self, group_id: str, message_id: int, mentions: list[str]) -> int:
        """一条带有效点名的群消息建一个接力 job；position 从 0 开始，回执同步占位。"""
        receipts = [""] * len(mentions)
        row = self.one(
            "INSERT INTO team_jobs (group_id, message_id, mentions, receipts, created_at) "
            "VALUES (?, ?, ?, ?, ?) RETURNING id",
            (group_id, message_id, json.dumps(mentions, ensure_ascii=False), json.dumps(receipts), time.time()))
        return int(row["id"])

    def _team_job_items(self, rows: list[dict]) -> list[dict]:
        for row in rows:
            row["mentions"] = json.loads(row["mentions"] or "[]")
            row["receipts"] = json.loads(row["receipts"] or "[]")
        return rows

    def team_jobs_for_group(self, group_id: str) -> list[dict]:
        """群上所有未完成 job（按创建顺序）；JSON 列解开成列表，调用方只读不改。"""
        return self._team_job_items(
            self.all("SELECT * FROM team_jobs WHERE group_id = ? ORDER BY id", (group_id,)))

    def team_jobs_for_message(self, group_id: str, message_id: int) -> list[dict]:
        """某条群消息还没跑完的接力 job（撤回时按消息删除、插话时找当前回执）。"""
        return self._team_job_items(self.all(
            "SELECT * FROM team_jobs WHERE group_id = ? AND message_id = ? ORDER BY id",
            (group_id, message_id)))

    def delete_team_jobs(self, group_id: str, message_id: int | None = None) -> int:
        """删掉群（或其中一条消息）的全部未完成 job：终态监听器反查不到 job，
        就不会再往下一位派发。返回删掉的行数。"""
        sql = "DELETE FROM team_jobs WHERE group_id = ?"
        params: list = [group_id]
        if message_id is not None:
            sql += " AND message_id = ?"
            params.append(message_id)
        with self._lock:
            return self._conn.execute(sql, params).rowcount

    def team_unfinished_tasks(self, group_id: str) -> list[dict]:
        """群里所有成员会话未完成的轮（running 与 queued），按入队顺序。"""
        return self.all(
            "SELECT t.id, t.session_id, t.mode, t.status, t.created_at "
            "FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.team_id = ? AND t.status IN ('queued', 'running') ORDER BY t.rowid",
            (group_id,))

    def team_tasks_for_message(self, group_id: str, message_id: int) -> list[dict]:
        """一条群消息派出的未完成轮：回执写在任务 meta 的 team_message_id 上，
        单点名没有 job 也查得到（票 04 派发时一直在写这个字段）。"""
        return self.all(
            "SELECT t.id, t.session_id, t.mode, t.status, t.created_at "
            "FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.team_id = ? AND t.status IN ('queued', 'running') "
            "AND json_valid(t.meta) AND CAST(json_extract(t.meta, '$.team_message_id') AS INTEGER) = ? "
            "ORDER BY t.rowid", (group_id, message_id))

    def team_pending_messages(self, group_id: str) -> list[dict]:
        """待处理消息：未撤回的群 user 行，且还有在跑/排队轮或未完成 job。"""
        return self.all(
            "SELECT tm.id, tm.text, tm.created_at FROM team_messages tm "
            "WHERE tm.group_id = ? AND tm.kind = 'user' AND tm.withdrawn = 0 "
            "AND (EXISTS (SELECT 1 FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "  WHERE s.team_id = tm.group_id AND t.status IN ('queued', 'running') "
            "  AND json_valid(t.meta) AND CAST(json_extract(t.meta, '$.team_message_id') AS INTEGER) = tm.id) "
            "  OR EXISTS (SELECT 1 FROM team_jobs j WHERE j.group_id = tm.group_id "
            "  AND j.message_id = tm.id)) ORDER BY tm.id", (group_id,))

    def team_message_exists(self, group_id: str, message_id: int) -> bool:
        """这条群时间线行还在不在（任意 kind）：撤回删行后终态监听的锚点守卫用。"""
        return self.one(
            "SELECT 1 AS x FROM team_messages WHERE group_id = ? AND id = ?",
            (group_id, int(message_id))) is not None

    def delete_team_message_thread(self, group_id: str, message_id: int) -> list[int] | None:
        """撤回时删掉一条用户群消息及由它直接派生的 reply/notice 行（ADR 0129）。
        派生行靠任务 meta.team_message_id 关联；返回被删的行 id（用户行在前），
        消息不存在 / 不是 user 行 / 已被删返回 None。"""
        with self._lock:
            row = self.one(
                "SELECT id, kind FROM team_messages WHERE group_id = ? AND id = ?",
                (group_id, message_id))
            if row is None or row["kind"] != "user":
                return None
            derived = [int(r["id"]) for r in self.all(
                "SELECT tm.id FROM team_messages tm WHERE tm.group_id = ? "
                "AND tm.kind IN ('reply', 'notice') AND tm.task_id IN ("
                "  SELECT t.id FROM tasks t JOIN sessions s ON s.id = t.session_id "
                "  WHERE s.team_id = ? AND json_valid(t.meta) "
                "  AND CAST(json_extract(t.meta, '$.team_message_id') AS INTEGER) = ?) "
                "ORDER BY tm.id", (group_id, group_id, message_id))]
            ids = [int(message_id), *derived]
            self._conn.executemany(
                "DELETE FROM team_messages WHERE group_id = ? AND id = ?",
                [(group_id, i) for i in ids])
            return ids

    def set_team_job_receipt(self, job_id: int, position: int, receipt: str) -> None:
        """派发成功时立刻记下该位置的回执（终态监听靠它反查 job；票 04）。"""
        with self._lock:
            row = self.one("SELECT receipts FROM team_jobs WHERE id = ?", (job_id,))
            if row is None:
                return
            receipts = json.loads(row["receipts"] or "[]")
            if 0 <= position < len(receipts):
                receipts[position] = receipt
                self._conn.execute("UPDATE team_jobs SET receipts = ? WHERE id = ?",
                                   (json.dumps(receipts), job_id))

    def team_job_for_receipt(self, group_id: str, receipt: str) -> dict | None:
        """按成员轮的回执反查它属于哪个 job；不靠内存字典，重启后表也在。
        回执在派发时（而非终态时）就写进了 receipts，所以这里查得到。"""
        for job in self.team_jobs_for_group(group_id):
            if receipt in job["receipts"]:
                return job
        return None

    def advance_team_job(self, job_id: int, receipt: str) -> dict | None:
        """成员轮终态时把 job 的 position 前移（回执已在派发时写入）；下一成员由
        调用方派发。race（同一回执的两个终态事件）由 position 条件挡住：回执的
        下标不等于当前 position 说明已推进过，返回 None。"""
        with self._lock:
            row = self.one("SELECT * FROM team_jobs WHERE id = ?", (job_id,))
            if row is None:
                return None
            mentions = json.loads(row["mentions"] or "[]")
            receipts = json.loads(row["receipts"] or "[]")
            position = int(row["position"])
            if position >= len(mentions) or position >= len(receipts) or receipts[position] != receipt:
                return None
            if position + 1 >= len(mentions):
                self._conn.execute("DELETE FROM team_jobs WHERE id = ?", (job_id,))
                next_position = None
            else:
                self._conn.execute(
                    "UPDATE team_jobs SET position = ? WHERE id = ?", (position + 1, job_id))
                next_position = position + 1
            return {"id": job_id, "group_id": row["group_id"], "message_id": row["message_id"],
                    "mentions": mentions, "next_position": next_position,
                    "next_agent": mentions[next_position] if next_position is not None else None}

    # -- 成员会话广播（ADR 0122） ----------------------------------------
    # 群上下文不再在每轮派发时临时拼一段注入文本，而是作为一条带 _team_broadcast
    # 标记的 user 消息真正落进成员会话的历史。这样成员被直接打开时上下文也在，
    # 且旧内容只存一次；team_seen 是"这条历史读到哪"的持久游标。
    def team_context(self, group_id: str, after: int) -> tuple[str, int]:
        """兼容取数口：群增量的 (文本, 已见最大 id)，供测试与只读诊断用。
        新的落史路径走 team_broadcast + append_team_broadcast（ADR 0122）。"""
        payload = self.team_broadcast(group_id, after)
        return payload["text"], payload["seen"]

    def team_broadcast(self, group_id: str, after: int, before: int | None = None,
                       skip_speaker: str | None = None) -> dict:
        """成员还没见过的群增量，用于写进它的会话历史。

        `before` 是当前正在派发的群消息 id：那条消息本身就是本轮指令，不能
        再广播一遍；但接力时晚于它的上一位回复要照常带上。`skip_speaker`
        跳过成员自己已写在自己历史里的回复/错误行，游标照样推进。
        票 09 的摘要仍覆盖旧区间；返回值带 ids 供撤回级联，seen 供推进游标。"""
        from .tasks import TEAM_BROADCAST_LIMIT  # 常量只在此处定义（避免循环导入）
        lower = max(0, int(after))
        summary = self.get_team_summary(group_id)
        through = int(summary["through_id"]) if summary else 0
        prefix = ""
        if summary and lower < through and str(summary["text"] or "").strip():
            prefix = (f"[群聊摘要：覆盖前 {int(summary['count'])} 条消息]\n"
                      f"{str(summary['text']).strip()}\n")
        sql = ("SELECT id, kind, speaker, text FROM team_messages "
               "WHERE group_id = ? AND id > ? AND withdrawn = 0 ORDER BY id")
        rows = self.all(sql, (group_id, max(lower, through)))
        if before is not None:
            rows = [r for r in rows if r["id"] != int(before)]
        if skip_speaker is not None:
            rows = [r for r in rows if not (
                r["kind"] in ("reply", "notice") and r["speaker"] == skip_speaker)]
        rendered = [(r["id"], self._team_context_line(r)) for r in rows]
        ids = [row_id for row_id, _ in rendered]
        total = sum(len(line) for _, line in rendered)
        omitted = 0
        while len(rendered) > 1 and total > TEAM_BROADCAST_LIMIT:
            _, line = rendered.pop(0)
            total -= len(line)
            ids.pop(0)
            omitted += 1
        # 每一段都记着来源行 id：撤回其中一行时只删这一段，别的行仍留在历史里。
        parts = [{"id": 0, "text": prefix}] if prefix else []
        if omitted:
            note = f"（更早的群聊消息已省略 {omitted} 条"
            note += ("；更早部分见群聊摘要" if prefix else "") + "）\n"
            parts.append({"id": -1, "text": note})
        parts += [{"id": row_id, "text": line} for row_id, line in rendered]
        text = "".join(p["text"] for p in parts)
        seen = max(lower, through, *(ids or [0]))
        if before is not None:
            seen = max(seen, int(before))
        return {"text": text.strip(), "seen": seen, "ids": ids,
                "summary_through": through if prefix else 0, "parts": parts}

    def append_team_broadcast(self, session_id: str, payload: dict) -> bool:
        """把一份群增量落进成员会话历史（role=user 的转发行，不进系统提示词）。
        返回是否真的写了文本；只推进游标也算一次成功调用。"""
        with self._lock:
            row = self.one("SELECT messages, team_id, team_seen, deleted_at FROM sessions WHERE id = ?",
                           (session_id,))
            if not row or not row["team_id"] or row["deleted_at"]:
                return False
            seen = max(int(payload.get("seen") or 0), int(row["team_seen"] or 0))
            text = str(payload.get("text") or "")
            fields = {"team_seen": seen}
            if text:
                messages = json.loads(row["messages"] or "[]")
                messages.append({"role": "user", "content": "【群聊上下文·广播】\n" + text,
                                 "_team_broadcast": payload.get("ids") or [],
                                 "_team_broadcast_parts": payload.get("parts") or [],
                                 "_team_summary_through": payload.get("summary_through") or 0})
                fields["messages"] = json.dumps(messages, ensure_ascii=False)
            self.update_session(session_id, **fields)
            return bool(text)

    def drop_team_broadcast(self, group_id: str, message_id: int) -> int:
        """撤回群消息时，从成员历史的广播消息里只删这一行对应的段落；
        同条广播里的其它行继续留着。没有分段信息的旧广播整条删除。
        模型在已开始的那一轮里读过的文本无法收回（ADR 0122 的限制）。
        返回改动的消息条数。"""
        with self._lock:
            changed = 0
            for member in self.team_members(group_id, deleted=None):
                row = self.get_session(member["id"])
                if row is None:
                    continue
                messages = json.loads(row["messages"] or "[]")
                out: list[dict] = []
                touched = False
                for msg in messages:
                    if message_id not in (msg.get("_team_broadcast") or []):
                        out.append(msg)
                        continue
                    touched = True
                    parts = [p for p in (msg.get("_team_broadcast_parts") or [])
                             if p.get("id") != message_id]
                    if not parts:
                        continue
                    kept = dict(msg)
                    kept["_team_broadcast"] = [p["id"] for p in parts if int(p.get("id") or 0) > 0]
                    kept["_team_broadcast_parts"] = parts
                    kept["content"] = ("【群聊上下文·广播】\n" +
                                        "".join(str(p.get("text") or "") for p in parts).strip())
                    out.append(kept)
                if touched:
                    self.update_session(member["id"],
                                        messages=json.dumps(out, ensure_ascii=False))
                    changed += 1
            return changed

    @staticmethod
    def _team_context_line(row: dict) -> str:
        speaker = row["speaker"] or "通用 agent"
        if row["kind"] == "user":
            label = "用户"
        elif row["kind"] == "notice":
            # notice 也可能是「已启动子任务」这样的进度提示，不一律说成出错。
            label = f"成员 {speaker} 的提示"
        else:
            label = f"成员 {speaker}"
        return f"[{label}] {row['text']}\n"

    def _active_team_rows(self, group_id: str, after: int = 0) -> list[dict]:
        """时间线上还算活跃内容的行：未撤回的 user/reply，按 id 排。"""
        return self.all(
            "SELECT id, kind, speaker, text FROM team_messages "
            "WHERE group_id = ? AND id > ? AND kind IN ('user', 'reply') AND withdrawn = 0 ORDER BY id",
            (group_id, max(0, int(after))))

    def team_timeline_stats(self, group_id: str, after: int = 0) -> dict:
        """活跃内容的字符数、行数与最大 id（票 09 的触发判定）；after 之后
        只算那一段，用来判断摘要之后又攒了多少新内容。"""
        row = self.one(
            "SELECT COALESCE(SUM(LENGTH(text)), 0) AS chars, COUNT(*) AS count, "
            "COALESCE(MAX(id), 0) AS last_id FROM team_messages "
            "WHERE group_id = ? AND id > ? AND kind IN ('user', 'reply') AND withdrawn = 0",
            (group_id, max(0, int(after))))
        return {"chars": int(row["chars"]), "count": int(row["count"]),
                "last_id": int(row["last_id"])}

    def team_summary_source(self, group_id: str, after: int = 0) -> tuple[str, int, int]:
        """给摘要生成器的原文：(带发言人的文本, 末行 id, 行数)。"""
        rows = self._active_team_rows(group_id, after)
        return ("".join(self._team_context_line(r) for r in rows),
                max((r["id"] for r in rows), default=0), len(rows))

    def get_team_summary(self, group_id: str) -> dict | None:
        """群上那一份摘要（含文本）。没有摘要时 None；建群后随群删除一起消失。"""
        return self.one("SELECT group_id, through_id, count, text, created_at "
                        "FROM team_summaries WHERE group_id = ?", (group_id,))

    def team_summary_info(self, group_id: str) -> dict | None:
        """给群视图的摘要提示信息：不把摘要正文发给前端，只给边界与覆盖条数。"""
        row = self.get_team_summary(group_id)
        if row is None:
            return None
        return {"through_id": int(row["through_id"]), "count": int(row["count"]),
                "created_at": row["created_at"]}

    def save_team_summary(self, group_id: str, text: str, through_id: int, count: int) -> bool:
        """保存/更新群摘要。游标只会前进：晚到的一次旧生成不能覆盖更新的摘要。
        返回是否真的写入。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT through_id FROM team_summaries WHERE group_id = ?", (group_id,)).fetchone()
            if row is not None and int(row["through_id"]) > int(through_id):
                return False
            self._conn.execute(
                "INSERT INTO team_summaries(group_id, through_id, count, text, created_at) "
                "VALUES(?, ?, ?, ?, ?) ON CONFLICT(group_id) DO UPDATE SET "
                "through_id = excluded.through_id, count = excluded.count, text = excluded.text, "
                "created_at = team_summaries.created_at",
                (group_id, int(through_id), int(count), text, time.time()))
            return True

    # -- system prompt versions and snapshots (ADR 0110) --------------------
    # The prompt a session's turns use is a stored version of the composed
    # prompt, refreshed when the cache is gone anyway: a session without a
    # snapshot, a session that has not started (no stored history — its first
    # turn has no cache to protect), a session whose own switches changed, a
    # snapshot composed on an earlier day (the date line broke the cache), and
    # a compaction (which swaps the history and the cache with it). Nothing of
    # it lives on the session row.
    def save_system_prompt(self, content: str, content_hash: str) -> int:
        # Concurrent turns can compose the same version: the unique hash makes
        # the insert harmless, then both read the one row (ADR 0110).
        with self._lock:
            self._conn.execute(
                "INSERT INTO system_prompts(hash, content, created_at) VALUES(?, ?, ?) "
                "ON CONFLICT(hash) DO NOTHING",
                (content_hash, content, time.time()))
            return self._conn.execute("SELECT id FROM system_prompts WHERE hash = ?",
                                      (content_hash,)).fetchone()["id"]

    def get_system_prompt(self, prompt_id: int) -> dict | None:
        return self.one("SELECT * FROM system_prompts WHERE id = ?", (prompt_id,))

    def get_prompt_snapshot(self, session_id: str) -> dict | None:
        return self.one("SELECT * FROM system_prompt_snapshots WHERE session_id = ?", (session_id,))

    def save_prompt_snapshot(self, session_id: str, prompt_id: int, agent_sig: str = "") -> None:
        """Point the session at a prompt version. `agent_sig` is the selected
        agent's configuration fingerprint (ADR 0116): a session whose agent
        changed recomposes instead of holding the old version."""
        self.execute(
            "INSERT INTO system_prompt_snapshots(session_id, prompt_id, stale, updated_at, agent_sig) "
            "VALUES(?, ?, 0, ?, ?) "
            "ON CONFLICT(session_id) DO UPDATE SET prompt_id = excluded.prompt_id, "
            "stale = 0, updated_at = excluded.updated_at, agent_sig = excluded.agent_sig",
            (session_id, prompt_id, time.time(), agent_sig))

    def mark_prompt_snapshot_stale(self, session_id: str) -> None:
        """The session's own switches changed: its snapshot refreshes at once
        on the next turn (ADR 0110). Without a snapshot there is nothing to
        mark — a new session composes anyway."""
        self.execute("UPDATE system_prompt_snapshots SET stale = 1 WHERE session_id = ?", (session_id,))

    def mark_task_prompt_snapshots_stale(self) -> None:
        """The task settings changed — the switches every AgentTask runs under
        (ADR 0035): the task sessions' snapshots refresh at once on their next
        turn (ADR 0110). Conversations run under their own switches and keep
        their snapshots."""
        self.execute("UPDATE system_prompt_snapshots SET stale = 1 WHERE session_id IN "
                     "(SELECT id FROM sessions WHERE source <> 'chat')")

    def drop_prompt_snapshot(self, session_id: str) -> None:
        self.execute("DELETE FROM system_prompt_snapshots WHERE session_id = ?", (session_id,))

    def soft_delete_session(self, session_id: str) -> None:
        """Move a session to the recycle bin: it keeps its tasks and traces."""
        self.execute("UPDATE sessions SET deleted_at = ? WHERE id = ?", (time.time(), session_id))

    def restore_session(self, session_id: str) -> None:
        self.execute("UPDATE sessions SET deleted_at = NULL WHERE id = ?", (session_id,))

    def purge_session(self, session_id: str) -> None:
        """Remove a session for good: its conversation text is archived first
        (ADR 0067), then the row goes and its tasks, traces and schedules
        cascade with it (the schema deletes them ON DELETE CASCADE). Its usage
        and delivery rows go first: the statistics cover the sessions that
        exist, the recycle bin included, and nothing else (ADR 0038, 0050)."""
        with self._lock:
            self.archive_session(session_id)
            from . import shared as _shared
            _shared.delete_session_dir(self, session_id)
            self.execute("DELETE FROM model_usage WHERE task_id IN "
                         "(SELECT id FROM tasks WHERE session_id = ?)", (session_id,))
            self.execute("DELETE FROM model_delivery WHERE task_id IN "
                         "(SELECT id FROM tasks WHERE session_id = ?)", (session_id,))
            self.unlink_attachments("SELECT id FROM tasks WHERE session_id = ?", (session_id,))
            # 上传文件挂在会话名下（spec 0103）：彻底删除时一并清掉。
            gone_files = self.delete_files_for_sessions([session_id])
            files.remove_files(self.path, gone_files)
            self.drop_prompt_snapshot(session_id)
            self.execute("DELETE FROM sessions WHERE id = ?", (session_id,))

    def archive_session(self, session_id: str) -> None:
        """Copy the conversation text of a session into the archive before its
        records go (ADR 0067): per turn the user message and the final reply -
        the content of the turn's last model call - nothing else. Tool calls,
        tool results, intermediate steps and reasoning are dropped with the
        trace; images and other resources are not copied (ADR 0053). A session
        with no turn of talk still gets a row, empty of messages."""
        session = self.get_session(session_id)
        if session is None:
            return
        with self._lock:
            self.execute(
                "INSERT OR REPLACE INTO archived_sessions(id, title, cwd, source, caller, "
                "ext_source, ext_conversation, created_at, updated_at, archived_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, session["title"], session["cwd"], session["source"], session["caller"],
                 session["ext_source"], session["ext_conversation"],
                 session["created_at"], session["updated_at"], time.time()))
            # One row per turn of the session, in order. A compaction is no
            # conversation turn and is left out (ADR 0050, 0067).
            turns = self.all(
                "SELECT id, instruction, status, created_at FROM tasks "
                "WHERE session_id = ? AND (mode IS NULL OR mode != 'compact') ORDER BY rowid",
                (session_id,))
            for turn in turns:
                # The final reply is the content of the last model call of the
                # turn; every call records its full text (the deltas feed off it).
                row = self.one(
                    "SELECT data FROM events WHERE task_id = ? AND type = 'llm_call' "
                    "ORDER BY id DESC LIMIT 1", (turn["id"],))
                reply = (json.loads(row["data"]).get("content") or "") if row else ""
                self.execute(
                    "INSERT INTO archived_messages(session_id, ts, user_text, assistant_text, status) "
                    "VALUES(?, ?, ?, ?, ?)",
                    (session_id, turn["created_at"], turn["instruction"] or "", reply, turn["status"] or ""))

    def list_archived(self, limit: int = 10, offset: int = 0) -> list[dict]:
        # The archive reads newest archiving first, like the recycle bin does.
        return self.all(
            "SELECT a.*, (SELECT COUNT(*) FROM archived_messages m "
            "WHERE m.session_id = a.id) AS turns "
            "FROM archived_sessions a ORDER BY a.archived_at DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 100)), max(0, int(offset))))

    def count_archived(self) -> int:
        return self.one("SELECT COUNT(*) AS n FROM archived_sessions")["n"]

    def get_archived(self, session_id: str) -> dict | None:
        row = self.one("SELECT * FROM archived_sessions WHERE id = ?", (session_id,))
        if row is not None:
            row["messages"] = self.all(
                "SELECT id, ts, user_text, assistant_text, status FROM archived_messages "
                "WHERE session_id = ? ORDER BY id", (session_id,))
        return row

    def purge_archives_older_than(self, days: float) -> int:
        """Delete archives kept longer than `days` (ADR 0067); the messages
        cascade with their session row."""
        return self.execute("DELETE FROM archived_sessions WHERE archived_at < ?",
                            (time.time() - days * 86400,)).rowcount

    def list_trash(self, limit: int = 10, offset: int = 0) -> list[dict]:
        # The recycle bin reads newest deletion first. An integration session
        # says where it came from, so the bin can tell it apart (ADR 0058).
        return self.all(
            "SELECT s.id, s.title, s.cwd, s.source, s.caller, s.created_at, s.updated_at, s.deleted_at, "
            "s.ext_source, s.ext_conversation, COALESCE(c.source_name, '') AS ext_source_name "
            "FROM sessions s LEFT JOIN integration_conversations c "
            "ON c.source = s.ext_source AND c.conversation = s.ext_conversation "
            "WHERE s.deleted_at IS NOT NULL AND s.team_id = '' "
            "ORDER BY s.deleted_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )

    def count_trash(self) -> int:
        # 成员会话不单独进回收站：随群容器一起级联（ADR 0121）。
        return self.one("SELECT COUNT(*) AS n FROM sessions WHERE deleted_at IS NOT NULL AND team_id = ''")["n"]

    def list_session_events(self, session_id: str, after: int = 0, limit: int = 500) -> list[dict]:
        # Cap a single fetch so a long session cannot pull the whole trace at once;
        # callers page through with `after` set to the last returned id.
        limit = max(1, min(int(limit), 10000))
        rows = self.all(
            "SELECT e.id, e.task_id, e.ts, e.type, e.data FROM events e JOIN tasks t ON t.id = e.task_id "
            "WHERE t.session_id = ? AND e.id > ? ORDER BY e.id LIMIT ?",
            (session_id, after, limit),
        )
        for r in rows:
            r["data"] = json.loads(r["data"])
        return rows

    # -- 接入会话查看器按页取轮次（ADR 0069） ---------------------------------
    def latest_event_id(self) -> int:
        """服务里最新的事件编号，没有事件时为 0。查看器先读它再取轮次概要，
        之后从它往后订阅会话事件流：两次读取之间写入的事件由事件流补上，不回放历史。"""
        return self.one("SELECT COALESCE(MAX(id), 0) AS n FROM events")["n"]

    def list_turns(self, session_id: str, before: str = "", start: str = "",
                   limit: int = 50) -> tuple[list[dict], int | None] | None:
        """按插入顺序（rowid）取会话的轮次行，从旧到新。

        - `before`：取这一轮之前的 `limit` 轮；
        - `start`：取这一轮和它之后的全部轮次，不分页（查看器实时补拉用）；
        - 都不给：取最近 `limit` 轮。

        `limit` 限制在 1–200。返回（轮次行，更早的还有几轮），用 `start` 时第二项为 None；
        游标给的那一轮不属于这个会话时返回 None，由调用方回 404。"""
        limit = max(1, min(int(limit), 200))
        anchor = before or start
        pivot = None
        if anchor:
            row = self.one("SELECT rowid AS r FROM tasks WHERE id = ? AND session_id = ?", (anchor, session_id))
            if row is None:
                return None
            pivot = row["r"]
        if start:
            rows = self.all("SELECT rowid AS row_no, * FROM tasks WHERE session_id = ? AND rowid >= ? "
                            "ORDER BY rowid", (session_id, pivot))
            remaining = None
        else:
            # 先倒序取一页再翻回从旧到新；pivot 为空时 rowid < 一个足够大的数即不设上界
            rows = self.all("SELECT rowid AS row_no, * FROM tasks WHERE session_id = ? AND rowid < ? "
                            "ORDER BY rowid DESC LIMIT ?",
                            (session_id, pivot if pivot is not None else 2 ** 63 - 1, limit))
            rows.reverse()
            remaining = 0
            if rows:
                remaining = self.one("SELECT COUNT(*) AS n FROM tasks WHERE session_id = ? AND rowid < ?",
                                     (session_id, rows[0]["row_no"]))["n"]
        for r in rows:
            del r["row_no"]
        return rows, remaining

    def turn_voids_timeout_delivery(self, task_id: str) -> bool:
        """超时收尾时读回这一轮的处理过程：有没有让它不进交付流水的事（见
        `voids_timed_out_delivery`）。只读这几类事件，不碰这一轮的工具输出。"""
        for row in self.all("SELECT type, data FROM events WHERE task_id = ? "
                            "AND type IN ('model_failed', 'model_wait', 'model_busy', 'retry')", (task_id,)):
            try:
                data = json.loads(row["data"])
            except ValueError:
                data = {}  # unreadable: assume the worse, it stays out
            if voids_timed_out_delivery(row["type"], data):
                return True
        return False

    def turn_event_counts(self, task_ids: list[str]) -> dict[str, dict]:
        """每一轮里轮换和压缩的情况，给收起时的信息行用：
        `switches` 是 failover 事件数；`compactions` 是 compaction 事件数；
        `compaction` 是最后一次压缩的前后 token 数（压缩轮显示它）。没有这些事件的轮次不在结果里。"""
        if not task_ids:
            return {}
        marks = ", ".join("?" * len(task_ids))
        out: dict[str, dict] = {}
        for row in self.all(f"SELECT task_id, type, data FROM events WHERE task_id IN ({marks}) "
                            f"AND type IN ('failover', 'compaction') ORDER BY id", task_ids):
            c = out.setdefault(row["task_id"], {"switches": 0, "compactions": 0, "compaction": None})
            if row["type"] == "failover":
                c["switches"] += 1
            else:
                data = json.loads(row["data"])
                c["compactions"] += 1
                c["compaction"] = {"before_tokens": data.get("before_tokens"),
                                   "after_tokens": data.get("after_tokens")}
        return out

    # -- tasks -------------------------------------------------------------
    def insert_task(self, task_id: str, instruction: str, cwd: str, caller: str,
                    session_id: str | None = None, mode: str = "task", timeout_s: float | None = None,
                    depends_on: list[dict] | None = None, attachments: list[str] | None = None,
                    meta: dict | None = None, agent: str | None = None) -> None:
        """A task is one turn of a session. Without a session, it gets its own.
        `attachments` are the ids of the images the message carries (ADR 0053).
        `agent` is the agent this turn runs under; omitted takes the session's
        current one ('' = main agent), captured when the turn is enqueued."""
        if session_id is None:
            session_id = "s_" + task_id
            self.insert_session(session_id, cwd, "mcp", instruction[:60], caller)
        session = self.get_session(session_id)
        selected = agent if agent is not None else ((session or {}).get("agent") or "")
        self.execute(
            "INSERT INTO tasks(id, session_id, mode, instruction, cwd, caller, agent, status, created_at, timeout_s, "
            "depends_on, attachments, meta) VALUES(?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
            (task_id, session_id, mode, instruction, cwd, caller, selected, time.time(), timeout_s,
             json.dumps(depends_on or []), json.dumps(list(attachments or [])), json.dumps(meta or {}, ensure_ascii=False)),
        )
        self._turn_moved(session_id)
        if attachments:
            self.link_attachments(list(attachments), task_id)

    # -- attachments (ADR 0053) ----------------------------------------------
    # One row per stored image. `task_ids` is the only record of who refers to
    # it: a task id goes in when a message or a tool result carries the image,
    # and out when the task's session is deleted for good or the message is
    # taken back. An image with an empty list is swept a day after it was last
    # touched, which leaves room for drafts not sent yet.
    def upsert_attachment(self, image_id: str, mime: str, width: int, height: int, size: int) -> dict:
        now = time.time()
        self.execute(
            "INSERT INTO attachments(id, mime, width, height, bytes, created_at, touched_at, task_ids) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, '[]') ON CONFLICT(id) DO UPDATE SET touched_at = excluded.touched_at",
            (image_id, mime, int(width), int(height), int(size), now, now),
        )
        return self.get_attachment(image_id)

    def get_attachment(self, image_id: str) -> dict | None:
        row = self.one("SELECT * FROM attachments WHERE id = ?", (image_id,))
        if row is not None:
            row["task_ids"] = json.loads(row["task_ids"] or "[]")
        return row

    def link_attachments(self, image_ids: list[str], task_id: str) -> None:
        now = time.time()
        with self._lock:
            for image_id in dict.fromkeys(image_ids):
                row = self.one("SELECT task_ids FROM attachments WHERE id = ?", (image_id,))
                if row is None:
                    continue
                ids = json.loads(row["task_ids"] or "[]")
                if task_id not in ids:
                    ids.append(task_id)
                self.execute("UPDATE attachments SET task_ids = ?, touched_at = ? WHERE id = ?",
                             (json.dumps(ids), now, image_id))

    def unlink_attachments(self, task_query: str, params: tuple | list = ()) -> None:
        """Take the tasks `task_query` selects (a SELECT of task ids) out of
        every image's list. Touching the row restarts its day of grace, so an
        image taken back with its message survives in the editor's draft."""
        now = time.time()
        with self._lock:
            gone = {r["id"] for r in self.all(task_query, params)}
            if not gone:
                return
            marks = ", ".join("?" for _ in gone)
            rows = self.all(
                "SELECT DISTINCT a.id, a.task_ids FROM attachments a, json_each(a.task_ids) j "
                f"WHERE j.value IN ({marks})", list(gone))
            for row in rows:
                ids = [t for t in json.loads(row["task_ids"] or "[]") if t not in gone]
                self.execute("UPDATE attachments SET task_ids = ?, touched_at = ? WHERE id = ?",
                             (json.dumps(ids), now, row["id"]))

    def sweep_attachments(self, grace_s: float) -> list[str]:
        """Remove the rows no task refers to that were last touched more than
        `grace_s` ago; returns their ids so the caller deletes the files."""
        cutoff = time.time() - grace_s
        with self._lock:
            rows = self.all("SELECT id FROM attachments WHERE task_ids = '[]' AND touched_at < ?", (cutoff,))
            ids = [r["id"] for r in rows]
            if ids:
                marks = ", ".join("?" for _ in ids)
                self.execute(f"DELETE FROM attachments WHERE id IN ({marks})", ids)
        return ids

    # -- uploaded files (spec 0103) ------------------------------------------
    def upsert_file(self, file_id: str, name: str, size: int, session_id: str) -> dict:
        self.execute(
            "INSERT INTO files(id, session_id, name, bytes, created_at) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id, session_id) DO UPDATE SET name = excluded.name, bytes = excluded.bytes",
            (file_id, session_id, name, int(size), time.time()),
        )
        return self.get_file(file_id, session_id)

    def get_file(self, file_id: str, session_id: str) -> dict | None:
        return self.one("SELECT * FROM files WHERE id = ? AND session_id = ?", (file_id, session_id))

    def file_ids(self) -> list[str]:
        """所有还有会话引用的文件 id，给清扫认出磁盘上的孤儿。"""
        return [r["id"] for r in self.all("SELECT DISTINCT id FROM files")]

    def delete_files_for_sessions(self, session_ids: list[str]) -> list[str]:
        """删掉这些会话的上传文件行，返回从此没有任何会话引用的文件 id；
        内容只存一份，所以只有最后一个引用走了才能删磁盘上的文件。"""
        ids = list(dict.fromkeys(session_ids))
        if not ids:
            return []
        marks = ", ".join("?" for _ in ids)
        with self._lock:
            rows = self.all(f"SELECT DISTINCT id FROM files WHERE session_id IN ({marks})", ids)
            if not rows:
                return []
            candidates = [r["id"] for r in rows]
            self.execute(f"DELETE FROM files WHERE session_id IN ({marks})", ids)
            holds = ", ".join("?" for _ in candidates)
            left = {r["id"] for r in self.all(f"SELECT DISTINCT id FROM files WHERE id IN ({holds})", candidates)}
            return [file_id for file_id in candidates if file_id not in left]

    def get_task(self, task_id: str) -> dict | None:
        return self.one("SELECT * FROM tasks WHERE id = ?", (task_id,))

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.execute(f"UPDATE tasks SET {cols} WHERE id = ?", (*fields.values(), task_id))
        if "status" in fields:
            self._turn_moved(None, task_id)

    # -- appended messages for an AgentTask (ADR 0126) -----------------------
    # One row per message the caller sends to a task: sender, content, time
    # and state (queued, read, discarded). Kept in the database so a restart
    # does not lose unread messages.
    def add_task_message(self, task_id: str, content: str, sender: str = "") -> dict:
        cur = self.execute(
            "INSERT INTO task_messages(task_id, sender, content, status, created_at) "
            "VALUES(?, ?, ?, 'queued', ?)",
            (task_id, sender, content, time.time()))
        return self.one("SELECT * FROM task_messages WHERE id = ?", (cur.lastrowid,))

    def queued_task_messages(self, task_id: str) -> list[dict]:
        return self.all("SELECT * FROM task_messages WHERE task_id = ? AND status = 'queued' ORDER BY id",
                        (task_id,))

    def count_queued_messages(self, task_id: str) -> int:
        return self.one(
            "SELECT COUNT(*) AS n FROM task_messages WHERE task_id = ? AND status = 'queued'",
            (task_id,))["n"]

    def take_queued_messages(self, task_id: str) -> list[dict]:
        """Mark every queued message of this task as read and return them in
        send order, so each becomes its own user message in the context."""
        with self._lock:
            rows = self.queued_task_messages(task_id)
            if rows:
                ids = [r["id"] for r in rows]
                marks = ",".join("?" * len(ids))
                self.execute(
                    f"UPDATE task_messages SET status = 'read', read_at = ? WHERE id IN ({marks})",
                    (time.time(), *ids))
            return rows

    def discard_queued_messages(self, task_id: str) -> list[dict]:
        """Mark every queued message of this task as discarded and return them."""
        with self._lock:
            rows = self.queued_task_messages(task_id)
            if rows:
                ids = [r["id"] for r in rows]
                marks = ",".join("?" * len(ids))
                self.execute(f"UPDATE task_messages SET status = 'discarded' WHERE id IN ({marks})", ids)
            return rows

    def clear_flag(self, session_id: str) -> None:
        """A person sent the session a message: whatever mark it had is gone and
        the list shows the turn again, the running dots soon (ADR 0056)."""
        self.execute("UPDATE sessions SET flag = '' WHERE id = ? AND flag != ''", (session_id,))

    def _turn_moved(self, session_id: str | None, task_id: str | None = None) -> None:
        """A turn of the session was added or changed status: that overwrites a
        "done" or "cancelled" mark and a cleared one, which then show the turn's
        status again; "in_progress" and "follow_up" stay until the user changes them (ADR 0056)."""
        if session_id is None:
            row = self.one("SELECT session_id FROM tasks WHERE id = ?", (task_id,))
            if not row:
                return
            session_id = row["session_id"]
        self.execute("UPDATE sessions SET flag = '' WHERE id = ? AND flag IN ('done', 'cancelled', 'cleared')", (session_id,))

    def reorder_tasks(self, task_ids: list[str], slots: list[tuple[int, float]]) -> None:
        """Hand the given places (rowid, created_at) to the given tasks, in
        order. The places are those the same tasks hold now, so this permutes
        them: rows of one session are ordered by either column, and both move
        together. Rowids are unique, hence the detour over negative ones."""
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                for i, task_id in enumerate(task_ids):
                    self._conn.execute("UPDATE tasks SET rowid = ? WHERE id = ?", (-1 - i, task_id))
                for task_id, (rowid, created_at) in zip(task_ids, slots):
                    self._conn.execute("UPDATE tasks SET rowid = ?, created_at = ? WHERE id = ?",
                                       (rowid, created_at, task_id))
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def add_event(self, task_id: str, type_: str, data: dict) -> dict:
        ts = time.time()
        cur = self.execute(
            "INSERT INTO events(task_id, ts, type, data) VALUES(?, ?, ?, ?)",
            (task_id, ts, type_, json.dumps(data, ensure_ascii=False)),
        )
        return {"id": cur.lastrowid, "task_id": task_id, "ts": ts, "type": type_, "data": data}

    def list_events(self, task_id: str, after: int = 0) -> list[dict]:
        rows = self.all(
            "SELECT id, task_id, ts, type, data FROM events WHERE task_id = ? AND id > ? ORDER BY id",
            (task_id, after),
        )
        for r in rows:
            r["data"] = json.loads(r["data"])
        return rows

    def expired_session_ids(self, days: float) -> list[str]:
        """Session ids untouched for `days`, with no queued or running turn to
        protect them (ADR 0038)."""
        cutoff = time.time() - days * 86400
        return [r["id"] for r in self.all(
            "SELECT id FROM sessions WHERE updated_at < ? AND id NOT IN "
            "(SELECT session_id FROM tasks WHERE status IN ('queued', 'running'))", (cutoff,))]

    def purge_older_than_with_ids(self, days: float) -> list[str]:
        """Delete sessions untouched for `days`, with their tasks, traces and
        usage rows (ADR 0038); their conversation text is archived first
        (ADR 0067). Returns the ids actually purged."""
        with self._lock:
            ids = self.expired_session_ids(days)
            for session_id in ids:
                self.archive_session(session_id)
            marks = ", ".join("?" for _ in ids) if ids else ""
            # By task id, through the index: the flow tables are never scanned here.
            self.execute("DELETE FROM model_usage WHERE task_id IN "
                         f"(SELECT id FROM tasks WHERE session_id IN ({marks}))", ids)
            self.execute("DELETE FROM model_delivery WHERE task_id IN "
                         f"(SELECT id FROM tasks WHERE session_id IN ({marks}))", ids)
            self.unlink_attachments(f"SELECT id FROM tasks WHERE session_id IN ({marks})", ids)
            # 数据保留天数清理走与回收站彻底删除同一个挂钩（spec 0103）。
            gone_files = self.delete_files_for_sessions(ids)
            files.remove_files(self.path, gone_files)
            if ids:
                self.execute(f"DELETE FROM system_prompt_snapshots WHERE session_id IN ({marks})", ids)
                self.execute(f"DELETE FROM sessions WHERE id IN ({marks})", ids)
        return ids

    def purge_older_than(self, days: float) -> int:
        """Delete sessions untouched for `days`; returns how many went."""
        return len(self.purge_older_than_with_ids(days))

    def sweep_model_usage(self, days: float) -> int:
        """The full pass over the usage rows, run every few hours rather than
        on each deletion (ADR 0038): a row whose task is gone is dropped, so is
        a row that names no task once it is older than `days`. It catches what
        the deletions by session cannot see - rows left by sessions deleted
        before usage followed them, and by tasks removed on their own."""
        cutoff = time.time() - days * 86400
        cur = self.execute(
            "DELETE FROM model_usage WHERE "
            "(task_id IS NOT NULL AND task_id NOT IN (SELECT id FROM tasks)) "
            "OR (task_id IS NULL AND ts < ?)",
            (cutoff,),
        )
        return cur.rowcount

    def retention_days(self) -> float:
        """The data retention in days, kept within 7 to 365 (ADR 0106) whatever
        an older install saved."""
        try:
            days = float(self.get_setting("retention_days"))
        except (TypeError, ValueError):
            days = float(DEFAULT_SETTINGS["retention_days"])
        return min(max(days, RETENTION_MIN), RETENTION_MAX)

    def fit_retention(self) -> None:
        """At start: a saved data retention outside 7 to 365 days is brought
        within them, so the settings page shows what the cleanup uses."""
        if self.has_setting("retention_days") and self.get_setting("retention_days") != self.retention_days():
            self.set_setting("retention_days", self.retention_days())

    def sweep_gen_jobs(self) -> int:
        """The image and video generation records of sessions that are gone
        (ADR 0106): they go with their session, as its turns do. The files the
        jobs wrote are the user's, in their folders, and stay."""
        return self.execute(
            "DELETE FROM gen_jobs WHERE status NOT IN ('queued', 'running') "
            "AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = gen_jobs.session_id)").rowcount

    def purge_integration_events(self, days: float) -> int:
        """The integration event stream older than `days` (ADR 0106)."""
        return self.execute("DELETE FROM integration_events WHERE ts < ?",
                            (time.time() - days * 86400,)).rowcount

    def sweep_costs(self, grace_s: float = 86400) -> int:
        """The cost data that no longer belongs to any usage (ADR 0105), in the
        same six-hourly pass as the usage sweep, so it lives as long as the
        usage does (the session retention):

        - a Magpie cost no logged call matches, once older than `grace_s`
          (another agent's call, a deleted session's; the grace covers a log
          row that arrives before our own record of the call);
        - price and dollar-rate records from before the oldest usage still
          kept, except the last one on or before that day (per model for the
          prices), which the remaining days are priced from."""
        n = self.execute(
            "DELETE FROM provider_costs WHERE ts < ? AND NOT EXISTS "
            "(SELECT 1 FROM model_usage mu WHERE mu.response_id = provider_costs.response_id)",
            (time.time() - grace_s,)).rowcount
        firsts = [r["ts"] for r in (self.one("SELECT MIN(ts) AS ts FROM model_usage"),
                                    self.one("SELECT MIN(created_at) AS ts FROM tasks")) if r and r["ts"] is not None]
        day = self._date_str(min(firsts)) if firsts else time.strftime("%Y-%m-%d")
        n += self.execute(
            "DELETE FROM model_prices WHERE day < (SELECT MAX(p.day) FROM model_prices p "
            "WHERE p.model = model_prices.model AND p.day <= ?)", (day,)).rowcount
        n += self.execute("DELETE FROM fx_rates WHERE day < (SELECT MAX(day) FROM fx_rates WHERE day <= ?)",
                          (day,)).rowcount
        return n

    def sweep_model_delivery(self, days: float) -> int:
        """The same full pass over the delivery rows (ADR 0050): one whose task
        is gone is dropped. A delivery row always names a task - it is written
        when a turn ends - so no older-than cutoff applies to it."""
        return self.execute(
            "DELETE FROM model_delivery WHERE task_id IS NOT NULL "
            "AND task_id NOT IN (SELECT id FROM tasks)"
        ).rowcount

    # -- model usage statistics --------------------------------------------
    def log_model_usage(self, ts: float, task_id: str | None, session_id: str | None,
                        model: str, prompt_tokens: int = 0, completion_tokens: int = 0,
                        gen_ms: float = 0, cached_tokens: int = 0, response_id: str = "") -> None:
        """One successful model call, with the time it spent generating, so the
        auto-selection's "speed" order can rank models by measured pace, and
        the completion id it was answered with, which Magpie's request log
        names it by (ADR 0105)."""
        self.execute(
            "INSERT INTO model_usage(ts, task_id, session_id, model, prompt_tokens, completion_tokens, cached_tokens, "
            "gen_ms, response_id) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (float(ts), task_id, session_id, model, int(prompt_tokens or 0),
             int(completion_tokens or 0), int(cached_tokens or 0), float(gen_ms or 0), str(response_id or "")),
        )

    def model_exchange_counts(self) -> dict[str, int]:
        """各模型的沟通次数，覆盖现存的全部会话（含回收站）：「按常用自动」
        的排名（ADR 0063）。全量统计，调度器留存结果、每六小时重算一次（ADR 0038）。"""
        counts: dict[str, int] = {}
        for r in self.all("SELECT models, COUNT(*) AS n FROM tasks WHERE exchange = 1 GROUP BY models"):
            name = exchange_model(r["models"])
            if name:
                counts[name] = counts.get(name, 0) + int(r["n"])
        return counts

    def log_model_delivery(self, ts: float, task_id: str, session_id: str | None,
                           model: str, tool_calls: int, ms: float) -> None:
        """One delivered turn and its wall-clock time, from the turn starting to
        run to its final call (ADR 0052): the auto-selection's "delivery" order
        and the per-model average. The agent writes only the turns that count -
        one model throughout, no wait for a slot, at least one tool call; a
        failed call retried on that same model is part of the elapsed time.
        The tool calls ride along for reference. A standalone task names no
        session: its delivery is the task's own."""
        self.execute(
            "INSERT INTO model_delivery(ts, task_id, session_id, model, tool_calls, ms) "
            "VALUES(?, ?, ?, ?, ?, ?)",
            (float(ts), task_id, session_id, model, int(tool_calls or 0), float(ms or 0)),
        )

    def model_delivery_averages(self) -> dict[str, float]:
        """Average milliseconds per delivered turn, per model, over every session
        that exists - the "delivery" auto-selection order (ADR 0052). Rows from
        the call-count days (ADR 0050) carry no time and stay out."""
        return {
            r["model"]: r["ms"] / r["turns"]
            for r in self.all(
                "SELECT model, SUM(ms) AS ms, COUNT(*) AS turns FROM model_delivery "
                "WHERE ms > 0 GROUP BY model")
        }

    def model_speeds(self) -> dict[str, float]:
        """Average generation speed per model, in output tokens per second, from
        the calls that logged a generation time — the "speed" order. Tokens from
        calls without a time stay out: they would flatter the model."""
        return {
            r["model"]: (r["tok"] or 0) * 1000.0 / r["ms"]
            for r in self.all(
                "SELECT model, SUM(CASE WHEN gen_ms > 0 THEN completion_tokens ELSE 0 END) AS tok, "
                "SUM(gen_ms) AS ms FROM model_usage "
                "GROUP BY model HAVING ms > 0")
        }

    @staticmethod
    def _date_str(ts: float) -> str:
        """The local calendar day an instant falls on: statistics group by the day
        the reader looks at, not by UTC."""
        return time.strftime("%Y-%m-%d", time.localtime(float(ts)))

    @staticmethod
    def _stats_bounds(start: Any = None, end: Any = None) -> tuple[float, float]:
        """The first instant of `start` and the one after `end`. A plain date
        ("YYYY-MM-DD") covers its whole local day; a longer string or a number is
        the instant itself. Raises ValueError on something that is neither."""
        def cut(value: Any, upper: bool) -> float:
            if value is None or value == "":
                return float("inf") if upper else float("-inf")
            if isinstance(value, (int, float)):
                return float(value)
            text = str(value).strip()
            if len(text) == 10:
                day = datetime.date.fromisoformat(text)  # ValueError when it is no date
                base = datetime.datetime(day.year, day.month, day.day).timestamp()
                return base + 86400 if upper else base
            return datetime.datetime.fromisoformat(text).timestamp()
        return cut(start, False), cut(end, True)

    NUMBERS = ("prompt_tokens", "completion_tokens", "total_tokens", "calls", "gen_ms", "timed_tokens",
               "exchanges", "cached_tokens")

    def stats(self, group: tuple[str, ...] = ("date", "model"), start: Any = None, end: Any = None,
              model: str | None = None, currency: str = "CNY") -> list[dict]:
        """Model usage added up by group: input and output tokens, model calls,
        and the summed generation time.

        `group` picks the parts to add up over, "date", "model", or both, and the
        rows carry exactly those keys plus the numbers - the four usage
        counts, `cached_tokens`, the cached prompt tokens (clamped to the
        prompt tokens; ADR 0131), `gen_ms`, the milliseconds spent generating,
        `timed_tokens`, the output tokens those milliseconds belong to, `delivery_ms`,
        the average wall-clock milliseconds of the turns this group's model
        delivered (None when it delivered none; ADR 0052), `cost`, the
        estimated cost in `currency` at each day's price and dollar rate (None
        when nothing in the group has a price; ADR 0105), and `exchanges`,
        沟通次数（ADR 0063）：按消息发出的日期归日，没有就是 0. A per-model speed divides the two:
        tokens whose generation was never timed - old tasks folded in
        without a time - stay out of it, or they would inflate the pace. Each
        successful model call is one `model_usage` row, so a task that failed
        over between models is counted per model exactly. Tasks that have no
        such rows - the ones from before the table existed - are folded in from
        `tasks`, their totals split evenly over the models the task recorded.
        `model` keeps one model by its "provider/model" label.
        """
        return self._stats_group(*self._stats_fine(start, end, model, currency), group)

    def stats_views(self, start: Any = None, end: Any = None, model: str | None = None,
                    currency: str = "CNY") -> dict[str, list[dict]]:
        """The three groupings the statistics page shows, from one pass."""
        fine, delivered = self._stats_fine(start, end, model, currency)
        return {"items": self._stats_group(fine, delivered, ("date", "model")),
                "by_date": self._stats_group(fine, delivered, ("date",)),
                "by_model": self._stats_group(fine, delivered, ("model",))}

    def _stats_fine(self, start: Any, end: Any, model: str | None, currency: str) -> tuple[dict, dict]:
        """The usage in range added up by (local date, model) - in SQL for the
        logged calls - with each group's cost worked out once at its day's
        price and rate: the cost is linear in the tokens, so a day's sums price
        the same as its calls one by one (ADR 0105). Also the delivery sums
        (milliseconds, turns) by the same key."""
        from .prices import PriceBook, RateBook, cost, is_magpie_label
        lo, hi = self._stats_bounds(start, end)
        fine: dict[tuple[str, str], dict] = {}

        def row(day: str, name: str) -> dict:
            return fine.setdefault((day, name), {
                "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0, "gen_ms": 0.0,
                "timed_tokens": 0, "exchanges": 0, "cached_tokens": 0, "paid_usd": None})

        where, params = ["mu.ts >= ?", "mu.ts < ?"], [lo, hi]
        if model:
            where.append("mu.model = ?")
            params.append(model)
        # A call Magpie served carries the dollars its request log tells, found
        # by the completion id; every other call is priced below (ADR 0105).
        for r in self.all(
                "SELECT date(mu.ts, 'unixepoch', 'localtime') AS day, mu.model AS model, "
                "SUM(mu.prompt_tokens) AS pt, SUM(mu.completion_tokens) AS ct, "
                "SUM(MIN(mu.cached_tokens, mu.prompt_tokens)) AS cached, COUNT(*) AS calls, SUM(mu.gen_ms) AS ms, "
                "SUM(CASE WHEN mu.gen_ms > 0 THEN mu.completion_tokens ELSE 0 END) AS timed, "
                "SUM(CASE WHEN mu.response_id != '' THEN (SELECT MAX(pc.cost_usd) FROM provider_costs pc "
                "    WHERE pc.response_id = mu.response_id) END) AS paid "
                f"FROM model_usage mu WHERE {' AND '.join(where)} GROUP BY day, mu.model", params):
            g = row(r["day"], r["model"])
            pt, ct = int(r["pt"] or 0), int(r["ct"] or 0)
            g["prompt_tokens"] += pt
            g["completion_tokens"] += ct
            g["total_tokens"] += pt + ct
            g["calls"] += int(r["calls"] or 0)
            g["gen_ms"] += float(r["ms"] or 0)
            g["timed_tokens"] += int(r["timed"] or 0)
            g["cached_tokens"] += int(r["cached"] or 0)
            if r["paid"] is not None:
                g["paid_usd"] = float(r["paid"])

        # Delivery (ADR 0052): rows from the call-count days (ADR 0050) carry
        # no time and stay out.
        where, params = ["ts >= ?", "ts < ?"], [lo, hi]
        if model:
            where.append("model = ?")
            params.append(model)
        delivered = {(r["day"], r["model"]): (float(r["ms"]), int(r["n"])) for r in self.all(
            "SELECT date(ts, 'unixepoch', 'localtime') AS day, model, SUM(ms) AS ms, COUNT(*) AS n "
            f"FROM model_delivery WHERE {' AND '.join(where)} AND ms > 0 GROUP BY day, model", params)}

        where, params = ["t.created_at >= ?", "t.created_at < ?"], [lo, hi]
        if model:
            where.append("t.models LIKE ?")
            params.append(f'%"{model}"%')
        for t in self.all("SELECT t.id, t.created_at, t.models, t.prompt_tokens, t.completion_tokens, t.cached_tokens, "
                          "t.rounds, t.gen_ms, t.exchange, "
                          "EXISTS(SELECT 1 FROM model_usage mu WHERE mu.task_id = t.id) AS logged "
                          f"FROM tasks t WHERE {' AND '.join(where)}", params):
            day = self._date_str(t["created_at"])
            # 沟通次数（ADR 0063）：按消息发出的时间归日，记给本轮唯一的模型。
            # 只有沟通、没有用量的分组（模型还没回完一次就被停止）也要有一行。
            if t["exchange"]:
                name = exchange_model(t["models"])
                if name and (not model or name == model):
                    row(day, name)["exchanges"] += 1
            if t["logged"]:
                continue
            try:
                names = json.loads(t["models"] or "[]")
            except ValueError:
                names = []
            pt, ct = int(t["prompt_tokens"] or 0), int(t["completion_tokens"] or 0)
            cached = int(t["cached_tokens"] or 0)
            calls = int(t["rounds"] or 0) or (1 if pt or ct else 0)
            if not calls and not pt and not ct:  # a task that never reached a model is not usage
                continue
            split = len(names) or 1
            ms = float(t["gen_ms"] or 0)

            def share(total, i: int):
                base, rem = divmod(total, split)
                return base + rem if i == 0 else base

            for i, name in enumerate(names or [""]):
                if model and name != model:
                    continue
                g = row(day, name)
                spt, sct, sms = share(pt, i), share(ct, i), share(ms, i)
                g["prompt_tokens"] += spt
                g["completion_tokens"] += sct
                g["total_tokens"] += spt + sct
                g["calls"] += share(calls, i)
                g["gen_ms"] += sms
                if sms > 0:
                    g["timed_tokens"] += sct
                g["cached_tokens"] += min(share(cached, i), spt)

        book, rates = PriceBook(self), RateBook(self)
        for (day, name), g in fine.items():
            g["cost"] = None
            rate = rates.at(day)
            if is_magpie_label(name):  # Magpie bills its own calls, in dollars (ADR 0105)
                if g["paid_usd"] is not None:
                    g["cost"] = g["paid_usd"] if currency == "USD" else g["paid_usd"] * rate
                continue
            price = book.at(name, day) if g["prompt_tokens"] or g["completion_tokens"] else None
            if price is not None:
                yuan = cost(price, g["prompt_tokens"], g["completion_tokens"], g["cached_tokens"])
                g["cost"] = yuan / rate if currency == "USD" else yuan
        return fine, delivered

    def _stats_group(self, fine: dict, delivered: dict, group: tuple[str, ...]) -> list[dict]:
        """The fine rows added up by `group`, with each group's delivery average."""
        added: dict[tuple, dict] = {}
        for (day, name), g in fine.items():
            parts = {"date": day, "model": name}
            out = added.setdefault(tuple(parts[part] for part in group), {
                **{part: parts[part] for part in group}, **{k: 0 for k in self.NUMBERS},
                "gen_ms": 0.0, "delivery_ms": None, "cost": None})
            for k in self.NUMBERS:
                out[k] += g[k]
            if g["cost"] is not None:
                out["cost"] = (out["cost"] or 0.0) + g["cost"]
        sums: dict[tuple, list] = {}
        for (day, name), (ms, n) in delivered.items():
            parts = {"date": day, "model": name}
            acc = sums.setdefault(tuple(parts[part] for part in group), [0.0, 0])
            acc[0] += ms
            acc[1] += n
        for key, out in added.items():
            ms, n = sums.get(key, (0.0, 0))
            if n:
                out["delivery_ms"] = ms / n
        return sorted(added.values(), key=lambda r: tuple(str(r.get(part, "")) for part in group))

