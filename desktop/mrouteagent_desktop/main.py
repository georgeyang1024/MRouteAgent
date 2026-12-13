"""mrouteagent as a desktop program: the panel in its own window.

The window is a client of the Python service (`mrouteagent serve`) and can
also run one itself (ADR 0065, revised 2026-12-13): no agent, no database and
no MCP endpoint of its own until it starts one.

Where the service comes from, in this order (ADR 0065):

1. One that already answers at the address: the window opens on it.
2. A start command from the settings (`start`): run it, then wait for the
   service to answer.
3. When the address is this machine: the `mrouteagent` command on this machine's
   PATH, run as `mrouteagent serve --port <the address's port>`, its output
   appended to `<data dir>/serve.log`.
4. On Windows, after that: the `mrouteagent` command on the PATH of the default
   WSL distribution (its login shell), run the same way inside WSL.
5. The service bundled with this program, run in this same process, in a
   thread beside the window's GUI loop.

While 2–5 run, the window is already open and says what it is doing; once
the service answers, the panel replaces that page. The services of steps 2–4
are detached from the window and keep running when it closes, and the window
never stops them; the bundled one is part of this process and stops when the
program exits.

The tray (ADR 0118): closing the window hides it to a tray icon instead of
exiting; the tray's menu has "Show panel" (one click on the icon does that
too) and "Exit". Exiting ends the program, which stops the bundled in-process
service with it — the services of steps 2–4 are detached and keep running.
Where no tray can be created (a GNOME desktop without an extension, say),
closing exits as it always did. A second launch of the program asks the first
one, over a loopback port, to show its window, and quits.

What the window adds over a browser tab is that nobody has to type an access
token every time. It reads one from the token file (`<data dir>/token`, the
same file the terminal chat uses; or `--token` / `MROUTEAGENT_TOKEN`) and puts it
where the panel keeps its own, so the panel opens signed in. The service never
hands a token to a caller that does not already have one; without a token file
the panel shows its sign-in form, as in a browser. A token the service rejects
is not put into the panel, and a token file holding one is emptied: the next
start does not try it again, and the token the panel keeps (one typed into its
sign-in form) is not overwritten with it.

Settings that differ from the defaults (another port, a start command) live in
`<data dir>/desktop.json`, so the program itself starts without arguments;
command-line options override the file. On Windows, a settings file or token
file that this machine's data directory does not have is looked for in the data
directory inside WSL: with the service in WSL, everything is configured there.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_PORT = 8730
WSL_TIMEOUT_S = 30  # reading a file from WSL may have to boot it first
# 等拉起的服务应答的默认上限：窗口已经开着，多等一会儿好过 WSL 冷启动时误报失败（ADR 0065）
DEFAULT_START_TIMEOUT_S = 60.0
SERVE_LOG = "serve.log"  # 拉起的服务的输出，在服务所在系统的数据目录里
LOG_TAIL_LINES = 20  # 等不到应答时，失败页附上日志的这么多行
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TOKEN_KEY = "mrouteagent-token"  # the localStorage key of the panel (frontend/src/api.js)
TITLE = "MRouteAgent"
SERVICE_NAME = "mrouteagent"  # /api/meta name: the service's identity, not its display title
# 单实例唤醒端口 = 服务端口 + 10（ADR 0118）：同一个服务地址共用一个桌面实例
ACTIVATION_PORT_OFFSET = 10
TRAY_HINT = "tray-hint-shown"  # 首次藏托盘的提示给过了的标记（数据目录里）


def get_json(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def is_up(base_url: str) -> bool:
    try:
        return get_json(base_url + "/api/meta").get("name") == SERVICE_NAME
    except (OSError, ValueError, AttributeError):
        return False


def start_service(command: str) -> None:
    """Run the user's start command and do not wait for it: it may be the
    service itself, in the foreground."""
    # 只用 CREATE_NO_WINDOW：Windows 上它和 DETACHED_PROCESS 一起用会被系统
    # 忽略（文档规定两者互斥），cmd.exe 便不带控制台，它启动的 wsl.exe 这类
    # 控制台程序只好自己新建一个控制台，黑窗就是这么来的（ADR 0065）。
    # 只有 CREATE_NO_WINDOW 时 cmd.exe 的控制台是隐藏的，子进程都继承它。
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW
    subprocess.Popen(command, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags, env=child_env())


def child_env() -> dict:
    """拉起服务用的环境变量。打包成独立程序时（PyInstaller），引导器把
    LD_LIBRARY_PATH 一类变量指向了窗口自带的库、原值存在 `<名字>_ORIG` 里；
    不还原的话，服务那边的 Python 会加载到窗口自带的库。"""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        for key in ("LD_LIBRARY_PATH", "LIBPATH", "DYLD_LIBRARY_PATH"):
            original = env.pop(key + "_ORIG", None)
            if original is not None:
                env[key] = original
            else:
                env.pop(key, None)
    return env


def spawn_detached(command: list[str], **kw) -> subprocess.Popen:
    """在后台启动一个和窗口脱离的进程：窗口关了它照旧运行（ADR 0065）。

    Windows 上用隐藏的控制台（CREATE_NO_WINDOW），不用 DETACHED_PROCESS：
    mrouteagent.exe 这类启动器会再起一个 python.exe，父进程完全没有控制台时
    子进程会另弹一个控制台窗口。能脱离窗口所在的作业对象就脱离，作业
    不允许时退回不脱离（关窗口不会结束它，只是少一层保险）。"""
    kw.setdefault("stdin", subprocess.DEVNULL)
    kw.setdefault("env", child_env())
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **kw)
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:
        return subprocess.Popen(command, creationflags=flags, **kw)


def is_local(base_url: str) -> bool:
    """窗口要连的是不是本机的服务：只有本机的才自动拉起，指向别的机器时只连不拉。"""
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def url_port(base_url: str) -> int:
    """窗口要连的端口，拉起服务时用它：desktop.json 里只写了 url 的也能拉到对的端口。"""
    parts = urllib.parse.urlsplit(base_url)
    try:
        port = parts.port
    except ValueError:  # 端口写错了：按协议的默认端口
        port = None
    return port or (443 if parts.scheme == "https" else 80)


def shown(command: list[str]) -> str:
    """一条命令显示给人看的样子，按本机 shell 的引号习惯。"""
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def serve_command(port: int) -> list[str]:
    """拉起服务的参数：只定端口，监听地址和数据目录用服务自己的默认值。"""
    return ["serve", "--port", str(port)]


def bundled_available() -> bool:
    """第⑤步自带服务在不在（ADR 0065 修订）：只查服务模块找不找得到，
    不真正 import——导入会把 fastapi、识别模型运行时这些服务的依赖提前拖进
    窗口进程，而窗口平时只是客户端，不该付这份代价。"""
    from importlib.util import find_spec
    try:
        return find_spec("mrouteagent") is not None
    except (ImportError, ValueError):
        return False


class _ThreadWatch:
    """wait_for 的 process 参数替身：poll() 在线程活着时返回 None（没退出），
    线程结束（端口被占、启动报错）后返回非 None，等待就此打住（ADR 0065）。"""

    def __init__(self, thread: threading.Thread):
        self._thread = thread

    def poll(self):
        return None if self._thread.is_alive() else 0


def start_bundled(port: int) -> _ThreadWatch:
    """第⑤步：把自带的服务在窗口进程里跑起来（ADR 0065 修订）。服务在线程里
    跑 uvicorn，与窗口的 GUI 循环并存；线程是 daemon，进程一退出它就没了——
    从托盘退出=自带服务一并停止（ADR 0118），外部拉起的服务则不受影响。"""
    from mrouteagent.cli import serve_server
    server = serve_server(port=port)
    thread = threading.Thread(target=server.run, daemon=True, name="mrouteagent-service")
    thread.start()
    return _ThreadWatch(thread)


def find_local_mrouteagent() -> str | None:
    """本机 PATH 上的 mrouteagent 命令；没有时 None。只认 PATH，不猜安装目录。"""
    return shutil.which("mrouteagent")


def find_wsl_mrouteagent() -> str | None:
    """只在 Windows 上：WSL 默认发行版里，登录 shell 的 PATH 上的 mrouteagent；没有时 None。"""
    out = wsl_output("command -v mrouteagent")
    # 登录 shell 可能先打印别的东西（~/.profile 里的 echo），命令路径在最后一行
    last = (out or "").strip().splitlines()[-1:]
    return last[0].strip() if last and last[0].strip().startswith("/") else None


def launch_local(program: str, port: int) -> subprocess.Popen:
    """在本机后台拉起服务，输出追加进 `<数据目录>/serve.log`（新建时权限 600）。"""
    os.makedirs(data_dir(), exist_ok=True)
    fd = os.open(os.path.join(data_dir(), SERVE_LOG), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        return spawn_detached([program, *serve_command(port)], stdout=fd, stderr=subprocess.STDOUT)
    finally:
        os.close(fd)  # 子进程已经继承了这个文件，窗口这边不再需要


def wsl_serve_script(port: int) -> str:
    """在 WSL 里拉起服务的脚本：输出追加进 WSL 里的 `<数据目录>/serve.log`。

    日志在子 shell 里用 umask 077 新建，只收紧日志本身：服务进程不继承这个
    umask，模型在工作目录里新建的文件照旧是普通权限。用 exec 让服务顶替
    shell，在前台运行：启动它的 wsl.exe 活多久服务就活多久，WSL 发行版也
    不会因为没有会话而被关掉。"""
    args = " ".join(serve_command(port))
    return ('d="${MROUTEAGENT_HOME:-$HOME/.mrouteagent}"; mkdir -p "$d"; '
            '[ -e "$d/serve.log" ] || (umask 077; : > "$d/serve.log"); '
            f'exec mrouteagent {args} >> "$d/serve.log" 2>&1 < /dev/null')


def launch_wsl(port: int) -> subprocess.Popen:
    """在 WSL 里后台拉起服务，见 wsl_serve_script。"""
    return spawn_detached(["wsl", "-e", "sh", "-lc", wsl_serve_script(port)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def log_tail(where: str, lines: int = LOG_TAIL_LINES) -> str:
    """拉起的服务的日志最后几行（'local'/'bundled' 本机，'wsl' WSL 里），读不到时为空。"""
    if where == "wsl":
        return (wsl_output(f'tail -n {lines} "${{MROUTEAGENT_HOME:-$HOME/.mrouteagent}}/{SERVE_LOG}"') or "").strip()
    try:
        with open(os.path.join(data_dir(), SERVE_LOG), encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:]).strip()
    except OSError:
        return ""


@dataclass
class Outcome:
    """找服务、拉起服务的结果，失败页按它说明原因（ADR 0065）。"""

    # up：服务应答了；remote：地址不是本机，不拉起；missing：哪儿都没找到；
    # failed：拉起了（或执行了配置的命令）但等不到应答，或命令本身执行失败
    state: str
    how: str = ""  # 用的哪种办法：start（配置的启动命令）、local（本机 PATH）、wsl（WSL 里的 PATH）、bundled（自带服务）
    command: str = ""  # 执行的命令，显示给人看
    tried: list[str] = field(default_factory=list)  # 没找到时找过的地方：local、wsl
    log: str = ""  # 等不到应答时日志的最后几行（配置的命令的输出不归窗口管，没有这一项）
    error: str = ""  # 命令本身执行失败时的说明


def wait_for(base_url: str, seconds: float, process: subprocess.Popen | None = None) -> bool:
    """等服务应答；拉起的进程已经退出（端口被占、启动报错）就不再干等。"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if is_up(base_url):
            return True
        if process is not None and process.poll() is not None:
            return is_up(base_url)
        time.sleep(0.5)
    return is_up(base_url)


