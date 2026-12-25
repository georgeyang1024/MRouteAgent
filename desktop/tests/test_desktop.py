"""The desktop window's own logic: finding the service, getting a token, and
the script that signs the panel in. The window itself needs a display."""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from mrouteagent_desktop import main as desktop


class FakeService(BaseHTTPRequestHandler):
    tokens = [{"id": 1, "name": "default", "prefix": "nat_abc", "token": "nat_abc123"}]

    def do_GET(self):
        body = {"/api/meta": {"name": "mrouteagent"}, "/api/tokens": self.tokens}.get(self.path)
        self.send_response(200 if body is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        # /api/auth/check: 200 for the one valid token, 401 for any other
        if self.path != "/api/auth/check":
            self.send_response(404)
        elif self.headers.get("Authorization") == "Bearer nat_good":
            self.send_response(200)
        else:
            self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@pytest.fixture
def service():
    server = HTTPServer(("127.0.0.1", 0), FakeService)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(autouse=True)
def no_real_pystray(monkeypatch):
    """整个模块都钉死「没有 pystray」：装了 pystray 但托盘环境坏掉时 run_detached
    不一定当场报错（后台线程才报「Failed to dock icon」），靠环境会时过时不过，
    还会留下非 daemon 线程拖住测试进程退出。要托盘的用例自己造假 make_tray。"""
    monkeypatch.setitem(sys.modules, "pystray", None)


def test_finds_the_service(service):
    assert desktop.is_up(service) and desktop.wait_for(service, 1)


def test_token_comes_from_the_token_file_not_from_the_service(tmp_path, monkeypatch):
    assert not hasattr(desktop, "fetch_token")  # the service is never asked for a token
    monkeypatch.delenv("MROUTEAGENT_TOKEN", raising=False)
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "read_wsl", lambda name: None)  # only this machine's file counts here
    assert desktop.load_token() == ""
    (tmp_path / "token").write_text("nat_from_file\n")
    assert desktop.load_token() == "nat_from_file"
    (tmp_path / "desktop.json").write_text(json.dumps({"token": "nat_elsewhere"}))
    assert "token" not in desktop.load_config()  # one place for the token, and it is not desktop.json
    assert desktop.parse_args(["--token", "nat_arg"], config={}).token == "nat_arg"


def test_the_service_says_whether_a_token_is_valid(service):
    assert desktop.check_token(service, "nat_good") is True
    assert desktop.check_token(service, "nat_wrong") is False
    assert desktop.check_token("http://127.0.0.1:9", "nat_good") is None  # no answer: cannot tell


def test_a_rejected_token_file_is_emptied_and_not_tried_again(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "read_wsl", lambda name: None)
    token_file = tmp_path / "token"
    token_file.write_text("nat_good\n")
    assert desktop.sign_in_token(service, None) == "nat_good" and token_file.read_text() == "nat_good\n"
    token_file.write_text("nat_wrong\n")
    assert desktop.sign_in_token(service, None) == ""  # the panel keeps the token it has
    assert token_file.exists() and token_file.read_text() == ""  # emptied, not removed
    assert desktop.load_token() == ""
    checked = []
    monkeypatch.setattr(desktop, "check_token", lambda url, token: checked.append(token))
    assert desktop.sign_in_token(service, None) == "" and checked == []  # next start: nothing to retry


def test_an_emptied_file_here_lets_the_one_in_wsl_count(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "read_wsl", lambda name: "nat_wsl\n" if name == "token" else None)
    (tmp_path / "token").write_text("")
    assert desktop.find_token() == ("nat_wsl", "wsl")


def test_a_rejected_token_file_in_wsl_is_emptied_there(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "read_wsl", lambda name: "nat_wrong\n" if name == "token" else None)
    cleared = []
    monkeypatch.setattr(desktop, "clear_token_file", cleared.append)
    assert desktop.sign_in_token(service, None) == "" and cleared == ["wsl"]


