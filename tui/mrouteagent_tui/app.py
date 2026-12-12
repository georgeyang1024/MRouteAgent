"""The Textual app: transcript above, editor and status bar fixed below.

The app renders the actions the SessionView produces and talks to the service
through it; everything about model selection happens server-side.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

import httpx
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Collapsible, Footer, Header, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .client import (FINAL_STATUSES, Busy, Service, _err, _hm, fmt_tokens,
                     model_label, pick_resume_session)
from .clipboard import can_read_image, in_wsl, native_copy, read_clipboard_image
from .images import (MAX_PER_MESSAGE, ImageRefused, draft_message, next_number, pasted_file_paths,
                     pasted_image_paths, placeholder, prepare_image, present_numbers, read_image_file,
                     token_after, token_before)
from .skill_complete import apply_skill, filter_skills, move_active, skill_query
from .view import (SessionView, activity_detail, activity_listed, activity_overview, agent_overview,
                   attachment_list, mcp_overview, tool_image_lines, tool_images_text, tool_title,
                   turn_text, user_display)

COMMANDS = "/model 模型 · /agent 列出/切换 agent · /mcp MCP 服务器 · /compact 压缩上下文 · /activity 后台活动 · /image on|off 图片开关（Alt+V 贴图） · /memory on|off 记忆开关 · /<技能名> 用这个技能 · /new 新会话 · /cwd 工作目录 · /copy 复制上一条回复 · /cancel 中断本轮 · /quit 退出"

VISION_OFF = "本会话没有开启图片：先用 /image on 开启"

RIGHT_BUTTON = 3  # the mouse button number Textual reports for a right-click
TOOL_OUTPUT_CAP = 8000  # characters of a tool result shown when expanded
TOOL_INPUT_CAP = 4000  # characters of the tool's arguments shown when expanded


def _pretty_json(raw: str) -> str:
    """Tool arguments come as a JSON string; indent them so they read well."""
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return raw


class Editor(TextArea):
    """The message editor: Enter sends, Shift+Enter inserts a newline.

    Ctrl+C copies. The editor always holds the focus, so its own Ctrl+C would
    swallow the key and copy nothing when the selection is up in the
    transcript; here it takes whichever selection exists.

    Images (ADR 0053): a paste with no text reads an image off the system
    clipboard, Alt+V does so explicitly, and a pasted (dragged) image path
    attaches that file. Each image is a `[图片 #n]` token in the text;
    Backspace or Delete next to a token removes it whole, and with it the image.

    The caret does not blink: with heavy streaming the blink timer can be
    starved and leave the caret stuck in its invisible phase, which reads as
    a lost cursor.
    """

    BINDINGS = [
        Binding("enter", "submit", "发送", priority=True),
        Binding("shift+enter", "newline", "换行", priority=True, show=False),
        Binding("ctrl+c", "copy_selection", "复制选中", priority=True, show=False),
        Binding("alt+v", "paste_image", "贴图", show=False),
        Binding("tab", "completion_confirm", "选技能", priority=True, show=False),
        Binding("escape", "completion_close", "关补全", priority=True, show=False),
    ]

    cursor_blink = False

    def action_newline(self) -> None:
        self.insert("\n")

    def _on_paste(self, event: events.Paste) -> None:
        """A paste the app takes as images is not inserted as text; any other
        goes on to TextArea's own handling."""
        if self.app.take_paste(event.text):
            event.prevent_default()
            event.stop()

    def action_paste(self) -> None:
        """Ctrl+V that reached the app (the terminal did not paste itself):
        the app's last copy as text, or else the clipboard's image."""
        if not self.app.take_paste(self.app.clipboard):
            super().action_paste()

    def action_paste_image(self) -> None:
        self.app.paste_image()

    def action_delete_left(self) -> None:
        if self.selection.is_empty:
            row, column = self.cursor_location
            start = token_before(self.document.get_line(row), column)
            if start is not None:
                self.delete((row, start), (row, column))
                self.move_cursor((row, start))
                return
        super().action_delete_left()

    def action_delete_right(self) -> None:
        if self.selection.is_empty:
            row, column = self.cursor_location
            end = token_after(self.document.get_line(row), column)
            if end is not None:
                self.delete((row, column), (row, end))
                self.move_cursor((row, column))
                return
        super().action_delete_right()

    def action_cursor_up(self) -> None:
        if self.app.skill_popup_open:
            self.app.move_skill(-1)
            return
        super().action_cursor_up()

    def action_cursor_down(self) -> None:
        if self.app.skill_popup_open:
            self.app.move_skill(1)
            return
        super().action_cursor_down()

    async def action_submit(self) -> None:
        if self.app.skill_popup_open:
            await self.app.confirm_skill()
            return
        await self.app.submit_editor()

    async def action_completion_confirm(self) -> None:
        """Tab confirms the popup; with the popup closed Tab keeps its
        native job (focus next with the default tab_behavior, indent otherwise)."""
        if self.app.skill_popup_open:
            await self.app.confirm_skill()
            return
        if self.tab_behavior == "indent":
            insert = ("\t" if self.indent_type == "tabs"
                      else " " * self._find_columns_to_next_tab_stop())
            self.insert(insert)
        else:
            self.screen.focus_next()

    async def action_completion_close(self) -> None:
        """Escape closes the popup; otherwise it still stops a running turn."""
        if self.app.skill_popup_open:
            self.app.close_skill_popup()
            return
        await self.app.action_cancel_turn()

    def action_copy_selection(self) -> None:
        self.app.copy_selection(self.selected_text)

    def on_mouse_down(self, event: events.MouseDown) -> None:
        """A right-click copies (see ChatApp.on_event). The editor's own
        handling is skipped for that button: it would move the caret and drop
        the selection that was just copied."""
        if event.button == RIGHT_BUTTON:
            event.prevent_default()
            event.stop()