def bring_up(base_url: str, start: str | None, timeout: float,
             report: Callable[[str, str], None] = lambda how, command: None) -> Outcome:
    """服务没在应答时，按 ADR 0065 的顺序拉起它：配置的启动命令；地址是本机时，
    本机 PATH 上的 mrouteagent；Windows 上再找 WSL 里 PATH 上的 mrouteagent；
    最后用程序自带的服务在进程里跑（ADR 0065 修订）。
    report(how, command) 在动手前报告要做什么，给“正在启动”页显示。"""
    if start:
        # 配置的命令可能只是拉起服务就退出的脚本（如 start.sh），不按它的进程判断，也不读日志
        return launch_and_wait(base_url, timeout, "start", start, lambda: start_service(start), report)
    if not is_local(base_url):
        return Outcome("remote")
    port = url_port(base_url)
    report("search", "")
    program = find_local_mrouteagent()
    if program:
        return launch_and_wait(base_url, timeout, "local", shown([program, *serve_command(port)]),
                               lambda: launch_local(program, port), report)
    tried = ["local"]
    if sys.platform == "win32" and shutil.which("wsl"):
        program = find_wsl_mrouteagent()
        if program:
            return launch_and_wait(base_url, timeout, "wsl", f"wsl: {program} {' '.join(serve_command(port))}",
                                   lambda: launch_wsl(port), report)
        tried.append("wsl")
    # 第⑤步：自带的服务（ADR 0065 修订）。到这一步说明什么都没装：程序自己
    # 就是完整的应用。只有本机地址才会走到这里，remote 早在前面就返回了。
    if bundled_available():
        return launch_and_wait(base_url, timeout, "bundled", shown(["mrouteagent", *serve_command(port)]),
                               lambda: start_bundled(port), report)
    tried.append("bundled")
    return Outcome("missing", tried=tried)