def test_a_rejected_given_token_is_not_used_and_no_file_is_touched(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    (tmp_path / "token").write_text("nat_good\n")
    assert desktop.sign_in_token(service, "nat_wrong") == ""
    assert (tmp_path / "token").read_text() == "nat_good\n"
    assert desktop.sign_in_token(service, " nat_good ") == "nat_good"


def test_a_token_is_kept_when_the_service_cannot_tell(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    (tmp_path / "token").write_text("nat_maybe\n")
    monkeypatch.setattr(desktop, "check_token", lambda url, token: None)
    assert desktop.sign_in_token("http://127.0.0.1:9", None) == "nat_maybe"
    assert (tmp_path / "token").read_text() == "nat_maybe\n"


def test_nothing_listening_is_not_up():
    assert not desktop.is_up("http://127.0.0.1:9")


def test_another_program_on_the_port_is_not_the_service(service, monkeypatch):
    monkeypatch.setattr(desktop, "SERVICE_NAME", "something-else")
    assert not desktop.is_up(service)


def test_login_script_stores_the_token_and_reloads_only_on_change():
    script = desktop.login_script('nat_"quoted"')
    assert json.dumps(desktop.TOKEN_KEY) in script and json.dumps('nat_"quoted"') in script
    assert "localStorage.getItem(key) !== token" in script and "location.reload()" in script


def test_page_script_marks_the_desktop_with_or_without_a_token():
    assert desktop.page_script("") == desktop.DESKTOP_MARK and "data-desktop" in desktop.DESKTOP_MARK
    with_token = desktop.page_script("nat_x")
    assert with_token.startswith(desktop.DESKTOP_MARK) and desktop.login_script("nat_x") in with_token


def test_settings_come_from_this_machine_first_then_from_wsl(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    in_wsl = {"desktop.json": json.dumps({"port": 8731, "start": "sh ~/mrouteagent/start.sh"}), "token": "nat_wsl\n"}
    asked = []
    monkeypatch.setattr(desktop, "read_wsl", lambda name: asked.append(name) or in_wsl.get(name))
    # nothing here: both files are taken from WSL, and `start` runs in WSL
    config = desktop.load_config()
    assert config["port"] == 8731 and config["start"] == desktop.in_wsl("sh ~/mrouteagent/start.sh")
    assert config["start"].startswith("wsl -e sh -lc ") and desktop.load_token() == "nat_wsl"
    # files on this machine win, and WSL is not even asked
    asked.clear()
    (tmp_path / "desktop.json").write_text(json.dumps({"port": 9000, "start": "start.cmd"}))
    (tmp_path / "token").write_text("nat_here")
    assert desktop.load_config() == {"port": 9000, "start": "start.cmd"} and desktop.load_token() == "nat_here"
    assert asked == []
    # no WSL (another system, or no such file): nothing, not an error
    monkeypatch.setattr(desktop, "read_wsl", lambda name: None)
    (tmp_path / "desktop.json").unlink(); (tmp_path / "token").unlink()
    assert desktop.load_config() == {} and desktop.load_token() == ""


def test_wsl_is_only_asked_on_windows(monkeypatch):
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert desktop.read_wsl("token") is None


def test_pages_escape_what_they_show():
    page = desktop.starting_page("start", "run <me>", 60)
    assert "run &lt;me&gt;" in page and "<me>" not in page
    failed = desktop.Outcome("failed", "local", "mrouteagent serve", log="<b>boom</b>")
    page = desktop.failure_page("http://127.0.0.1:8730", failed, 60)
    assert "&lt;b&gt;boom&lt;/b&gt;" in page and "<b>boom</b>" not in page


def test_pages_come_in_both_languages_and_show_the_system_one():
    page = desktop.starting_page("local", "mrouteagent serve --port 8730", 60)
    assert "正在启动 mrouteagent 服务" in page and "Starting the mrouteagent service" in page
    assert "navigator.language" in page and "html[lang=zh] .en" in page


def test_arguments():
    args = desktop.parse_args(["--port", "8731", "--start", "start.sh"], config={})
    assert args.port == 8731 and args.start == "start.sh" and args.url is None


def test_config_file_makes_arguments_unnecessary(tmp_path):
    path = tmp_path / "desktop.json"
    path.write_text(json.dumps({"url": "http://127.0.0.1:8731", "start": "start.sh", "width": "1400",
                                "height": True, "unknown": 1}))
    config = desktop.load_config(str(path))
    assert config == {"url": "http://127.0.0.1:8731", "start": "start.sh", "width": 1400}
    args = desktop.parse_args([], config=config)
    assert args.url == "http://127.0.0.1:8731" and args.start == "start.sh" and args.width == 1400
    assert args.height == 860  # a mistyped value falls back to the default
    assert desktop.parse_args(["--url", "http://other"], config=config).url == "http://other"  # options win
    assert desktop.load_config(str(tmp_path / "missing.json")) == {}
    path.write_text("not json")
    assert desktop.load_config(str(path)) == {}


def test_no_service_found_says_where_it_looked_and_how_to_install(monkeypatch):
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    page = desktop.failure_page("http://127.0.0.1:8730", desktop.Outcome("missing", tried=["local", "wsl"]), 60)
    assert "没有找到 mrouteagent 服务" in page and "WSL 里 PATH 上的" in page and "desktop.json" in page
    page = desktop.failure_page("http://127.0.0.1:8730", desktop.Outcome("missing", tried=["local"]), 60)
    assert "WSL：没有安装" in page  # Windows without WSL: said so, not silently skipped
    page = desktop.failure_page("http://10.0.0.5:8730", desktop.Outcome("remote"), 60)
    assert "不是本机" in page and "10.0.0.5" in page


def test_a_failed_start_shows_the_command_and_the_log():
    outcome = desktop.Outcome("failed", "wsl", "wsl: /usr/bin/mrouteagent serve --port 8730", log="address in use")
    page = desktop.failure_page("http://127.0.0.1:8730", outcome, 60)
    assert "服务没有启动起来" in page and "address in use" in page and "serve.log" in page
    page = desktop.failure_page("http://127.0.0.1:8730", desktop.Outcome("failed", "start", "start.sh"), 60)
    assert "start.sh" in page and "<pre>" not in page  # the start command's output is not the window's


def test_only_a_service_on_this_machine_is_started():
    assert desktop.is_local("http://127.0.0.1:8731") and desktop.is_local("http://localhost:8730")
    assert desktop.is_local("http://[::1]:8730") and desktop.is_local("http://127.0.1.1:8730")
    assert not desktop.is_local("http://192.168.1.20:8730") and not desktop.is_local("http://devbox:8730")
    assert desktop.url_port("http://127.0.0.1:8731") == 8731 and desktop.url_port("http://localhost") == 80
    assert desktop.serve_command(8731) == ["serve", "--port", "8731"]


def fake_launches(monkeypatch, local=None, wsl=None, platform="linux", up_after=None, bundled=False):
    """bring_up 的各个外部动作换成记录：哪条路找到了什么、拉起了什么。"""
    done = []
    monkeypatch.setattr(desktop.sys, "platform", platform)
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "C:/Windows/wsl.exe" if name == "wsl" else None)
    monkeypatch.setattr(desktop, "find_local_mrouteagent", lambda: local)
    monkeypatch.setattr(desktop, "find_wsl_mrouteagent", lambda: wsl)
    monkeypatch.setattr(desktop, "bundled_available", lambda: bundled)
    monkeypatch.setattr(desktop, "start_bundled", lambda port: done.append(("bundled", port)))
    monkeypatch.setattr(desktop, "start_service", lambda command: done.append(("start", command)))
    monkeypatch.setattr(desktop, "launch_local", lambda program, port: done.append(("local", program, port)))
    monkeypatch.setattr(desktop, "launch_wsl", lambda port: done.append(("wsl", port)))
    monkeypatch.setattr(desktop, "log_tail", lambda where: f"log of {where}")
    monkeypatch.setattr(desktop, "wait_for", lambda url, seconds, process=None: up_after in [d[0] for d in done])
    return done


def test_a_configured_start_command_comes_first(monkeypatch):
    done = fake_launches(monkeypatch, local="/usr/bin/mrouteagent", up_after="start")
    outcome = desktop.bring_up("http://127.0.0.1:8731", "sh start.sh", 60)
    assert outcome.state == "up" and outcome.how == "start" and done == [("start", "sh start.sh")]


def test_the_start_command_gets_only_create_no_window(monkeypatch):
    """Windows 上执行配置的 start 时只给 cmd.exe CREATE_NO_WINDOW：
    再加 DETACHED_PROCESS 会被系统忽略 CREATE_NO_WINDOW，cmd.exe 便没有
    控制台，它启动的 wsl.exe 这类控制台程序会自己新建一个可见的控制台，
    弹出黑窗（ADR 0065）。只有 CREATE_NO_WINDOW 时控制台是隐藏的，
    子进程都继承它。"""
    opened = {}

    class FakePopen:
        def __init__(self, command, **kw):
            opened.update(kw, command=command)

    monkeypatch.setattr(desktop.os, "name", "nt")
    # CREATE_NO_WINDOW 只在 Windows 的 subprocess 里定义，这里补上它的真实值
    monkeypatch.setattr(desktop.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(desktop.subprocess, "Popen", FakePopen)
    desktop.start_service("wsl -e sh -lc start.sh")
    assert opened["command"] == "wsl -e sh -lc start.sh"
    assert opened["creationflags"] == desktop.subprocess.CREATE_NO_WINDOW
    assert opened["shell"] and opened["stdout"] == desktop.subprocess.DEVNULL
    assert opened["stderr"] == desktop.subprocess.DEVNULL and opened["stdin"] == desktop.subprocess.DEVNULL


def test_without_a_start_command_the_mrouteagent_on_this_machine_is_started_on_the_windows_port(monkeypatch):
    done = fake_launches(monkeypatch, local="/usr/bin/mrouteagent", wsl="/home/u/.local/bin/mrouteagent", up_after="local")
    reported = []
    outcome = desktop.bring_up("http://127.0.0.1:8731", None, 60, report=lambda how, cmd: reported.append(how))
    assert outcome.state == "up" and outcome.how == "local" and done == [("local", "/usr/bin/mrouteagent", 8731)]
    assert reported == ["search", "local"]


def test_on_windows_the_mrouteagent_in_wsl_comes_after_this_machine(monkeypatch):
    done = fake_launches(monkeypatch, wsl="/home/u/.local/bin/mrouteagent", platform="win32", up_after="wsl")
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "up" and outcome.how == "wsl" and done == [("wsl", 8730)]
    # elsewhere WSL is not looked at
    done = fake_launches(monkeypatch, wsl="/home/u/.local/bin/mrouteagent", platform="linux")
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "missing" and outcome.tried == ["local", "bundled"] and done == []


def test_the_bundled_service_is_the_last_resort(monkeypatch):
    """第⑤步（ADR 0065 修订）：什么都没装时，程序自己就是完整的应用；
    本机装了的服务仍在它前面。"""
    done = fake_launches(monkeypatch, platform="win32", bundled=True, up_after="bundled")
    reported = []
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60, report=lambda how, cmd: reported.append(how))
    assert outcome.state == "up" and outcome.how == "bundled" and done == [("bundled", 8730)]
    assert reported[-1] == "bundled"
    done = fake_launches(monkeypatch, platform="win32", local="/x/mrouteagent", bundled=True, up_after="local")
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.how == "local" and done == [("local", "/x/mrouteagent", 8730)]


def test_a_bundled_start_that_never_answers_brings_the_log(monkeypatch):
    fake_launches(monkeypatch, platform="win32", bundled=True)
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "failed" and outcome.how == "bundled" and outcome.log == "log of bundled"


def test_the_bundled_service_logs_beside_the_window(tmp_path, monkeypatch):
    """进程内服务的 uvicorn 日志也追加进本机数据目录的 serve.log（cli.serve_server），
    失败页拿得到日志尾部。"""
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    (tmp_path / "serve.log").write_text("address already in use", encoding="utf-8")
    assert desktop.log_tail("bundled") == "address already in use"


def test_the_missing_page_says_the_bundled_service_is_not_here(monkeypatch):
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    page = desktop.failure_page("http://127.0.0.1:8730",
                                desktop.Outcome("missing", tried=["local", "wsl", "bundled"]), 60)
    assert "程序自带的服务" in page and "self-contained build" in page


def test_nothing_found_or_a_remote_address_starts_nothing(monkeypatch):
    done = fake_launches(monkeypatch, platform="win32")
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "missing" and outcome.tried == ["local", "wsl", "bundled"] and done == []
    done = fake_launches(monkeypatch, local="/usr/bin/mrouteagent")
    assert desktop.bring_up("http://192.168.1.20:8730", None, 60).state == "remote" and done == []


def test_a_started_service_that_never_answers_brings_its_log(monkeypatch):
    fake_launches(monkeypatch, local="/usr/bin/mrouteagent")
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "failed" and outcome.log == "log of local"
    assert outcome.command == desktop.shown(["/usr/bin/mrouteagent", "serve", "--port", "8730"])


def test_a_launch_that_cannot_run_is_reported(monkeypatch):
    fake_launches(monkeypatch, local="/usr/bin/mrouteagent")

    def broken(program, port):
        raise PermissionError("not executable")

    monkeypatch.setattr(desktop, "launch_local", broken)
    outcome = desktop.bring_up("http://127.0.0.1:8730", None, 60)
    assert outcome.state == "failed" and "not executable" in outcome.error


def test_the_wait_ends_when_the_started_process_exits(monkeypatch):
    monkeypatch.setattr(desktop, "is_up", lambda url: False)

    class Exited:
        def poll(self):
            return 1

    started = desktop.time.monotonic()
    assert desktop.wait_for("http://127.0.0.1:9", 30, Exited()) is False
    assert desktop.time.monotonic() - started < 5


def test_the_wsl_script_logs_beside_the_service_and_keeps_it_in_the_foreground():
    script = desktop.wsl_serve_script(8731)
    assert 'exec mrouteagent serve --port 8731 >> "$d/serve.log" 2>&1' in script
    assert "(umask 077; : > \"$d/serve.log\")" in script  # only the new log is private, not the service's files
    assert '${MROUTEAGENT_HOME:-$HOME/.mrouteagent}' in script


def test_the_mrouteagent_in_wsl_is_the_last_line_of_a_login_shell(monkeypatch):
    monkeypatch.setattr(desktop, "wsl_output", lambda script: "welcome!\n/home/u/.local/bin/mrouteagent\n")
    assert desktop.find_wsl_mrouteagent() == "/home/u/.local/bin/mrouteagent"
    monkeypatch.setattr(desktop, "wsl_output", lambda script: None)  # not found: command -v exits 1
    assert desktop.find_wsl_mrouteagent() is None


def test_a_local_launch_appends_to_a_private_log(tmp_path, monkeypatch):
    import os
    import stat
    import sys

    if os.name != "posix":
        pytest.skip("只测 POSIX：脚本靠 shebang 直接执行，Windows 跑不了（真正的服务是 exe）")
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    program = tmp_path / "mrouteagent"
    program.write_text(f"#!{sys.executable}\nimport sys\nprint('serving', sys.argv[1:])\n")
    program.chmod(0o755)
    process = desktop.launch_local(str(program), 8731)
    process.wait(10)
    log = tmp_path / "serve.log"
    assert "serving ['serve', '--port', '8731']" in log.read_text()
    assert stat.S_IMODE(os.stat(log).st_mode) == 0o600
    assert desktop.log_tail("local") == "serving ['serve', '--port', '8731']"


def test_a_frozen_window_hands_the_service_the_original_library_path(monkeypatch):
    monkeypatch.setattr(desktop.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")
    assert desktop.child_env()["LD_LIBRARY_PATH"] == "/usr/local/lib"
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG")
    assert "LD_LIBRARY_PATH" not in desktop.child_env()


class FakeWindow:
    def __init__(self):
        self.pages, self.handlers, self.closing_handlers = [], [], []
        self.hidden, self.destroyed = 0, 0

        class Loaded:
            def __iadd__(inner, handler):
                self.handlers.append(handler)
                return inner

        class Closing:
            def __iadd__(inner, handler):
                self.closing_handlers.append(handler)
                return inner

        self.events = type("events", (), {"loaded": Loaded(), "closing": Closing()})

    def load_html(self, html):
        self.pages.append(("html", html))

    def load_url(self, url):
        self.pages.append(("url", url))

    def hide(self):
        self.hidden += 1

    def show(self):
        pass

    def destroy(self):
        self.destroyed += 1


def fake_webview(monkeypatch, opened):
    monkeypatch.setattr(desktop, "notify_running_instance", lambda port: False)  # the tests are the first instance
    window = FakeWindow()

    class Webview:
        @staticmethod
        def create_window(title, url=None, html=None, **kw):
            opened.update(url=url, html=html, **kw)
            return window

        @staticmethod
        def start(func=None, **kw):
            opened["storage_path"] = kw.get("storage_path")
            if func:
                func()  # pywebview runs it on a thread once the window is up

    monkeypatch.setitem(__import__("sys").modules, "webview", Webview)
    return window


def test_a_running_service_opens_the_panel_directly(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    opened = {}
    window = fake_webview(monkeypatch, opened)
    assert desktop.main(["--url", service, "--token", "nat_good"]) == 0
    assert opened["url"] == service + "/" and window.pages == [] and len(window.handlers) == 1
    assert "confirm_close" not in opened  # closing the window never stops the service


def test_the_window_opens_first_and_the_panel_follows_once_the_service_answers(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "is_up", lambda url: False)  # not answering when the window opens
    ran = []
    monkeypatch.setattr(desktop, "start_service", ran.append)
    monkeypatch.setattr(desktop, "wait_for", lambda url, seconds, process=None: True)
    opened = {}
    window = fake_webview(monkeypatch, opened)
    assert desktop.main(["--url", service, "--start", "start.sh", "--token", "nat_good"]) == 0
    assert opened["url"] is None and "正在启动 mrouteagent 服务" in opened["html"]  # the window is up at once
    assert ran == ["start.sh"] and window.pages[-1] == ("url", service + "/") and len(window.handlers) == 1
    assert any("start.sh" in page for kind, page in window.pages if kind == "html")


def test_a_service_that_cannot_be_started_leaves_a_failure_page(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    monkeypatch.setattr(desktop, "is_up", lambda url: False)
    monkeypatch.setattr(desktop, "bring_up", lambda *a, **kw: desktop.Outcome("missing", tried=["local"]))
    opened = {}
    window = fake_webview(monkeypatch, opened)
    assert desktop.main(["--port", "8799"]) == 1
    assert "没有找到 mrouteagent 服务" in window.pages[-1][1] and window.handlers == []


def test_the_sign_in_script_only_runs_on_the_panel():
    window = FakeWindow()
    desktop.open_panel(window, "http://127.0.0.1:9", "", navigate=True)
    ran = []
    window.evaluate_js = ran.append
    window.handlers[0]()
    assert ran[0].startswith('if (location.href.indexOf("http://127.0.0.1:9/") === 0)')
    assert window.pages == [("url", "http://127.0.0.1:9/")]


def test_the_service_is_imported_only_when_the_bundled_start_runs():
    """自带服务（ADR 0065 修订）是第⑤步才 import 的：窗口平时只是客户端，
    import 本模块不得把服务的依赖拖进进程。"""
    import sys

    assert hasattr(desktop, "start_bundled") and hasattr(desktop, "bundled_available")
    assert not any(name == "mrouteagent" or name.startswith("mrouteagent.") for name in sys.modules)


# -- dropped file paths (spec 0103) -----------------------------------------------

def test_dropped_paths_takes_the_full_paths_pywebview_added():
    event = {"dataTransfer": {"files": [
        {"name": "a.py", "pywebviewFullPath": "/home/x/a.py"},
        {"name": "b.txt"},  # no path: not a file the engine could name
        {"pywebviewFullPath": "C:\\r\\p.pdf"},
        "not a file",
    ]}}
    assert desktop.dropped_paths(event) == ["/home/x/a.py", "C:\\r\\p.pdf"]


def test_dropped_paths_of_odd_events_is_empty():
    assert desktop.dropped_paths({}) == []
    assert desktop.dropped_paths({"dataTransfer": {"files": []}}) == []
    assert desktop.dropped_paths({"dataTransfer": {}}) == []
    assert desktop.dropped_paths({"dataTransfer": {"files": "x"}}) == []


def test_drop_event_js_hands_the_paths_over_as_a_page_event():
    js = desktop.drop_event_js(["/a/b.py", "C:\\x\\y.pdf"])
    assert "pywebviewDrop" in js
    assert '["/a/b.py", "C:\\\\x\\\\y.pdf"]' in js


def test_watch_drops_forwards_the_paths_once():
    js = []
    drop = _DropEvents()

    class Window:
        dom = type("dom", (), {"document": type("document", (), {"events": type("events", (), {"drop": drop})})})

        def evaluate_js(self, script):
            js.append(script)

    window = Window()
    desktop.watch_drops(window)
    desktop.watch_drops(window)  # a second subscribe is a no-op: one event per drop
    assert len(drop.handlers) == 1
    drop.handlers[0]({"dataTransfer": {"files": [{"pywebviewFullPath": "/x/a.py"}]}})
    assert len(js) == 1 and "pywebviewDrop" in js[0] and "/x/a.py" in js[0]
    drop.handlers[0]({"dataTransfer": {"files": [{"name": "no path"}]}})
    assert len(js) == 1  # nothing nameable: nothing forwarded
    drop.handlers[0]({"dataTransfer": {"files": [{"pywebviewFullPath": "/x/b.py"}]}})
    assert len(js) == 2  # a later drop forwards again


class _DropEvents:
    """Just the `drop` event of pywebview's DOM document, as `+=` sees it."""

    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


# -- tray icon, close-to-tray and the single instance (ADR 0118) ------------------

class FakeIcon:
    def __init__(self):
        self.notes, self.stopped = [], False

    def notify(self, message, title):
        self.notes.append((title, message))

    def stop(self):
        self.stopped = True


def test_closing_hides_to_the_tray_and_the_hint_shows_once(tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    window, icon = FakeWindow(), FakeIcon()
    on_closing = desktop.close_to_tray(window, icon)
    assert on_closing() is False and window.hidden == 1  # False 取消关闭：窗口藏进托盘
    assert icon.notes and ("托盘" in icon.notes[0][1] or "tray" in icon.notes[0][1])  # the balloon says where the exit is
    assert (tmp_path / desktop.TRAY_HINT).exists()
    on_closing()
    assert window.hidden == 2 and len(icon.notes) == 1  # the hint shows once, not every time


def test_a_window_without_a_tray_gets_no_closing_handler(service, tmp_path, monkeypatch):
    """托盘建不起来（这里没有 pystray，或没有托盘环境）：关闭保持旧行为。"""
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    window = fake_webview(monkeypatch, {})
    assert desktop.main(["--url", service, "--token", "nat_good"]) == 0
    assert window.closing_handlers == []  # nothing subscribed: closing exits, as it always did


def test_the_window_with_a_tray_hides_on_close(service, tmp_path, monkeypatch):
    monkeypatch.setenv("MROUTEAGENT_HOME", str(tmp_path))
    window = fake_webview(monkeypatch, {})
    monkeypatch.setattr(desktop, "make_tray", lambda w: FakeIcon())
    assert desktop.main(["--url", service, "--token", "nat_good"]) == 0
    assert len(window.closing_handlers) == 1
    assert window.closing_handlers[0]() is False and window.hidden == 1


def test_the_tray_exit_stops_the_icon_and_closes_the_window():
    """托盘菜单的「退出」：停托盘、关窗口——webview 循环结束，进程退出，
    进程内的自带服务随之停止（ADR 0065 修订）。"""
    window, icon = FakeWindow(), FakeIcon()
    desktop.exit_app(window, icon)
    assert icon.stopped and window.destroyed == 1


def test_the_tray_language_follows_the_system(monkeypatch):
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    monkeypatch.delenv("LANG", raising=False)
    assert desktop.ui_lang() == "zh"
    monkeypatch.setenv("LC_ALL", "C")
    assert desktop.ui_lang() == "en"


def test_the_activation_port_rides_on_the_service_port():
    assert desktop.activation_port("http://127.0.0.1:8731") == 8741
    assert desktop.activation_port("http://localhost") == 90  # 80 + 10


def test_a_second_instance_wakes_the_first_one():
    """第二个实例给唤醒端口发 show 就退出；第一个实例把窗口亮出来（ADR 0118）。"""
    show = []
    bound = desktop.watch_activation(0, lambda: show.append(1))
    assert bound and bound != 0
    assert desktop.notify_running_instance(bound) is True
    deadline = desktop.time.monotonic() + 2
    while not show and desktop.time.monotonic() < deadline:
        desktop.time.sleep(0.05)
    assert show == [1]
    assert desktop.notify_running_instance(activation_port_of(9)) is False  # nobody listens: refused at once


def activation_port_of(port):
    return desktop.activation_port(f"http://127.0.0.1:{port}")


def test_a_busy_port_degrades_to_no_single_instance():
    import socket as s
    holder = s.socket()
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    assert desktop.watch_activation(port, lambda: None) is None  # the port is taken: nothing breaks
    holder.close()
