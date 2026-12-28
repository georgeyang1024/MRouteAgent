#!/usr/bin/env python3
"""钉钉消息转办助手：mrouteagent 的配套脚本，把钉钉里超时未回复的消息交给值守处理。

定时查看当前登录钉钉账号（`dws` 命令行的登录身份）收到的消息：别人发来的单聊消息、
群里 @我 的消息，超过一段时间（默认 30 分钟）我还没在那个会话里回复的，作为一条
值守指令交给 mrouteagent（POST /api/assistants/webhook），这叫「消息接管」。打开「接管后回复已转交」
开关（默认关）时，mrouteagent 接受后脚本先用当前账号通过 dws 回对方一句「消息接管自动回复」，再由值守处理；
值守不需要配任何巡检内容，只要总开关开着。

不带参数运行进设置界面：改配置（mrouteagent 地址、访问令牌、未回复多久算超时等）、
开始循环检测、停止循环。配置存在 ~/.mrouteagent/dingtalk-delegate/config.json。
带 --run / --once 时不进界面，直接按存好的配置跑。

脚本只发送一种钉钉消息：转交成功后的消息接管自动回复，而且只在打开了「接管后回复已转交」开关时才发；
其余钉钉命令都是读取。只用标准库，
Python 3.9+。用法见同目录的 dingtalk_delegate.md。

消息原文和发送人姓名只留在内存里：要转交前按消息 ID 现查一次，查到直接拼进给值守的指令；
状态文件、小时缓存和日志里都只有消息 ID、时间、发送人 ID 和几个判断用的标记。

「已回复」的口径：那条消息之后，我在同一个会话里发过任何一条消息，或者我给那条消息
贴过表情。已读不算回复。对方撤回的消息不算未回复。只处理带文字的消息：对方发来的表情、
纯图片、纯语音、纯视频、文件这类不带文字的消息不算未回复，不转交。日程邀请（钉钉的日程卡片）
我已经在日历上接受、拒绝或暂定的，也算回过了，不转交。

消息接管自动回复只在值守可受理时发：mrouteagent 回复 `in_window: false`（不在巡检时间范围、指令进了未处理队列、
条件满足后才处理）时，指令照样算已转交，但不回对方「已转交给 AI 助手处理，稍后回复你」。

给值守的指令按「指令提示词」模板拼，变量写成 {小写英文}，设置界面里按 p 改
（默认模板见本文件 DEFAULT_TEMPLATE）。默认要求值守先自己处理、回答，要本人拍板的事、办不了或拿不准的，
用指令里给的 dws 命令给本人建一条钉钉待办；建待办、发回复都是值守做，脚本自己仍只发上面那一种消息。
"""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger("dingtalk_delegate")

DWS_TIME = "%Y-%m-%d %H:%M:%S"
OVERLAP_S = 180          # 每次多往回拉一段：消息搜索的索引有延迟，重复的按消息 ID 去掉
HOUR_S = 3600            # 按整点小时缓存消息：已经过完的一小时只向钉钉拉一次，之后从磁盘读
SETTLE_S = OVERLAP_S     # 过完 3 分钟才算「这一小时过完了」：给消息搜索的索引留出追赶的时间
PAGE_LIMIT = 50
MAX_PAGES = 200          # 一次检查最多翻这么多页，防止游标出问题时死循环
EXCERPT_MAX = 500        # 指令里每条消息摘录最多多长；总长放不下时按 fit_excerpts 再压短
LISTED_MAX = 10           # 指令里最多列几条消息，其余只给条数
EXTRA_LISTED_MAX = 5      # extra 保持原来的消息 ID 上限
TEXT_MAX = 5000           # 本脚本给指令正文留的上限（字符），比服务端能收的更保守；拼的时候就控制在内，结尾的命令不会被截掉
EXTRA_MAX = 2000          # 本脚本给 extra 留的上限（序列化后的字符数），比服务端能收的更保守
FIELD_MAX = 100           # extra 里每个 ID、群名最多留多少字；指令正文里的群名也按它截
SOURCE_NAME = "钉钉消息转办助手"


class DwsError(Exception):
    """dws 命令失败，或返回的不是成功结果。"""


# -- 钉钉一侧 ---------------------------------------------------------------
class Dws:
    """经 dws 命令行读钉钉，只发送转交后的消息接管自动回复。"""

    def __init__(self, exe: str = "dws", profile: str = "", timeout_s: int = 120):
        self.exe = exe
        resolved = shutil.which(exe)
        if resolved:
            self.path = str(Path(resolved).resolve())
        elif Path(exe).is_file():
            self.path = str(Path(exe).resolve())
        else:
            self.path = exe
        self.profile = profile
        self.timeout_s = timeout_s

    def run(self, *args: str) -> dict:
        cmd = [self.exe]
        if self.profile:
            cmd += ["--profile", self.profile]
        cmd += [*args, "--format", "json"]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=self.timeout_s, stdin=subprocess.DEVNULL)
        except FileNotFoundError as e:
            raise DwsError(f"找不到 dws 命令（{self.exe}）：先安装并登录 dws，或用 --dws 指定路径") from e
        except subprocess.TimeoutExpired as e:
            raise DwsError(f"dws {' '.join(args[:3])} 超过 {self.timeout_s} 秒没有返回") from e
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace").strip()
        start = out.find("{")  # 升级提示之类的杂项在 stderr；这里只防 stdout 前面多出一行
        try:
            data = json.loads(out[start:]) if start >= 0 else None
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            # 不回抄 stdout：里面可能是钉钉的消息内容
            detail = err[:300] if err else f"输出不是 JSON（{len(proc.stdout)} 字节）"
            raise DwsError(f"dws {' '.join(args[:3])} 没有返回 JSON（退出码 {proc.returncode}）：{detail}")
        # 有的命令把布尔值写成字符串（"True" / "False"）
        if str(data.get("success")).lower() == "false" or str(data.get("errorCode") or "None") not in ("None", "null"):
            hint = data.get("friendly_hint") or data.get("errorMsg") or data.get("message") or err
            raise DwsError(f"dws {' '.join(args[:3])} 失败：{str(hint)[:300]}")
        return data

    def reply(self, conversation_id: str, ref_message_id: str, ref_sender_id: str, text: str, uuid: str = "") -> dict:
        args = ["chat", "message", "reply", "--conversation-id", conversation_id,
                "--ref-msg-id", ref_message_id, "--ref-sender", ref_sender_id, "--text", text]
        if uuid:
            args += ["--uuid", uuid]
        return self.run(*args)

    def messages_by_ids(self, ids: list[str]) -> dict[str, dict]:
        """按消息 ID 再查一遍现在的样子：{消息 ID: 消息}。查不到的不在结果里（被撤回、删掉了）。"""
        found: dict[str, dict] = {}
        for i in range(0, len(ids), 50):  # 一次最多 50 条
            data = self.run("chat", "message", "list-by-ids", "--msg-ids", ",".join(ids[i:i + 50]))
            for m in (data.get("result") or {}).get("messages") or []:
                if message_id(m):
                    found[message_id(m)] = m
        return found

    def my_response(self, event_id: str) -> str:
        """我对这个日程的响应：accepted、declined、tentative、needsAction；日程已取消时是 cancelled，
        我是组织者时是 organizer；参会人里找不到我时为空。只读。"""
        result = self.run("calendar", "event", "get", "--id", event_id).get("result") or {}
        if str(result.get("status") or "").lower() == "cancelled":
            return "cancelled"
        if str((result.get("organizer") or {}).get("self")).lower() == "true":
            return "organizer"
        for attendee in result.get("attendees") or []:
            if isinstance(attendee, dict) and str(attendee.get("self")).lower() == "true":
                return str(attendee.get("responseStatus") or "")
        return ""

    def self_identity(self) -> dict:
        """当前登录人：用来认出「我发的消息」。"""
        data = self.run("contact", "user", "get-self")
        return collect_identity(data)

    def _pages(self, args: list[str]):
        cursor = "0"
        for _ in range(MAX_PAGES):
            data = self.run(*args, "--limit", str(PAGE_LIMIT), "--cursor", cursor)
            result = data.get("result") or {}
            for conversation in result.get("conversationMessagesList") or []:
                for message in conversation.get("messages") or []:
                    # 会话一级也带着会话 ID、标题、是否单聊；消息里缺的从这里补
                    message.setdefault("openConversationId", conversation.get("openConversationId"))
                    message.setdefault("conversationTitle", conversation.get("title"))
                    message.setdefault("singleChat", conversation.get("singleChat"))
                    yield message
            cursor = str(result.get("nextCursor") or "")
            if not result.get("hasMore") or not cursor:
                return
        log.warning("翻了 %d 页还没到头，这一次先处理已经拿到的", MAX_PAGES)

    def all_messages(self, start: float, end: float) -> list[dict]:
        """时间范围内我所有会话的消息（含我自己发的）。"""
        return [m for m in self._pages(["chat", "message", "list-all", "--start", fmt_time(start),
                                        "--end", fmt_time(end)])]

    def mention_ids(self, start: float, end: float) -> set[str]:
        """时间范围内 @我 的消息的 ID。"""
        return {message_id(m) for m in self._pages(["chat", "message", "list-mentions", "--start", fmt_time(start),
                                                    "--end", fmt_time(end)])} - {""}