class ChatApp(App):
    TITLE = "mrouteagent"

    ENABLE_COMMAND_PALETTE = False
    AUTO_FOCUS = None  # focus is managed explicitly: the editor always owns it

    CSS = """
    #transcript { height: 1fr; padding: 0 1; }
    .user { background: $surface; border-left: thick $accent; padding: 0 1; margin: 1 0 0 0; }
    .assistant { background: $panel; margin: 0 0 1 0; }
    Static.assistant { padding: 0 2; }  /* streaming text sits in the same bubble as the final markdown */
    .system { color: $text-muted; margin: 0 0 1 0; }
    /* tool rows share the reply's panel so one turn reads as one block; the
       title keeps the theme's own cursor-block look — no color of our own on it */
    Collapsible.tool { margin: 0 0 1 2; background: $panel; padding: 0 1 1 1; }
    Collapsible.tool-error { border-left: thick $error; }
    /* a compaction is a divider: one full row in a round yellow border, the
       same shape as a tool call, with the notice as its title */
    Collapsible.compaction { margin: 0 0 1 0; border: round $warning; background: $panel; padding: 0 1 1 1; }
    .tool-label { color: $text-muted; text-style: bold; }
    #statusbar { height: 1; background: $surface; color: $text-muted; padding: 0 1; }
    #editor { height: auto; min-height: 3; max-height: 12; border: round $primary; }
    /* 技能补全（ADR 0090）：弹层贴在编辑器上方，不抢焦点；无匹配时里面是一条禁用的占位项 */
    #skill-menu { display: none; height: auto; max-height: 8; border: round $accent; }
    #skill-menu.visible { display: block; }
    """

    BINDINGS = [
        Binding("escape", "cancel_turn", "中断本轮"),
        Binding("ctrl+c", "copy_selection", "复制选中"),
        Binding("ctrl+q", "quit", "退出"),
    ]

    def __init__(self, base_url: str, cwd: str, resume: bool = False, token: str = "",
                 token_source: str = "none", service: Service | None = None):
        super().__init__()
        self.base_url = base_url
        self.cwd = cwd
        self.resume = resume
        self.service = service or Service(base_url, token=token, token_source=token_source)
        self.view = SessionView()
        self.session_id: str | None = None
        self.version = ""
        self._connected = True
        self._closing = False
        self._stream_task: asyncio.Task | None = None
        self._block_widgets: list[Any] = []  # widgets parallel to view.blocks
        self._streaming: dict[str, Static] = {}  # task_id -> its streaming text widget
        self._activity_items: list[dict] = []  # what /activity last listed: its numbers
        self._draft_images: dict[int, dict] = {}  # n of [图片 #n] -> the uploaded image {id, width, height}
        self._attaching = asyncio.Lock()  # one image at a time, so the numbers and the limit hold
        # Skill completion (ADR 0090): fetched once per session, then reused.
        self._skill_cache: list[dict] | None = None
        self._skill_items: list[dict] = []
        self._skill_active = 0
        self._skill_open = False
        self._skill_dismissed: str | None = None
        self._skill_task: asyncio.Task | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with VerticalScroll(id="transcript"):
            pass
        yield Static("", id="statusbar")
        yield OptionList(id="skill-menu")
        yield Editor(id="editor", placeholder="输入消息，Enter 发送 · /help 看命令", soft_wrap=True)
        yield Footer()

    # -- startup ------------------------------------------------------------
    async def on_mount(self) -> None:
        self._scroll = self.query_one("#transcript", VerticalScroll)
        try:
            meta = await self.service.meta()
        except httpx.HTTPError as e:
            self.exit(message=f"连不上服务 {self.base_url}（{_err(e)}）。先启动 mrouteagent serve。")
            return
        self.version = str(meta.get("version") or "")
        try:
            session = None
            if self.resume:
                listing = await self.service.sessions(source="chat")
                session = pick_resume_session(listing.get("items") or [], self.cwd)
            if session is None:
                session = await self.service.create_session(self.cwd)
            await self._open_session(session)
        except httpx.HTTPError as e:
            self.exit(message=f"无法打开会话：{_err(e)}")
            return
        self.sub_title = f"{self.cwd} · 服务 v{self.version}"
        self._start_stream()
        self._focus_editor()

    # -- copying -------------------------------------------------------------
    def copy_to_clipboard(self, text: str) -> None:
        """OSC 52 through the terminal, and the system's clipboard tool as well:
        not every terminal honours the escape sequence (see clipboard.py)."""
        super().copy_to_clipboard(text)
        native_copy(text)

    def action_copy_selection(self) -> None:
        self.copy_selection("")

    def copy_selection(self, editor_text: str = "", hint: bool = True) -> None:
        """Copy what is selected: in the editor, or else in the transcript.
        `hint` says how to select when nothing is; a stray right-click stays quiet."""
        text = editor_text or self.screen.get_selected_text() or ""
        if text:
            self.copy_to_clipboard(text)
            self.notify(f"已复制 {len(text)} 个字符")
        elif hint:
            self.notify("没有选中内容：先用鼠标拖选，再按 Ctrl+C 或点右键；/copy 复制上一条回复；Ctrl+Q 退出")

    async def on_event(self, event: events.Event) -> None:
        """Right-click copies the selection, as terminals do. It is read here,
        when the press arrives and before the screen sees it: a click clears
        the selection on screen, so any later handler would find nothing."""
        if isinstance(event, events.MouseDown) and event.button == RIGHT_BUTTON and not event.is_forwarded:
            try:
                editor_text = self.query_one("#editor", Editor).selected_text
            except Exception:
                editor_text = ""
            self.copy_selection(editor_text, hint=False)
        await super().on_event(event)

    def on_click(self, event: events.Click) -> None:
        """Any click returns the caret to the editor, chat-style — expanding a
        tool call or scrolling must not leave the input ownerless."""
        self._focus_editor()

    # -- skill completion (ADR 0090) --------------------------------------
    @property
    def skill_popup_open(self) -> bool:
        return self._skill_open

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        """A draft that begins with a slash drives the popup; typing and
        deleting need no state of their own (the panel does the same)."""
        if event.text_area.id != "editor":
            return
        query = skill_query(event.text_area.text)
        if query is None:
            self._skill_dismissed = None
            self._hide_skill_popup()
            return
        if self._skill_task:
            self._skill_task.cancel()
        self._skill_task = asyncio.create_task(self._update_skill_popup(query))

    async def _update_skill_popup(self, query: str) -> None:
        menu = self.query_one("#skill-menu", OptionList)
        if self._skill_cache is None:
            # The fetch is still in flight: the popup opens now with a loading
            # placeholder, the items fill in when it lands — Enter is held all
            # the meanwhile, so a half-typed mention can never be sent.
            self._skill_items = []
            self._skill_active = 0
            menu.set_options([Option("正在加载技能…", disabled=True)])
            menu.highlighted = None
            self._skill_open = True
            menu.add_class("visible")
            try:
                self._skill_cache = await self.service.skills(self.session_id)
            except httpx.HTTPError as e:
                self._render(self.view.note(f"取技能列表失败：{_err(e)}"))
                self._skill_cache = []
        if self._skill_dismissed == query or skill_query(self.query_one("#editor", Editor).text) != query:
            return  # Esc dismissed it, or the draft moved on while we fetched
        self._skill_items = filter_skills(self._skill_cache, query)
        self._skill_active = 0
        menu = self.query_one("#skill-menu", OptionList)
        if self._skill_items:
            menu.set_options([Option(self._skill_option(s)) for s in self._skill_items])
            menu.highlighted = 0
        else:
            menu.set_options([Option("没有匹配的技能", disabled=True)])
            menu.highlighted = None
        self._skill_open = True
        menu.add_class("visible")

    @staticmethod
    def _skill_option(skill: dict) -> str:
        name = str(skill.get("name") or "")
        desc = str(skill.get("description") or skill.get("path") or "")
        if len(desc) > 40:
            desc = desc[:39] + "…"
        suffix = " [系统]" if skill.get("system") else ""
        return f"/{name}{suffix}  {desc}".rstrip()

    def _hide_skill_popup(self) -> None:
        self._skill_open = False
        self._skill_items = []
        self._skill_active = 0
        try:
            self.query_one("#skill-menu", OptionList).remove_class("visible")
        except Exception:
            pass  # the app is closing

    def close_skill_popup(self) -> None:
        """Esc: keep it closed until the name field changes again."""
        try:
            self._skill_dismissed = skill_query(self.query_one("#editor", Editor).text)
        except Exception:
            self._skill_dismissed = None
        self._hide_skill_popup()

    def move_skill(self, delta: int) -> None:
        if not self._skill_items:
            return
        self._skill_active = move_active(len(self._skill_items), self._skill_active, delta)
        self.query_one("#skill-menu", OptionList).highlighted = self._skill_active

    async def confirm_skill(self) -> None:
        if not self._skill_items:
            return
        skill = self._skill_items[min(self._skill_active, len(self._skill_items) - 1)]
        editor = self.query_one("#editor", Editor)
        text, caret = apply_skill(editor.text, str(skill.get("name") or ""))
        editor.load_text(text)
        row = text[:caret].count("\n")
        col = caret - (text.rfind("\n", 0, caret) + 1)
        editor.move_cursor((row, col))
        self._skill_dismissed = None
        self._hide_skill_popup()

    def _focus_editor(self) -> None:
        if self._closing:
            return
        try:
            editor = self.query_one("#editor", Editor)
        except Exception:
            return
        if self.focused is not editor:
            self.set_focus(editor)

    async def on_unmount(self) -> None:
        self._closing = True
        if self._stream_task:
            self._stream_task.cancel()
        if self.service is not None:
            try:
                await self.service.aclose()
            except Exception:
                pass

    async def _open_session(self, session: dict) -> None:
        """Point the TUI at a session: reset the view and replay its history.

        The history comes from the stream itself: connecting with after=0
        first replays every stored event, then goes live. The session detail
        supplies the instructions, so the replay needs no further requests.
        """
        self.session_id = session["id"]
        self.view = SessionView()
        self.view.session = session
        self._block_widgets = []
        self._streaming = {}
        self._activity_items = []
        self._skill_cache = None
        self._skill_dismissed = None
        self._hide_skill_popup()
        self._scroll.remove_children()
        detail = session if "tasks" in session else await self.service.session(self.session_id)
        self.view.session = detail
        self.view.preload(detail.get("tasks") or [])
        self._start_stream(after=0)
        await self._refresh_activity()
        self._scroll.scroll_end(animate=False)
        self._focus_editor()

    def _start_stream(self, after: int | None = None) -> None:
        if self._stream_task:
            self._stream_task.cancel()
        self._stream_task = asyncio.create_task(self._stream_worker(after))

    async def _stream_worker(self, after: int | None = None) -> None:
        """Follow the session's event stream, reconnecting until the app closes.

        The first run replays the stored backlog (after=0 unless told otherwise);
        a reconnect replays only what is missing, and the view drops duplicates.
        Streamed text is not stored, so text streamed during a gap stays
        missing until the model call that produced it arrives.
        """
        while not self._closing:
            sid = self.session_id
            try:
                async for ev in self.service.stream(sid, self.view.last_event_id if after is None else after):
                    after = None
                    if self._closing or sid != self.session_id:
                        return
                    await self._handle_event(ev)
                self._connected = False
                self._refresh_status()
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, OSError):
                self._connected = False
                self._refresh_status()
            except Exception as e:  # a bug must not kill the stream silently
                self._connected = False
                self._refresh_status()
                self._render(self.view.note(f"连接出错：{_err(e)}"))
            if not self._closing:
                await asyncio.sleep(1.0)

    async def _refresh_activity(self) -> None:
        """The status bar's activity count, read again (ADR 0034)."""
        try:
            self.view.activity_count = int((await self.service.activity(self.session_id)).get("count") or 0)
        except (httpx.HTTPError, ValueError, TypeError):
            pass  # an older service, or a hiccup: the bar keeps what it had
        self._refresh_status()

    async def _handle_event(self, ev: dict) -> None:
        if ev.get("type") == "activity":
            # Not part of the trace: what hangs on the session changed.
            await self._refresh_activity()
            return
        if ev.get("type") == "caught_up" or "task_id" not in ev:
            return  # stream markers carry nothing to show
        actions: list = []
        tid = ev.get("task_id")
        if tid:
            if tid not in self.view.tasks:
                # A turn submitted from somewhere else (the panel): fetch its instruction.
                try:
                    task = await self.service.task(tid)
                    actions += self.view.add_user(tid, turn_text(task), await self._turn_images(tid, task))
                except httpx.HTTPError:
                    actions += self.view.add_user(tid, "")
            else:
                actions += self.view.ensure_user(tid)  # the turn's first event, instruction known
        actions += self.view.apply(ev)
        self._render(actions)
        status = (ev.get("data") or {}).get("status")
        if ev["type"] == "status" and status in FINAL_STATUSES:
            self._focus_editor()  # the turn ended: the caret belongs back in the input

    async def _turn_images(self, task_id: str, task: dict) -> list[dict]:
        """The images of a turn fetched alone: the task carries only their ids,
        so their sizes come from the session detail, unless this TUI's own
        send has already recorded them."""
        images = attachment_list(task.get("attachments"))
        if not images or all("width" in i for i in images):
            return images
        known = (self.view.tasks.get(task_id) or {}).get("images")
        if known:
            return known
        try:
            detail = await self.service.session(self.session_id)
        except httpx.HTTPError:
            return images
        row = next((t for t in detail.get("tasks") or [] if t.get("id") == task_id), None)
        return attachment_list(row.get("attachments")) if row else images

    # -- sending ------------------------------------------------------------
    async def submit_editor(self) -> None:
        """Enter: run a command or send the message. The draft (text and images)
        is cleared only once that went through; a refusal leaves it to fix."""
        editor = self.query_one("#editor", Editor)
        raw = editor.text.strip()
        if not raw:
            return
        text, images = draft_message(raw, self._draft_images)
        if images and not text:
            self._render(self.view.note("发图必须配文字"))
            return
        if raw.startswith("/"):
            done = await self._command(text, images)
        else:
            done = await self._send(text, images)
        if done:
            self._clear_draft()

    def _clear_draft(self) -> None:
        self._draft_images = {}
        try:
            self.query_one("#editor", Editor).clear()
        except Exception:
            pass  # the app is closing

    async def _send(self, text: str, images: list[dict] | None = None) -> bool:
        """Send a message, with the draft's images. It cuts in (ADR 0036): a turn
        in progress is stopped and this message starts at once. Only a
        compaction is not interrupted; the message then waits for it in the
        service. Returns whether it was sent."""
        images = list(images or [])
        try:
            sent = await self.service.interject(self.session_id, text, attachments=[i["id"] for i in images])
        except httpx.HTTPError as e:
            self._render(self.view.note(f"发送失败：{_err(e)}"))
            return False
        actions = self.view.add_user(sent["task_id"], text, images)
        if sent.get("waiting"):
            actions += self.view.note("正在压缩上下文，这条消息已排队，压缩完成后开始。")
        self._render(actions)
        self._refresh_status()
        return True

    # -- images (ADR 0053) ----------------------------------------------------
    def take_paste(self, text: str) -> bool:
        """Whether a paste is taken as images rather than inserted as text: one
        with no text (the clipboard may hold an image, which a terminal cannot
        paste), or the path of image files (a terminal pastes a dragged file
        as its path). Taking it starts reading and uploading the images; a
        paste that is only existing local paths gets an "imported as file
        references" notice even while staying text (spec 0103)."""
        if not text.strip():
            if not self.view.vision:
                if not text:
                    self.notify(f"粘贴的内容是空的。{VISION_OFF}后才能粘贴图片", severity="warning")
                return False
            self._attach_later(clipboard=True, fallback=text)
            return True
        wsl = in_wsl()
        paths = pasted_image_paths(text, wsl=wsl)
        if not paths:
            # A dragged non-image file or folder arrives as its path and stays
            # text; say so when the whole paste is existing local paths.
            if pasted_file_paths(text, wsl=wsl):
                self.notify("已按文件路径引入", severity="information")
            return False
        if not self.view.vision:
            self.notify(f"粘贴的是图片文件路径，已按文件路径引入。{VISION_OFF}后才能作为图片发送", severity="warning")
            return False
        self._attach_later(paths=paths)
        return True

    def paste_image(self) -> None:
        """Alt+V: attach the image on the system clipboard."""
        if not self.view.vision:
            self.notify(VISION_OFF, severity="warning")
            return
        self._attach_later(clipboard=True)

    def _attach_later(self, paths: list[str] | None = None, clipboard: bool = False, fallback: str = "") -> None:
        self.run_worker(self._attach(paths or [], clipboard, fallback), group="images", exit_on_error=False)

    async def _attach(self, paths: list[str], clipboard: bool, fallback: str = "") -> None:
        """Read, shrink and upload images one by one, each landing in the
        editor as a token at the caret. `fallback` is the whitespace a paste
        brought, inserted after all when the clipboard holds no image."""
        async with self._attaching:
            if clipboard:
                data = await asyncio.to_thread(read_clipboard_image)
                if data is None:
                    if fallback:
                        self._insert_in_editor(fallback)
                    elif can_read_image():
                        self.notify("剪贴板里没有图片", severity="warning")
                    else:
                        self.notify("这里没有读剪贴板图片的工具（Linux 需要 wl-paste 或 xclip）；"
                                    "可以粘贴或拖入图片文件", severity="warning")
                    return
                await self._attach_one(data, "剪贴板图片")
            for path in paths:
                try:
                    data = await asyncio.to_thread(read_image_file, path)
                except ImageRefused as e:
                    self.notify(str(e), severity="warning")
                    continue
                if not await self._attach_one(data, os.path.basename(path)):
                    return

    async def _attach_one(self, data: bytes, label: str) -> bool:
        """One image into the draft. False when the message is full."""
        editor = self.query_one("#editor", Editor)
        if len(present_numbers(editor.text, self._draft_images)) >= MAX_PER_MESSAGE:
            self.notify(f"每条消息最多 {MAX_PER_MESSAGE} 张图片", severity="warning")
            return False
        try:
            prepared = await asyncio.to_thread(prepare_image, data)
            info = await self.service.upload_image(prepared.data, prepared.filename, prepared.mime)
            image = {"id": info["id"], "width": info.get("width") or prepared.width,
                     "height": info.get("height") or prepared.height}
        except ImageRefused as e:
            self.notify(f"{label}：{e}", severity="warning")
            return True
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:  # refused, or an odd answer
            self.notify(f"{label}上传失败：{_err(e)}", severity="error")
            return True
        n = next_number(editor.text, self._draft_images)
        self._draft_images[n] = image
        self._insert_in_editor(placeholder(n) + " ")
        self.notify(f"已添加图片 #{n}（{image['width']}×{image['height']}，{len(prepared.data) // 1024} KB）")
        return True

    def _insert_in_editor(self, text: str) -> None:
        editor = self.query_one("#editor", Editor)
        result = editor.insert(text, editor.cursor_location)
        editor.move_cursor(result.end_location)
        self._focus_editor()

    async def _image_command(self, args: list[str]) -> None:
        """/image shows the session's image switch, read afresh (the panel may
        have changed it); /image on|off sets it (ADR 0053)."""
        arg = args[0].lower() if args else ""
        if arg not in ("", "on", "off"):
            self._render(self.view.note("用法：/image 查看图片开关；/image on 开启；/image off 关闭"))
            return
        if not arg:
            try:
                detail = await self.service.session(self.session_id)
                self.view.vision = bool((detail.get("options") or {}).get("vision"))
            except httpx.HTTPError:
                pass  # show what was last known
            self._refresh_status()
            if self.view.vision:
                self._render(self.view.note(
                    "图片：开 · Alt+V 贴剪贴板里的图片，或粘贴、拖入图片文件；每条消息最多 5 张，要配文字；"
                    "删掉输入框里的 [图片 #n] 就不发这张 · /image off 关闭"))
            else:
                self._render(self.view.note("图片：关 · /image on 开启后才能发图"))
            return
        on = arg == "on"
        try:
            await self.service.set_vision(self.session_id, on)
        except httpx.HTTPError as e:
            self._render(self.view.note(f"设置图片开关失败：{_err(e)}"))
            return
        self.view.vision = on
        self._refresh_status()
        self._render(self.view.note(
            "已开启图片，下一轮生效：Alt+V 贴剪贴板里的图片，或粘贴、拖入图片文件。" if on
            else "已关闭图片，下一轮生效：历史里的图片只以占位交给模型，也不能再发图。"))

    async def _memory_command(self, args: list[str]) -> None:
        """/memory shows the session's memory switch, read afresh (the panel may
        have changed it); /memory on|off sets it (ADR 0054)."""
        arg = args[0].lower() if args else ""
        if arg not in ("", "on", "off"):
            self._render(self.view.note("用法：/memory 查看记忆开关；/memory on 开启；/memory off 关闭"))
            return
        if not arg:
            try:
                detail = await self.service.session(self.session_id)
                self.view.memory = (detail.get("options") or {}).get("memory") is not False
            except httpx.HTTPError:
                pass  # show what was last known
            self._refresh_status()
            if self.view.memory:
                self._render(self.view.note(
                    "记忆：开 · 模型可以查、写记忆条目，并在共用数据库里执行 SQL；所有会话共用 · /memory off 关闭"))
            else:
                self._render(self.view.note("记忆：关 · 模型拿不到记忆工具和共用数据库 · /memory on 开启"))
            return
        on = arg == "on"
        try:
            await self.service.set_memory(self.session_id, on)
        except httpx.HTTPError as e:
            self._render(self.view.note(f"设置记忆开关失败：{_err(e)}"))
            return
        self.view.memory = on
        self._refresh_status()
        self._render(self.view.note(
            "已开启记忆，下一轮生效：模型可以查、写记忆条目，并在共用数据库里执行 SQL。" if on
            else "已关闭记忆，下一轮生效：模型拿不到记忆工具和共用数据库。"))

    async def _agent_command(self, args: list[str]) -> None:
        """/agent lists the available agents and marks the current one;
        /agent <名字> switches the conversation from the next turn on, and
        /agent main goes back to the main agent (spec 0116 §9). The service
        applies the agent's model silently, so the session is re-read."""
        if len(args) > 1:
            self._render(self.view.note("用法：/agent 列出；/agent <名字> 切换；/agent main 切回主 agent"))
            return
        if not args:
            try:
                items = (await self.service.agents(self.cwd)).get("items") or []
            except httpx.HTTPError as e:
                self._render(self.view.note(f"读取 agent 列表失败：{_err(e)}"))
                return
            try:
                self.view.session = await self.service.session(self.session_id)
            except httpx.HTTPError:
                pass  # the list itself is still useful; keep the last known agent
            self._refresh_status()
            self._render(self.view.note(agent_overview(items, self.view.agent)))
            return
        name = args[0]
        if name == "main":
            name = ""
        try:
            await self.service.set_agent(self.session_id, name)
        except httpx.HTTPError as e:
            self._render(self.view.note(f"切换 agent 失败：{_err(e)}"))
            return
        self.view.agent = name
        try:
            self.view.session = await self.service.session(self.session_id)
        except httpx.HTTPError:
            pass  # the local switch stands; a later stream event re-reads it
        self._refresh_status()
        self._render(self.view.note(
            f"已切回主 agent，下一轮生效。" if not name else f"已切换到 {name}，下一轮生效。"))

    async def action_cancel_turn(self) -> None:
        """Escape: stop the running turn."""
        if self.view.running_task:
            try:
                await self.service.cancel(self.view.running_task)
            except httpx.HTTPError as e:
                self._render(self.view.note(f"取消失败：{_err(e)}"))

    async def _command(self, text: str, images: list[dict] | None = None) -> bool:
        """Run a command. Returns whether the draft is done with: False keeps
        it, for a refusal the user can fix. Only a skill's message carries the
        draft's images; /compact refuses them (ADR 0053)."""
        parts = text.split()
        cmd = parts[0].lower()
        done = True
        if images and cmd == "/compact":
            self._render(self.view.note("/compact 不能带图片：删掉输入框里的 [图片 #n] 再压缩"))
            return False
        if cmd == "/help":
            self._render(self.view.note("命令：" + COMMANDS))
        elif cmd == "/model":
            await self._model_command(parts[1:])
        elif cmd == "/mcp":
            await self._mcp_command(" ".join(parts[1:]))
        elif cmd == "/compact":
            await self._compact_command(text[len(parts[0]):].strip())
        elif cmd == "/activity":
            await self._activity_command(parts[1:])
        elif cmd == "/image":
            await self._image_command(parts[1:])
        elif cmd == "/memory":
            await self._memory_command(parts[1:])
        elif cmd == "/agent":
            await self._agent_command(parts[1:])
        elif cmd == "/new":
            await self._new_session()
        elif cmd == "/cwd":
            self._render(self.view.note(f"工作目录：{self.cwd}"))
        elif cmd == "/copy":
            reply = next((b["text"] for b in reversed(self.view.blocks)
                          if b.get("kind") == "assistant" and b.get("text")), "")
            if reply:
                self.copy_to_clipboard(reply)
                self._render(self.view.note(f"已复制上一条回复（{len(reply)} 个字符）"))
            else:
                self._render(self.view.note("还没有可以复制的回复"))
        elif cmd == "/cancel":
            await self.action_cancel_turn()
        elif cmd in ("/quit", "/q", "/exit"):
            self.exit()
        elif await self._is_skill(parts[0][1:]):
            # "/name ..." of a skill of the working directory is a message: the
            # service attaches that skill's instructions to it.
            done = await self._send(text, images)
        else:
            self._render(self.view.note(f"未知命令 {cmd}（/help 查看命令）"))
        self._focus_editor()
        return done

    async def _is_skill(self, name: str) -> bool:
        try:
            return any(s.get("name") == name for s in await self.service.skills(self.session_id))
        except httpx.HTTPError:
            return False

    async def _activity_command(self, args: list[str]) -> None:
        """/activity lists what hangs on the session (ADR 0034): scheduled
        tasks, background shells and the AgentTasks its turns started, numbered.
        /activity <编号> shows one in full (a shell with the tail of its output);
        /activity cancel <编号> cancels it. The numbers are those of the last list."""
        usage = "用法：/activity 列出；/activity <编号> 看详情；/activity cancel <编号> 取消"
        cancel = bool(args) and args[0].lower() == "cancel"
        number = args[1] if cancel and len(args) > 1 else (args[0] if args and not cancel else "")
        if args and not number.isdigit():
            self._render(self.view.note(usage))
            return
        try:
            if not args:
                snap = await self.service.activity(self.session_id)
                self._activity_items = activity_listed(snap.get("items") or [])
                self.view.activity_count = int(snap.get("count") or 0)
                self._refresh_status()
                self._render(self.view.note(activity_overview(self._activity_items)))
                return
            if not 1 <= int(number) <= len(self._activity_items):
                self._render(self.view.note("没有这个编号：先用 /activity 列出，再用列表里的编号。"))
                return
            item = self._activity_items[int(number) - 1]
            if cancel:
                await self.service.cancel_activity(self.session_id, item)
                self._render(self.view.note(f"已取消 {number}. {item['id']}"))
                await self._refresh_activity()
                return
            peek = await self.service.shell(self.session_id, item["id"]) if item["type"] == "shell" else None
            self._render(self.view.note(activity_detail(item, peek)))
        except httpx.HTTPError as e:
            self._render(self.view.note(f"后台活动操作失败：{_err(e)}"))

    async def _compact_command(self, instructions: str) -> None:
        """/compact [what to keep]: the service replaces the history the model
        sees by a progress summary. It is a turn of the session, so it waits
        behind a turn in progress and shows up in the transcript."""
        try:
            task_id = await self.service.compact(self.session_id, instructions)
        except Busy:
            self._render(self.view.note("这个会话还没有对话历史，没有可压缩的内容"))
            return
        except httpx.HTTPError as e:
            self._render(self.view.note(f"压缩失败：{_err(e)}"))
            return
        self._render(self.view.add_user(task_id, f"/compact {instructions}".strip()))
        self._refresh_status()

    async def _mcp_command(self, which: str) -> None:
        """/mcp lists the MCP servers the service is configured with: its own
        task tools and the downstream servers. /mcp <name or number> lists one
        server's tools. Read-only: they are configured in the panel."""
        try:
            meta = await self.service.meta()
            settings = await self.service.settings()
            servers = await self.service.downstream()
        except httpx.HTTPError as e:
            self._render(self.view.note(f"读取 MCP 配置失败：{_err(e)}"))
            return
        sub_agents = None  # this conversation's sub-agents switch: it alone decides the task tools
        if self.session_id:
            try:
                detail = await self.service.session(self.session_id)
                sub_agents = (detail.get("options") or {}).get("tasks") is not False
            except httpx.HTTPError:
                pass
        self._render(self.view.note(mcp_overview(meta, settings, servers, which, sub_agents)))

    async def _model_command(self, args: list[str]) -> None:
        """/model lists the models and the session's choice. /model auto|usage|speed|delivery|high|low
        selects automatically (auto = follow the system's model_sort_chat); /model <编号>
        pins the session to that model, with no automatic switching. /model last
        pins the session to the last-used model, a snapshot of the global record
        taken right now (ADR 0027). /model random has the service draw one model
        now and pins the session to it (ADR 0033)."""
        try:
            models = await self.service.models()
            settings = await self.service.settings()
        except httpx.HTTPError as e:
            self._render(self.view.note(f"读取模型失败：{_err(e)}"))
            return
        system_order = settings.get("model_sort_chat") or "high"
        sess = self.view.session or {}
        if args:
            arg = args[0].strip().lower()
            body: dict | None = None
            if arg == "last":
                # The last-used model (ADR 0027): one-shot snapshot of the global
                # record, pinned like any other model.
                try:
                    last_id = int((await self.service.settings()).get("last_chat_model_id") or 0)
                except httpx.HTTPError as e:
                    self._render(self.view.note(f"读取上次模型失败：{_err(e)}"))
                    return
                if last_id < 1 or not next((m for m in models if m["id"] == last_id), None):
                    self._render(self.view.note("还没有记录过使用的模型，或该模型已被删除。"))
                    return
                body = {"model_id": last_id}
            elif arg == "random":
                # Drawn by the service, uniform over the enabled models that are
                # not cooling down, and pinned like any other model (ADR 0033).
                try:
                    await self.service.set_session_model(self.session_id, {"random_model": True})
                    drawn = int((await self.service.session(self.session_id)).get("model_id") or 0)
                except httpx.HTTPError as e:
                    self._render(self.view.note(f"随机选模型失败：{_err(e)}"))
                    return
                sess["model_id"], sess["auto_order"] = drawn, None
                name = next((model_label(m) for m in models if m["id"] == drawn), "?")
                self._render(self.view.note(
                    f"随机抽中 {name}，本会话钉死为它：不再自动切换；失败重试 3 次后本轮停止。"))
                return
            elif arg in ("auto", "usage", "speed", "delivery", "high", "low"):
                body = {"auto_order": arg}
            elif arg.isdigit() and 1 <= int(arg) <= len(models):
                body = {"model_id": models[int(arg) - 1]["id"]}
            if body is None:
                self._render(self.view.note(
                    f"用法：/model 列出；/model auto（跟随系统设置）|usage|speed|delivery|high|low 自动；"
                    f"/model last 钉死最后选用的模型；/model random 随机抽一个并钉死；/model <编号 1–{len(models)}> 钉死该模型。"))
                return
            try:
                await self.service.set_session_model(self.session_id, body)
            except httpx.HTTPError as e:
                self._render(self.view.note(f"设置失败：{_err(e)}"))
                return
            if "model_id" in body:
                sess["model_id"], sess["auto_order"] = body["model_id"], None
                m = models[int(arg) - 1]
                self._render(self.view.note(
                    f"本会话钉死为 {model_label(m)}：不再自动切换；失败重试 3 次后本轮停止。"))
            else:
                sess["model_id"], sess["auto_order"] = None, (None if arg == "auto" else arg)
                shown = f"跟随系统设置（{system_order}）" if arg == "auto" else arg
                self._render(self.view.note(f"本会话改为自动选择：{shown}，下一轮生效。"))
            return
        # no argument: show what is in effect and the choices
        pinned = int(sess.get("model_id") or 0)
        stored = sess.get("auto_order")
        if pinned:
            head = f"会话模型：钉死 {next((model_label(m) for m in models if m['id'] == pinned), '（已删除）')}"
        else:
            head = f"会话模型：自动（{stored or '跟随系统设置：' + system_order}） · /model <编号> 钉死"
        lines = [head, "自动：/model auto（系统设置）· usage · speed · high · low · /model last 最后选用的模型 · /model random 随机抽一个钉死"]
        for n, m in enumerate(models, 1):
            marks = []
            if not (m["enabled"] and m["provider_enabled"]):
                marks.append("已停用")
            elif m["cooldown_until"] > time.time():
                marks.append(f"冷却到 {_hm(m['cooldown_until'])}")
            if m["id"] == pinned:
                marks.append("本会话钉死")
            lines.append(f"{n}. {model_label(m)} · 第 {m['tier']} 档 · 上下文 {fmt_tokens(m['context_window'])}"
                         + (f" · {'、'.join(marks)}" if marks else ""))
        for line in lines:
            self._render(self.view.note(line))

    async def _new_session(self) -> None:
        try:
            session = await self.service.create_session(self.cwd)
        except httpx.HTTPError as e:
            self._render(self.view.note(f"建新会话失败：{_err(e)}"))
            return
        await self._open_session(session)

    # -- rendering ----------------------------------------------------------
    def _render(self, actions: list) -> None:
        if not actions:
            return
        stick = self._at_bottom()
        for action in actions:
            self._render_one(action)
        if stick:
            self._scroll.scroll_end(animate=False)

    def _render_one(self, action: tuple) -> None:
        kind = action[0]
        if kind == "add":
            widget = self._widget_for(action[1])
            self._block_widgets.append(widget)
            self._scroll.mount(widget)
        elif kind == "insert":
            index, block = action[1], action[2]
            widget = self._widget_for(block)
            self._block_widgets.insert(index, widget)
            before = self._block_widgets[index + 1] if index + 1 < len(self._block_widgets) else None
            self._scroll.mount(widget, before=before)
        elif kind == "update":
            block = action[2]
            self._block_widgets[action[1]].update(user_display(block) if block.get("kind") == "user" else block["text"])
        elif kind == "delta":
            widget = self._streaming.get(action[1])
            if widget is None:  # first content of this turn
                widget = Static("", classes="assistant")
                self._streaming[action[1]] = widget
                self._scroll.mount(widget)
            widget.update(action[2])
        elif kind == "clear_delta":
            widget = self._streaming.pop(action[1], None)
            if widget:
                widget.remove()
        elif kind == "stats":
            self._refresh_status()

    def _widget_for(self, block: dict) -> Any:
        kind = block["kind"]
        if kind == "user":
            return Static(user_display(block), classes="user")
        if kind == "assistant":
            return Markdown(block["text"] or "", classes="assistant")
        if kind == "tool":
            title = tool_title(block)
            rows = []
            raw = block.get("input")
            if raw:
                pretty = _pretty_json(raw)
                if len(pretty) > TOOL_INPUT_CAP:
                    pretty = pretty[:TOOL_INPUT_CAP] + "\n[已截断，完整参数在面板的处理过程里]"
                rows.append(Static("输入", classes="tool-label"))
                rows.append(Static(pretty, classes="toolout"))
            output = block["output"] or "（无输出）"
            if len(output) > TOOL_OUTPUT_CAP:
                output = output[:TOOL_OUTPUT_CAP] + "\n[已截断，完整输出在面板的处理过程里]"
            rows.append(Static("输出", classes="tool-label"))
            rows.append(Static(output, classes="toolout"))
            if block.get("images"):
                rows.append(Static(tool_images_text(block["images"]), classes="tool-label"))
                rows.append(Static(tool_image_lines(block["images"]), classes="toolout"))
            collapsible = Collapsible(*rows, title=title)
            collapsible.add_class("tool-error" if block["is_error"] else "tool")
            return collapsible
        if kind == "compaction":
            rows = []
            if block.get("summary"):
                rows.append(Static("摘要", classes="tool-label"))
                rows.append(Static(block["summary"], classes="toolout"))
            collapsible = Collapsible(*rows, title=block["text"])
            collapsible.add_class("compaction")
            return collapsible
        return Static(block["text"], classes="system")  # system

    def _at_bottom(self) -> bool:
        return self._scroll.scroll_offset.y >= self._scroll.max_scroll_y - 2

    def _refresh_status(self) -> None:
        bar = self.query_one("#statusbar", Static)
        bar.update(self.view.status_text(self._connected))
