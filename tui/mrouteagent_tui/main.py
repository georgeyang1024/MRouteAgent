"""The CLI entry: token resolution, connectivity check, then Textual."""

from __future__ import annotations

import argparse
import os

import httpx

from .client import DEFAULT_PORT, _err, load_token_file
from .app import ChatApp

SERVER_NAME = "mrouteagent-tui"


def run_tui(directory: str | None, base_url: str, resume: bool = False, token: str | None = None) -> int:
    """CLI entry: check that the service is up, pick a token, then Textual.

    The token comes from --token, the environment, or the token file kept from
    an earlier run. The service is never asked for one: it does not hand a
    token to a caller that has none.
    """
    cwd = os.path.abspath(os.path.expanduser(directory or os.getcwd()))
    if not os.path.isdir(cwd):
        print(f"不是目录：{cwd}")
        return 2
    token_source = "none"
    if token:
        token, token_source = token.strip(), "arg"
    elif os.environ.get("MROUTEAGENT_TOKEN"):
        token, token_source = os.environ["MROUTEAGENT_TOKEN"].strip(), "env"
    else:
        token = load_token_file()
        token_source = "cache" if token else "none"
    try:
        with httpx.Client(timeout=3, trust_env=False) as probe:  # local service: never via the shell's proxy
            meta = probe.get(base_url.rstrip("/") + "/api/meta").raise_for_status().json()
    except httpx.HTTPError as e:
        print(f"连不上服务 {base_url}（{_err(e)}）。")
        print("先启动服务：mrouteagent serve（systemd 用户服务：systemctl --user start mrouteagent）")
        return 1
    if not token:
        print("提示：没有访问令牌，发送消息会被拒绝。")
        print("  mrouteagent-tui --token <令牌>   （首次传入后会保存，之后免参数）")
        print("  令牌在面板的 设置 → 访问令牌 里复制；丢了用 mrouteagent token --reset 重置。")
    print(f"mrouteagent TUI · 服务 v{meta.get('version')} · 会话目录 {cwd}")
    app = ChatApp(base_url, cwd, resume=resume, token=token, token_source=token_source)
    app.run()
    return app.return_code or 0


def main(argv: list[str] | None = None) -> int:
    from . import __version__

    parser = argparse.ArgumentParser(
        prog=SERVER_NAME, description="Chat with mrouteagent in the terminal (needs the service to be running)."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("directory", nargs="?", default=None, help="the session's working directory (default: here)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"port the service listens on (default {DEFAULT_PORT})")
    parser.add_argument("--url", default=None, help="service base URL (default http://127.0.0.1:PORT)")
    parser.add_argument("--token", default=None, help="access token for writes (cached after the first use)")
    parser.add_argument("--continue", dest="resume", action="store_true",
                        help="continue the most recent chat session of this directory instead of starting one")
    args = parser.parse_args(argv)
    base_url = args.url or f"http://127.0.0.1:{args.port}"
    return run_tui(args.directory, base_url, resume=args.resume, token=args.token)


if __name__ == "__main__":
    raise SystemExit(main())