def collect_identity(data) -> dict:
    """从 get-self 的返回里取出能认人的字段。返回结构各版本不一样，按键名在整棵树里找。"""
    ids: set[str] = set()
    names: set[str] = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                low = key.lower()
                if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                    if low in ("userid", "user_id", "opendingtalkid", "open_dingtalk_id", "unionid", "union_id",
                               "staffid", "staff_id", "dingtalkid"):
                        ids.add(str(value).strip())
                    elif low in ("name", "username", "nick", "nickname", "orgusername"):
                        names.add(str(value).strip())
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return {"ids": sorted(ids), "names": sorted(names)}


def fmt_time(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime(DWS_TIME)


def parse_time(value) -> float | None:
    """消息的 createTime：'2026-12-03 20:08:39'（本机时区），也认毫秒时间戳。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value / 1000 if value > 1e11 else float(value)
    text = str(value or "").strip()
    if text.isdigit():
        n = int(text)
        return n / 1000 if n > 1e11 else float(n)
    for pattern in (DWS_TIME, "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text[:19], pattern).timestamp()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def message_id(m: dict) -> str:
    return str(m.get("openMessageId") or m.get("messageId") or "")


def conversation_id(m: dict) -> str:
    return str(m.get("openConversationId") or m.get("conversationId") or "")


def is_self(m: dict, me: dict) -> bool:
    sender_ids = {str(m.get(k) or "") for k in ("senderId", "senderOpenDingTalkId", "senderUserId", "senderStaffId")}
    sender_ids.discard("")
    if sender_ids & set(me.get("ids") or []):
        return True
    # 只有 get-self 给的 ID 和消息里的 ID 对不上号时才退到按名字认（--self-name 也走这里）
    return bool(me.get("by_name")) and str(m.get("sender") or "") in set(me.get("names") or [])


def reacted_by_me(m: dict, me: dict) -> bool:
    """我给这条消息贴过表情（表情回应里只有名字，按名字认）。贴了表情就算回过了。"""
    names = set(me.get("names") or [])
    groups = list(m.get("emotionReplyList") or [])
    reactions = m.get("reactions")
    if isinstance(reactions, dict):
        groups += list(reactions.get("details") or [])
    return any(names & {str(u) for u in (g.get("replyUsers") or [])} for g in groups if isinstance(g, dict))


RECALL_MARKS = ("撤回了一条消息", "消息已撤回", "已被撤回")


def is_recalled(m: dict) -> bool:
    """这条消息被撤回了。列表里撤回的消息一般直接查不到；万一还在，按标记认。"""
    for key in ("recalled", "isRecalled", "isRecall", "recall"):
        if str(m.get(key)).lower() == "true":
            return True
    if "recall" in str(m.get("flowStatus") or "").lower() or "recall" in str(m.get("msgType") or "").lower():
        return True
    text = str(m.get("text") or m.get("content") or "").strip()
    return len(text) < 40 and any(mark in text for mark in RECALL_MARKS)


# 不带文字的消息类型：表情、图片、语音、视频、文件。dws 各版本放类型的字段名不一样，几个常见的都认；
# 图文混排（richText）、Markdown、卡片不在这里，按正文有没有字判断
MEDIA_TYPES = frozenset({"picture", "image", "photo", "pic", "audio", "voice", "video", "file",
                         "sticker", "emotion", "emoji", "face", "gif"})
TYPE_KEYS = ("msgType", "msgtype", "messageType", "contentType")
# 正文里的方括号短词：钉钉的表情代码（[微笑]、[OK]）和非文字消息的占位（[图片]、[语音]、[动画表情]）
PLACEHOLDER = re.compile(r"\[[^\[\]\s]{1,8}\]")
# dws 给图片、自定义表情的正文：「[图片消息](mediaId=$iwEc…)」，整段都不是字
MEDIA_LINK = re.compile(r"\[[^\[\]]{1,12}\]\((?:mediaId|fileId|resourceId)=[^)]*\)")
# 带着素材（resources）的文件、视频、语音消息，正文是「[文件] 文件名 file」这种，文件名不算字
MEDIA_LINE = re.compile(r"^\s*\[(?:文件|视频|语音|音频)[^\[\]]{0,4}\]")
# 去掉以后不算「字」的字符类别：emoji 与其他符号、肤色修饰、零宽连接与变体选择符、组合记号、控制和私用区字符
NOT_WORD_CATEGORIES = frozenset({"So", "Sk", "Cf", "Mn", "Me", "Cc", "Co"})


def message_text(m: dict) -> str:
    """消息的文字部分：一般在 text；个别命令放在 content，可能是字符串，也可能是带 text 的对象。"""
    for value in (m.get("text"), m.get("content")):
        if isinstance(value, dict):
            value = value.get("text") or value.get("content")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def has_words(text: str) -> bool:
    """去掉表情代码、非文字占位和 emoji 以后还剩下字。只剩标点的（如一个「？」）仍算有字：那也是在问话。"""
    rest = PLACEHOLDER.sub("", text)
    return any(not ch.isspace() and unicodedata.category(ch) not in NOT_WORD_CATEGORIES for ch in rest)


def is_textless(m: dict) -> bool:
    """不带文字的消息：表情、纯图片、纯语音、纯视频、文件等，只处理带文字的消息，这类不转交。
    按 dws 实际的返回认（2026-12 的 dws v1.0.69 没有消息类型字段）：自定义表情带 isEmotion: true；
    图片的正文是「[图片消息](mediaId=…)」；文件带着 resources（resourceType 是 file），正文是
    「[文件] 文件名 file」。另外也认消息类型字段（别的版本可能有）。其余的看正文：去掉 [微笑] 这类
    表情代码、[图片] 这类占位、图片链接和 emoji 以后一个字都不剩的也算。"""
    if str(m.get("isEmotion")).lower() == "true":
        return True
    kind = next((str(m.get(k)).strip().lower() for k in TYPE_KEYS if m.get(k)), "")
    if kind in MEDIA_TYPES:
        return True
    text = MEDIA_LINK.sub("", message_text(m))
    resources = m.get("resources") if isinstance(m.get("resources"), list) else []
    media = any(isinstance(r, dict) and str(r.get("resourceType") or "").lower() in MEDIA_TYPES for r in resources)
    if media and MEDIA_LINE.match(text):
        return True
    return not has_words(text)


# 钉钉日程邀请卡片的正文：「日程：…\n时间：…\n地点：…\n入会：…\n详情：…\n日程ID：<id>」
EVENT_ID = re.compile(r"日程ID[：:]\s*([A-Za-z0-9+/=_-]{8,})")
# 我在日历上已经给过答复的日程邀请不用再回：键是 my_response 的返回，值是日志里写的不转交原因
RESPONDED = {"accepted": "是日程邀请，已在日历上接受", "declined": "是日程邀请，已在日历上拒绝",
             "tentative": "是日程邀请，已在日历上暂定", "organizer": "是我自己发起的日程", "cancelled": "是已取消的日程"}


def meeting_event_id(m: dict) -> str:
    """这条消息是钉钉日程邀请时，取正文里的日程 ID（可直接给 dws calendar event get --id 用）；不是时为空。"""
    found = EVENT_ID.search(message_text(m))
    return found.group(1) if found else ""


def is_single(m: dict) -> bool:
    value = m.get("singleChat")
    return value.strip().lower() == "true" if isinstance(value, str) else bool(value)


def is_robot(m: dict) -> bool:
    return str(m.get("sendType") or "").lower() in ("robot", "bot")


def slim(m: dict, me: dict) -> dict:
    """只留判断和转交所需的字段：消息原文、发送人姓名、引用消息、素材等一概不进缓存。
    是不是我发的、我贴没贴表情、撤回没有、带不带文字，都趁原文还在的时候算成布尔值带下去。"""
    single = is_single(m)
    kept = {"openMessageId": message_id(m), "openConversationId": conversation_id(m),
            "createTime": m.get("createTime"), "senderId": str(m.get("senderId") or ""),
            "senderOpenDingTalkId": str(m.get("senderOpenDingTalkId") or ""),
            "sendType": str(m.get("sendType") or ""), "singleChat": single}
    if not single:
        kept["conversationTitle"] = str(m.get("conversationTitle") or "")  # 单聊的标题就是对方姓名，不留
    kept["fromMe"] = is_self(m, me)
    kept["reactedByMe"] = reacted_by_me(m, me)
    kept["recalled"] = is_recalled(m)
    kept["textless"] = is_textless(m)
    return kept


# -- 状态 -------------------------------------------------------------------
def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict) or state.get("version") != 1:
        state = {}
    state.setdefault("version", 1)
    state.setdefault("fetched_until", 0)
    state.setdefault("conversations", {})  # 会话 ID -> {title（只群聊有）, single, waiting: [在等回复的消息：id、at、sender_id、robot、reported]}
    # 上一次存的消息原文和姓名（更早的版本存的）在这里清掉，下一次保存就是干净的
    conversations = state["conversations"]
    if isinstance(conversations, dict):
        for conv in conversations.values():
            if not isinstance(conv, dict):
                continue
            if conv.get("single"):
                conv["title"] = ""
            for w in conv.get("waiting") or []:
                if isinstance(w, dict):
                    w.pop("text", None)
                    w.pop("sender", None)
    return state


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def hour_start(ts: float) -> float:
    """包含 ts 的那个整点小时的开始时刻 h0（本机时区）。"""
    return datetime.fromtimestamp(ts).replace(minute=0, second=0, microsecond=0).timestamp()


def hour_end(h0: float) -> float:
    """整点小时 h0 的结束时刻（= 下一小时的开始）。按日历加一小时，换夏令时的那天也对。"""
    return (datetime.fromtimestamp(h0) + timedelta(hours=1)).timestamp()


class MessageCache:
    """已经过完的小时的消息缓存：状态文件旁边的 cache 目录里一小时一个 JSON 文件。
    里面只有消息 ID、会话 ID、时间、发送人 ID、群名和几个判断用的标记，没有消息原文
    和姓名；和状态文件一样，只放在本人的用户目录下。"""

    # 1 版存的是完整的钉钉消息，带着原文和姓名；2 版没有「不带文字」（textless）标记，3 版的标记还认不出
    # dws 实际给的图片（「[图片消息](mediaId=…)」）和文件，读进来会把它们当成待回复的消息。
    # 这几版都由 purge_old_versions 清掉，那几个小时下一次重新向钉钉拉
    VERSION = 4

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    def path(self, h0: float) -> Path:
        return self.directory / (datetime.fromtimestamp(h0).strftime("%Y%m%d-%H") + ".json")

    def load(self, h0: float) -> tuple[list[dict], set[str]] | None:
        """这一小时的缓存 (消息, @我 的消息 ID)；文件没了、读不了、不是 JSON、版本或形状不对都当没有。"""
        try:
            data = json.loads(self.path(h0).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("version") != self.VERSION:
            return None
        messages, mentions = data.get("messages"), data.get("mentions")
        if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
            return None
        if not isinstance(mentions, list) or not all(isinstance(x, str) for x in mentions):
            return None
        return messages, set(mentions)

    def save(self, h0: float, messages: list[dict], mentions: set[str]) -> None:
        """写这一小时的缓存：先写临时文件再改名放到位；写不进去只记日志，不影响这一次检查。"""
        body = json.dumps({"version": self.VERSION, "hour": fmt_time(h0), "fetched_at": time.time(),
                           "messages": messages, "mentions": sorted(mentions)}, ensure_ascii=False)
        path = self.path(h0)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(body, encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)  # 里面没有消息原文，但仍是你自己的消息记录；Windows 上不起作用，靠用户目录自己的权限
            except OSError:
                pass
            os.replace(tmp, path)
        except OSError as e:
            log.warning("小时缓存写失败（%s）：%s", path.name, e)

    def purge_old_versions(self) -> int:
        """删掉这个目录里读不出 JSON、或不是当前版本的 .json（旧版本里存过消息原文），返回删了几个。
        文件名认不出的、不是 .json 的不算。"""
        removed = 0
        try:
            entries = list(self.directory.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            try:
                data = json.loads(entry.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and data.get("version") == self.VERSION:
                continue
            try:
                entry.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    def prune(self, keep_after: float) -> int:
        """删掉「这一小时在 keep_after 之前就结束了」的缓存文件，返回删了几个；文件名认不出的不动。"""
        removed = 0
        try:
            entries = list(self.directory.iterdir())
        except OSError:
            return 0
        for entry in entries:
            if not entry.name.endswith(".json"):
                continue
            try:
                h0 = datetime.strptime(entry.name[:-5], "%Y%m%d-%H").timestamp()
            except ValueError:
                continue
            if h0 + HOUR_S < keep_after:
                try:
                    entry.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed


def acquire_lock(path: Path):
    file = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        file = path.open("a+")
        if os.name == "nt":
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return file
    except OSError:
        if file is not None:
            file.close()
        return None


def absorb(state: dict, messages: list[dict], mentions: set[str], me: dict, include_robots: bool) -> None:
    """把新拉到的消息并进状态：别人发来的带文字的单聊消息、@我 的消息记为「在等回复」；
    我在某个会话里发了消息（发个表情、图片也算），就把那之前在等的全部勾掉。
    进来的消息可以是原样的，也可以是 slim 过的（collect 给的是 slim 过的：那几个标记
    已经算好在里面）。在等回复的条目只记消息 ID、时间、发送人 ID，不记原文和姓名；
    会话标题只有群聊才留，单聊的标题是对方姓名。"""
    rows = []
    for m in messages:
        at, mid, cid = parse_time(m.get("createTime")), message_id(m), conversation_id(m)
        if at is None or not mid or not cid:
            continue
        rows.append((at, mid, cid, m))
    rows.sort(key=lambda r: r[0])
    conversations = state["conversations"]
    for at, mid, cid, m in rows:
        conv = conversations.get(cid)
        single = is_single(m)
        from_me = m["fromMe"] if "fromMe" in m else is_self(m, me)
        if from_me:
            if conv:
                conv["waiting"] = [w for w in conv["waiting"] if w["at"] > at]
                conv["replied_at"] = max(at, conv.get("replied_at", 0))
            else:
                conversations[cid] = {"title": "" if single else str(m.get("conversationTitle") or ""),
                                      "single": single, "waiting": [], "replied_at": at}
            continue
        if not single and mid not in mentions:
            continue
        if is_robot(m) and not include_robots:
            continue
        reacted = m["reactedByMe"] if "reactedByMe" in m else reacted_by_me(m, me)
        recalled = m["recalled"] if "recalled" in m else is_recalled(m)
        # slim 过却没有这个标记的（不该出现：旧缓存已按版本清掉）原文已经不在，判断不了，
        # 先记下，转交前的 recheck 拿到原文再筛
        textless = m["textless"] if "textless" in m else ("fromMe" not in m and is_textless(m))
        if reacted or recalled or textless:
            continue  # 我贴过表情的算回过了；撤回的不用回；表情、图片、语音、视频这类不带文字的不处理
        if conv is None:
            conv = conversations[cid] = {"title": "", "single": single, "waiting": [], "replied_at": 0}
        conv["title"] = "" if single else str(m.get("conversationTitle") or conv.get("title") or "")
        conv["single"] = single
        if at <= conv.get("replied_at", 0) or any(w["id"] == mid for w in conv["waiting"]):
            continue  # 已经回过，或上一次重叠拉取时记过
        conv["waiting"].append({"id": mid, "at": at,
                                "sender_id": str(m.get("senderId") or m.get("senderOpenDingTalkId") or ""),
                                "robot": is_robot(m), "reported": False})


def prune(state: dict, now: float, keep_s: float) -> None:
    """丢掉太久以前的：等了这么久的不再提醒，已回复的会话记录也不用留。"""
    for cid in list(state["conversations"]):
        conv = state["conversations"][cid]
        conv["waiting"] = [w for w in conv["waiting"] if now - w["at"] <= keep_s]
        if not conv["waiting"] and now - conv.get("replied_at", 0) > keep_s:
            del state["conversations"][cid]


def label(cid: str, conv: dict) -> str:
    """日志里提到一个会话时用的名字：只有会话类型和会话 ID 的尾巴，不写群名，也不写人名。"""
    return ("单聊" if conv.get("single") else "群聊") + "#" + str(cid)[-6:]


def meeting_answers(dws, late: list[dict], fresh: dict[str, dict]) -> dict[str, str | None]:
    """在等回复的消息里的日程邀请，按消息 ID 给出不转交的原因：我已经在日历上接受、拒绝、暂定的，
    我自己发起的，已取消的。查日程失败的给 None：这一条这一轮先不转交，留着下一轮再查，同一个会话里
    别的消息照常转交。还没响应（needsAction）的不在结果里，照常转交。同一个日程一轮只查一次。"""
    out: dict[str, str | None] = {}
    seen: dict[str, str | None] = {}
    for w in late:
        m = fresh.get(w["id"])
        event_id = meeting_event_id(m) if m is not None else ""
        if not event_id:
            continue
        if event_id not in seen:
            try:
                seen[event_id] = RESPONDED.get(dws.my_response(event_id), "")
            except DwsError as e:
                log.warning("查不到日程邀请的响应状态，这一条这一轮先不转交：%s", e)
                seen[event_id] = None
        if seen[event_id] != "":
            out[w["id"]] = seen[event_id]
    return out


def recheck(conv: dict, late: list[dict], fresh: dict[str, dict], me: dict, cid: str,
            meetings: dict[str, str | None] | None = None) -> list[dict]:
    """转交前按现在的样子再筛一遍：已经撤回的（查不到了）、我后来贴了表情的、不带文字的
    （升级前就记进状态文件的表情、图片等）、我已经在日历上答复过的日程邀请（meetings，见
    meeting_answers），从在等回复的里面去掉。返回还需要转交的。"""
    meetings = meetings or {}
    keep = []
    for w in late:
        m = fresh.get(w["id"])
        if m is None or is_recalled(m):
            why = "已撤回"
        elif reacted_by_me(m, me):
            why = "已用表情回应"
        elif is_textless(m):
            why = "不带文字（表情、图片、语音、视频等）"
        elif w["id"] in meetings:
            why = meetings[w["id"]]
            if why is None:
                continue  # 日程没查成：这一轮不转交它，也不从等待里去掉，下一轮再查
        else:
            keep.append(w)
            continue
        conv["waiting"] = [x for x in conv["waiting"] if x["id"] != w["id"]]
        log.info("不再转交：%s 在 %s 发的一条消息%s", label(cid, conv), datetime.fromtimestamp(w["at"]).strftime("%m-%d %H:%M"), why)
    return keep


def overdue(state: dict, now: float, threshold_s: float) -> list[tuple[str, dict, list[dict]]]:
    """每个会话里等回复超过时限、还没报过的消息。一个会话一组。"""
    out = []
    for cid, conv in state["conversations"].items():
        late = [w for w in conv["waiting"] if not w["reported"] and now - w["at"] >= threshold_s]
        if late:
            out.append((cid, conv, sorted(late, key=lambda w: w["at"])))
    return sorted(out, key=lambda item: item[2][0]["at"])


# -- 指令 -------------------------------------------------------------------
def wants_ack(late: list[dict], ack_text: str, ack_robots: bool) -> bool:
    return bool(ack_text) and (ack_robots or any(not w.get("robot") for w in late))


def fit_excerpts(texts: list[str], room: int) -> list[int]:
    """每条摘录能留多长：每条最多 EXCERPT_MAX，加起来不超过 room。先满足短的，
    短的用不完的份额让给长的，所以只有长消息会被压短。"""
    caps = [0] * len(texts)
    left = max(room, 0)
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    for k, i in enumerate(order):
        caps[i] = min(len(texts[i]), EXCERPT_MAX, left // (len(texts) - k))
        left -= caps[i]
    return caps


# 指令提示词模板：变量写成 {小写英文}。DEFAULT_TEMPLATE、TEMPLATE_VARIABLES 和下面的校验、
# 渲染都定义在本文件里；改默认模板时同步更新使用说明。
DEFAULT_TEMPLATE = """钉钉消息转办：下面的钉钉消息是发给「{me}」的，已经超过 {threshold_min} 分钟没有回复（最早的一条等了 {waited_min} 分钟）。请你代他处理并回复对方。
{conversation}
未回复的消息（共 {message_count} 条，按时间先后）：
{messages}
处理要求：
1. 先弄清对方要什么：需要时用下面的命令读这个会话更早的消息，或查你能查到的资料。
2. 先自己尝试处理、回答：能查到、能答复的直接答复，不要编造。
3. 不能替他做决定的事（要他拍板、表态、答应时间或资源、审批的），以及你办不了、拿不准的，不要替他答应或拒绝：回复对方已记下、会转给本人处理，并用下面的命令给他建一条钉钉待办，标题写清是谁、在哪个会话、要他决定或处理什么；对方提了时限就加 --at 截止时间（ISO8601 带时区，如 2026-12-31T18:00:00+08:00）。一件事只建一条，你已经答复完的不用建。
4. 回复用中文，简短、礼貌，开头说明是 AI 助手代为回复。
5. 发送人标了「机器人」时，除非消息明确要求答复，否则不要回复。
6. 只往这个会话发消息，不要发到别处；回复一条即可，不要刷屏。
7. {ack_rule}
发送回复用这条命令（以他本人的钉钉身份发出，引用最后一条未回复的消息）：
{reply_command}
给他建钉钉待办用这条命令（以他本人的身份建，只建给他自己）：
{todo_command}
读这个会话更早的消息：
{read_command}
处理完后，用一两句话说明你回了什么、建了什么待办、还有什么需要本人跟进。"""

# 设置界面里列出的变量，顺序就是显示顺序
TEMPLATE_VARIABLES: list[tuple[str, str]] = [
    ("me", "本人在钉钉上的名字"),
    ("threshold_min", "未回复多久算超时（分钟）"),
    ("waited_min", "最早一条已经等了多少分钟"),
    ("conversation", "会话说明一整行：单聊写对方名字、openDingTalkId、会话 ID；群聊写群名、openConversationId 和「这些消息 @了他」"),
    ("chat_type", "「单聊」或「群聊」"),
    ("conversation_id", "会话 ID"),
    ("title", "群名，单聊为空"),
    ("senders", "发送人名字，「、」分隔，最多列 3 个"),
    ("message_count", "未回复消息的条数"),
    ("messages", "消息摘录，一条一行，最多列 10 条，其余只给条数"),
    ("ack_rule", "消息接管自动回复的说明；「接管后回复已转交」关着时为空"),
    ("reply_command", "以本人身份发回复的 dws 命令"),
    ("read_command", "读这个会话更早消息的 dws 命令"),
    ("todo_command", "给本人建一条钉钉待办的 dws 命令（以本人身份建，只建给他自己；带 --yes，不等人确认）"),
    ("now", "现在的时间（年-月-日 时:分）"),
]
TEMPLATE_MAX = 3000                      # 模板最长多少字，给消息摘录留出空间
REQUIRED_VARIABLES = ("messages", "reply_command")
_VAR_RE = re.compile(r"\{([a-z_]+)\}")
_EMPTY_LINE_RE = re.compile(r"^\s*(?:\d+[.、．)]|[-*•])?\s*$")  # 只剩空白或序号、项目符号的行
_MESSAGES_MARK = "\x00messages\x00"       # 渲染时先占住 {messages} 的位置，等算出摘录长度再换成摘录


def check_template(text: str) -> list[str]:
    """模板有什么问题，一条一句中文；空列表表示可以用。只认 {小写英文} 形状的变量，其他花括号不管。"""
    text = str(text or "")
    known = {name for name, _ in TEMPLATE_VARIABLES}
    errors = [f"缺少必需的变量 {{{name}}}" for name in REQUIRED_VARIABLES if "{" + name + "}" not in text]
    unknown = list(dict.fromkeys(n for n in _VAR_RE.findall(text) if n not in known))
    if unknown:
        errors.append("不认识的变量 " + "、".join("{" + n + "}" for n in unknown))
    if len(text) > TEMPLATE_MAX:
        errors.append(f"太长：{len(text)} 字，最多 {TEMPLATE_MAX} 字")
    return errors


def _render_template(template: str, values: dict[str, str]) -> str:
    """只替换认识的 {变量}；一行里有变量、替换后空了或只剩序号的整行去掉。"""
    out = []
    for line in template.split("\n"):
        used = []

        def sub(m):
            if m.group(1) in values:
                used.append(m.group(1))
                return values[m.group(1)]
            return m.group(0)
        rendered = _VAR_RE.sub(sub, line)
        if used and _EMPTY_LINE_RE.match(rendered):
            continue
        out.append(rendered)
    return "\n".join(out)


def build_instruction(cid: str, conv: dict, late: list[dict], now: float, threshold_min: int,
                      priority: int, me_name: str, dws_path: str, ack_text: str, template: str = "") -> dict:
    """拼一条值守指令：正文不超过 TEXT_MAX、extra 不超过 EXTRA_MAX（本脚本自留的上限）。
    template 是指令提示词模板（空就用 DEFAULT_TEMPLATE）：先把除 {messages} 以外的部分替换好，
    剩下的长度再分给消息摘录。"""
    template = template or DEFAULT_TEMPLATE
    first = late[0]
    last = late[-1]
    waited = int((now - first["at"]) // 60)
    people = list(dict.fromkeys(w["sender"] or "对方" for w in late))
    names = ("、".join(people[:3]) + ("等" if len(people) > 3 else "")) or "对方"
    if conv.get("single"):
        ids = list(dict.fromkeys(w["sender_id"] for w in late if w["sender_id"]))
        sender_id = ids[0] if ids else ""
        title = ""
        conversation_line = f"会话：单聊，对方 {names}（openDingTalkId：{sender_id}），会话 ID：{cid}"
    else:
        title = conv.get("title") or "未知群"
        title = title[:FIELD_MAX] + ("…" if len(title) > FIELD_MAX else "")
        conversation_line = f"会话：群聊「{title}」（openConversationId：{cid}），这些消息 @了他"
    ack_rule = (f"在巡检时间范围内转交时，脚本会先替他回对方一句「{ack_text}」（范围外不回），不要重复这句话。"
                if ack_text else "")
    reply_command = (f'"{dws_path}" chat message reply --conversation-id "{cid}" --ref-msg-id "{last["id"]}" '
                     f'--ref-sender "{last["sender_id"]}" --text "<回复内容>"')
    if conv.get("single"):
        read_command = f'"{dws_path}" chat message list --open-dingtalk-id "{last["sender_id"]}" --time "{fmt_time(first["at"])}" --direction older --limit 20 --format json'
    else:
        read_command = f'"{dws_path}" chat message list --group "{cid}" --time "{fmt_time(first["at"])}" --direction older --limit 20 --format json'
    # 给本人建钉钉待办：dws 的 todo +remind 默认要人确认，值守无人看着，带 --yes；
    # 这条命令是本人在指令提示词默认模板里授权值守执行的
    todo_command = f'"{dws_path}" todo +remind --task "<待办内容>" --yes'
    values = {
        "me": me_name, "threshold_min": str(threshold_min), "waited_min": str(waited),
        "conversation": conversation_line, "chat_type": "单聊" if conv.get("single") else "群聊",
        "conversation_id": cid, "title": title, "senders": names, "message_count": str(len(late)),
        "messages": _MESSAGES_MARK, "ack_rule": ack_rule, "reply_command": reply_command,
        "read_command": read_command, "todo_command": todo_command,
        "now": datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M"),
    }
    # 消息摘录：先按空摘录算出固定部分，剩下的长度按 fit_excerpts 分给列出的几条
    skeleton = _render_template(template, values)
    head, mark, tail = skeleton.partition(_MESSAGES_MARK)
    skeleton = head + mark + tail.replace(_MESSAGES_MARK, "")  # 模板里写了多个 {messages} 时只有第一个放摘录
    listed = late[:LISTED_MAX]
    prefixes = [f"- [{datetime.fromtimestamp(w['at']).strftime('%m-%d %H:%M')}] {w['sender'] or '对方'}"
                f"{'（机器人）' if w.get('robot') else ''}（openDingTalkId：{w['sender_id']}，消息 ID：{w['id']}）："
                for w in listed]
    texts = [" ".join(w.get("text", "").split()) or "（非文字消息）" for w in listed]
    more = [f"- ……另有 {len(late) - len(listed)} 条"] if len(late) > len(listed) else []
    if mark:
        n_lines = len(listed) + len(more)
        fixed = (len(skeleton) - len(_MESSAGES_MARK) + sum(len(p) for p in prefixes) + sum(len(x) for x in more)
                 + max(n_lines - 1, 0))
        caps = fit_excerpts(texts, TEXT_MAX - fixed)
    else:
        caps = [0] * len(listed)
    excerpts = [p + (t if len(t) <= c else t[:max(c - 1, 0)] + "…") for p, t, c in zip(prefixes, texts, caps)]
    text = skeleton.replace(_MESSAGES_MARK, "\n".join(excerpts + more))
    text = text[:TEXT_MAX]  # 最后的保险：固定部分自己就超长时（命令、群名很长）也不超过上限
    extra = {
        "kind": "dingtalk_unreplied",
        "chat_type": "single" if conv.get("single") else "group_at",
        "conversation_id": cid[:FIELD_MAX],
        "conversation_title": ("" if conv.get("single") else (conv.get("title") or ""))[:FIELD_MAX],
        "sender_ids": [w["sender_id"][:FIELD_MAX] for w in late if w["sender_id"]][:EXTRA_LISTED_MAX],
        "first_message_at": fmt_time(first["at"]),
        "waited_minutes": waited,
        "message_ids": [w["id"][:FIELD_MAX] for w in late[:EXTRA_LISTED_MAX]],
    }
    # 按上面的截法正常远到不了上限；ID 里万一全是要转义的字符，从列表尾部减到放得下为止
    while len(json.dumps(extra, ensure_ascii=False)) > EXTRA_MAX and (extra["message_ids"] or extra["sender_ids"]):
        (extra["message_ids"] or extra["sender_ids"]).pop()
    return {
        "text": text,
        "source_name": SOURCE_NAME,
        "priority": priority,
        # 同一批消息重发时（上次发出去了但没来得及记下）mrouteagent 按它去重
        "message_id": f"dingtalk-unreplied:{last['id']}"[:200],
        "extra": extra,
    }


class MrouteAgent:
    def __init__(self, base_url: str, token: str, timeout_s: int = 20, use_proxy: bool = False):
        self.url = base_url.rstrip("/") + "/api/assistants/webhook"
        self.token = token
        self.timeout_s = timeout_s
        # 默认不走系统代理：mrouteagent 一般在本机或局域网，代理只会挡路
        handlers = [] if use_proxy else [urllib.request.ProxyHandler({})]
        self.opener = urllib.request.build_opener(*handlers)

    HINTS = {401: "访问令牌无效", 403: "这个访问令牌没有勾「webhook」", 404: "值守总开关没开"}

    def _post(self, body: dict) -> tuple[int, dict | str]:
        """(HTTP 状态码, 返回体)；连不上时状态码是 0、返回体是原因。"""
        request = urllib.request.Request(
            self.url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
        try:
            with self.opener.open(request, timeout=self.timeout_s) as response:
                return response.status, json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")[:300]
        except (urllib.error.URLError, OSError, ValueError) as e:
            return 0, f"连不上 mrouteagent（{self.url}）：{e}"

    def test(self) -> tuple[bool, str]:
        """不发任何指令地验一下地址、令牌和值守总开关：发一个没有 text 的请求，
        令牌和总开关都过了才会走到正文校验、回 400。"""
        status, body = self._post({})
        if status == 400:
            return True, "地址、访问令牌都对，值守总开关开着"
        if status == 0:
            return False, str(body)
        return False, f"HTTP {status}：{self.HINTS.get(status, '')} {body if isinstance(body, str) else ''}".strip()

    def send_instruction(self, instruction: dict) -> tuple[bool, str, bool]:
        """(mrouteagent 是否收下, 说明, 是否在值守可受理时间内)。没收下的下一次检查再发。
        是否在可受理时间内取回复里的 in_window（ADR 0111、0140）：不可受理时收下的指令进未处理队列、
        条件满足后才处理，调用方据此不发「稍后回复你」的消息接管自动回复。没收下时这一项没有意义，
        给 True；更早的 mrouteagent 回复里没有这个字段，也按在可受理时间内算，和以前一样发。"""
        status, body = self._post(instruction)
        if status == 0:
            return False, str(body), True
        if status != 200 or not isinstance(body, dict):
            return False, f"HTTP {status}：{self.HINTS.get(status, '')} {body if isinstance(body, str) else ''}".strip(), True
        in_window = body.get("in_window") is not False
        if body.get("dropped"):
            return False, "值守的指令队列满了，这条被淘汰（优先级最低）", in_window
        if body.get("duplicate"):
            return True, "mrouteagent 已经收过这一条", in_window
        if "task_id" in body:
            return True, f"已交给值守，轮次 {body['task_id']}", in_window
        if not in_window:
            return True, "不在巡检时间范围内，已进值守的未处理队列，条件满足后处理", in_window
        return True, "已进值守的未处理队列", in_window


# -- 一次检查 ---------------------------------------------------------------
def collect(dws, cache: MessageCache | None, start: float, end: float, me: dict) -> tuple[list[dict], set[str], dict]:
    """按整点小时拉 [start, end] 的消息：已经过去足够久的一小时只向钉钉拉一次、缓存起来，之后从磁盘读；
    当前这一小时（以及刚过完不到 SETTLE_S 的）只按 [lo, hi] 实时拉、不缓存。
    拉到的消息先 slim 一遍再往下给、再往缓存里写：消息原文和姓名不留在这里面的任何一处。
    返回 (消息, @我 的消息 ID, 统计 {"cached", "fetched", "live"})。"""
    stats = {"cached": 0, "fetched": 0, "live": 0}
    messages: list[dict] = []
    mentions: set[str] = set()
    seen: set[str] = set()
    t = start
    while True:
        h0 = hour_start(t)
        h1 = hour_end(h0)
        lo, hi = max(start, h0), min(end, h1)
        if cache is not None and end >= h1 + SETTLE_S:  # 这一小时已经过完一会儿了
            got = cache.load(h0)
            if got is None:
                got = ([slim(m, me) for m in dws.all_messages(h0, h1)], dws.mention_ids(h0, h1))  # 拉完整的一小时，只留该留的，再缓存
                cache.save(h0, got[0], got[1])
                stats["fetched"] += 1
            else:
                stats["cached"] += 1
        else:  # 当前这一小时、刚过完不到 SETTLE_S 的、或没有缓存：只拉要的这段，不缓存
            got = ([slim(m, me) for m in dws.all_messages(lo, hi)], dws.mention_ids(lo, hi))
            stats["live"] += 1
        for m in got[0]:
            at = parse_time(m.get("createTime"))
            if at is not None and not (lo <= at <= hi):
                continue  # 缓存里整点小时的消息，只留这一次要的这一段（认不出时间的留着）
            mid = message_id(m)
            if mid:
                if mid in seen:
                    continue  # 相邻/重叠时段拉到同一条：按消息 ID 去重，先到的算
                seen.add(mid)
            messages.append(m)
        mentions |= got[1]
        if h1 >= end:
            break
        t = h1
    return messages, mentions, stats


def check_once(args, dws: Dws, mrouteagent: MrouteAgent | None, me: dict, state_path: Path) -> int:
    """拉新消息、更新状态、把超时未回复的消息转交给值守。返回这次转交数（试跑时是会转交的数）。"""
    now = time.time()
    state = load_state(state_path)
    lookback_s = args.lookback_hours * 3600
    start = max(now - lookback_s, state["fetched_until"] - OVERLAP_S) if state["fetched_until"] else now - lookback_s
    cache = MessageCache(state_path.with_name("cache"))
    cache.purge_old_versions()  # 旧格式的缓存里存过消息原文：删掉重拉（这个目录最多二十来个文件，每次检查扫一遍不贵）
    # 缓存里的消息可能已经旧了：整点过去之后才被撤回、或我后来才贴上表情的。
    # 下面转交前的 recheck 会按消息 ID 再查一遍现在的样子，缓存不会把这类消息交出去。
    messages, mentions, stats = collect(dws, cache, start, now, me)
    absorb(state, messages, mentions, me, args.include_robots)
    state["fetched_until"] = now
    prune(state, now, lookback_s)
    cache.prune(now - lookback_s - HOUR_S)  # 比「往回收集多久 + 1 小时」更早的缓存文件删掉
    late = overdue(state, now, args.threshold_min * 60)
    log.info("拉到 %d 条消息（其中 @我 %d 条；按小时缓存读 %d 小时、新拉并缓存 %d 小时、实时拉 %d 段），"
             "在等回复的会话 %d 个，超时未报的 %d 个",
             len(messages), len(mentions), stats["cached"], stats["fetched"], stats["live"],
             sum(1 for c in state["conversations"].values() if c["waiting"]), len(late))
    sent = 0
    handing = 0
    for cid, conv, items in late:
        name = label(cid, conv)
        try:  # 等的这段时间里可能已经撤回，或者我贴了表情、在日历上接受了日程邀请
            fresh = dws.messages_by_ids([w["id"] for w in items])
            items = recheck(conv, items, fresh, me, cid, meeting_answers(dws, items, fresh))
        except DwsError as e:
            log.warning("核对不了消息现在的状态，这一次先不转交：%s — %s", name, e)
            continue
        if not items:
            continue
        # 消息原文和发送人姓名只活在这一份内存清单里：它们是上面按消息 ID 现查回来的，
        # 不进状态文件、不进缓存、不进日志，只进给值守的指令
        view = [{**w, "sender": str(fresh[w["id"]].get("sender") or ""), "text": message_text(fresh[w["id"]])}
                for w in items]
        handing += 1
        acknowledge = wants_ack(view, args.ack_text, args.ack_robots)
        instruction = build_instruction(
            cid, conv, view, now, args.threshold_min, args.priority,
            (me.get("names") or ["本人"])[0], getattr(dws, "path", "dws"),
            args.ack_text if acknowledge else "", getattr(args, "instruction_template", ""))
        if args.dry_run or mrouteagent is None:
            print(json.dumps(instruction, ensure_ascii=False, indent=1))
            continue  # 试跑不记「已转交」，正式跑时才转交
        ok, why, in_window = mrouteagent.send_instruction(instruction)
        if ok:
            sent += 1
            for w in items:
                w["reported"] = True
            ack_note = "未发送"
            if acknowledge and not in_window:
                # 巡检时间范围外进了未处理队列，条件满足才处理：不回「稍后回复你」，免得对方干等
                ack_note = "不发送（不在巡检时间范围内）"
            elif acknowledge:
                ack_items = view if args.ack_robots else [w for w in view if not w.get("robot")]
                last = ack_items[-1]
                try:
                    dws.reply(cid, last["id"], last["sender_id"], args.ack_text, uuid="dd-ack-" + last["id"])
                    ack_note = "已发送"
                except DwsError as e:
                    log.warning("已转交但消息接管自动回复发送失败：%s — %s", name, e)
            log.info("已转交：%s（%d 条）— %s；消息接管自动回复%s", name, len(items), why, ack_note)
        else:
            log.warning("没转交成：%s — %s；下一次检查再转交", name, why)
    if args.dry_run:
        return handing  # 试跑：会转交几条
    save_state(state_path, state)
    return sent


# -- 配置 -------------------------------------------------------------------
HOME = Path.home() / ".mrouteagent" / "dingtalk-delegate"
CONFIG_PATH = HOME / "config.json"
STATE_PATH = HOME / "state.json"

# 键、界面上的名字、默认值、类型、下限、说明
FIELDS = [
    ("mrouteagent_url", "mrouteagent 地址", "http://127.0.0.1:8730", str, None, "如 http://<mrouteagent 所在电脑的地址>:8730"),
    ("token", "访问令牌", "", str, None, "mrouteagent「访问令牌」里勾了 webhook 的那个"),
    ("threshold_min", "未回复多久算超时（分钟）", 30, int, 1, "消息等了这么久我还没回，就转交给值守"),
    ("lookback_hours", "往回收集多久的消息（小时）", 24, float, 0.1, "第一次检查拉这么久；等了超过这么久的不再提醒"),
    ("interval_s", "收集未读触发转办间隔（秒）", 300, int, 30, "每隔多久收集一次未回复的消息，并把超时的转交给值守；最少 30"),
    ("include_robots", "机器人发的消息也算", False, bool, None, "默认不算；填 y 就算"),
    ("ack_enabled", "接管后回复已转交", False, bool, None,
     "默认关；填 y 打开：巡检时间范围内转交成功后，先以本人身份给对方发下面的消息接管自动回复"),
    ("ack_text", "消息接管自动回复", "【自动回复】消息已收到，已转交给 AI 助手处理，稍后回复你。", str, None,
     "上面的开关打开时才发；填 - 表示不发"),
    ("ack_robots", "对方是机器人时也发消息接管自动回复", False, bool, None, "默认不发，避免和机器人互相刷屏"),
    ("priority", "值守指令优先级（数字越大越优先）", 0, int, None,
     "整数，默认 0；值守排着几件事时大的先做，队列满了先淘汰小的；填 1 以上排在其他来源前面，填负数让别的先做"),
]
DEFAULTS = {key: default for key, _, default, *_ in FIELDS}
# 指令提示词是多行文字，不在上面逐项问的清单里，设置界面里按 p 单独改。存空字符串表示用默认模板：
# 以后升级改了默认措辞，没改过的人自动跟着变
TEMPLATE_KEY = "instruction_template"
DEFAULTS[TEMPLATE_KEY] = ""
ENV = {"mrouteagent_url": "MROUTEAGENT_URL", "token": "MROUTEAGENT_WEBHOOK_TOKEN"}


def normalize_template(value) -> str:
    """存之前的指令提示词：统一换行、去掉首尾空白；和默认模板一样的存成空字符串。不合法时抛 ValueError。"""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or text == DEFAULT_TEMPLATE:
        return ""
    errors = check_template(text)
    if errors:
        raise ValueError("指令提示词：" + "；".join(errors))
    return text


def coerce(key: str, value):
    """把一个配置值变成它该有的类型并检查下限；不合法时抛 ValueError（说明是中文的）。"""
    if key == TEMPLATE_KEY:
        return normalize_template(value)
    _, label, _, kind, low, _ = next(f for f in FIELDS if f[0] == key)
    if kind is bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("y", "yes", "true", "1", "是", "算", "开"):
            return True
        if text in ("n", "no", "false", "0", "否", "不算", "关", ""):
            return False
        raise ValueError(f"{label}：填 y 或 n")
    if kind is str:
        text = str(value).strip()
        if key == "mrouteagent_url":
            text = text.rstrip("/")
            if not text.startswith(("http://", "https://")):
                raise ValueError(f"{label}：要以 http:// 或 https:// 开头")
        if key == "ack_text" and text == "-":
            return ""
        return text
    try:
        number = kind(str(value).strip())
    except ValueError:
        raise ValueError(f"{label}：要填数字") from None
    if low is not None and number < low:
        raise ValueError(f"{label}：不能小于 {low}")
    return number


def check_config(config: dict) -> None:
    if config["lookback_hours"] * 60 <= config["threshold_min"]:
        raise ValueError("「往回收集多久」要比「未回复多久算超时」长")


def load_config(path: Path = CONFIG_PATH) -> dict:
    """存着的配置；没存的、存坏的项用默认值，没存过的地址和令牌再看环境变量。"""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    config = dict(DEFAULTS)
    for key in DEFAULTS:
        value = saved.get(key) if isinstance(saved, dict) else None
        if value is None and os.environ.get(ENV.get(key, "")):
            value = os.environ[ENV[key]]
        if value is None:
            continue
        try:
            config[key] = coerce(key, value)
        except ValueError as e:
            if key == TEMPLATE_KEY:  # 别的项存坏了悄悄用默认；改过的提示词用不了要说一声
                log.warning("配置文件里的%s，这次按默认的指令提示词", e)
    return config


def save_config(config: dict, path: Path = CONFIG_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: config[k] for k in DEFAULTS}, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)  # 里面有访问令牌；Windows 上不起作用，靠用户目录自己的权限
    except OSError:
        pass
    os.replace(tmp, path)


def preview_instruction(config: dict, now: float | None = None) -> str:
    """用一段内置的示例会话把配置里的指令提示词渲染一遍给人看：不调 dws、不碰状态、不发给 mrouteagent。
    超时分钟数和消息接管自动回复按配置。"""
    now = time.time() if now is None else now
    late = [{"id": "msg-sample-1", "at": now - 12 * 60, "sender_id": "sample-user-zhang", "robot": False,
             "reported": False, "sender": "张三", "text": "@我 这周的版本什么时候能提测？"},
            {"id": "msg-sample-2", "at": now - 8 * 60, "sender_id": "sample-user-li", "robot": False,
             "reported": False, "sender": "李四", "text": "另外那个接口的文档也麻烦补一下"}]
    conv = {"title": "项目群", "single": False, "waiting": [], "replied_at": 0}
    ack_text = config["ack_text"] if config["ack_enabled"] else ""
    return build_instruction("sample-conversation-id", conv, late, now, config["threshold_min"], config["priority"],
                             "本人", "dws", ack_text, config.get(TEMPLATE_KEY, ""))["text"]


def open_editor(path: Path) -> None:
    """用编辑器打开文件，等它关掉再返回。先看环境变量 VISUAL、EDITOR（图形编辑器要带等待参数，
    如 code --wait），没有时 Windows 用记事本，其他系统找 nano、vi。打不开时抛 OSError。"""
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    if editor:
        cmd = [*shlex.split(editor, posix=os.name != "nt"), str(path)]
    elif os.name == "nt":
        cmd = ["notepad.exe", str(path)]
    else:
        found = shutil.which("nano") or shutil.which("vi")
        if not found:
            raise OSError("没有找到编辑器，可以设置环境变量 EDITOR")
        cmd = [found, str(path)]
    subprocess.run(cmd, check=False)


def mask(token: str) -> str:
    if not token:
        return "（未设置）"
    return token[:4] + "****" + token[-4:] if len(token) > 12 else "****"


def mask_name(name: str) -> str:
    """日志里的姓名：只留第一个字，其余每个字一个星号；只剩一个字时连这个字也不留。"""
    name = str(name or "").strip()
    if not name:
        return "（未知）"
    return (name[0] + "*" * (len(name) - 1)) if len(name) > 1 else "*"


# -- 循环检测 ---------------------------------------------------------------
class Delegate:
    """按配置跑检查。循环在后台线程里跑，界面那边可以随时让它停。"""

    def __init__(self, config: dict, dws_exe: str = "", profile: str = "", state_path: Path = STATE_PATH,
                 self_ids=(), self_names=(), use_proxy: bool = False):
        self.config = config
        self.dws = Dws(dws_exe or shutil.which("dws") or "dws", profile)
        self.state_path = state_path
        self.self_ids, self.self_names = list(self_ids), list(self_names)
        self.use_proxy = use_proxy
        self.me: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = None
        self.checks = 0        # 这次循环已经查了几次
        self.sent = 0          # 这次循环转交出去几条指令
        self.last_error = ""

    def mrouteagent(self) -> MrouteAgent | None:
        if not self.config["token"]:
            return None
        return MrouteAgent(self.config["mrouteagent_url"], self.config["token"], use_proxy=self.use_proxy)

    def _args(self, dry_run: bool):
        c = self.config
        # 「接管后回复已转交」关着时，消息接管自动回复当空的传下去：check_once 只认「有没有要回的话」
        return argparse.Namespace(lookback_hours=c["lookback_hours"], threshold_min=c["threshold_min"],
                                  include_robots=c["include_robots"],
                                  ack_text=c["ack_text"] if c["ack_enabled"] else "",
                                  ack_robots=c["ack_robots"], priority=c["priority"],
                                  instruction_template=c.get(TEMPLATE_KEY, ""), dry_run=dry_run)

    def check(self, dry_run: bool = False) -> int:
        """查一次。出错时抛 DwsError 或别的异常。"""
        if self.me is None:
            self.me = resolve_identity(argparse.Namespace(self_id=self.self_ids, self_name=self.self_names), self.dws)
            log.info("当前登录的钉钉账号：%s",
                     "、".join(mask_name(n) for n in self.me["names"])
                     or "、".join(f"ID 尾号 {str(i)[-4:]}" for i in self.me["ids"]))
        return check_once(self._args(dry_run), self.dws, None if dry_run else self.mrouteagent(), self.me, self.state_path)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    BUSY = "已经有一个钉钉消息转办助手在循环检测（比如另一个窗口里的），这里不再启动"

    def start(self) -> bool:
        if self.running():
            return True
        self._lock = acquire_lock(self.state_path.with_name("loop.lock"))
        if self._lock is None:
            self.last_error = self.BUSY
            return False
        self._stop.clear()
        self.checks = self.sent = 0
        self.last_error = ""
        self._thread = threading.Thread(target=self.loop, name="dingtalk-delegate", daemon=True)
        self._thread.start()
        return True

    def stop(self, wait_s: float = 150) -> None:
        """让循环停下：正在查的那一次查完才停（dws 一条命令最长等两分钟）。"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(wait_s)

    def loop(self) -> bool:
        if self._lock is None:
            self._lock = acquire_lock(self.state_path.with_name("loop.lock"))
            if self._lock is None:
                log.error(self.BUSY)
                self.last_error = self.BUSY
                return False
        try:
            log.info("开始循环检测：每 %d 秒收集一次未读，未回复超过 %d 分钟的转交给 %s",
                     self.config["interval_s"], self.config["threshold_min"], self.config["mrouteagent_url"])
            while not self._stop.is_set():
                try:
                    self.sent += self.check()
                    self.last_error = ""
                except DwsError as e:
                    self.last_error = str(e)
                    log.error("%s", e)
                except Exception as e:  # 一次出错不让循环停掉
                    self.last_error = str(e)
                    log.exception("这一次检查出错")
                self.checks += 1
                self._stop.wait(self.config["interval_s"])
            log.info("循环检测已停止")
            return True
        finally:
            if self._lock is not None:
                self._lock.close()
                self._lock = None


def resolve_identity(args, dws: Dws) -> dict:
    me = {"ids": [], "names": [], "by_name": False}
    try:
        me.update(dws.self_identity())
    except DwsError as e:
        if not (args.self_id or args.self_name):
            raise
        log.warning("取不到当前登录人（%s），只用 --self-id / --self-name", e)
    me["ids"] = sorted(set(me["ids"]) | set(args.self_id))
    if args.self_name:
        me["names"], me["by_name"] = sorted(set(me["names"]) | set(args.self_name)), True
    if not me["ids"] and not me["names"]:
        raise DwsError("认不出当前登录人：用 --self-id 或 --self-name 指定")
    if not me["ids"]:
        me["by_name"] = True
    return me


# -- 设置界面 ---------------------------------------------------------------
class Menu:
    """终端里的设置界面：看配置、改配置、测试连接、开始和停止循环检测。"""

    def __init__(self, delegate: Delegate, config_path: Path = CONFIG_PATH, ask=input, out=print, edit=open_editor):
        self.delegate, self.config_path = delegate, config_path
        self.ask, self.out, self.edit = ask, out, edit

    @property
    def config(self) -> dict:
        return self.delegate.config

    def show(self) -> None:
        c, k = self.config, self.delegate
        self.out("")
        self.out("========== 钉钉消息转办助手（mrouteagent 配套）==========")
        for n, (key, label, *_rest) in enumerate(FIELDS, 1):
            value = c[key]
            if key == "token":
                value = mask(value)
            elif key in ("ack_enabled", "ack_robots"):
                value = "开" if value else "关"
            elif isinstance(value, bool):
                value = "算" if value else "不算"
            elif key == "ack_text" and not value:
                value = "（不回）"
            self.out(f"  {n}. {label}：{value}")
        template = c.get(TEMPLATE_KEY, "")
        self.out("  指令提示词：" + (f"已修改（{len(template)} 字）" if template else "默认"))
        if k.running():
            self.out(f"  状态：循环检测中（已查 {k.checks} 次，转交 {k.sent} 条指令）"
                     + (f"；上一次出错：{k.last_error}" if k.last_error else ""))
        else:
            self.out("  状态：未运行")
        self.out("-----------------------------------------------")
        if k.running():
            self.out("  [x] 停止循环检测    [q] 停止并退出")
        else:
            self.out("  [c] 修改配置    [p] 指令提示词    [t] 测试连接    [d] 试跑一次（只看不转交）")
            self.out("  [s] 开始循环检测    [q] 退出")

    def configure(self) -> None:
        """逐项问一遍：直接回车保留原值。问完检查、保存。"""
        self.out("逐项修改，直接回车保留原值。")
        draft = dict(self.config)
        for key, label, _default, kind, _low, hint in FIELDS:
            current = mask(draft[key]) if key == "token" else ("y" if draft[key] is True else "n" if draft[key] is False else draft[key])
            while True:
                answer = self.ask(f"{label}（{hint}）[{current}]：").strip()
                if not answer:
                    break
                try:
                    draft[key] = coerce(key, answer)
                    break
                except ValueError as e:
                    self.out(f"  {e}")
        try:
            check_config(draft)
        except ValueError as e:
            self.out(f"没有保存：{e}")
            return
        self.config.update(draft)
        save_config(self.config, self.config_path)
        self.out(f"已保存到 {self.config_path}")

    # -- 指令提示词 --
    def template(self) -> None:
        """指令提示词：看是默认还是改过、有哪些变量；用编辑器改、用示例预览、恢复默认。"""
        self.out("")
        self.out(f"可用的变量（写成 {{变量名}}，{{messages}} 和 {{reply_command}} 必须有，整篇最长 {TEMPLATE_MAX} 字）：")
        for name, desc in TEMPLATE_VARIABLES:
            self.out(f"  {{{name}}}：{desc}")
        while True:
            current = self.config.get(TEMPLATE_KEY, "")
            self.out("")
            self.out("指令提示词：" + (f"已修改（{len(current)} 字）" if current else "默认"))
            self.out("  [e] 用编辑器修改    [v] 用示例预览    [r] 恢复默认    直接回车返回")
            try:
                choice = self.ask("请选择：").strip().lower()
            except (EOFError, KeyboardInterrupt):
                return
            if not choice:
                return
            if choice == "e":
                try:
                    self.edit_template()
                except (EOFError, KeyboardInterrupt):
                    return
            elif choice == "v":
                self.out(preview_instruction(self.config))
                self.out("（以上是用示例会话渲染的，不是真实消息）")
            elif choice == "r":
                if current:
                    self._save_template("")
                    self.out("已恢复默认指令提示词。")
                else:
                    self.out("现在用的就是默认指令提示词。")
            else:
                self.out("没有这个选项。")

    def _save_template(self, value: str) -> None:
        self.config[TEMPLATE_KEY] = value
        save_config(self.config, self.config_path)

    def edit_template(self) -> None:
        """把现在的提示词写到配置旁边的临时文件，用编辑器打开；关掉编辑器后读回来、检查、保存。
        有问题时可以再改一次，或放弃这次修改。临时文件用完就删。"""
        path = self.config_path.with_name("instruction_template.txt")
        before = self.config.get(TEMPLATE_KEY, "")
        written = (before or DEFAULT_TEMPLATE) + "\n"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(written, encoding="utf-8")
        except OSError as e:
            self.out(f"写不了临时文件 {path}：{e}")
            return
        try:
            while True:
                self.out(f"在编辑器里改 {path}，改完保存并关掉编辑器……")
                try:
                    self.edit(path)
                except (OSError, subprocess.SubprocessError) as e:
                    self.ask(f"打不开编辑器（{e}）。自己用编辑器改好上面这个文件并保存，再回车：")
                else:
                    try:
                        unchanged = path.read_text(encoding="utf-8-sig") == written
                    except OSError:
                        unchanged = False
                    if unchanged:  # 编辑器没等人改完就返回了，如 Windows 11 的记事本开在已有窗口的新标签里
                        self.ask("文件还没有变化：编辑器还开着的话，改好保存后回车；不改了直接回车：")
                try:
                    text = path.read_text(encoding="utf-8-sig")  # 记事本可能存成带 BOM 的 UTF-8
                    value = normalize_template(text)
                except OSError as e:
                    self.out(f"读不回来：{e}")
                    return
                except ValueError as e:
                    self.out(f"没有保存：{e}")
                    if self.ask("再改一次输入 e，放弃这次修改直接回车：").strip().lower() == "e":
                        written = text  # 接着这次写的改；编辑器又立刻返回时按它判断有没有改
                        continue
                    return
                if value == before:
                    self.out("指令提示词没有变化。")
                else:
                    self._save_template(value)
                    self.out("已保存：" + (f"已修改（{len(value)} 字）" if value else "和默认相同，按默认") + "。按 v 可以预览。")
                return
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def test(self) -> bool:
        mrouteagent = self.delegate.mrouteagent()
        if mrouteagent is None:
            self.out("还没有设置访问令牌：先按 c 修改配置")
            return False
        ok, why = mrouteagent.test()
        self.out(("连接正常：" if ok else "连接不通：") + why)
        return ok

    def dry_run(self) -> None:
        self.out("试跑一次：只打印会转交的指令，不发给 mrouteagent，也不发消息接管自动回复、不记状态……")
        try:
            count = self.delegate.check(dry_run=True)
            self.out(f"试跑结束：会转交 {count} 条指令（见上面）" if count else "试跑结束：现在没有超时未回复的消息")
        except Exception as e:
            self.out(f"试跑出错：{e}")

    def start(self) -> None:
        if not self.test():
            self.out("没有开始：先把上面的问题处理掉（按 c 修改配置）")
            return
        if not self.delegate.start():
            self.out(self.delegate.BUSY)
            return
        self.out("已开始循环检测。日志会接着打在下面；按 x 回车停止。")

    def stop(self) -> None:
        self.out("正在停止（查到一半的那一次查完才停）……")
        self.delegate.stop()
        self.out("循环检测已停止。")

    def run(self) -> int:
        while True:
            self.show()
            try:
                choice = self.ask("请选择：").strip().lower()
            except (EOFError, KeyboardInterrupt):
                choice = "q"
            running = self.delegate.running()
            if choice == "q":
                if running:
                    self.stop()
                return 0
            if running:
                if choice == "x":
                    self.stop()
                elif choice:
                    self.out("循环检测中只能按 x 停止或 q 退出；改配置要先停止。")
            elif choice == "c":
                self.configure()
            elif choice == "p":
                self.template()
            elif choice == "t":
                self.test()
            elif choice == "d":
                self.dry_run()
            elif choice == "s":
                self.start()
            elif choice:
                self.out("没有这个选项。")


def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="钉钉消息转办助手（mrouteagent 配套）：把钉钉单聊、群聊 @我 超时未回复的消息转成 mrouteagent 值守指令。"
                    "不带 --run / --once 时进设置界面。")
    p.add_argument("--run", action="store_true", help="不进设置界面，直接按存好的配置循环检测")
    p.add_argument("--once", action="store_true", help="不进设置界面，检查一次就退出")
    p.add_argument("--dry-run", action="store_true", help="配合 --once：只打印要转交的指令，不发给 mrouteagent，也不改状态文件")
    p.add_argument("--mrouteagent-url", default=None, help="这一次用的 mrouteagent 地址（不写进配置文件）")
    p.add_argument("--token", default=None, help="这一次用的访问令牌（不写进配置文件）")
    p.add_argument("--token-file", default="", help="从这个文件读访问令牌")
    p.add_argument("--threshold-min", default=None, help="这一次用的：多少分钟没回复算超时")
    p.add_argument("--lookback-hours", default=None, help="这一次用的：最多往回收集多少小时的消息")
    p.add_argument("--interval", dest="interval_s", default=None, help="这一次用的：收集未读触发转办间隔（秒）")
    p.add_argument("--priority", default=None, help="这一次用的：值守指令优先级（整数，越大越先处理，默认 0）")
    p.add_argument("--ack-text", default=None, help="这一次用的：转交后先回对方的话")
    ack = p.add_mutually_exclusive_group()
    ack.add_argument("--ack", dest="ack_enabled", action="store_const", const=True, default=None,
                     help="这一次打开「接管后回复已转交」（不写进配置文件）")
    ack.add_argument("--no-ack", dest="ack_enabled", action="store_const", const=False, default=None,
                     help="这一次关掉「接管后回复已转交」（不写进配置文件）")
    p.add_argument("--include-robots", action="store_const", const=True, default=None, help="这一次机器人发的消息也算")
    p.add_argument("--template-file", default="",
                   help="这一次用这个文件里的指令提示词（UTF-8 文本，变量写成 {变量名}；不写进配置文件）")
    p.add_argument("--config", default="", help=f"配置文件（默认 {CONFIG_PATH}）")
    p.add_argument("--state", default="", help=f"状态文件（默认 {STATE_PATH}）")
    p.add_argument("--dws", default="", help="dws 命令的路径（默认从 PATH 里找）")
    p.add_argument("--profile", default="", help="dws 的组织 profile（非默认组织时用）")
    p.add_argument("--self-id", action="append", default=[], help="我的 userId / openDingTalkId（认不出自己时补充，可重复）")
    p.add_argument("--self-name", action="append", default=[], help="按发送人名字认「我」（ID 对不上时才用，可重复）")
    p.add_argument("--use-proxy", action="store_true", help="访问 mrouteagent 时走系统代理（默认不走）")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    if args.dry_run and not args.once:
        p.error("--dry-run 要和 --once 一起用（设置界面里按 d 试跑）")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Windows 控制台默认编码写不出中文
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%m-%d %H:%M:%S")
    logging.getLogger().setLevel(logging.DEBUG if args.verbose else logging.INFO)
    state_path = Path(args.state).expanduser() if args.state else STATE_PATH
    try:  # 日志同时写一份到状态文件旁边的 run.log，关掉窗口以后还能回头看
        state_path.parent.mkdir(parents=True, exist_ok=True)
        file_log = logging.handlers.RotatingFileHandler(state_path.with_name("run.log"), maxBytes=1_000_000,
                                                        backupCount=2, encoding="utf-8")
        file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%m-%d %H:%M:%S"))
        logging.getLogger().addHandler(file_log)
    except OSError as e:
        log.warning("写不了日志文件：%s", e)
    config_path = Path(args.config).expanduser() if args.config else CONFIG_PATH
    config = load_config(config_path)
    try:
        if args.token_file:
            config["token"] = Path(args.token_file).expanduser().read_text(encoding="utf-8").strip()
        if args.template_file:
            config[TEMPLATE_KEY] = normalize_template(
                Path(args.template_file).expanduser().read_text(encoding="utf-8-sig"))
        for key in DEFAULTS:
            value = getattr(args, key, None)
            if value is not None:
                config[key] = coerce(key, value)
        check_config(config)
    except (OSError, ValueError) as e:
        log.error("%s", e)
        return 2
    delegate = Delegate(config, args.dws, args.profile,
                          state_path,
                          args.self_id, args.self_name, args.use_proxy)
    if not (args.run or args.once):
        return Menu(delegate, config_path).run()
    if not config["token"] and not args.dry_run:
        log.error("没有访问令牌：先不带参数运行、在设置界面里配好，或用 --token / --token-file / 环境变量 MROUTEAGENT_WEBHOOK_TOKEN")
        return 2
    if args.once:
        try:
            delegate.check(dry_run=args.dry_run)
            return 0
        except DwsError as e:
            log.error("%s", e)
        except Exception:
            log.exception("这一次检查出错")
        return 1
    try:
        if not delegate.loop():
            return 3
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