def launch_and_wait(base_url: str, timeout: float, how: str, command: str,
                    launch: Callable[[], subprocess.Popen | None],
                    report: Callable[[str, str], None]) -> Outcome:
    """用一种办法拉起服务并等它应答。launch 返回拉起的进程时，进程退出就不再
    干等；等不到应答时附上该系统 serve.log 的最后几行（配置的命令除外）。"""
    report(how, command)
    try:
        process = launch()
    except OSError as e:
        return Outcome("failed", how, command, error=str(e))
    if wait_for(base_url, timeout, process):
        return Outcome("up", how, command)
    return Outcome("failed", how, command, log="" if how == "start" else log_tail(how))


def login_script(token: str) -> str:
    """JavaScript that signs the panel in. It runs after every page load; the
    reload happens only when the stored token had to change, so it settles
    after one round."""
    return (
        "(function () {"
        f"var key = {json.dumps(TOKEN_KEY)}, token = {json.dumps(token)};"
        "try {"
        "if (localStorage.getItem(key) !== token) { localStorage.setItem(key, token); location.reload(); }"
        "} catch (e) {}"
        "})()"
    )


# Marks the page as running inside this program. The panel hides what only
# makes sense in a browser: the sign-out button, since the window signs in by
# itself and would sign straight back in (frontend/src/style.css).
DESKTOP_MARK = "document.documentElement.setAttribute('data-desktop', '');"


