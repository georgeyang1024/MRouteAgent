"""Task lifecycle: receipts, queueing, batches with dependencies, concurrency,
time limits, cancellation, restart recovery, retention, and fan-out of trace events
to the panel."""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import re
import secrets
import threading
import time
import traceback
from collections import deque
from typing import Any, Iterable

from .agent import (Agent, OverLimit, TaskFailed, is_team_member_session, load_settings, model_label,
                    over_limit_reason, session_options)
from .assistant import ASSISTANT_CALLER
from .defaults import CONCLUSION_PROMPT, MAIN_AGENT_NAME, TEAM_SUMMARY_PROMPT, TEAM_SUMMARY_SYSTEM
from . import files, skills, project_mcp, scratch
from . import agents, computers, computer_transport, remote_agent

from .tools import bgshell
from .tools.shell import resolve_call_limit_s
from . import activity, runclock
from .db import FINAL_STATUSES, Database, exchange_model
from .integrations import event_keep_days
from .scheduler import USAGE_REFRESH_S
from .schedules import SCHEDULE_CALLER
from .tasktools import TaskMessageError, TaskTools

log = logging.getLogger(__name__)

RESTART_REASON = "Interrupted by a service restart."

# agent 团队（ADR 0121）：群容器会话的 source 与群里通用成员（agent=''）的展示名。
# @main 与通用成员等价；保留名 main 与前端 agentComplete.js 的 MAIN_AGENT_NAME 一致。
# 成员会话不设 ext_source（那会把装配切到接入位置）：隐藏靠 team_id 过滤。
TEAM_SOURCE = "team"
TEAM_TITLE = "👥 agent团队"

# 群时间线里没有错误文本时的兜底文案（失败、已取消、超限无结论）。
_TEAM_NOTICE_TEXT = {"failed": "The turn failed.", "cancelled": "The turn was cancelled.",
                     "over_limit": "The turn reached its limit without a conclusion.",
                     "succeeded": "The turn ended without a reply."}

# 成员轮注入的群增量预算（字符数，票 04）：超出从最旧一行开始丢，并注明省略。
TEAM_CONTEXT_LIMIT = 16000
# ADR 0122：广播落史时单条消息的字符预算；更旧的区间由群聊摘要覆盖。
TEAM_BROADCAST_LIMIT = 32000
# 子任务结论回流群时间线时的节选长度：群里的成员看证据，完整结果仍在任务行。
TEAM_CHILD_TEXT_LIMIT = 4000
# 成员回复 @ 成员时的自动接力上限（ADR 0124 2026-12-27 修订）：用户首发 hop 0，
# 成员回复触发的派发 +1。互 @ 循环由 team_chain_loops 按成员序列周期识别，
# 这个上限只作非重复长链的兜底，避免一直接力烧 token。
TEAM_MENTION_MAX_HOPS = 20
# 群聊摘要的单次生成预算（票 09）：无工具调用，只写一段可注入的文本。
TEAM_SUMMARY_MAX_TOKENS = 1500
# 群增量放进任务 meta 的键；Agent.run 构造本轮 user 消息时取它，不入历史。
TEAM_CONTEXT_META_KEY = "team_context"
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@([^\s@]+)")
# A trailing structural annotation after a member id (e.g. @developer（P0）：…,
# @developer: 后端, @developer/P0) is a task label, not part of the name.
_MENTION_LABEL_SPLIT = re.compile(r"[（(：:/]")


def team_member_names(db, group_id: str, members: Iterable[dict]) -> list[dict]:
    """给群成员行补上各自的显示名（YAML 的 ``name``，没定义就是 agent 名）：
    @ 点名和成员名单都用它，内部仍按 agent 名（文件名）记。"""
    group = db.get_session(group_id) if group_id else None
    cwd = (group or {}).get("cwd") or "."
    cache: dict[str, str] = {}
    out = []
    for member in members:
        row = dict(member)
        agent = row.get("agent") or ""
        if agent and "display_name" not in row:
            if agent not in cache:
                cache[agent] = agents.display_name(cwd, agent, db=db)
            row["display_name"] = cache[agent]
        out.append(row)
    return out


def parse_mentions(text: str, members: Iterable[dict]) -> list[str]:
    """服务端点名解析（票 04，ADR 0124 放宽前界）：@ 前只要不是 ASCII 标识符字符
    （即开头、空白、中文或标点后的 @ 都算，邮箱 x@a1 不算）；名字匹配成员
    agent 名或其 YAML ``name`` 显示名（单段、不能叫 main），@main 映射到通用
    成员（agent=''），其余跳过。按出现顺序去重，文本原样保留。"""
    members = list(members)
    ids = {m.get("agent") or "" for m in members} - {""}
    known = {agent: agent for agent in ids}
    for m in members:
        agent = m.get("agent") or ""
        display = str(m.get("display_name") or "").strip()
        if agent and display and display != MAIN_AGENT_NAME and display not in ids \
                and not any(ch.isspace() for ch in display):
            known.setdefault(display, agent)
    mentions: list[str] = []
    for name in _MENTION_RE.findall(text or ""):
        # 正则按捕获组返回名字，@ 前面那个空白不计入；同名的多种写法不会漏掉。
        # 精确匹配优先；失败时只按结构标注分隔符取最长前缀再匹配，
        # 不把 @a1! 这类非法写法当成点名（ADR 0141）。
        target = "" if name == MAIN_AGENT_NAME else known.get(name)
        if target is None:
            split = _MENTION_LABEL_SPLIT.search(name)
            if split is not None and split.start() > 0:
                prefix = name[:split.start()]
                target = "" if prefix == MAIN_AGENT_NAME else known.get(prefix)
        if target is None or target in mentions:
            continue
        mentions.append(target)
    return mentions


def team_turn_meta(db, member: dict, message_id: int | None = None) -> dict:
    """兼容取数口（ADR 0122 前用任务 meta 注入群增量）：现在派发前由
    team_dispatch 直接把增量落进成员历史，这里只保留诊断用的元数据。"""
    meta = {}
    if message_id:
        meta["team_message_id"] = message_id
    return meta


def _task_hop(task: dict | None) -> int:
    """成员轮任务的自动接力跳数（ADR 0124）：写进 meta 的 team_hop，缺省 0。"""
    raw = (task or {}).get("meta")
    try:
        data = json.loads(raw or "{}")
        return max(0, int(data.get("team_hop") or 0))
    except (TypeError, ValueError, json.JSONDecodeError):
        return 0


def _task_team_chain(task: dict | None) -> list[str]:
    """这条成员轮自动接力链的成员序列（ADR 0124 修订）：meta 的 team_chain，缺省空。"""
    raw = (task or {}).get("meta")
    try:
        data = json.loads(raw or "{}")
        chain = data.get("team_chain")
        if isinstance(chain, list):
            return [str(item) for item in chain]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return []


