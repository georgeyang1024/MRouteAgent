# mrouteagent-tui

终端对话界面（TUI）：`mrouteagent` 的第三个入口，界面参考 pi coding agent。它是常驻服务的客户端，只做 chat 对话；模型调度（轮换、冷却、扩容、压缩）全部留在服务里。设计与取舍见主仓库的 [ADR 0002](../docs/adr/0002-TUI是常驻服务的终端对话客户端.md)，安装与使用见主 [README](../README.md)。

The terminal chat of `mrouteagent`, in the shape of pi: a client of the running service, chat only. Model selection stays in the service; see the main README for install and usage.

```bash
pip install mrouteagent-tui        # from this repo: pip install -e ./tui
mrouteagent-tui [directory]        # equals: mrouteagent tui [directory]
```

- `client.py` — the panel API from the TUI's point of view: HTTP, SSE, access token.
- `view.py` — the pure display model: trace events in, render actions out (no widgets).
- `app.py` — the Textual app: transcript, editor, status bar, commands.
- `clipboard.py` — the system clipboard tool for this platform, next to Textual's OSC 52; reads an image off the clipboard.
- `images.py` — images in the editor (ADR 0053): pasted image paths, shrinking with Pillow, the `[图片 #n]` tokens.
- `main.py` — the CLI entry: token resolution, connectivity check, hand over to Textual.

图片 / Images（[ADR 0053](../docs/adr/0053-图片输入.md)）：`/image on|off` 切换本会话的图片开关，状态栏显示「图片 开/关」。开启后，Alt+V 贴剪贴板里的图片（WSL 和 Windows 用 PowerShell，macOS 用 osascript，Linux 用 wl-paste 或 xclip）；没有文字的粘贴同样会读剪贴板图片；粘贴或拖入图片文件路径也会作为图片加入。图片先用 Pillow 缩到长边 1200 再上传，在输入框里显示为 `[图片 #n]`，删掉占位就是不发这张；每条最多 5 张，必须配文字。

开发 / Development: `pip install -e ".[dev]"` then `pytest` (pure tests; the end-to-end tests live in the main repo's `tests/`).