def dropped_paths(event: dict) -> list[str]:
    """The full local paths of the files in a pywebview DOM drop event, in drop
    order. The page cannot see these — the browser's File has no path — pywebview
    adds them on the Python side (spec 0103)."""
    try:
        items = event["dataTransfer"]["files"]
    except (KeyError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    return [str(f["pywebviewFullPath"]) for f in items
            if isinstance(f, dict) and f.get("pywebviewFullPath")]


def drop_event_js(paths: list[str]) -> str:
    """JavaScript that hands the dropped paths to the page: a `pywebviewDrop`
    CustomEvent whose detail carries them (JSON keeps any quoting safe)."""
    return ("window.dispatchEvent(new CustomEvent('pywebviewDrop', "
            "{ detail: { paths: " + json.dumps(paths) + " } }))")


def watch_drops(window) -> None:
    """Forward dropped files' full paths to the panel once (spec 0103): the panel
    references the originals instead of uploading them. A page without the bridge
    (a browser tab) never hears the event and uploads instead."""
    if getattr(window, "_drops_watched", False):
        return
    window._drops_watched = True

    def on_drop(event, *_):  # a stray second argument is how some backends call it
        paths = dropped_paths(event)
        if not paths:
            return
        try:
            window.evaluate_js(drop_event_js(paths))
        except Exception:  # noqa: BLE001 - the window may be closing; the page falls back to uploading
            pass

    try:
        window.dom.document.events.drop += on_drop
    except Exception:  # noqa: BLE001 - an engine without DOM events: the page uploads, as in a browser
        pass


def page_script(token: str) -> str:
    """What runs in the page after every load: the desktop mark, and the sign-in when there is a token."""
    return DESKTOP_MARK + (login_script(token) if token else "")


# 窗口自己的页面（正在启动、失败）的样式：跟随系统的深浅色；html 的 lang
# 由页面里的脚本按系统语言设成 zh 或 en，只显示对应的一份（ADR 0065）。
PAGE_STYLE = (
    ":root { color-scheme: light dark; --bg: #f6f7f9; --fg: #1c2430; --muted: #5b6575; --code: #e7eaf0; }"
    "@media (prefers-color-scheme: dark) {"
    " :root { --bg: #141518; --fg: #d4d7dd; --muted: #8e95a2; --code: #23262c; } }"
    "body { font-family: system-ui, sans-serif; margin: 48px; line-height: 1.6;"
    " background: var(--bg); color: var(--fg); }"
    "code, pre { background: var(--code); border-radius: 4px; padding: 1px 5px; overflow-wrap: anywhere; }"
    "pre { padding: 10px 12px; white-space: pre-wrap; font-size: 12px; max-height: 45vh; overflow: auto; }"
    ".muted { color: var(--muted); }"
    "html:not([lang=zh]) .zh, html[lang=zh] .en { display: none; }"
)
LANG_SCRIPT = "document.documentElement.lang = /^zh/i.test(navigator.language || '') ? 'zh' : 'en'"

# 拉起服务的几种办法，页面上怎么称呼（中文, 英文）
HOW = {
    "start": ("执行配置的启动命令", "Running the start command from the settings"),
    "local": ("用本机的 mrouteagent 拉起服务", "Starting the mrouteagent installed on this machine"),
    "wsl": ("在 WSL 里拉起服务", "Starting the mrouteagent installed in WSL"),
    "bundled": ("启动程序自带的服务", "Starting the service bundled with this program"),
}


def window_page(zh: str, en: str) -> str:
    """窗口自己的页面：中英文各一份（都是已转义的 HTML），按系统语言只显示一份。"""
    return ("<!doctype html><meta charset='utf-8'><title>MRouteAgent</title>"
            f"<style>{PAGE_STYLE}</style><script>{LANG_SCRIPT}</script>"
            f"<body><div class='zh'>{zh}</div><div class='en'>{en}</div></body>")


def starting_page(how: str, command: str, timeout: float) -> str:
    """服务没在应答、正在拉起时窗口显示的页面：在做什么、用哪条命令、最多等多久。"""
    seconds = f"{timeout:g}"
    if how in HOW:
        zh = (f"<p>{HOW[how][0]}：<code>{_esc(command)}</code></p>"
              f"<p class='muted'>最多等 {seconds} 秒，服务应答后自动进入面板。</p>")
        en = (f"<p>{HOW[how][1]}: <code>{_esc(command)}</code></p>"
              f"<p class='muted'>Waiting up to {seconds} seconds; the panel opens once the service answers.</p>")
    elif how == "search":
        zh = "<p>服务没有在运行，正在查找本机已安装的 mrouteagent …</p>"
        en = "<p>The service is not running. Looking for an installed mrouteagent …</p>"
    else:
        zh = "<p>服务没有在运行，准备启动 …</p>"
        en = "<p>The service is not running. Getting ready to start it …</p>"
    return window_page(f"<h2>正在启动 mrouteagent 服务</h2>{zh}", f"<h2>Starting the mrouteagent service</h2>{en}")


def failure_page(base_url: str, outcome: Outcome, timeout: float) -> str:
    """服务没能应答时窗口显示的页面：按 Outcome 说清是哪一种、接下来怎么办。"""
    url = f"<code>{_esc(base_url)}</code>"
    settings = f"<code>{_esc(os.path.join(data_dir(), 'desktop.json'))}</code>"
    if outcome.state == "remote":
        return window_page(
            f"<h2>连不上服务</h2><p>{url} 没有应答。这个地址不是本机，桌面版不会去拉起它；"
            "请先在那台机器上启动服务，再重新打开窗口。</p>",
            f"<h2>Cannot reach the service</h2><p>Nothing answered at {url}. It is not on this machine, "
            "so the window does not start it: start the service there, then open the window again.</p>")
    if outcome.state == "missing":
        zh_items = ["<li>设置里的启动命令（<code>start</code>）：没有配置</li>",
                    "<li>本机 PATH 上的 <code>mrouteagent</code> 命令：没有找到</li>"]
        en_items = ["<li>a start command in the settings (<code>start</code>): none</li>",
                    "<li>the <code>mrouteagent</code> command on this machine's PATH: not found</li>"]
        if "wsl" in outcome.tried:
            zh_items.append("<li>WSL 里 PATH 上的 <code>mrouteagent</code> 命令：没有找到</li>")
            en_items.append("<li>the <code>mrouteagent</code> command on the PATH inside WSL: not found</li>")
        elif sys.platform == "win32":
            zh_items.append("<li>WSL：没有安装，跳过</li>")
            en_items.append("<li>WSL: not installed, skipped</li>")
        if "bundled" in outcome.tried:
            zh_items.append("<li>程序自带的服务：这个程序没有带服务（用自包含构建，或在这个 Python 环境里装上服务）</li>")
            en_items.append("<li>the service bundled with this program: not present here (use a "
                            "self-contained build, or install the service into this Python environment)</li>")
        return window_page(
            f"<h2>没有找到 mrouteagent 服务</h2><p>{url} 没有应答，也没有找到能拉起的服务。找过：</p>"
            f"<ul>{''.join(zh_items)}</ul>"
            "<p>安装服务，让 <code>mrouteagent</code> 命令在 PATH 上（比如 <code>pipx install &lt;mrouteagent 的源码目录或 "
            f"wheel&gt;</code>）；或者在 {settings} 里用 <code>start</code> 写明启动服务的命令。然后重新打开窗口。</p>",
            f"<h2>No mrouteagent service found</h2><p>Nothing answered at {url}, and no service was found to start. "
            f"Looked for:</p><ul>{''.join(en_items)}</ul>"
            "<p>Install the service so that the <code>mrouteagent</code> command is on the PATH (for example "
            "<code>pipx install &lt;the mrouteagent source directory or wheel&gt;</code>), or name the command that "
            f"starts it as <code>start</code> in {settings}. Then open the window again.</p>")
    how_zh, how_en = HOW.get(outcome.how, ("拉起服务", "Starting the service"))
    zh = [f"<h2>服务没有启动起来</h2><p>{how_zh}：<code>{_esc(outcome.command)}</code></p>"]
    en = [f"<h2>The service did not start</h2><p>{how_en}: <code>{_esc(outcome.command)}</code></p>"]
    if outcome.error:
        zh.append(f"<p>命令没能执行：<code>{_esc(outcome.error)}</code></p>")
        en.append(f"<p>The command could not be run: <code>{_esc(outcome.error)}</code></p>")
    else:
        zh.append(f"<p>{url} 一直没有应答（最多等 {timeout:g} 秒；服务进程提前退出时不再等）。</p>")
        en.append(f"<p>Nothing answered at {url} (waited up to {timeout:g} seconds, "
                  "or until the service process exited).</p>")
    if outcome.how == "start":
        zh.append("<p class='muted'>配置的启动命令的输出由它自己管，请查看它的日志。</p>")
        en.append("<p class='muted'>The start command's output is its own: look at its log.</p>")
    elif outcome.log:
        where = f"WSL ~/.mrouteagent/{SERVE_LOG}" if outcome.how == "wsl" else os.path.join(data_dir(), SERVE_LOG)
        zh.append(f"<p>日志 <code>{_esc(where)}</code> 的最后几行：</p><pre>{_esc(outcome.log)}</pre>")
        en.append(f"<p>The last lines of <code>{_esc(where)}</code>:</p><pre>{_esc(outcome.log)}</pre>")
    zh.append("<p>处理好后关掉窗口，重新打开。</p>")
    en.append("<p>Close this window and open it again once that is sorted out.</p>")
    return window_page("".join(zh), "".join(en))


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


CONFIG_KEYS = {"url": str, "port": int, "start": str, "start_timeout": float, "width": int, "height": int}


def data_dir() -> str:
    return os.environ.get("MROUTEAGENT_HOME") or os.path.join(os.path.expanduser("~"), ".mrouteagent")


def read_local(name: str) -> str | None:
    """A file of this machine's data directory, or None when it is not there."""
    try:
        with open(os.path.join(data_dir(), name), encoding="utf-8-sig") as f:
            return f.read()
    except OSError:
        return None


def wsl_output(script: str) -> str | None:
    """在 WSL 默认发行版里用登录 shell 执行一段脚本，返回它的输出；
    不是 Windows、没有 WSL、执行失败或退出码不为 0 时 None。"""
    if sys.platform != "win32" or not shutil.which("wsl"):
        return None
    try:
        done = subprocess.run(["wsl", "-e", "sh", "-lc", script], capture_output=True, timeout=WSL_TIMEOUT_S,
                              stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8-sig", "replace") if done.returncode == 0 else None


def read_wsl(name: str) -> str | None:
    """The same file from the data directory inside WSL (the default
    distribution), or None: not Windows, no WSL, or no such file there."""
    return wsl_output('cat "${MROUTEAGENT_HOME:-$HOME/.mrouteagent}/%s"' % name)


def read_data_file(name: str) -> tuple[str | None, str]:
    """A settings file and where it was found: this machine's data directory
    first; on Windows, when it is not there, the data directory inside WSL,
    where a service that runs in WSL keeps it. ('local' | 'wsl' | '')"""
    text = read_local(name)
    if text is not None and text.strip():  # an emptied file is as good as none
        return text, "local"
    text = read_wsl(name)
    return (text, "wsl") if text is not None else (None, "")


def in_wsl(command: str) -> str:
    """A command of the WSL system as a command of this one."""
    return subprocess.list2cmdline(["wsl", "-e", "sh", "-lc", command])


def load_token() -> str:
    """The access token from the token file, `<data dir>/token`: the one file
    every client of the service reads (the terminal chat too), or ''."""
    return find_token()[0]


def find_token() -> tuple[str, str]:
    """The token from the token file and where the file is ('local' | 'wsl' | '')."""
    text, where = read_data_file("token")
    token = (text or "").strip()
    return (token, where) if token else ("", "")


def check_token(base_url: str, token: str) -> bool | None:
    """Whether the service accepts the token: True, False (it answered 401),
    or None when that cannot be told (no answer, another error): only a clear
    rejection counts as a wrong token."""
    request = urllib.request.Request(base_url + "/api/auth/check", data=b"", method="POST",
                                     headers={"Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(request, timeout=3.0):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code == 401 else None
    except OSError:
        return None


def clear_token_file(where: str) -> None:
    """Empty the token file where it was found, so a token the service rejected
    is not tried again. The file stays, with its permissions, for the right
    token to be put in; an emptied file counts as none."""
    if where == "local":
        try:
            with open(os.path.join(data_dir(), "token"), "r+", encoding="utf-8") as f:
                f.truncate(0)
        except OSError:
            pass
    elif where == "wsl" and sys.platform == "win32" and shutil.which("wsl"):
        script = 'f="${MROUTEAGENT_HOME:-$HOME/.mrouteagent}/token"; [ -f "$f" ] && : > "$f"'
        try:
            subprocess.run(["wsl", "-e", "sh", "-lc", script], capture_output=True, timeout=WSL_TIMEOUT_S,
                           stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass


def sign_in_token(base_url: str, given: str | None) -> str:
    """The token to sign the panel in with: --token / MROUTEAGENT_TOKEN, else the
    token file; '' when there is none or the service rejects it. A rejected
    token from the file empties the file."""
    token, where = ((given or "").strip(), "") if (given or "").strip() else find_token()
    if token and check_token(base_url, token) is False:
        if where:
            clear_token_file(where)
        return ""  # the panel keeps whatever token it has, or shows its sign-in form
    return token


def load_config(path: str | None = None) -> dict:
    """Settings from desktop.json: any of url, port, start, start_timeout,
    width, height. A missing or unreadable file, and unknown or mistyped
    keys, are ignored, so a bad file never keeps the window from opening.
    In a file found inside WSL, `start` is a command of that system."""
    where = "local"
    if path:
        try:
            with open(path, encoding="utf-8-sig") as f:
                text = f.read()
        except OSError:
            return {}
    else:
        text, where = read_data_file("desktop.json")
    try:
        raw = json.loads(text) if text is not None else None
    except ValueError:
        return {}
    config = {}
    for key, type_ in CONFIG_KEYS.items():
        value = raw.get(key) if isinstance(raw, dict) else None
        if value is None or isinstance(value, bool):
            continue
        try:
            config[key] = type_(value)
        except (TypeError, ValueError):
            pass
    if where == "wsl" and config.get("start"):
        config["start"] = in_wsl(config["start"])
    return config


def parse_args(argv: list[str] | None = None, config: dict | None = None) -> argparse.Namespace:
    config = load_config() if config is None else config
    parser = argparse.ArgumentParser(
        prog="mrouteagent-desktop",
        description="Open the mrouteagent panel in a desktop window, signed in automatically.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"port the service listens on (default {DEFAULT_PORT})")
    parser.add_argument("--url", default=None, help="service base URL (default http://127.0.0.1:PORT)")
    parser.add_argument("--token", default=os.environ.get("MROUTEAGENT_TOKEN"),
                        help="access token to sign in with (default: the token file, <data dir>/token)")
    parser.add_argument("--start", default=None, metavar="COMMAND",
                        help="command that starts the service, run when it does not answer")
    parser.add_argument("--start-timeout", type=float, default=DEFAULT_START_TIMEOUT_S,
                        help="seconds to wait for a service the window started "
                             f"(default {DEFAULT_START_TIMEOUT_S:g})")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=860)
    parser.set_defaults(**config)  # desktop.json replaces the built-in defaults; options still win
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    base_url = (args.url or f"http://127.0.0.1:{args.port}").rstrip("/")
    # 单实例（ADR 0118）：已经有实例在跑，请它把窗口亮出来，自己退出。
    if notify_running_instance(activation_port(base_url)):
        return 0
    try:
        import webview
    except ImportError:
        print("pywebview is not installed: pip install pywebview", file=sys.stderr)
        return 1

    prepare_macos_app()
    prepare_qt_app()
    size = {"width": args.width, "height": args.height, "min_size": (720, 480), "text_select": True}
    # private_mode off: the panel keeps the token, the theme and the layout in localStorage.
    # Closing the window hides it to the tray; quitting happens from the tray's menu (ADR 0118).
    storage = {"private_mode": False, "storage_path": storage_dir()}

    if is_up(base_url):
        window = webview.create_window(TITLE, base_url + "/", **size)
        finish_window(window, activation_port(base_url))
        open_panel(window, base_url, args.token, navigate=False)
        webview.start(**storage)
        return 0

    # 服务没在应答：窗口先打开，显示正在做什么；拉起服务在后台线程里做（ADR 0065）
    window = webview.create_window(TITLE, html=starting_page("", "", args.start_timeout), **size)
    finish_window(window, activation_port(base_url))
    result = {}

    def show(page: str) -> None:
        try:
            window.load_html(page)
        except Exception:  # noqa: BLE001 - 窗口已经关了：服务照旧拉起，只是没人看
            pass

    def boot() -> None:
        outcome = bring_up(base_url, args.start, args.start_timeout,
                           report=lambda how, command: show(starting_page(how, command, args.start_timeout)))
        result["outcome"] = outcome
        if outcome.state == "up":
            open_panel(window, base_url, args.token, navigate=True)
        else:
            show(failure_page(base_url, outcome, args.start_timeout))

    webview.start(boot, **storage)
    outcome = result.get("outcome")
    return 0 if outcome is not None and outcome.state == "up" else 1


def open_panel(window, base_url: str, given_token: str | None, navigate: bool) -> None:
    """在窗口里打开面板：取令牌（服务要已经在应答，才能校验），挂上每次加载
    都执行的脚本（桌面标记和自动登录），navigate 时再跳到面板。"""
    watch_drops(window)  # 拖入文件的原路径从这里转给页面（spec 0103），与令牌无关
    token = sign_in_token(base_url, given_token)
    # 只在面板的页面上执行：窗口自己的“正在启动”页晚一步加载完时，不往它那里写令牌
    script = f"if (location.href.indexOf({json.dumps(base_url + '/')}) === 0) {{ {page_script(token)} }}"
    window.events.loaded += lambda: window.evaluate_js(script)
    # Without a token the panel shows its own sign-in form, as in a browser.
    if navigate:
        window.load_url(base_url + "/")


def show_window(window) -> None:
    """把窗口亮出来带到前台；窗口可能正在关，失败了就随它去。"""
    try:
        window.show()
    except Exception:  # noqa: BLE001 - the window may be closing
        pass


def ui_lang() -> str:
    """托盘菜单和提示用哪种语言：只有中文和英文，与窗口自己的页面一致
    （ADR 0065）。页面能问 navigator.language，托盘在 Python 这边：Windows
    问系统 UI 语言，其它看 LANG/LC_ALL。"""
    try:
        if sys.platform == "win32":
            import ctypes
            lid = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0xFFFF
            return "zh" if lid in (0x0004, 0x0804, 0x0C04, 0x1004, 0x1404) else "en"
        return "zh" if (os.environ.get("LC_ALL") or os.environ.get("LANG") or "").lower().startswith("zh") else "en"
    except Exception:  # noqa: BLE001 - 拿不到语言就英文
        return "en"


TRAY_LABELS = {
    "zh": {"open": "打开面板", "exit": "退出", "hint": "已最小化到托盘；从托盘图标退出。"},
    "en": {"open": "Show panel", "exit": "Exit", "hint": "Minimized to the tray; exit from its menu."},
}


def tray_icon_image():
    """托盘用的图标：现成的应用图标（ADR 0041 的那一份），读不出就 None。"""
    path = _icon_png_path()
    if not path:
        return None
    try:
        from PIL import Image
        return Image.open(path)
    except Exception:  # noqa: BLE001 - Pillow 不在或图坏了：没有托盘
        return None


def exit_app(window, icon) -> None:
    """托盘菜单的「退出」（ADR 0118）：停托盘、关窗口。webview 循环随之结束，
    main() 返回，进程退出：进程内的自带服务一并停止（ADR 0065 修订）；外部
    拉起的服务本来就不归这个进程管，照旧继续跑。"""
    try:
        if icon is not None:
            icon.stop()
    except Exception:  # noqa: BLE001
        pass
    try:
        window.destroy()
    except Exception:  # noqa: BLE001 - 正常途径走不通就硬退
        os._exit(0)


def make_tray(window):
    """托盘图标（ADR 0118）：菜单「打开面板 / 退出」，左键单击托盘即打开面板。
    建不起来（pystray 不在、图标读不出、没有托盘环境，如 GNOME 没装扩展）
    返回 None：关闭退回旧行为（关闭即退出），不会比没有托盘更差。"""
    try:
        import pystray
    except ImportError:
        return None
    image = tray_icon_image()
    if image is None:
        return None
    labels = TRAY_LABELS[ui_lang()]
    holder = {}

    icon = pystray.Icon(SERVICE_NAME, image, TITLE, pystray.Menu(
        pystray.MenuItem(labels["open"], lambda *_: show_window(window), default=True),
        pystray.MenuItem(labels["exit"], lambda *_: exit_app(window, holder.get("icon"))),
    ))
    holder["icon"] = icon
    try:
        icon.run_detached()
    except Exception:  # noqa: BLE001 - 没有托盘环境（如 GNOME 没装扩展）
        return None
    return icon


def close_to_tray(window, icon):
    """closing 事件的处理器（ADR 0118）：返回 False 取消关闭，改为藏进托盘。
    pywebview 的 closing 事件同步执行，赶得上取消。第一次藏托盘给一条气泡
    提示，让“程序还在跑”这件事看得见。"""
    def on_closing():
        try:
            window.hide()
        except Exception:  # noqa: BLE001 - 藏不起来就让它关
            return None
        tray_hint_once(icon)
        return False
    return on_closing


def tray_hint_once(icon) -> None:
    """第一次藏托盘时的气泡提示（ADR 0118）。标记文件写不出去就不提示：
    与其每次打扰，不如一次都不打扰。"""
    marker = os.path.join(data_dir(), TRAY_HINT)
    if os.path.exists(marker):
        return
    try:
        open(marker, "w").close()
    except OSError:
        return
    try:
        icon.notify(TRAY_LABELS[ui_lang()]["hint"], TITLE)
    except Exception:  # noqa: BLE001 - 有的后端不支持 notify
        pass


def activation_port(base_url: str) -> int:
    """单实例唤醒端口：服务端口 + 10（ADR 0118）。同一个服务地址共用一个
    桌面实例；别的程序恰好占了这个端口时，单实例退化为没有（各自都正常跑）。"""
    return url_port(base_url) + ACTIVATION_PORT_OFFSET


def notify_running_instance(port: int) -> bool:
    """已经有实例在跑：请它把窗口亮出来，返回 True（本进程该退出了）。
    没人听就立刻连接失败，返回 False（本进程是第一个）。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5) as s:
            s.sendall(b"show\n")
        return True
    except OSError:
        return False


def watch_activation(port: int, show) -> int | None:
    """第一个实例听着唤醒端口：收到 show 就把窗口亮出来（ADR 0118）。绑定
    失败（端口被占）就退回没有单实例。Windows 上不开 SO_REUSEADDR：它的
    语义允许两个套接字绑同一个端口，单实例就漏了；POSIX 上需要它，否则
    重启时旧连接还在 TIME_WAIT，绑定会失败。返回实际绑定的端口，失败 None。"""
    server = socket.socket()
    if os.name != "nt":
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("127.0.0.1", port))
        server.listen(4)
    except OSError:
        return None
    bound = server.getsockname()[1]

    def loop():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return  # 套接字关了：进程在退出
            try:
                if conn.recv(64) == b"show\n":
                    show()
            except Exception:  # noqa: BLE001 - 一次唤醒失败不能拖垮监听
                pass
            finally:
                conn.close()

    threading.Thread(target=loop, daemon=True, name="single-instance").start()
    return bound


def finish_window(window, act_port: int) -> None:
    """窗口的托盘与关闭行为（ADR 0118）：托盘建得起来，关闭就是藏托盘；
    建不起来保持旧行为（关闭即退出）。第一个实例同时听着单实例唤醒端口。"""
    watch_activation(act_port, lambda: show_window(window))
    icon = make_tray(window)
    if icon is not None:
        window.events.closing += close_to_tray(window, icon)


def _icon_png_path() -> str | None:
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", "mrouteagent.png"))
    candidates.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "mrouteagent.png"))
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def prepare_macos_app() -> None:
    if sys.platform != "darwin":
        return
    icon = _icon_png_path()
    if not icon:
        return
    try:
        from AppKit import NSApplication, NSImage  # type: ignore[import-not-found]
        app = NSApplication.sharedApplication()
        img = NSImage.alloc().initWithContentsOfFile_(icon)
        if img is not None:
            app.setApplicationIconImage_(img)
    except Exception:
        pass


def prepare_qt_app() -> None:
    """Give the window its own icon and taskbar name when pywebview is going
to use Qt: its qt backend reuses an already created QApplication
(QApplication.instance() first), so create it here, named and with the icon
from the icon theme ('mrouteagent', the name the menu entry gets). Only on Linux,
and only when GTK cannot be imported, which is how pywebview picks between
the two backends. Without a display nothing is done: the window needs one
anyway (the tests run without), and QApplication would abort instead of
failing gently."""
    if sys.platform not in ("linux", "freebsd", "openbsd"):
        return
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return
    try:
        import gi  # noqa: F401  GTK backend wins when this imports
        return
    except ImportError:
        pass
    try:
        from qtpy.QtGui import QIcon
        from qtpy.QtWidgets import QApplication

        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        if "disable-gpu" not in flags:
            # the panel needs no WebGL, and GL compositing has been seen to
            # error in a tight loop on NVIDIA over XWayland
            os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (flags + " --disable-gpu").strip()

        app = QApplication.instance() or QApplication(sys.argv)
        app.setApplicationName("mrouteagent-desktop")
        app.setDesktopFileName("mrouteagent")  # the Wayland app id: matches mrouteagent.desktop
        app.setWindowIcon(QIcon.fromTheme("mrouteagent"))
    except Exception:  # Qt not installed: pywebview reports that itself
        pass


def storage_dir() -> str:
    """Where the window keeps the page's localStorage between runs."""
    path = os.path.join(data_dir(), "desktop")
    os.makedirs(path, exist_ok=True)
    return path


if __name__ == "__main__":
    raise SystemExit(main())