def team_chain_loops(chain: list[str]) -> bool:
    """接力链是否已进入循环（ADR 0124 修订）：链尾连续出现同一个周期序列
    两次以上且仍在继续（至少 2p+1 项同一周期）。允许正常回访与多轮往返，
    拦下 A/B 互 @ 这类反复点名；只看链尾，不受进入循环前的前缀影响。"""
    n = len(chain)
    for period in range(1, n // 2 + 1):
        if n < 2 * period + 1:
            continue
        tail = chain[-(2 * period + 1):]
        if all(tail[i] == tail[i - period] for i in range(period, len(tail))):
            return True
    return False


def _task_wrap_up(task: dict | None) -> bool:
    """这条成员轮是否是接力停止后由通用 agent 给出的收尾结论（ADR 0124 修订）。"""
    raw = (task or {}).get("meta")
    try:
        data = json.loads(raw or "{}")
        return bool(isinstance(data, dict) and data.get("team_wrap_up"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return False


def _task_team_message_id(task: dict | None) -> int:
    """这条任务派发时锚定的群消息/回复行 id（ADR 0129 锚点守卫）：缺省 0。"""
    raw = (task or {}).get("meta")
    try:
        return int(json.loads(raw or "{}").get("team_message_id") or 0)
    except (TypeError, ValueError, json.JSONDecodeError):
        return 0


def team_dispatch(tasks, group_id: str, group_message: str, member: dict, *, caller: str,
                  attachments: list[str] | None = None, before: int | None = None,
                  hop: int = 0, chain: list[str] | None = None,
                  wrap_up: bool = False, extra_meta: dict | None = None) -> str:
    """把一条群消息投给某个成员会话：先把该成员没见过的群时间线增量写进它的
    历史，再像普通消息一样投递（ADR 0122）。`before` 是当前群消息 id，它本身
    就是本轮指令，不重复广播；接力时晚于它的上一位回复照样落史。
    `hop` 是自动接力跳数（ADR 0124），成员回复触发的派发 > 0；`chain` 是到
    上一位发言为止的接力成员序列，用于识别互 @ 循环（ADR 0124 修订）。
    `wrap_up` 标记接力停止后由通用 agent 给出结论的收尾轮，不再触发接力。
    `extra_meta` 是调用方（面板消息）带给这一轮的元数据（如 via='panel'），
    群路由自己的键优先，不会被它覆盖。"""
    db = tasks.db
    payload = db.team_broadcast(group_id, member["team_seen"] or 0, before=before,
                                skip_speaker=member["agent"] or "")
    db.append_team_broadcast(member["id"], payload)
    # meta 不再带群上下文正文，但 team_message_id 仍要留：排队列表、撤回、插话
    # 都靠它反查这条群消息派出的轮次（票 04/06）；team_hop/team_chain 供回复 @
    # 路由限深与循环识别。
    meta: dict = dict(extra_meta or {})
    if before:
        meta["team_message_id"] = before
    if hop:
        meta["team_hop"] = int(hop)
    meta["team_chain"] = list(chain or []) + [member["agent"] or ""]
    if wrap_up:
        meta["team_wrap_up"] = True
    return tasks.send(member["id"], group_message, caller=caller,
                      attachments=attachments, meta=meta)


def broadcast_team_rows(db, group_id: str, *, skip_session: str | None = None,
                        skip_agents: Iterable[str] = ()) -> None:
    """把群里还没被看到的增量写进空闲成员会话（ADR 0122）。在跑的成员
    交给下一轮派发前追同步；`skip_session` 是刚说过这句话的成员，它自己的
    回复已在自己的历史里；`skip_agents` 是回复点名的首位成员（它收到的是
    本轮指令，不重复广播，ADR 0124）。用户消息一落群就 broadcast，空闲成员
    不必等回复。"""
    busy = {t["session_id"] for t in db.team_active_tasks(group_id)}
    skip_agents = set(skip_agents or ())
    for member in db.team_members(group_id, deleted=False):
        if (member["id"] == skip_session or member["id"] in busy
                or member["agent"] in skip_agents):
            continue
        db.append_team_broadcast(member["id"],
                                 db.team_broadcast(group_id, member["team_seen"] or 0,
                                                   skip_speaker=member["agent"] or ""))


def _task_team_group(db, task: dict | None) -> str:
    """一条任务属于哪个群：成员会话的 team_id，或委派时带下来的 team_group_id。"""
    if task is None:
        return ""
    session = db.get_session(task["session_id"])
    group = (session or {}).get("team_id") or ""
    if group:
        return group
    raw = task.get("meta")
    try:
        return str(json.loads(raw or "{}").get("team_group_id") or "")
    except (TypeError, ValueError):
        return ""


def team_timeline_listener(db, state=None):
    """群时间线回流与成员广播（ADR 0121 + 0122）：挂在 tasks.listeners 上。

    成员会话的聊天轮到终态时把结果写回群；委派出去的子任务（带 team_group_id
    的 meta）到终态时把结论也写回群，开始时就先写一条带回执的提示行——这样
    长轮次在群里不是黑洞。新行写完立即广播给空闲成员会话的历史（在跑的成员
    留给下一轮派发前追同步，避免和 Agent.run 的历史写回撞车）。"""

    def publish(group_id: str, mid: int) -> None:
        if state is None:
            return
        row = db.team_message(group_id, mid)
        if row is not None:
            state.publish_team_message(group_id, row)
        # 票 09：活跃内容过阈值时排一次群聊摘要（每群同时最多一次）。
        try:
            state.schedule_team_summary(group_id)
        except Exception:
            log.exception("could not schedule a team summary for %s", group_id)

    def on_trace(receipt: str, type_: str, data: dict) -> None:
        task = db.get_task(receipt)
        if task is None:
            return

        # 委派开始：群里先亮一条带子任务回执的提示，别人不必等最终结论才知道
        # 有活正在进行（ADR 0122）。不带群归属的普通子任务不受影响。
        if type_ == "subtask_spawned":
            group = _task_team_group(db, task)
            if not group:
                return
            anchor = _task_team_message_id(task)
            if anchor and not db.team_message_exists(group, anchor):
                return  # 触发它的群行已被撤回删除：不再补写孤儿提示（ADR 0129）
            child = str(data.get("child") or "")
            desc = str(data.get("description") or "").strip()[:120]
            speaker = (db.get_session(task["session_id"]) or {}).get("agent") or ""
            mid = db.add_team_message(group, "notice", speaker, child,
                                      f"已启动子任务【{desc}】({child})；结论稍后回流群聊")
            publish(group, mid)
            broadcast_team_rows(db, group)
            return

        if type_ != "status" or data.get("status") not in FINAL_STATUSES:
            return
        # _finish 先落库后 emit，这里读到的就是终态。
        result = (task.get("result") or "").strip()
        error = (task.get("error") or "").strip()
        if task["status"] in ("succeeded", "over_limit") and result:
            kind, text = "reply", result
        else:
            kind, text = "notice", error or _TEAM_NOTICE_TEXT.get(task["status"], task["status"])

        session = db.get_session(task["session_id"])
        if (task["mode"] == "chat" and session and not session["deleted_at"]
                and session["source"] == "chat" and session["team_id"]):
            # 成员轮的最终回复（ADR 0121，票 03）。compaction 等非聊天轮不进群。
            group_id = session["team_id"]
            anchor = _task_team_message_id(task)
            if anchor and not db.team_message_exists(group_id, anchor):
                return  # 触发它的群行已被撤回删除：不再补写孤儿回复/提示（ADR 0129）
            speaker = session["agent"] or ""
            hop = _task_hop(task)
            chain = _task_team_chain(task) or [speaker]
            wrap_up = _task_wrap_up(task)
            members = team_member_names(db, group_id, db.team_members(group_id, deleted=False))
            # ADR 0124：最终回复里的 @ 点名（排除自己）触发成员间接力；
            # 链尾已进入循环（team_chain_loops）或到兜底上限只落时间线，不再自动派发，
            # 改为显示接力停止提示并交给通用 agent 给出结论（收尾轮本身不再接力）。
            route_mentions: list[str] = []
            if kind == "reply":
                route_mentions = [m for m in parse_mentions(text, members) if m != speaker]
            looping = bool(route_mentions) and team_chain_loops(chain + [route_mentions[0]])
            will_route = (bool(route_mentions) and not wrap_up
                          and hop < TEAM_MENTION_MAX_HOPS and not looping)
            blocked_reason = ""
            if route_mentions and not wrap_up and not will_route:
                blocked_reason = "hop" if hop >= TEAM_MENTION_MAX_HOPS else "loop"
            mid = db.add_team_message(group_id, kind, speaker, receipt, text)
            publish(group_id, mid)
            # 首位被点名成员不先收广播：本轮指令就是这条回复（与用户消息 @ 规则一致）。
            broadcast_team_rows(db, group_id, skip_session=session["id"],
                                skip_agents=route_mentions[:1] if will_route else ())
            # 广播已推进各成员的 team_seen，派发前重新读取成员游标，避免重复广播。
            members = db.team_members(group_id, deleted=False)
            # 接力（票 04）：写时间线在前，下一位的广播一定含这条回复/错误行。
            if state is not None:
                job = db.team_job_for_receipt(group_id, receipt)
                if job is not None:
                    advanced = db.advance_team_job(job["id"], receipt)
                    if advanced is not None and advanced["next_position"] is not None:
                        following = next((m for m in members
                                          if m["agent"] == advanced["next_agent"]), None)
                        if following is not None:
                            message = db.one("SELECT text FROM team_messages WHERE id = ?",
                                             (advanced["message_id"],))
                            if message is not None:
                                try:
                                    next_receipt = team_dispatch(
                                        state, group_id, message["text"], following,
                                        caller="panel", before=advanced["message_id"], hop=hop)
                                    db.set_team_job_receipt(advanced["id"], advanced["next_position"],
                                                            next_receipt)
                                except LookupError:
                                    log.exception("could not dispatch the next team member of job %s",
                                                  advanced["id"])
                # ADR 0124：本条回复点名的新接力链（回复行本身作为触发消息，不新增 user 行）。
                if will_route:
                    first = next((m for m in members if m["agent"] == route_mentions[0]), None)
                    if first is not None:
                        new_job = (db.add_team_job(group_id, mid, route_mentions)
                                   if len(route_mentions) > 1 else None)

                        try:
                            next_receipt = team_dispatch(state, group_id, text, first,
                                                         caller="panel", before=mid, hop=hop + 1,
                                                         chain=chain)
                        except LookupError:
                            log.exception("could not route a member reply mention to %s", first["agent"])
                            if new_job is not None:
                                db.delete_team_jobs(group_id, mid)
                        else:
                            if new_job is not None:
                                db.set_team_job_receipt(new_job, 0, next_receipt)
                # ADR 0124 修订：接力因上限或循环停止时显示原因，并交给通用 agent 给出结论。
                if blocked_reason:
                    general = next((m for m in members if not m["agent"]), None)
                    target = route_mentions[0]
                    shown = "@" + (target or MAIN_AGENT_NAME)
                    why = (f"已达接力上限（{TEAM_MENTION_MAX_HOPS} 跳）" if blocked_reason == "hop"
                           else "检测到成员间互 @ 循环")
                    tail = "；已交给通用Agent给出结论" if general is not None else ""
                    nid = db.add_team_message(group_id, "notice", speaker, "",
                                              f"接力已停止：{why}，{shown} 未自动接力{tail}。")
                    publish(group_id, nid)
                    broadcast_team_rows(db, group_id, skip_session=session["id"])
                    if general is not None:
                        prompt = (
                            f"【接力已停止：{why}】{shown} 没有自动接力。"
                            "请作为通用Agent根据群时间线给出结论：已完成什么、关键结论与证据、"
                            "还有什么未完成或待确认、建议的下一步。本次是收尾结论，不要再 @ 其他成员。"
                        )
                        try:
                            team_dispatch(state, group_id, prompt, general, caller="panel",
                                          before=nid, hop=hop + 1, chain=chain, wrap_up=True)
                        except LookupError:
                            log.exception("could not dispatch the team wrap-up conclusion")
            return

        # 委派的子任务（ADR 0122）：把结论/错误回流到发起它的群。父轮自己的回复
        # 照旧回流，两者都留在群里——成员的历史因此看得到原始验收证据，
        # 不只是通用成员转述过的那一句。
        if task["mode"] == "task":
            group = _task_team_group(db, task)
            if not group:
                return
            anchor = _task_team_message_id(task)
            if anchor and not db.team_message_exists(group, anchor):
                return  # 触发它的群行已被撤回删除：不再补写子任务结论（ADR 0129）
            agent_name = task.get("agent") or ""
            task_session = db.get_session(task["session_id"]) or {}
            who = (agents.display_name(task.get("cwd") or task_session.get("cwd") or ".", agent_name, db=db)
                   if agent_name else "通用")
            speaker = f"子任务 {who}"
            mid = db.add_team_message(group, kind, speaker, receipt, text[:TEAM_CHILD_TEXT_LIMIT])
            publish(group, mid)
            broadcast_team_rows(db, group)

    return on_trace


# Bounds of a generated conclusion (ADR 0101, 0103). The captured text is only
# a tail: a model call cancelled mid-stream never produces a complete message.
CONCLUSION_TAIL_CHARS = 4000
CONCLUSION_EVIDENCE_CHARS = 8000
CONCLUSION_GOAL_CHARS = 4000
CONCLUSION_LAST_CONTENT_CHARS = 2000
CONCLUSION_TOOL_ARGS_CHARS = 500
CONCLUSION_TOOL_RESULT_CHARS = 1500
CONCLUSION_MAX_TOOL_CALLS = 8
CONCLUSION_MAX_TOOL_RESULTS = 5
CONCLUSION_MAX_TOKENS = 2000
CONCLUSION_MAX_SWITCHES = 2
CONCLUSION_SECTIONS = ("## 结论", "## 证据", "## 未完成部分")
# 排队消息合并为一条发给 LLM（ADR 0138）。合并发生在 TaskManager 的放行点
# （_settle_next_turn 与 start() 的启动恢复），只针对「纯本机普通对话」会话。
def merge_texts(rows: list[dict]) -> str:
    """把按发送顺序排好的排队 `chat` 行拼成一个 `<queued-messages>` 合并块。

    原文逐字保留（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀、换行、代码块）；
    唯一改写是中和原文里大小写不敏感的闭合标签 `</queued-message>`、
    `</queued-messages>`（换成 `&lt;/…&gt;`），保证原文不能闭合块结构。
    `meta.merged_from[].text` 另存未转义原文。"""
    def neutral(text: str) -> str:
        return re.sub(r"(</queued-messages?>)",
                      lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"),
                      text, flags=re.IGNORECASE)

    parts = []
    for i, row in enumerate(rows, start=1):
        when = datetime.datetime.fromtimestamp(row["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
        parts.append(
            f'<queued-message index="{i}" caller="{row.get("caller") or ""}" time="{when}">'
            f"\n{neutral(row['instruction'])}\n</queued-message>")
    count = len(rows)
    body = "\n".join(parts)
    return (
        f"[上一轮进行期间排队的 {count} 条消息，按发出的先后顺序合并如下；请在一次回复里逐条处理]"
        f"\n\n<queued-messages count=\"{count}\">\n{body}\n</queued-messages>")


def _merged_from_of(task: dict) -> list | None:
    """任务行 `meta.merged_from`（合并轮的来源记录）；不是非空列表返回 None。"""
    try:
        meta = json.loads(task.get("meta") or "{}")
    except (TypeError, ValueError):
        return None
    raw = meta.get("merged_from") if isinstance(meta, dict) else None
    return raw if isinstance(raw, list) and raw else None


# The statuses a conclusion can be generated for: ended without a usable
# result. An over-limit turn qualifies only while it has no conclusion (ADR 0103).
CONCLUDABLE_STATUSES = ("cancelled", "failed", "over_limit")
# After its time limit a turn finishes the step in progress and wraps up (ADR
# 0103). It is stopped hard only when it is still going this long after the
# limit plus the longest a command may run.
WRAP_UP_GRACE_S = 120.0
# How long after its last end a final AgentTask can still be reopened by an
# appended message (ADR 0126).
REOPEN_MAX_AGE_S = 24 * 3600

# Modes whose tasks are turns of a conversation: one at a time per session, in
# the order sent. "compact" is a turn that replaces the history by a summary.
TURN_MODES = ("chat", "compact")


def is_exchange(task: dict, status: str) -> bool:
    """一轮以 `status` 结束时算不算一次沟通（ADR 0063）。

    要同时满足：结束状态是完成、超限或已取消（失败不算，ADR 0103）；是对话消息
    （智能体任务、手动压缩不是）；不是定时任务送的（没有人在说话）；本轮
    只用过一个模型（原地重试、轮换回自己仍是一个，换过模型的整轮不算；
    选到模型之前就结束的轮没有模型可记）。"""
    if status not in ("succeeded", "over_limit", "cancelled") or task.get("mode") != "chat":
        return False
    if (task.get("caller") or "") in (SCHEDULE_CALLER, ASSISTANT_CALLER, bgshell.DELIVERY_CALLER):
        return False  # 定时任务送的、回送消息唤醒的、值守心跳与 webhook 唤醒的，都不是人在说话（ADR 0073、0114）
    if (task.get("caller") or "").startswith("a2a:"):
        return False  # 外部 A2A 调用，不算一次沟通（spec §3.3）
    return exchange_model(task.get("models")) is not None


def _title(text: str) -> str:
    line = text.strip().splitlines()[0] if text.strip() else ""
    return line[:60]


def prerequisite_results(results: list[tuple]) -> str:
    """What follows the instruction of a task with dependencies once they have
    succeeded: each one's (index in the batch, receipt, result text), and its
    status when it is not `succeeded`. A prerequisite over its limit hands on
    the conclusion it wrote, marked as such (ADR 0103). The prompt preview
    (ADR 0033) shows the same text with variables in it."""
    blocks, partial = [], False
    for index, receipt, result, *rest in results:
        status = rest[0] if rest else "succeeded"
        mark = f' status="{status}"' if status != "succeeded" else ""
        partial = partial or status == "over_limit"
        blocks.append(f'<task index="{index}" id="{receipt}"{mark}>\n{result}\n</task>')
    note = (" A task marked over_limit ran out of its steps or time: its result is a partial conclusion."
            if partial else "")
    return ("\n\n<prerequisite_results>\n"
            f"The tasks this one depends on have finished.{note} Their results:\n\n"
            + "\n\n".join(blocks) + "\n</prerequisite_results>")


class TurnNotInterruptible(Exception):
    """A message cannot cut in: it is not a chat message, or the turn in
    progress is a compaction (ADR 0036)."""


class TaskManager:
    def __init__(self, db: Database, agent: Agent):
        self.db = db
        self.agent = agent
        # The task tools reach the queue through the agent's tool context;
        # attaching here avoids a circular import (tasks builds on agent).
        agent.manager = self
        self.tools = TaskTools(db, self)  # six task tools: for MCP callers and for turns
        self.queue: deque[str] = deque()
        self.running: dict[str, asyncio.Task] = {}
        self._done: dict[str, asyncio.Event] = {}
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self._session_of: dict[str, str] = {}  # task id -> session id, for event fan-out
        self._waiting: dict[str, list[set[str]]] = {}  # turn blocked in `wait` -> the id sets it waits for
        self._children: dict[str, set[str]] = {}  # parent receipt -> its unfinished children
        self._parent_of: dict[str, str] = {}  # child receipt -> parent receipt
        self._dependents: dict[str, set[str]] = {}  # receipt -> held tasks that wait for it
        self._cancelling: set[str] = set()  # running tasks already asked to stop
        # Tasks reopened from a final state (ADR 0126): they start directly
        # without waiting for a concurrency slot, and the turn that reopened
        # one takes it down when that turn ends while it is still unfinished.
        self._reopen_pending: dict[str, dict] = {}  # receipt -> info while the old runner exits
        self._unmetered: set[str] = set()  # running receipts that do not count against max_concurrency
        self._reopened_children: dict[str, set[str]] = {}  # parent turn -> receipts it reopened
        self._generating: dict[str, asyncio.Event] = {}  # one conclusion generation per receipt
        self._conclusion_errors: dict[str, str] = {}  # transient failure shown to callers, never stored
        # Shared-file detection (spec §4.5): worker threads and the awaitable
        # handles that keep them visible to stop() and tests.
        self._background: set[asyncio.Task] = set()
        self._detect_threads: set[threading.Thread] = set()
        # 正在流式输出的思考/回复文字（按任务 id）：delta 不落库，只推给当时在线的
        # 订阅者；保留一份内存副本，供新连上的会话流/群流在 caught_up 后补发，
        # 打开正在跑的轮（agent团队 → 成员详情、断线重连）时已思考出的内容不丢。
        # 本轮调用结束（llm_call）、reset 或任务终态时清掉。
        self._stream_text: dict[str, dict[str, str]] = {}
        self._team_summary_tasks: dict[str, asyncio.Task] = {}  # one in-flight team summary per group
        self._stopping = False
        # Called with (receipt, type, data) for every stored trace event, after
        # it is stored and published; the integrations (ADR 0057) listen here.
        self.listeners: list = []
        self._purger: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        activity.set_listener(self.activity_changed)

    # -- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        # A task that was running when the service went down cannot be resumed
        # safely (half-run commands, half-made edits), so it fails. Queued tasks
        # had not started and simply run now.
        self._loop = asyncio.get_running_loop()
        for row in self.db.all("SELECT id, meta FROM tasks WHERE status = 'running'"):
            # A remote computer task left running is cancelled on the other
            # machine (best effort, never blocking startup); it is not resent.
            try:
                meta = json.loads(row.get("meta") or "{}")
            except (TypeError, ValueError):
                meta = {}
            if isinstance(meta, dict) and meta.get("computer_id") and meta.get("remote_task_id"):
                try:
                    asyncio.create_task(computer_transport.cancel_leftover(self.db, row))
                except RuntimeError:
                    pass
            # Unread appended messages stay queued: a later send reopens the
            # task and reads them along with the new message (ADR 0126).
            self._finish(row["id"], "failed", error=RESTART_REASON, reopen_unread=False)
        # A plain conversation that was restarted with waiting messages gets
        # its release point now: fold what accumulated into one merged turn
        # before the rows are queued one by one (ADR 0138).
        for row in self.db.all("SELECT DISTINCT session_id AS sid FROM tasks WHERE status = 'queued'"):
            self._merge_queued(row["sid"])
        for row in self.db.all("SELECT id FROM tasks WHERE status = 'queued' ORDER BY created_at"):
            self._settle(row["id"])  # queues it, unless it still waits for other tasks
        self._purger = asyncio.create_task(self._purge_loop(), name="purge")
        self._pump()

    async def stop(self) -> None:
        self._stopping = True
        if self._purger:
            self._purger.cancel()
        tasks = list(self.running.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)  # let the done-callbacks record the final statuses
        # Finish in-flight shared-file detections (their worker threads keep
        # running through a loop teardown; give them a bounded moment here).
        for th in list(self._detect_threads):
            th.join(5.0)
        if self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)
        await bgshell.kill_all()  # nothing survives a restart (ADR 0026)

    async def _purge_loop(self) -> None:
        """One integrated pass, every six hours of wall-clock time (ADR 0038):
        everything the data retention covers (ADR 0106) - expired sessions,
        the usage/delivery sweeps, cost data, generation records, integration
        events, orphaned images, the scratchpad's old files, orphaned shared
        directories - and the audit archive by its own retention;
        then the model-selection statistics are added up afresh. The
        deadline is judged on `time.time()` and checked hourly, so the hours a
        suspended machine spends asleep count toward it; the first pass runs
        at startup."""
        next_pass = 0.0
        while True:
            try:
                if time.time() >= next_pass:
                    next_pass = time.time() + USAGE_REFRESH_S
                    await self._purge_once()
            except Exception:
                log.exception("purge failed")
            await asyncio.sleep(3600)

    async def _purge_once(self) -> None:
        """One retention pass (extracted so tests can run it directly)."""
        from . import shared as _shared
        days = self.db.retention_days()  # 7 to 365 (ADR 0106)
        # Use the ids the purge actually removed: the expiry cutoff is
        # computed once, inside the purge.
        purged = self.db.purge_older_than_with_ids(days)
        if purged:
            log.info("purged %d expired sessions", len(purged))
        # The archives of the deleted sessions keep their conversation
        # text for their own retention (ADR 0067).
        a = self.db.purge_archives_older_than(float(self.db.get_setting("archive_retention_days")))
        if a:
            log.info("purged %d expired archives", a)
        # The full pass over the usage rows: the ones whose task is gone
        # are dropped. A delivery row always names a task; both go with
        # the session deletions above, this catches the rest.
        n = self.db.sweep_model_usage(days)
        m = self.db.sweep_model_delivery(days)
        if n or m:
            log.info("swept %d usage and %d delivery rows of deleted tasks", n, m)
        # The cost data goes with the usage it belongs to (ADR 0105).
        c = self.db.sweep_costs()
        if c:
            log.info("swept %d cost rows no usage needs", c)
        # The rest of the stored data follows the same retention (ADR 0106):
        # generation records go with their session, integration events
        # are kept 7 days or the retention when shorter.
        g = self.db.sweep_gen_jobs()
        e = self.db.purge_integration_events(event_keep_days(self.db))
        if g or e:
            log.info("swept %d generation records and %d integration events", g, e)
        # The scratchpad's files untouched for the retention, walked
        # off the event loop: it can be a big tree (ADR 0106).
        f = await asyncio.to_thread(scratch.sweep, self.db.path, days)
        if f:
            log.info("swept %d old scratchpad entries", f)
        # Images no task refers to, untouched for a day (ADR 0053).
        k = self.agent.store.sweep()
        if k:
            log.info("swept %d images no task refers to", k)
        # 上传文件的行随会话删除，这里补扫删行时漏掉的磁盘文件。
        u = files.Store(self.db).sweep()
        if u:
            log.info("swept %d orphaned uploaded files", u)
        # 孤儿共享目录（spec §4.7）：会话已不存在的 <数据目录>/shared/<sid>/。
        try:
            o = await asyncio.to_thread(_shared.cleanup_orphans, self.db)
            if o:
                log.info("removed %d orphaned shared directories", o)
        except Exception:
            log.exception("shared directory orphan sweep failed")
        self.agent.scheduler.refresh_usage()
        try:
            computer_transport.sweep_workspaces(self.db)
            computers.sweep_local_outputs(self.db)
        except Exception:
            log.exception("computer workspace sweep failed")

    # -- caller-facing operations --------------------------------------------
    def submit(self, instruction: str, cwd: str, caller: str = "", timeout_s: float | None = None,
               source: str = "mcp", model_id: int | None = None,
               max_steps: int | None = None, compaction_threshold: float | None = None,
               computer: str = "", meta: dict | None = None) -> str:
        """A stand-alone task, from MCP or from the panel: a new session with this one turn.
        `timeout_s` overrides the default time limit for this task only.
        Every AgentTask runs under the General agent (ADR 0133).
        The panel's new-task dialog can also pin a model and set the step
        limit and the compaction threshold (spec 0118, ADR 0120): the model
        lands on the task session, the two limits in its options; a field
        left out follows the task defaults, and the MCP path passes none."""
        overrides = {}
        if max_steps is not None:
            overrides["max_steps"] = max_steps
        if compaction_threshold is not None:
            overrides["compaction_threshold"] = compaction_threshold
        session_id = self.create_session(cwd, source=source, title=_title(instruction), caller=caller,
                                         options=json.dumps(overrides) if overrides else None)
        if model_id:
            self.db.update_session(session_id, model_id=model_id)
        task_meta = {**(meta or {}), "computer_id": computer} if computer or meta else None
        return self._enqueue(session_id, instruction, cwd, caller, "task", timeout_s, meta=task_meta)

    def new_session_switches(self, cwd: str = "", source: str = "chat") -> dict:
        """The switches a new conversation starts with: the panel's system
        defaults (the chat settings page) and nothing else (ADR 0025). The
        MCP switches belong to each conversation alone and start from the
        system default. A task session carries no switches of its own."""
        if source != "chat":
            return {}
        mcp = bool(self.db.get_setting("default_session_mcp"))
        # The system-MCP switch got its own default later than the shared
        # MCP one: an install that never saved the split setting keeps
        # following `default_session_mcp`, exactly as it did before.
        system_mcp = self.db.get_setting("default_session_system_mcp") \
            if self.db.has_setting("default_session_system_mcp") else mcp
        switches = {
            "project_mcp": mcp,
            "system_mcp": bool(system_mcp),
            "skills": bool(self.db.get_setting("default_session_skills")),
            "system": bool(self.db.get_setting("default_session_system")),
            "schedules": bool(self.db.get_setting("default_session_schedules")),
            "tasks": bool(self.db.get_setting("default_session_tasks")),
            "bash_bg": bool(self.db.get_setting("default_session_bash_bg")),
            "modify_exec": bool(self.db.get_setting("default_session_modify_exec")),
            # The instruction-file switches (ADR 0030): both default on.
            "project_instructions": bool(self.db.get_setting("default_session_project_instructions")),
            "system_instructions": bool(self.db.get_setting("default_session_system_instructions")),
            # The image switch (ADR 0053): off by default.
            "vision": bool(self.db.get_setting("default_session_vision")),
            "image_gen": bool(self.db.get_setting("default_session_image_gen")),
            "video_gen": bool(self.db.get_setting("default_session_video_gen")),
            # The memory switch (ADR 0054): on by default.
            "memory": bool(self.db.get_setting("default_session_memory")),
        }
        # Generation switches are project defaults: a session change is reused
        # by the next conversation in the same working directory.
        project = self.db.get_project(cwd)
        if project:
            try:
                saved = json.loads(project["options"] or "{}")
                for key in ("image_gen", "video_gen"):
                    if isinstance(saved.get(key), bool):
                        switches[key] = saved[key]
            except (TypeError, ValueError):
                pass
        return switches

    def create_session(self, cwd: str, source: str = "chat", title: str = "", caller: str = "",
                       options: str | None = None) -> str:
        """`options` are the session's switches for MCP tools and skills, as a
        stored JSON string; given none, the session starts with
        `new_session_switches` (the system defaults, ADR 0025), and the project's skills
        and MCP config are read once, at creation time, and cached in them.
        A task session stores nothing: an AgentTask follows the task settings
        and never reads the project's skills or MCP config (ADR 0035)."""
        if options is None and source != "chat":
            options = "{}"
        if options is None:
            switches = dict(self.new_session_switches(cwd, source))
            try:
                switches["_skills"] = skills.discover(cwd, system=True, system_off=skills.system_off(self.db))
            except Exception:
                switches["_skills"] = []
            try:
                switches["_project_mcp"] = project_mcp.load(cwd)
            except Exception:
                switches["_project_mcp"] = {}
            options = json.dumps(switches, ensure_ascii=False)
        session_id = "s_" + secrets.token_hex(8)
        self.db.insert_session(session_id, cwd, source, title, caller, options or "{}")
        return session_id

    def send(self, session_id: str, text: str, caller: str = "panel", interrupt: bool = False,
             attachments: list[str] | None = None, on_created=None, meta: dict | None = None) -> str:
        """A message typed in the panel or the TUI: the next turn of an existing
        session. A session runs one turn at a time, so a message sent while a
        turn is still going waits behind it and starts when that turn ends,
        however it ends; until then it can be taken back with `withdraw`.

        With `interrupt` the message does not wait: it cuts in (see
        `interrupt`), in the same step as it is sent, so no other waiting
        message can start in between. While a compaction is the turn in
        progress it waits like any other message (ADR 0036).

        `attachments` are the ids of the images the message carries, already
        checked by the caller (ADR 0053).

        `on_created` is called with the receipt once the turn's row exists and
        before it can start, so a caller can record what belongs with it
        (the integrations do, ADR 0057)."""
        session = self.db.get_session(session_id)
        if session is None:
            raise LookupError("session not found")
        
        # 票 08：如果是团队容器（source=='team'），走团队投递路径
        # 核心规则：无有效点名（含无效 @）时，落群时间线 + 投通用成员；
        # 有效点名时，投对应成员会话但仍写入群时间线 user 行（@ 原样保留）。
        if session["source"] == "team":
            return self._send_to_team_session(session_id, text, caller, interrupt,
                                              attachments, on_created, meta)
        
        if not session["title"]:
            # Only fill the title if it is still empty: a rename that landed
            # between the read above and here must not be overwritten.
            self.db.execute("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ? AND title = ''",
                            (_title(text), time.time(), session_id))
        receipt = self._enqueue(session_id, text, session["cwd"], caller, "chat", attachments=attachments,
                                on_created=on_created, meta=meta)
        if interrupt:
            try:
                self.interrupt(receipt)
            except TurnNotInterruptible:
                pass  # behind a compaction: it stays in line
        return receipt
    
    def _send_to_team_session(self, session_id: str, text: str, caller: str,
                              interrupt: bool, attachments: list[str] | None,
                              on_created=None, meta: dict | None = None) -> str:
        """向团队容器发送消息：根据点名情况分流。
        
        规则：
        - 无有效点名（含无效 @）：落群时间线 user 行 + 投通用成员会话
        - 有效点名：投对应成员会话 + 仍写入群时间线 user 行（@ 原样保留）
        """
        from .api import parse_mentions, team_dispatch
        
        db = self.db
        members = team_member_names(db, session_id, db.team_members(session_id, deleted=False))
        general = next((m for m in members if not m["agent"]), None)
        
        if general is None:
            from fastapi import HTTPException
            raise HTTPException(409, "this team has no general member session")
        
        # 解析点名
        mentions = parse_mentions(text, members)
        first = (next((m for m in members if m["agent"] == mentions[0]), None) or general
                 if mentions else general)
        
        # 落群时间线 user 行（无论是否有有效点名，都写入）
        mid = db.add_team_message(session_id, "user", "", "", text)
        # 票 05：用户行也走实时流，群视图不再靠轮询看到自己刚发的那条。
        row = db.team_message(session_id, mid)
        if row is not None:
            self.publish_team_message(session_id, row)
        # ADR 0122：用户消息一落群就广播给空闲成员；被点名的成员由 team_dispatch
        # 追同步（它拿到的本轮指令就是这条消息，不重复写一份）。
        broadcast_team_rows(db, session_id, skip_session=first["id"])

        # 添加团队 job（如果有多个点名）
        job_id = db.add_team_job(session_id, mid, mentions) if len(mentions) > 1 else None
        
        # 清除标记
        db.clear_flag(session_id)
        
        if mentions:
            # 有效点名：投第一个被点名的成员（其余按 job 接力）
            # 通过 team_dispatch 投递到成员会话（群增量在派发前落进它的历史）
            try:
                task_id = team_dispatch(self, session_id, text, first,
                                        caller=caller.strip() or "panel",
                                        attachments=attachments, before=mid, extra_meta=meta)
                if job_id is not None:
                    db.set_team_job_receipt(job_id, 0, task_id)
            except LookupError as e:
                from fastapi import HTTPException
                raise HTTPException(404, str(e)) from e
        else:
            # 无有效点名：投通用成员会话
            try:
                task_id = team_dispatch(self, session_id, text, general,
                                        caller=caller.strip() or "panel",
                                        attachments=attachments, before=mid, extra_meta=meta)
                if job_id is not None:
                    db.set_team_job_receipt(job_id, 0, task_id)
            except LookupError as e:
                from fastapi import HTTPException
                raise HTTPException(404, str(e)) from e
        
        return task_id

    def hold(self, session_id: str, instruction: str, caller: str = "panel",
             timeout_s: float | None = None, meta: dict | None = None) -> str:
        """A turn created now but not started yet (ADR 0073, the debounce): the
        row exists and counts as queued — callers can append to its instruction
        and answer with its receipt — but it is not settled into the queue, so
        it waits for `release`. While an earlier turn of the session is still
        going, the held turn goes ahead naturally when that one ends."""
        session = self.db.get_session(session_id)
        if session is None:
            raise LookupError("session not found")
        receipt = "rcpt_" + secrets.token_hex(8)
        self.db.insert_task(receipt, instruction, session["cwd"], caller, session_id, "chat", timeout_s, meta=meta)
        self._session_of[receipt] = session_id
        self._publish(self.db.add_event(receipt, "status", {"status": "queued"}))
        return receipt

    def release(self, receipt: str) -> None:
        """Let a held turn go ahead (ADR 0073). Nothing happens to a turn that
        already started or ended in the meantime."""
        task = self.db.get_task(receipt)
        if task is None or task["status"] != "queued":
            return
        self._settle(receipt)
        self._pump()

    def compact(self, session_id: str, instructions: str = "", caller: str = "panel", on_created=None) -> str:
        """Compaction asked for by the user: a turn of the session that replaces
        its history by a progress summary. It queues behind a turn in progress
        like a message does, and can be taken back the same way. `instructions`
        is what the summary should pay attention to, and may be empty."""
        session = self.db.get_session(session_id)
        if session is None:
            raise LookupError("session not found")
        return self._enqueue(session_id, instructions, session["cwd"], caller, "compact", on_created=on_created)

    async def delete_session(self, session_id: str) -> None:
        for row in self.db.all("SELECT id FROM tasks WHERE session_id = ? AND status IN ('queued', 'running')", (session_id,)):
            self.cancel(row["id"])
        # Its scheduled tasks go with it: they fired into this conversation only.
        self.db.execute("DELETE FROM schedules WHERE session_id = ?", (session_id,))
        # So do its background shells: nothing can use them any more, and the
        # recycle bin restores records, not processes (ADR 0026).
        await bgshell.kill_session(session_id)
        # To the recycle bin only: the panel can restore the session; nothing
        # here deletes it for good.
        self.db.soft_delete_session(session_id)

    def _enqueue(self, session_id: str, instruction: str, cwd: str, caller: str, mode: str,
                 timeout_s: float | None = None, attachments: list[str] | None = None, on_created=None,
                 meta: dict | None = None) -> str:
        receipt = "rcpt_" + secrets.token_hex(8)
        self.db.insert_task(receipt, instruction, cwd, caller, session_id, mode, timeout_s,
                            attachments=attachments, meta=meta)
        if on_created is not None:
            on_created(receipt)
        self._session_of[receipt] = session_id
        self._publish(self.db.add_event(receipt, "status", {"status": "queued"}))
        self._settle(receipt)  # queues it, unless an earlier turn of the session is still going
        self._pump()
        return receipt

    def is_waiting(self, receipt: str) -> bool:
        """Whether a queued task is held back (behind an earlier turn, or for its dependencies)."""
        task = self.db.get_task(receipt)
        return bool(task) and task["status"] == "queued" and receipt not in self.queue

    def withdraw(self, receipt: str) -> dict | None:
        """Take back a chat message that has not started: it is removed as if
        it had never been sent. Returns the removed task row, or None when
        there is nothing to take back (not a chat turn, already started or
        finished, unknown, or a merged turn - once the merge has formed, the
        turn counts as started and cannot be unwound, ADR 0138)."""
        task = self.db.get_task(receipt)
        if task is None or task["mode"] not in TURN_MODES or task["status"] != "queued":
            return None
        if _merged_from_of(task):
            return None  # 合并行不可变：撤回会把合并文本回填输入框，也拆不回各条
        # Its images lose this reference; a day's grace keeps them for the
        # editor, where the panel puts a taken-back message (ADR 0053).
        self.db.unlink_attachments("SELECT ? AS id", (receipt,))
        dropped = self._drop_queued(receipt, settle_next=True)
        self._pump()
        return dropped

    def _drop_queued(self, receipt: str, *, settle_next: bool) -> dict | None:
        """Remove one still-queued turn row as if it had never been sent, and
        tell whoever watches. The row's images keep their reference: the merge
        (ADR 0138) drops rows whose attachments the main row still carries.
        `settle_next` lets the session's next waiting turn go ahead; the merge
        settles its own main row directly, so it passes False."""
        task = self.db.get_task(receipt)
        if task is None or task["status"] != "queued":
            return None
        try:
            self.queue.remove(receipt)
        except ValueError:
            pass  # it was waiting behind another turn
        # Tell whoever watches before the row goes: afterwards the session of the task is unknown.
        self._publish({"id": None, "task_id": receipt, "ts": time.time(), "type": "status",
                       "data": {"status": "withdrawn"}})
        self.db.execute("DELETE FROM tasks WHERE id = ?", (receipt,))
        self._session_of.pop(receipt, None)
        self._stream_text.pop(receipt, None)
        event = self._done.pop(receipt, None)
        if event:
            event.set()
        if settle_next:
            self._settle_next_turn(task["session_id"])
        return task

    def interrupt(self, receipt: str) -> dict | None:
        """Let a waiting chat message cut in (ADR 0036): it moves ahead of the
        session's other waiting messages, and the turn in progress is stopped
        the way `cancel` stops it, so this message is the next turn. The
        messages it passed stay in line, in their order.

        Returns the task row, or None for an unknown task. Nothing happens to
        a message that has started, or whose turn it is anyway. Raises
        TurnNotInterruptible for anything but a chat message, and while a
        compaction is the turn in progress."""
        task = self.db.get_task(receipt)
        if task is None:
            return None
        if task["mode"] != "chat":
            raise TurnNotInterruptible("only a chat message can cut in")
        if task["status"] != "queued":
            return task  # it started, or ended, in the meantime
        unfinished = self.db.all(
            "SELECT id, mode, status, rowid AS slot, created_at FROM tasks "
            "WHERE session_id = ? AND status IN ('queued', 'running') ORDER BY rowid", (task["session_id"],))
        head = unfinished[0]
        if head["id"] == receipt:
            return task  # nothing is in its way
        if head["mode"] == "compact":
            raise TurnNotInterruptible("a compaction in progress cannot be interrupted")
        # The order of a session's turns is the order of their rows, so cutting
        # in is trading places: this message takes the first place among those
        # that have not started, and the ones it passes move back by one.
        started = head["status"] == "running"
        passed = unfinished[1 if started else 0:]
        passed = passed[:[row["id"] for row in passed].index(receipt) + 1]
        self.db.reorder_tasks([receipt, *(row["id"] for row in passed[:-1])],
                              [(row["slot"], row["created_at"]) for row in passed])
        if started:
            if head["id"] not in self._cancelling:
                self.cancel(head["id"])  # its end lets this message go ahead
        else:
            # The head had not started: it waits for a free runner. This
            # message takes its place there as well.
            self.queue[self.queue.index(head["id"])] = receipt
        self._publish({"id": None, "task_id": receipt, "ts": time.time(), "type": "status",
                       "data": {"status": "queued", "interrupt": True}})
        return self.db.get_task(receipt)

    # -- agent 团队：停止、撤回与插话（票 06）-------------------------------
    def team_stop(self, group_id: str) -> dict:
        """停掉整个群：先删接力 job（这样终态监听器不会再派下一位），再撤回
        全部排队轮，最后把在跑的轮按「停止」收尾。监听器照常给每个已取消的轮
        写一条群时间线 notice。普通会话的 cancel/withdraw 路径不变。"""
        jobs = self.db.delete_team_jobs(group_id)
        unfinished = self.db.team_unfinished_tasks(group_id)
        running = [t for t in unfinished if t["status"] == "running"]
        queued = [t for t in unfinished if t["status"] != "running"]
        for task in queued:
            self.withdraw(task["id"])
        for task in running:
            self.cancel(task["id"])
        return {"ok": True, "cancelled": len(running), "withdrawn": len(queued),
                "jobs_removed": jobs}

    def team_withdraw_message(self, group_id: str, message_id: int) -> dict | None:
        """撤回一条群消息（ADR 0129）：删掉该用户行及它直接派生的 reply/notice 行，
        从成员历史里移除对应广播段落，删接力 job（后面的点名不再派），撤回排队轮、
        取消在跑轮。返回 None 表示消息不存在或不是 user 行。"""
        row = self.db.team_message(group_id, message_id)
        if row is None or row["kind"] != "user" or row["withdrawn"]:
            return None
        unfinished = self.db.team_tasks_for_message(group_id, message_id)
        running = [t for t in unfinished if t["status"] == "running"]
        queued = [t for t in unfinished if t["status"] != "running"]
        # 先断路再收尾：本轮终态时监听器反查不到 job，就不会接力派下一成员。
        jobs = self.db.delete_team_jobs(group_id, message_id)
        deleted_ids = self.db.delete_team_message_thread(group_id, message_id)
        if deleted_ids is None:
            return None  # 并发撤回：另一个请求已经删掉了
        # ADR 0122：成员历史里这些行对应的广播段落也撤掉，下次开轮不再看见撤回内容。
        for gone in deleted_ids:
            self.db.drop_team_broadcast(group_id, gone)
        # 行已删在取消/撤回之前：终态回调的锚点守卫看到锚点不在，不再补写群行。
        for task in queued:
            self.withdraw(task["id"])
        for task in running:
            self.cancel(task["id"])
        # 每个被删的行推一个删除标记：前端从时间线和排队列表里即时移除。
        for gone in deleted_ids:
            self.publish_team_message(group_id, {"id": gone, "deleted": True})
        return {"ok": True, "deleted": True, "cancelled": len(running),
                "withdrawn": len(queued), "jobs_removed": jobs, "deleted_ids": deleted_ids}

    def team_interject_message(self, group_id: str, message_id: int) -> dict | None:
        """让一条待处理群消息立即开跑（ADR 0036 语义）：它排在某个成员轮
        后面时，interrupt 那个排队轮，停掉该成员的当前轮并把它挪到队首；
        接力已到某位成员在跑时，停掉这一轮让监听器的下一位接力立刻接上。
        压缩在进行中照旧拒绝（TurnNotInterruptible）。已开跑/已结束返回 None。"""
        row = self.db.team_message(group_id, message_id)
        if row is None or row["kind"] != "user" or row["withdrawn"]:
            return None
        # 压缩进行中不能插话（ADR 0036）：群里任何成员正在压缩都挡住，和界面上的禁用一致。
        compacting = self.db.one(
            "SELECT t.id FROM tasks t JOIN sessions s ON s.id = t.session_id "
            "WHERE s.team_id = ? AND t.mode = 'compact' AND t.status = 'running' LIMIT 1", (group_id,))
        if compacting:
            raise TurnNotInterruptible("a compaction in progress cannot be interrupted")
        queued = next((t for t in self.db.team_tasks_for_message(group_id, message_id)
                       if t["status"] == "queued"), None)
        if queued is not None:
            task = self.interrupt(queued["id"])
            return {"ok": True, "receipt": queued["id"], "status": task["status"] if task else ""}
        job = next(iter(self.db.team_jobs_for_message(group_id, message_id)), None)
        if job is None or job["position"] >= len(job["receipts"]):
            return None
        receipt = job["receipts"][job["position"]]
        task = self.db.get_task(receipt)
        if task is None or task["status"] != "running":
            return None
        head = self.db.one(
            "SELECT mode FROM tasks WHERE session_id = ? AND status IN ('queued', 'running') "
            "ORDER BY rowid LIMIT 1", (task["session_id"],))
        if head and head["mode"] == "compact":
            raise TurnNotInterruptible("a compaction in progress cannot be interrupted")
        self.cancel(receipt)
        return {"ok": True, "receipt": receipt, "status": "cancelling"}

    # -- agent 团队：群聊摘要（票 09）---------------------------------------
    def _should_summarize_team(self, group_id: str) -> bool:
        """活跃内容（未撤回的 user/reply 字符数）过阈值才排摘要。首次摘要前
        比全量；已有摘要时比上次游标之后的新内容，免得越过阈值后每条都重压。
        内存里的在飞标记挡同一时刻的重复，库里的游标挡同一段历史的重复。"""
        summary = self.db.get_team_summary(group_id)
        cursor = int(summary["through_id"]) if summary else 0
        stats = self.db.team_timeline_stats(group_id)
        if not stats["count"] or stats["last_id"] <= cursor:
            return False
        threshold = max(1, int(self.db.get_setting("team_summary_threshold_chars")))
        if stats["chars"] <= threshold:
            return False
        if summary:
            fresh = self.db.team_timeline_stats(group_id, after=cursor)
            if fresh["chars"] < threshold:
                return False
        return True

    def schedule_team_summary(self, group_id: str) -> None:
        """从群时间线写入后调用；在事件循环里排一次摘要生成。非循环线程也能调
        （群消息接口跑在线程池里），转给 TaskManager 自己的循环。"""
        if group_id in self._team_summary_tasks:
            return

        def start() -> None:
            if group_id in self._team_summary_tasks or not self._should_summarize_team(group_id):
                return
            try:
                task = asyncio.create_task(self._generate_team_summary(group_id),
                                           name=f"team-summary:{group_id}")
            except RuntimeError:
                return  # loop is gone: a restart can pick it up from the stored timeline
            self._team_summary_tasks[group_id] = task

            def done(fut: asyncio.Task) -> None:
                if self._team_summary_tasks.get(group_id) is fut:
                    self._team_summary_tasks.pop(group_id, None)

            task.add_done_callback(done)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(start)
            return
        start()

    async def _generate_team_summary(self, group_id: str) -> dict | None:
        """一次无工具调用：通用成员按自己的模型/设置把游标前的活跃时间线压成
        一份群聊摘要，连同游标写在群上。失败不落库，下一条消息还能重试。"""
        summary = self.db.get_team_summary(group_id)
        cursor = int(summary["through_id"]) if summary else 0
        source, through, count = self.db.team_summary_source(group_id, cursor)
        if not through or not source.strip():
            return None
        general = next((m for m in self.db.team_members(group_id, deleted=False) if not m["agent"]), None)
        if general is None:
            return None
        general_session = self.db.get_session(general["id"])
        anchor = self.db.one(
            "SELECT * FROM tasks WHERE session_id = ? ORDER BY rowid DESC LIMIT 1", (general["id"],))
        pieces = []
        if summary and str(summary["text"] or "").strip():
            pieces.append("<previous_summary>\n" + str(summary["text"]).strip() + "\n</previous_summary>")
        pieces.append(f'<new_messages from_id="{cursor + 1}" through_id="{through}">\n'
                      + source + "\n</new_messages>")
        prompt = TEAM_SUMMARY_PROMPT.format(count=count, transcript="\n".join(pieces))
        start_label = ""
        if anchor is not None:
            start_label = self._last_model_label(anchor, self.db.list_events(anchor["id"]))
        if general_session is not None:
            for field in ("model_id", "last_model_id"):
                model_id = int(general_session.get(field) or 0)
                pinned = self.db.get_model(model_id) if model_id else None
                if pinned is not None:
                    start_label = model_label(pinned)
                    break
        task = anchor or {"id": "", "session_id": general["id"]}
        limit = resolve_call_limit_s(load_settings(self.db))
        try:
            text = await self.agent.one_shot(
                task, lambda _type, _data: None, prompt, system=TEAM_SUMMARY_SYSTEM,
                start_label=start_label, deadline_s=limit, max_tokens=TEAM_SUMMARY_MAX_TOKENS)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("team summary generation failed for %s: %s: %s", group_id, type(e).__name__, e)
            return None
        text = (text or "").strip()
        if not text:
            log.warning("team summary generation returned no text for %s", group_id)
            return None
        try:
            if not self.db.save_team_summary(group_id, text, through, count):
                return None  # a newer generation already moved the cursor
        except Exception as e:
            # The group may have been hard-deleted while the model was answering.
            log.warning("could not save the team summary for %s: %s: %s", group_id, type(e).__name__, e)
            return None
        info = self.db.team_summary_info(group_id)
        if info:
            self.publish_team_summary(group_id, info)
        return self.db.get_team_summary(group_id)

    def _push_group_event(self, event: dict) -> None:
        """Push one event to the '*' stream (the group SSE), from any thread."""
        def push() -> None:
            for q in self._subs.get("*", ()):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass  # a stalled panel connection must not block the group
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(push)
            return
        push()

    def publish_team_summary(self, group_id: str, info: dict) -> None:
        """摘要落库后推给群视图：时间线没有新行，但提示条要立刻出现。"""
        self._push_group_event({"id": None, "task_id": None, "session_id": group_id,
                                "ts": time.time(), "type": "team_summary", "data": info})

    def _mergeable_session(self, session_id: str) -> bool:
        """Whether this session is a plain local conversation turn queue that
        the merge (ADR 0138) applies to. Team and member sessions, integration
        sessions and the assistant (duty) session keep their one-turn-per-row
        behaviour."""
        session = self.db.get_session(session_id)
        if session is None:
            return False
        return (session["source"] == "chat" and (session["team_id"] or "") == ""
                and (session["ext_source"] or "") == ""
                and session_id != str(self.db.get_setting("assistant_session_id") or ""))

    def _merge_queued(self, session_id: str) -> None:
        """At a release point (ADR 0138): fold the session's still-queued chat
        rows into one merged turn, so the model gets them in a single pass.
        Nothing here starts a turn behind a running one; the oldest row just
        carries the merged text and stays queued until its turn comes. A
        leading compaction, or a row that is itself already a merged turn, is
        left alone (merged turns are immutable); rows after such a row wait
        for the next release point."""
        if not self._mergeable_session(session_id):
            return
        rows = self.db.all(
            "SELECT * FROM tasks WHERE session_id = ? AND status = 'queued' ORDER BY rowid", (session_id,))
        if not rows or rows[0]["mode"] != "chat" or _merged_from_of(rows[0]):
            return  # a compaction leads, or the oldest row is a merged turn already
        mergeable = []
        for row in rows:
            if row["mode"] != "chat" or _merged_from_of(row):
                break  # merged turns are immutable: never folded into another block
            mergeable.append(row)
        if len(mergeable) < 2:
            return  # a single waiting message runs as itself, untouched
        main, others = mergeable[0], mergeable[1:]
        attachments: list[str] = []
        for row in mergeable:
            try:
                ids = json.loads(row.get("attachments") or "[]")
            except (TypeError, ValueError):
                ids = []
            for i in ids:
                if isinstance(i, str) and i not in attachments:
                    attachments.append(i)
        merged_from = [{"index": i, "id": row["id"], "caller": row.get("caller") or "",
                        "created_at": row["created_at"], "text": row["instruction"]}
                       for i, row in enumerate(mergeable, start=1)]
        try:
            meta = json.loads(main.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        meta["merged_from"] = merged_from
        self.db.update_task(main["id"], instruction=merge_texts(mergeable),
                            attachments=json.dumps(attachments), meta=json.dumps(meta, ensure_ascii=False))
        # The main row now carries every attachment of the block: book-keep the
        # image references so the merged-away rows no longer hold any (their
        # files are not touched, the main row still refers to them).
        self.db.link_attachments(attachments, main["id"])
        for row in others:
            self._drop_queued(row["id"], settle_next=False)
            if attachments:
                self.db.unlink_attachments("SELECT ? AS id", (row["id"],))

    def _settle_next_turn(self, session_id: str | None) -> None:
        """Let the session's oldest waiting turn go ahead, if nothing is in its
        way any more. The release point first folds the waiting messages into
        one merged turn (ADR 0138), then lets the oldest row run."""
        if not session_id:
            return
        self._merge_queued(session_id)
        nxt = self.db.one("SELECT id FROM tasks WHERE session_id = ? AND status = 'queued' ORDER BY rowid LIMIT 1",
                          (session_id,))
        if nxt:
            self._settle(nxt["id"])

    def execute_batch(self, specs: list[dict], cwd: str, caller: str = "", parent: dict | None = None) -> list[str]:
        """Start a batch of tasks (see tasktools.parse_tasks for a spec). Each
        is a stand-alone task session. Tasks without dependencies are queued
        now and run in parallel up to the concurrency limit; the others are
        held until the tasks they depend on have succeeded. Returns the
        receipts in batch order.

        `parent` is the turn that started the batch, absent for an MCP caller.
        The tasks run in task mode in a delegated session, always under the
        General agent (ADR 0133)."""
        receipts = ["rcpt_" + secrets.token_hex(8) for _ in specs]
        source = "subtask" if parent else "mcp"
        # ADR 0122：群成员委派出去的子任务带上群归属，结束时结论回流群时间线。
        # 嵌套委派沿用父任务 meta 里的同一个群 id。
        team_group = ""
        if parent:
            team_group = _task_team_group(self.db, self.db.get_task(parent["id"]))
        # 子任务标记上级（MROUTEAGENT_SHARED_DIR 不给有上级任务的轮次，ADR 0143/0148）。
        child_meta: dict = {}
        if parent:
            child_meta["parent_task_id"] = parent["id"]
        if team_group:
            child_meta["team_group_id"] = team_group
        child_meta = child_meta or None
        # Every AgentTask works under the task settings (ADR 0035): the switches
        # of the conversation that started it are not handed down.
        for i, (receipt, spec) in enumerate(zip(receipts, specs)):
            session_id = self.create_session(cwd, source=source, caller=caller,
                                             title=_title(spec["description"] or spec["prompt"]))
            depends_on = [{"index": d, "id": receipts[d]} for d in spec["depends_on"]]
            # Every AgentTask runs under the General agent (ADR 0133): no agent on the row.
            self.db.insert_task(receipt, spec["prompt"], cwd, caller, session_id, "task",
                                None, depends_on, meta=child_meta, agent="")
            self._session_of[receipt] = session_id
            self._publish(self.db.add_event(receipt, "status", {"status": "queued"}))
            if parent:
                self._children.setdefault(parent["id"], set()).add(receipt)
                self._parent_of[receipt] = parent["id"]
                self.emit(parent["id"], "subtask_spawned", {
                    "child": receipt, "index": i, "description": spec["description"], "session_id": session_id})
        for receipt in receipts:
            self._settle(receipt)
        self._pump()
        if parent:
            activity.changed(self._session(parent["id"]))
        return receipts

    def _settle(self, receipt: str) -> None:
        """Decide what a queued task that is not in the queue yet does next.

        A chat turn is held while an earlier turn of its session is unfinished.
        A task with dependencies is queued when every task it depends on has
        succeeded or ended over its limit with a conclusion (their results are
        appended to its instruction, ADR 0103), skipped when one of them ended
        otherwise, and held otherwise. `_finish` calls this again for
        the held ones."""
        task = self.db.get_task(receipt)
        if task is None or task["status"] != "queued" or receipt in self.queue:
            return
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("computer_inputs_pending"):
            return  # a remote task still waiting for its input files
        if task["mode"] in TURN_MODES and self.db.one(
                "SELECT 1 AS x FROM tasks WHERE session_id = ? AND status IN ('queued', 'running') "
                "AND rowid < (SELECT rowid FROM tasks WHERE id = ?) LIMIT 1", (task["session_id"], receipt)):
            return
        deps = json.loads(task.get("depends_on") or "[]")
        results = []
        for dep in deps:
            row = self.db.get_task(dep["id"])
            status = row["status"] if row else "deleted"
            if status == "succeeded" or (status == "over_limit" and row["result"]):
                results.append((dep, row))
            elif row is None or status in FINAL_STATUSES:
                self._finish(receipt, "cancelled",
                             error=f"Skipped: it depends on task [{dep['index']}] ({dep['id']}), which ended as {status}.")
                self._forget_child(receipt)
                return
        if len(results) < len(deps):
            for dep in deps:
                self._dependents.setdefault(dep["id"], set()).add(receipt)
            return
        if deps and "<prerequisite_results>" not in task["instruction"]:
            # A dependent can be settled twice: once when its prerequisites
            # finish, and again when the service restarts while it is still
            # queued. Inject once, or the child sees duplicate results.
            self.db.update_task(receipt, instruction=task["instruction"] + prerequisite_results(
                [(dep["index"], dep["id"], row["result"] or "(no result text)", row["status"])
                 for dep, row in results]))
        self.queue.append(receipt)

    def get(self, receipt: str) -> dict | None:
        task = self.db.get_task(receipt)
        if task:
            if task["status"] == "queued":
                try:
                    task["queue_position"] = list(self.queue).index(receipt) + 1
                except ValueError:
                    task["queue_position"] = None
            task["queued_messages"] = self.db.count_queued_messages(receipt)
        return task

    async def wait_all(self, receipts: list[str], timeout: float, waiter: str | None = None) -> list[dict | None]:
        """Wait until every one of these tasks is final, or for `timeout`
        seconds. `waiter` is the receipt of a turn that blocks on the call:
        while it waits it does not count against the concurrency limit, so the
        tasks it waits for can always start."""
        waited = set(receipts)
        if waiter:
            self._waiting.setdefault(waiter, []).append(waited)
            self._pump()
        try:
            return list(await asyncio.gather(*(self.wait(r, timeout) for r in receipts)))
        finally:
            if waiter:
                waits = self._waiting.get(waiter)
                if waits is not None:
                    if waited in waits:
                        waits.remove(waited)
                    if not waits:
                        del self._waiting[waiter]
                self._pump()

    async def wait(self, receipt: str, timeout: float) -> dict | None:
        """Wait until the task is final, or for `timeout` seconds. A task that
        is reopened while being waited on (ADR 0126) is still waited for, not
        returned in its renewed running state."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            task = self.get(receipt)
            if task is None or task["status"] in FINAL_STATUSES:
                return task
            event = self._done.setdefault(receipt, asyncio.Event())
            try:
                await asyncio.wait_for(event.wait(), max(0.0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                return self.get(receipt)

    def send_message(self, receipt: str, message: str, sender: str = "",
                     parent: dict | None = None) -> tuple[dict, str]:
        """Send an additional caller message to an AgentTask (ADR 0126).

        A queued task reads it when it starts; a running task after its current
        step; a task that already ended is reopened with its full context. The
        message is stored first, so it survives a restart. Returns the task row
        and the outcome (`queued`, `running`, or `reopened`). Raises
        `TaskMessageError` when the task cannot take one."""
        task = self.db.get_task(receipt)
        if task is None:
            raise TaskMessageError(f"Task {receipt} not found (unknown id, or the task has expired).")
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("remote_agent"):
            raise TaskMessageError(
                f"{receipt} is a remote A2A Agent turn: appending messages or reopening remote "
                "A2A turns is not supported.")
        if (task.get("mode") or "task") != "task":
            raise TaskMessageError(
                f"{receipt} is a conversation message, not an AgentTask: only AgentTasks accept additional "
                "messages. Use the conversation's own queue, withdraw or interrupt to talk to a conversation.")
        if isinstance(meta, dict) and (meta.get("computer_id") or meta.get("computer_remote")):
            raise TaskMessageError(
                f"{receipt} runs on a remote computer: appending messages to remote computer tasks "
                "is not supported yet (P1) and will not be resent.")
        if parent is not None:
            # 自定义 A2A 会话的 send_message 只允许发给本会话派出的任务（spec §3.5）。
            parent_session = self.db.get_session(parent.get("session_id") or "") \
                if parent.get("session_id") else None
            if parent_session and parent_session["source"] == "chat" \
                    and (parent_session.get("caller") or "").startswith("a2a:") \
                    and (parent_session.get("agent") or ""):
                child_parent = meta.get("parent_task_id") if isinstance(meta, dict) else None
                owner = self.db.get_task(child_parent) if isinstance(child_parent, str) and child_parent else None
                if owner is None or owner.get("session_id") != parent_session["id"]:
                    raise TaskMessageError(
                        f"Task {receipt} was not started by this A2A conversation: send_message may "
                        "only reach AgentTasks that this conversation spawned.")
        status = task["status"]
        if status == "cancelling" or receipt in self._cancelling:
            raise TaskMessageError(
                f"Task {receipt} is being cancelled; wait until it shows cancelled, then send the message again.")
        sender_name = (sender or "").strip() or "caller"
        parent_id = parent["id"] if parent else None
        if status in ("queued", "running"):
            self.db.add_task_message(receipt, message, sender_name)
            return task, status
        finished = float(task.get("finished_at") or 0)
        if not finished or time.time() - finished > REOPEN_MAX_AGE_S:
            raise TaskMessageError(
                f"Task {receipt} ended more than 24 hours ago; submit it again as a new task.")
        self.db.add_task_message(receipt, message, sender_name)
        self._reopen(task, parent_id)
        return self.db.get_task(receipt), "reopened"

    def _set_owner(self, receipt: str, parent_id: str | None) -> None:
        """The turn that reopened a task owns it; an MCP caller (no parent)
        detaches it from any earlier owner (ADR 0126)."""
        old = self._parent_of.pop(receipt, None)
        if old is not None:
            children = self._children.get(old)
            if children is not None:
                children.discard(receipt)
            reopened = self._reopened_children.get(old)
            if reopened is not None:
                reopened.discard(receipt)
        if parent_id:
            self._parent_of[receipt] = parent_id
            self._children.setdefault(parent_id, set()).add(receipt)
            self._reopened_children.setdefault(parent_id, set()).add(receipt)

    def _reopen(self, task: dict, parent_id: str | None = None) -> None:
        """Bring a final AgentTask back to running under its old receipt and
        start a new run from its stored context (ADR 0126)."""
        receipt = task["id"]
        pending_old = receipt in self.running
        self.db.update_task(receipt, status="running", result=None, error=None, finished_at=None,
                            shared_files="[]",
                            started_at=task.get("started_at") or time.time())
        self._cancelling.discard(receipt)
        self._set_owner(receipt, parent_id)
        self._done.pop(receipt, None)  # a new wait creates a fresh event
        self._session_of[receipt] = task["session_id"]
        self.emit(receipt, "status", {"status": "running", "reopened": True})
        if pending_old:
            # The old runner is still winding down: the new one starts right
            # after it exits, while a wait called now already sees it running.
            self._reopen_pending[receipt] = {"parent": parent_id}
            return
        self._start_direct(receipt)

    def _start_direct(self, receipt: str) -> None:
        """Start a reopened task's run directly, bypassing the queue and the
        concurrency count (per-model limits still apply, ADR 0126)."""
        if self._stopping:
            return
        task = self.db.get_task(receipt)
        if task is None or task["status"] in FINAL_STATUSES:
            return
        self._session_of[receipt] = task["session_id"]
        runner = asyncio.create_task(self._run_one(receipt, reopened=True), name=f"task:{receipt}")
        runner.add_done_callback(lambda _fut, r=receipt: self._on_runner_done(r))
        self.running[receipt] = runner
        self._unmetered.add(receipt)

    def cancel(self, receipt: str) -> dict | None:
        task = self.db.get_task(receipt)
        if task is None or task["status"] in FINAL_STATUSES:
            return task
        if receipt in self._reopen_pending:
            # A reopened task is waiting for its old runner to exit: cancel it
            # without starting the new runner.
            self._reopen_pending.pop(receipt, None)
            dropped = len(self.db.discard_queued_messages(receipt))
            self._finish(receipt, "cancelled", reopen_unread=False)
            self._forget_child(receipt)
            out = self.db.get_task(receipt) or task
            out["dropped_messages"] = dropped
            return out
        if receipt in self.running:
            self._cancelling.add(receipt)
            dropped = len(self.db.discard_queued_messages(receipt))
            self.running[receipt].cancel()  # _run_one records the final status
            task["status"] = "cancelling"
            task["dropped_messages"] = dropped
            return task
        try:
            self.queue.remove(receipt)
        except ValueError:
            pass  # held for its dependencies or behind an earlier turn, so never queued
        dropped = len(self.db.discard_queued_messages(receipt))
        self._finish(receipt, "cancelled", reopen_unread=False)
        self._forget_child(receipt)
        self._pump()  # a turn that waited behind this one may have been queued
        out = self.db.get_task(receipt) or task
        out["dropped_messages"] = dropped
        return out

    def _detect_shared_worker(self, receipt: str, session_id: str, result: str, status: str,
                              finished_at: float | None, loop: asyncio.AbstractEventLoop | None) -> list[str]:
        """Detect shared file mentions and write them back only while the task
        is still in that same final state with the same result (a reopen or a
        changed result must never be overwritten by a late detection)."""
        from . import shared as _shared
        try:
            refs = _shared.detect_refs(_shared.shared_dir(self.db, session_id), result)
            if not refs:
                return []
            cur = self.db.execute(
                "UPDATE tasks SET shared_files = ? WHERE id = ? AND status = ? "
                "AND IFNULL(result, '') = ? AND finished_at = ?",
                (json.dumps(refs, ensure_ascii=False), receipt, status, result or "", finished_at))
            if not cur.rowcount:
                return []
            if loop is not None and not loop.is_closed():
                try:
                    loop.call_soon_threadsafe(self.emit, receipt, "shared_files", {"files": refs})
                except RuntimeError:
                    pass
            return refs
        except Exception:
            log.exception("shared detection failed for task %s", receipt)
            return []
        finally:
            self._detect_threads.discard(threading.current_thread())

    async def _detect_shared_files(self, done: threading.Event) -> None:
        """Awaitable handle for a detection worker thread (stop()/tests wait on
        it; the DB write itself lives in the thread and is never cancelled)."""
        await asyncio.to_thread(done.wait, 60)

    def _start_shared_detection(self, receipt: str, session_id: str, result: str, status: str,
                                finished_at: float) -> None:
        loop: asyncio.AbstractEventLoop | None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            self._detect_shared_worker(receipt, session_id, result, status, finished_at, None)
            return
        done = threading.Event()

        def run() -> None:
            try:
                self._detect_shared_worker(receipt, session_id, result, status, finished_at, loop)
            finally:
                done.set()

        th = threading.Thread(target=run, name=f"shared:{receipt}", daemon=True)
        self._detect_threads.add(th)
        th.start()
        try:
            task = loop.create_task(self._detect_shared_files(done), name=f"shared:{receipt}")
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        except Exception:
            log.exception("could not schedule shared detection for %s", receipt)

    def wait_shared_detection(self, timeout: float = 5.0) -> None:
        """Join in-flight detection workers (tests and orderly shutdown)."""
        deadline = time.monotonic() + timeout
        for th in list(self._detect_threads):
            th.join(max(0.0, deadline - time.monotonic()))

    async def ensure_shared_files(self, receipt: str) -> list[str]:
        """Have `tasks.shared_files` ready for a finished task: if detection
        has not written it yet, run it now in a worker thread. Used before
        external results (A2A/MCP) are rendered, so links are always complete."""
        task = self.db.get_task(receipt)
        if not task or task.get("status") not in FINAL_STATUSES or not task.get("result"):
            try:
                return json.loads((task or {}).get("shared_files") or "[]")
            except (TypeError, ValueError):
                return []
        try:
            refs = json.loads(task.get("shared_files") or "[]")
        except (TypeError, ValueError):
            refs = []
        if refs or not task.get("session_id"):
            return refs
        loop: asyncio.AbstractEventLoop | None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        await asyncio.to_thread(self._detect_shared_worker, receipt, task["session_id"],
                                task["result"], task["status"], task.get("finished_at"), loop)
        row = self.db.get_task(receipt) or task
        try:
            return json.loads(row.get("shared_files") or "[]")
        except (TypeError, ValueError):
            return []

    @staticmethod
    def _clip(text: Any, limit: int) -> str:
        text = str(text or "")
        return text if len(text) <= limit else text[:limit] + "\n[... clipped ...]"

    def _conclusion_snapshot(self, task: dict, events: list[dict]) -> str:
        """The bounded material the conclusion writer gets: goal, state, the streamed
        tail, the last completed model call and the few tool results after it."""
        receipt = task["id"]
        last_call = next((e for e in reversed(events) if e["type"] == "llm_call"), None)
        results = [e for e in events if e["type"] == "tool_result"][-CONCLUSION_MAX_TOOL_RESULTS:]
        begun = float(task.get("started_at") or 0)
        blocks = [
            "<task_goal>", self._clip(task["instruction"], CONCLUSION_GOAL_CHARS), "</task_goal>",
            "<task_state>",
            f"status: {task['status']}",
            f"elapsed seconds: {max(0.0, time.time() - begun):.1f}" if begun else "elapsed seconds: unknown",
            f"rounds: {task.get('rounds') or 0}",
            f"tool_calls: {task.get('tool_calls') or 0}",
        ] + ([f"error: {self._clip(task['error'], CONCLUSION_TAIL_CHARS)}"] if task.get("error") else []) + [
            "</task_state>",
        ]
        if last_call:
            data = last_call.get("data") or {}
            blocks += ["<last_model_call>",
                       self._clip(data.get("content") or "", CONCLUSION_LAST_CONTENT_CHARS)]
            for call in (data.get("tool_calls") or [])[:CONCLUSION_MAX_TOOL_CALLS]:
                # Stored llm_call events use flat {name, arguments}; accept the
                # nested OpenAI shape as well for hand-made events.
                fn = call.get("function") or call
                name = fn.get("name") or call.get("name") or "?"
                args = fn.get("arguments") or call.get("arguments") or ""
                blocks.append(f"- proposed tool: {name} "
                              f"arguments: {self._clip(args, CONCLUSION_TOOL_ARGS_CHARS)}")
            blocks.append("</last_model_call>")
        for event in results:
            blocks += ["<tool_result>",
                       self._clip((event.get("data") or {}).get("output") or "",
                                  CONCLUSION_TOOL_RESULT_CHARS),
                       "</tool_result>"]
        return self._clip("\n".join(blocks), CONCLUSION_EVIDENCE_CHARS)

    @staticmethod
    def _last_model_label(task: dict, events: list[dict]) -> str:
        """The model of the last completed call, not just the last first-seen
        label in `task.models` (a task switched A→B→A still ends on A)."""
        for event in reversed(events):
            if event["type"] == "llm_call":
                label = (event.get("data") or {}).get("model")
                if label:
                    return str(label)
        labels = json.loads(task.get("models") or "[]")
        return str(labels[-1]) if labels else ""

    async def generate_conclusion(self, receipt: str) -> dict | None:
        """Generate a conclusion for an AgentTask that ended without a usable
        result (cancelled, failed, or over its limit with no conclusion),
        without changing its status or error (ADR 0101, 0103). A conclusion
        that already exists is returned untouched;
        callers arriving during a generation wait for and share it (ADR 0101)."""
        task = self.db.get_task(receipt)
        if task is None or task["status"] not in CONCLUDABLE_STATUSES or task.get("result"):
            return task
        limit = resolve_call_limit_s(load_settings(self.db))
        if receipt in self._generating:
            try:
                await asyncio.wait_for(self._generating[receipt].wait(), limit)
            except asyncio.TimeoutError:
                current = self.db.get_task(receipt) or task
                if not current.get("result"):
                    return {**current, "conclusion_error": "结论仍在生成中，请稍后查询"}
            current = self.db.get_task(receipt) or task
            failure = self._conclusion_errors.get(receipt)
            return {**current, "conclusion_error": failure} if failure else current

        done = asyncio.Event()
        self._generating[receipt] = done
        self._conclusion_errors.pop(receipt, None)

        def failed(message: str) -> dict:
            self._conclusion_errors[receipt] = message
            return {**task, "conclusion_error": message}

        try:
            events = self.db.list_events(receipt)
            snapshot = self._conclusion_snapshot(task, events)
            start_label = self._last_model_label(task, events)
            prompt = (CONCLUSION_PROMPT.format(max_tokens=CONCLUSION_MAX_TOKENS) +
                      "\n<snapshot>\n" + snapshot + "\n</snapshot>\n")
            try:
                written = await asyncio.wait_for(
                    self.agent.one_shot(task, lambda _type, _data: None, prompt,
                                        start_label=start_label,
                                        max_switches=CONCLUSION_MAX_SWITCHES, deadline_s=limit,
                                        max_tokens=CONCLUSION_MAX_TOKENS),
                    limit + 1)
                text = written.strip()
                if not text:
                    return failed("生成结论失败：模型没有给出内容")
                if not all(section in text for section in CONCLUSION_SECTIONS):
                    return failed("生成结论失败：缺少结论、证据、未完成部分三段")
                result = text
            except asyncio.TimeoutError:
                return failed(f"生成结论失败：调用超过 {limit:g} 秒")
            except Exception as e:
                detail = str(e) if isinstance(e, TaskFailed) else f"{type(e).__name__}: {e}"
                return failed(f"生成结论失败：{detail}")
            self.db.update_task(receipt, result=result)
            return self.db.get_task(receipt)
        finally:
            self._generating.pop(receipt, None)
            done.set()

    # -- tasks started by a turn -----------------------------------------------
    def _drop_child(self, parent: str, receipt: str) -> None:
        """Forget one child; once none are left, a turn that has ended no
        longer needs an entry in the activity books either."""
        children = self._children.get(parent)
        if children is not None:
            children.discard(receipt)
            parent_task = self.db.get_task(parent)
            if not children and parent_task is not None and parent_task["status"] in FINAL_STATUSES:
                self._children.pop(parent, None)

    def _forget_child(self, receipt: str) -> None:
        """A child that ended without ever running leaves its parent's books here."""
        parent = self._parent_of.pop(receipt, None)
        if parent is not None:
            self._drop_child(parent, receipt)

    def _cancel_children(self, parent: str) -> None:
        """An explicitly stopped turn takes the unfinished tasks it started down with it (ADR 0009)."""
        children = self._children.pop(parent, None)
        if children:
            for child in children:
                self._parent_of.pop(child, None)
                self.cancel(child)
            activity.changed(self._session(parent))

    # -- execution -----------------------------------------------------------
    def enqueue_remote(self, receipt: str) -> None:
        """Queue a remote computer task once its inputs (if any) are ready."""
        task = self.db.get_task(receipt)
        if task is None or task["status"] != "queued":
            return
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("computer_inputs_pending"):
            return
        if receipt not in self.queue:
            self.queue.append(receipt)
        self._pump()

    def _pump(self) -> None:
        if self._stopping:
            return
        limit = max(1, int(self.db.get_setting("max_concurrency")))
        # A turn blocked in `wait` holds a runner but is idle: not counting it
        # keeps a slot free for the tasks it waits for. A reopened task runs
        # directly and does not count against the limit either (ADR 0126).
        idle = (self._waiting.keys() | self._unmetered) & self.running.keys()
        active = len(self.running) - len(idle)
        while self.queue and active < limit:
            receipt = self.queue.popleft()
            # Marked running here, not inside the coroutine, so a task is never
            # seen as "queued" after it has left the queue.
            self.db.update_task(receipt, status="running", started_at=time.time())
            self.emit(receipt, "status", {"status": "running"})
            runner = asyncio.create_task(self._run_one(receipt), name=f"task:{receipt}")
            runner.add_done_callback(lambda _fut, r=receipt: self._on_runner_done(r))
            self.running[receipt] = runner
            active += 1

    def _on_runner_done(self, receipt: str) -> None:
        # An explicit stop (stop button, cut-in, `cancel` tool) is the only end
        # that takes a turn's unfinished children down with it. A turn that
        # answers, runs over its limit or fails leaves them running: their
        # results stay collectable by receipt from a later turn (ADR 0009).
        stopped = receipt in self._cancelling
        self.running.pop(receipt, None)
        self._cancelling.discard(receipt)
        self._unmetered.discard(receipt)
        if receipt in self._reopen_pending:
            # A reopened task's old runner has exited: its new runner starts
            # now from the stored context; its owner and session stay as they are.
            self._reopen_pending.pop(receipt, None)
            self._start_direct(receipt)
            self._pump()
            return
        self._session_of.pop(receipt, None)
        self._stream_text.pop(receipt, None)
        self._waiting.pop(receipt, None)  # a parent that died while waiting frees its slot again
        # A runner cancelled before its first step never reaches its own
        # handlers, so the final status is settled here.
        task = self.db.get_task(receipt)
        status = task["status"] if task else None
        if task and status not in FINAL_STATUSES:
            if self._stopping:
                self._finish(receipt, "failed", error=RESTART_REASON, reopen_unread=False)
            else:
                self._finish(receipt, "cancelled", reopen_unread=False)
            status = self.db.get_task(receipt)["status"]
        # A finished child must not hand its slot to a queued task when its
        # parent is about to resume and reclaim its own; the parent's wait_all
        # pumps in that case. If the parent keeps waiting for other tasks, or
        # is not waiting, or is already gone (cancelled, crashed), backfill here.
        parent = self._parent_of.pop(receipt, None)
        skip_pump = False
        if parent is not None:
            self._drop_child(parent, receipt)
            reopened = self._reopened_children.get(parent)
            if reopened is not None:
                reopened.discard(receipt)
                if not reopened:
                    self._reopened_children.pop(parent, None)
            waits = self._waiting.get(parent)
            if waits and all(self._all_final(w) for w in waits):
                skip_pump = True
        if stopped or status == "cancelled":
            self._cancel_children(receipt)
        if task is not None and (task.get("mode") or "task") in TURN_MODES:
            # A conversation turn manages what it reopened: unfinished ones go
            # down with the turn when it ends, however it ends (ADR 0126).
            self._cancel_reopened_children(receipt)
        if not skip_pump:
            self._pump()

    def _cancel_reopened_children(self, parent: str) -> None:
        """Cancel the tasks this turn reopened that are still unfinished when
        the turn ends (ADR 0126)."""
        children = self._reopened_children.pop(parent, None)
        if not children:
            return
        for child in list(children):
            if self._parent_of.get(child) != parent:
                continue
            self._parent_of.pop(child, None)
            self._drop_child(parent, child)
            current = self.db.get_task(child)
            if current is not None and current["status"] not in FINAL_STATUSES:
                self.cancel(child)

    async def _wait_with_limit(self, coro, clock: runclock.LimitClock, timeout: float):
        """Run `coro` under the hard backstop on the run clock, watching the
        clock for resets when appended messages restart the limit (ADR 0126)."""
        runner = asyncio.ensure_future(coro)
        reset = clock.event
        while True:
            if runner.done():
                return runner.result()
            left = timeout - clock.ran()
            if left <= 0:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
                raise asyncio.TimeoutError
            reset.clear()
            waiter = asyncio.ensure_future(reset.wait())
            try:
                done, _ = await asyncio.wait({runner, waiter}, timeout=left,
                                             return_when=asyncio.FIRST_COMPLETED)
            except BaseException:
                waiter.cancel()
                runner.cancel()
                await asyncio.gather(waiter, runner, return_exceptions=True)
                raise
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
            if runner in done:
                return runner.result()
            # Either the clock was reset (loop again with its new start) or
            # the loop's timer fired; the next pass checks runclock.ran().

    def _remote_target(self, task: dict, session: dict | None) -> str:
        """The computer id bound to the selected agent, or '' for a local turn."""
        if (task.get("mode") or "task") == "compact" or session is None:
            return ""
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("computer_remote"):
            return ""
        if (task.get("mode") or "task") == "task":
            # Task-level binding (ADR 0134 revision): AgentTasks always run under
            # the General agent, so their computer comes from the task itself.
            return str((meta.get("computer_id") if isinstance(meta, dict) else "") or "")
        selected = getattr(self.agent, "_selected_agent", None)
        if callable(selected):
            slot, name = selected(session, task)
        else:
            # Test doubles (ScriptAgent/ReportingAgent) have no agent selection:
            # follow the same rules from the session/task fields directly.
            if (session.get("caller") or "") == ASSISTANT_CALLER:
                return ""
            if (task.get("mode") or "task") in ("chat", "compact"):
                slot, name = "chat", session.get("agent") or ""
            else:
                slot, name = "task", task.get("agent") or session.get("agent") or ""
            if session.get("ext_source"):
                slot = "integration"
        if not name or slot == "assistant":
            return ""  # 值守位置钳制为不跨机 (ADR 0130 §4)
        if slot == "integration":
            from . import integrations as _integrations
            cwd = str(_integrations.root(self.db))
        else:
            cwd = task.get("cwd") or session.get("cwd") or "."
        try:
            path = agents.find(cwd, name)
            if path is None:
                return ""
            definition = agents.load(path, name)
        except agents.AgentError:
            return ""  # let Agent.run raise its own error message
        return str(definition["keys"].get("computer") or "")

    def _merge_task_meta(self, receipt: str, updates: dict) -> None:
        try:
            current = json.loads((self.db.get_task(receipt) or {}).get("meta") or "{}")
        except (TypeError, ValueError):
            current = {}
        if not isinstance(current, dict):
            current = {}
        current.update(updates)
        self.db.update_task(receipt, meta=json.dumps(current, ensure_ascii=False))

    async def _run_remote_agent(self, receipt: str, task: dict, session: dict | None,
                                remote_row: dict, limit: float) -> None:
        """One turn against a remote A2A agent (ADR 0149 §3/§4)."""
        if (task.get("mode") or "task") == "compact":
            self._finish(receipt, "failed", error="远程 A2A Agent 会话不支持压缩", reopen_unread=False)
            return
        instruction = task.get("instruction") or ""
        session_id = (session or {}).get("id") or task.get("session_id") or ""
        run_row = dict(remote_row)
        stored = self.db.get_remote_agent(run_row.get("name") or "")
        run_row["token"] = (stored or {}).get("token") or ""
        try:
            outcome = await remote_agent.run_turn(run_row, instruction, session_id,
                                                  time_limit_s=limit)
        except asyncio.CancelledError:
            if self._stopping:
                raise
            outcome = {"status": "cancelled", "result": None, "error": "本轮已取消",
                       "meta": {"remote_agent": {"name": remote_row.get("name") or "",
                                                 "url": remote_row.get("url") or "",
                                                 "protocol": remote_row.get("protocol") or "",
                                                 "remote_task_id": "", "context_id": session_id}}}
        except Exception as e:
            log.exception("remote A2A turn %s crashed", receipt)
            outcome = {"status": "failed", "result": None,
                       "error": f"远程 A2A 轮次异常：{type(e).__name__}", "meta": {}}
        status = outcome.get("status")
        if self._stopping and status == "cancelled":
            raise asyncio.CancelledError()
        meta = outcome.get("meta") if isinstance(outcome.get("meta"), dict) else {}
        if meta.get("remote_agent") is not None:
            self._merge_task_meta(receipt, meta)
        if session is not None:
            try:
                history = json.loads(session.get("messages") or "[]")
            except (TypeError, ValueError):
                history = []
            if not isinstance(history, list):
                history = []
            history.append({"role": "user", "content": instruction})
            if status == "succeeded":
                history.append({"role": "assistant", "content": outcome.get("result") or ""})
            self.db.update_session(session["id"], messages=json.dumps(history, ensure_ascii=False))
        if status == "succeeded":
            self._finish(receipt, "succeeded", result=outcome.get("result") or "", reopen_unread=False)
        elif status == "over_limit":
            self._finish(receipt, "over_limit", result=outcome.get("result"),
                         error=outcome.get("error"), reopen_unread=False)
        elif status == "cancelled":
            self._finish(receipt, "cancelled", error=outcome.get("error"), reopen_unread=False)
        else:
            self._finish(receipt, "failed", error=outcome.get("error") or "远程 A2A 轮次失败",
                         reopen_unread=False)

    async def _run_one(self, receipt: str, reopened: bool = False) -> None:
        task = self.db.get_task(receipt)
        if task is None:
            return
        if reopened:
            # Its background shells died with the previous end; a reopened
            # task starts with none (ADR 0126).
            await bgshell.kill_session(task["session_id"])
        limit = self._time_limit(task)
        # The time limit is soft (ADR 0103): once it has passed, the agent lets
        # the step in progress finish and wraps up. The hard stop is a backstop
        # for a step or a wrap-up that does not end; a compaction cannot wrap
        # up, so it is stopped at the limit itself.
        # Both limits count the time the turn ran, not the hours the computer
        # slept in between (runclock).
        grace = 0.0 if task["mode"] == "compact" else self._wrap_up_grace()
        clock = runclock.LimitClock() if limit > 0 else None
        if clock is not None:
            clock.event = asyncio.Event()
        since = runclock.now()
        session = self.db.get_session(task["session_id"])
        mode = task.get("mode") or "task"
        remote_row = (remote_agent.session_remote_agent(self.db, session)
                      if mode in ("chat", "compact") else None)
        if remote_row is not None:
            await self._run_remote_agent(receipt, task, session, remote_row, limit)
            return
        target_id = self._remote_target(task, session)
        if target_id:
            settings = load_settings(self.db)
            try:
                assembled = self.agent.agent_config(session, settings,
                                                    task.get("cwd") or (session or {}).get("cwd"), task)
            except agents.AgentError as e:
                self._finish(receipt, "failed", error=str(e), reopen_unread=False)
                return
            try:
                # The controller only polls while the remote node runs (ADR 0134):
                # it holds no execution slot, so a self dispatch on the same node
                # cannot starve itself of a concurrency slot (ADR 0135).
                self._unmetered.add(receipt)
                self._pump()
                try:
                    outcome = await computer_transport.run_remote_turn(
                        self, task, session, assembled, time_limit=limit, grace=grace)
                finally:
                    self._unmetered.discard(receipt)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("remote turn %s crashed", receipt)
                outcome = {"status": "failed", "result": None,
                           "error": f"电脑「{(session or {}).get('agent') or '电脑'}」派发异常：{type(e).__name__}: {e}"}
            status = outcome.get("status")
            # The local session history stays the single source of truth: only
            # the user message and the final reply are written back (ADR 0130 §4).
            if session is not None:
                try:
                    history = json.loads(session.get("messages") or "[]")
                except (TypeError, ValueError):
                    history = []
                if not isinstance(history, list):
                    history = []
                history.append({"role": "user", "content": task.get("instruction") or ""})
                if status in ("succeeded", "over_limit") and outcome.get("result"):
                    history.append({"role": "assistant", "content": outcome.get("result")})
                self.db.update_session(session["id"], messages=json.dumps(history, ensure_ascii=False))
            if status == "succeeded":
                self._finish(receipt, "succeeded", result=outcome.get("result") or "", reopen_unread=False)
            elif status == "over_limit":
                self._finish(receipt, "over_limit", result=outcome.get("result"),
                             error=outcome.get("error"), reopen_unread=False)
            elif status == "cancelled":
                self._finish(receipt, "cancelled", error=outcome.get("error"), reopen_unread=False)
            else:
                self._finish(receipt, "failed", error=outcome.get("error") or "remote turn failed",
                             reopen_unread=False)
            return
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and meta.get("computer_remote"):
            payload = meta.get("computer_payload") if isinstance(meta.get("computer_payload"), dict) else {}
            backend = str(payload.get("backend") or "mrouteagent")
            if backend != "mrouteagent":
                await self._run_computer_backend(receipt, task, meta, payload, backend, limit)
                return
        try:
            coro = self.agent.run(task, lambda type_, data: self.emit(receipt, type_, data),
                                  time_limit=limit, clock=clock, resume=reopened)
            if clock is not None:
                result = await self._wait_with_limit(coro, clock, limit + grace)
            else:
                result = await coro
        except asyncio.TimeoutError:
            if not self.db.one("SELECT 1 AS x FROM events WHERE task_id = ? AND type = 'over_limit' LIMIT 1",
                               (receipt,)):
                # not logged yet: it never reached its wrap-up
                self.agent.log_timeout_delivery(receipt, clock.ran() if clock else runclock.now() - since)
            reason = over_limit_reason("time", limit)
            if grace:
                reason += f" It did not wrap up within {grace:g} more seconds, so it was stopped."
            self._finish(receipt, "over_limit", error=reason)
        except OverLimit as e:
            self._finish(receipt, "over_limit", result=e.conclusion or None, error=e.reason)
        except TaskFailed as e:
            # the last model timing out counts as a timed-out wait
            self.agent.log_timeout_delivery(receipt, clock.ran() if clock else runclock.now() - since)
            self._finish(receipt, "failed", error=str(e))
        except asyncio.CancelledError:
            pass  # _on_runner_done records cancelled, or interrupted on shutdown
        except Exception as e:
            log.exception("task %s crashed", receipt)
            self._finish(receipt, "failed", error=f"Internal error: {type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
        else:
            self._finish(receipt, "succeeded", result=result)

    async def _run_computer_backend(self, receipt: str, task: dict, meta: dict, payload: dict,
                                    backend: str, limit: float) -> None:
        """Run a remote computer turn through a node-local CLI backend (ADR 0134)."""
        from . import computer_backends, computer_transport
        ws = meta.get("computer_workspace") if isinstance(meta.get("computer_workspace"), dict) else {}
        context = payload.get("context") if isinstance(payload.get("context"), list) else []
        agent_def = payload.get("agent") if isinstance(payload.get("agent"), dict) else {}
        spec = computer_backends.BackendSpec(
            backend=backend, cwd=str(ws.get("cwd") or task.get("cwd") or ""),
            inputs_dir=str(ws.get("inputs_dir") or ""), outputs_dir=str(ws.get("outputs_dir") or ""),
            instruction=task.get("instruction") or "", context=context,
            extra_system=str(payload.get("extra_system") or ""), agent_def=agent_def,
            deadline_s=limit if limit > 0 else None, task_id=receipt,
            model=str(payload.get("computer_model") or ""))

        def merge_meta(**updates) -> None:
            try:
                current = json.loads(self.db.get_task(receipt).get("meta") or "{}")
            except (TypeError, ValueError):
                current = {}
            if not isinstance(current, dict):
                current = {}
            current.update(updates)
            self.db.update_task(receipt, meta=json.dumps(current, ensure_ascii=False))

        try:
            res = await computer_backends.run(spec, computer_transport.BACKEND_PROCS)
        except asyncio.CancelledError:
            computer_backends.cancel(receipt, computer_transport.BACKEND_PROCS)
            merge_meta(computer_error_code="cancelled")
            self.emit(receipt, "status", {"status": "cancelled"})
            raise
        status = ("succeeded" if res.ok else
                  "over_limit" if res.error_code == "timeout" else
                  "cancelled" if res.error_code == "cancelled" else "failed")
        stats = {k: int(res.stats.get(k) or 0) for k in
                 ("rounds", "tool_calls", "prompt_tokens", "completion_tokens")}
        self.db.update_task(
            receipt, status=status, result=res.result if res.ok else None,
            error=res.error or None, finished_at=time.time(),
            rounds=stats["rounds"], tool_calls=stats["tool_calls"],
            prompt_tokens=stats["prompt_tokens"], completion_tokens=stats["completion_tokens"])
        merge_meta(computer_error_code="" if res.ok else res.error_code,
                   computer_stats=stats, computer_warnings=res.warnings,
                   computer_backend=backend)
        self.emit(receipt, "status", {"status": status})

    def _wrap_up_grace(self) -> float:
        """How long after its time limit a turn may still run before the hard
        stop: the longest a command may run, plus time for the wrap-up call."""
        try:
            longest = float(self.db.get_setting("command_timeout_max_s") or 0)
        except (TypeError, ValueError):
            longest = 0.0
        return max(0.0, longest) + WRAP_UP_GRACE_S

    def _time_limit(self, task: dict) -> float:
        """Seconds the task may run, 0 for no limit (ADR 0047). A task's own
        `timeout_s` comes first. A chat turn or compaction then follows its
        session's own limit, else the chat setting `chat_timeout_s`; every
        other AgentTask the setting `task_timeout_s`. A turn that selected an
        agent takes the agent's assembled limit instead, assembled for its
        position; none of the session's own single-turn limits apply then
        (ADR 0116). A remote computer task carries its deadline explicitly in
        meta.computer_deadline (None = unlimited), never the remote default."""
        try:
            meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict) and "computer_deadline" in meta:
            deadline = meta.get("computer_deadline")
            try:
                return float(deadline) if deadline not in (None, "") and float(deadline) > 0 else 0.0
            except (TypeError, ValueError):
                return 0.0
        if task.get("timeout_s"):
            return float(task["timeout_s"])
        session = self.db.get_session(task["session_id"])
        if task["mode"] in TURN_MODES:
            if session and (session.get("agent") or ""):
                limit = self.agent.agent_timeout(session, task.get("cwd") or session["cwd"], task)
                if limit is not None:  # an agent is selected: its limit, or the chat setting behind it
                    return limit
            own = session_options(session).get("timeout_s")
            return float(own if own is not None else self.db.get_setting("chat_timeout_s") or 0)
        if session and (task.get("agent") or (session.get("agent") or "")):
            limit = self.agent.agent_timeout(session, task.get("cwd") or session["cwd"], task)
            if limit is not None:  # the task-position agent's own limit
                return limit
        return float(self.db.get_setting("task_timeout_s") or 0)

    def _finish(self, receipt: str, status: str, result: str | None = None, error: str | None = None,
                *, reopen_unread: bool = True) -> None:
        task = self.db.get_task(receipt)
        if task is None:
            return
        clear_switch = getattr(self.agent, "clear_model_switch", None)
        if clear_switch is not None:
            clear_switch(receipt)
        if status == "cancelled":
            # Cancelling still ends at once: unread messages are dropped (ADR 0126).
            self.db.discard_queued_messages(receipt)
        # 结束时一并打上沟通标记（ADR 0063）：这时本轮用过的模型已全部记进 `models`。
        try:
            task_meta = json.loads(task.get("meta") or "{}")
        except (TypeError, ValueError):
            task_meta = {}
        is_remote_turn = isinstance(task_meta, dict) and bool(task_meta.get("remote_agent"))
        shared_files = None
        finished_at = time.time()
        detect = bool(status in FINAL_STATUSES and result and task.get("session_id")
                      and not is_remote_turn)
        try:
            has_loop = asyncio.get_running_loop() is not None
        except RuntimeError:
            has_loop = False
        if detect and not has_loop:
            from . import shared as _shared
            shared_files = _shared.detect_refs(_shared.shared_dir(self.db, task["session_id"]), result)
        self.db.update_task(receipt, status=status, result=result, error=error, finished_at=finished_at,
                            **({"exchange": 1} if is_exchange(task, status) else {}),
                            **({"shared_files": json.dumps(shared_files, ensure_ascii=False)}
                               if shared_files is not None else {}))
        # Recognition runs in a worker thread so a large shared directory never
        # blocks the event loop (spec §4.5); the write-back re-checks the task
        # is still in this final state before touching it. A remote A2A turn
        # leaves shared-file recognition to local turns (spec 0149 §5).
        if detect and has_loop:
            try:
                self._start_shared_detection(receipt, task["session_id"], result, status, finished_at)
            except Exception:
                log.exception("could not start shared detection for %s", receipt)
        # A task session is one turn: when it ends, the background shells it
        # started die with it (ADR 0026). A conversation keeps its shells for
        # the turns still to come.
        if task["mode"] not in TURN_MODES:
            bgshell.schedule_kill(task["session_id"])
        data = {"status": status}
        if error:
            data["error"] = error
        if result is not None and status in FINAL_STATUSES:
            # 终态 status 事件带 result（spec §4.6）：流式读接口 shared_links=1
            # 据此改写链接，面板也能直接看到结论。
            data["result"] = result
        if shared_files is not None:
            self.emit(receipt, "shared_files", {"files": shared_files})
        self.emit(receipt, "status", data)
        event = self._done.pop(receipt, None)
        if event:
            event.set()
        parent = self._parent_of.get(receipt)
        if parent:
            self.emit(parent, "subtask_finished", {"child": receipt, "status": status})
        for dependent in self._dependents.pop(receipt, ()):
            self._settle(dependent)  # starts it, or skips it when this task did not succeed
        self._settle_next_turn(task["session_id"])  # a message that waited behind this turn
        # A message that was sent while the task was still running but missed
        # its last check reopens it right away, still owned by its turn (ADR 0126).
        if reopen_unread and status != "cancelled" and self.db.count_queued_messages(receipt):
            current = self.db.get_task(receipt)
            if current is not None:
                self._reopen(current, self._parent_of.get(receipt))

    def _all_final(self, receipts: set[str]) -> bool:
        for receipt in receipts:
            task = self.db.get_task(receipt)
            if task is not None and task["status"] not in FINAL_STATUSES:
                return False
        return True

    # -- trace events --------------------------------------------------------
    def live_stream(self, receipt: str) -> dict[str, str] | None:
        """在跑轮当前已流出的文字（内容/思考），没有或为空时返回 None。"""
        cur = self._stream_text.get(receipt)
        if not cur or not (cur.get("content") or cur.get("reasoning")):
            return None
        return {"content": cur.get("content", ""), "reasoning": cur.get("reasoning", "")}

    def emit(self, receipt: str, type_: str, data: dict) -> None:
        if type_ == "delta":
            # Streamed text is for whoever is watching right now; the complete
            # message is stored when the model call ends. Generated conclusions use
            # stored events, never this transient stream (ADR 0101).
            kind = data.get("kind")
            if kind == "reset":
                self._stream_text.pop(receipt, None)
            elif kind in ("content", "reasoning"):
                text = data.get("text") or ""
                if text:
                    cur = self._stream_text.setdefault(receipt, {"content": "", "reasoning": ""})
                    cur[kind] += text
            self._publish({"id": None, "task_id": receipt, "ts": time.time(), "type": type_, "data": data})
            return
        if type_ == "llm_call" or (type_ == "status" and data.get("status") in FINAL_STATUSES):
            # 本轮调用完成（完整内容已随 llm_call 落库）或任务结束：不再补发流式尾巴。
            self._stream_text.pop(receipt, None)
        if self.db.get_task(receipt) is None:
            return  # its session was deleted while it was still winding down
        self._publish(self.db.add_event(receipt, type_, data))
        for listener in self.listeners:
            try:
                listener(receipt, type_, data)
            except Exception:
                log.exception("a trace listener failed on %s of %s", type_, receipt)
        if type_ == "status" and receipt in self._parent_of:
            # A task some turn started moved on: that turn's session shows it (ADR 0034).
            activity.changed(self._session(self._parent_of[receipt]))
        if type_ == "status":
            session_id = self._session(receipt)
            if session_id:
                self.db.update_session(session_id)  # bumps updated_at
                # 团队成员轮的动静也算群会话的活动（2026-12-27）：成员开跑/结束/排队时
                # 把群容器一起顶到会话列表前面（列表按 updated_at 倒序）。
                owner = self.db.one("SELECT team_id FROM sessions WHERE id = ?", (session_id,))
                if owner and owner["team_id"]:
                    self.db.update_session(owner["team_id"])

    def _session(self, receipt: str) -> str | None:
        if receipt not in self._session_of:
            task = self.db.get_task(receipt)
            if task is None:
                return None
            self._session_of[receipt] = task["session_id"]
        return self._session_of[receipt]

    def _publish(self, event: dict) -> None:
        event["session_id"] = self._session(event["task_id"])
        for key in (event["task_id"], event["session_id"], "*"):
            for q in self._subs.get(key, ()):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass  # a stalled panel connection must not block tasks

    def publish_client_notice(self, task_id: str, text: str) -> None:
        """Publish a transient assistant notice to live SSE subscribers only."""
        task = self.db.get_task(task_id) if task_id else None
        session_id = task["session_id"] if task else None
        event = {"id": None, "task_id": task_id or None, "session_id": session_id,
                 "ts": time.time(), "type": "assistant_notice", "data": {"text": text}}
        for key in (session_id, "*"):
            if not key:
                continue
            for q in self._subs.get(key, ()):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass

    def publish_queue_changed(self) -> None:
        """Transient assistant_queue event: the pending queue changed, so the
        assistant tab re-reads its badge and dialog (ADR 0081). The queue is
        in memory only, so like activity_changed there is nothing to replay."""
        event = {"id": None, "task_id": None, "session_id": None, "ts": time.time(),
                 "type": "assistant_queue", "data": {}}
        for q in self._subs.get("*", ()):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # a stalled panel connection must not block the assistant

    def activity_changed(self, session_id: str) -> None:
        """Tell whoever watches the session that its activity is different now
        (ADR 0034): an unstored event, like streamed text, that makes a client
        read the list again. Callable from any thread: panel handlers that are
        plain functions run outside the loop."""
        event = {"id": None, "task_id": None, "session_id": session_id, "ts": time.time(),
                 "type": "activity", "data": {}}

        def push() -> None:
            # The session's watchers only: the all-tasks stream is about tasks.
            for q in self._subs.get(session_id, ()):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(push)
            return
        push()

    def publish_team_message(self, group_id: str, row: dict) -> None:
        """A row just written to a group's timeline (ADR 0121, ticket 05): pushed
        to the group event stream, which subscribes to '*'. The event carries the
        row's id, so a replay and the live copy of the same row deduplicate on
        the client. Callable from any thread like `activity_changed` (the send
        handler runs in a thread pool).

        A deletion marker (ADR 0129) is not a stored row, so its transport-level
        `id` is None: the client's `after` cursor is already at or past the
        deleted row id, and an event carrying that id would be dropped as seen."""
        event = {"id": None if row.get("deleted") else row["id"],
                 "task_id": row.get("task_id") or None, "session_id": group_id,
                 "ts": time.time(), "type": "team_message", "data": row}

        def push() -> None:
            for q in self._subs.get("*", ()):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:
                    pass  # a stalled panel connection must not block the group

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is not None and not self._loop.is_closed():
                self._loop.call_soon_threadsafe(push)
            return
        push()

    def subscribe(self, key: str) -> asyncio.Queue:
        """Subscribe to one task's events, or to every task's with key '*'."""
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self._subs.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, key: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(key)
        if subs:
            subs.discard(q)
            if not subs:
                del self._subs[key]
