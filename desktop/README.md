# mrouteagent-desktop

[mrouteagent](../README.md) as a desktop program: the panel in its own window, signed in automatically.

The window is a client of the Python service, and it can run one itself: the self-contained build carries the service, so a machine with only this program installed is a complete mrouteagent desktop ([ADR 0065](../docs/adr/0065-桌面版自动拉起已安装的服务.md), revised 2026-12-13). The service (`mrouteagent serve`) runs where you installed it — this machine, WSL, a container — and keeps running when the window is closed. The window finds it, starts it when it is installed but not running, signs in, and shows the panel.

## Where the service comes from

The program looks for a service in this order ([ADR 0065](../docs/adr/0065-桌面版自动拉起已安装的服务.md)):

1. **One that already answers** at the address. The window opens on it.
2. **A start command** you configured (`start`, see below). It is run, then the program waits for the service to answer.
3. **The `mrouteagent` command on this machine's PATH**, when the address is this machine (`127.0.0.1`, `localhost`, `::1`): it runs `mrouteagent serve --port <the address's port>`.
4. **On Windows, the `mrouteagent` command on the PATH inside WSL** (the default distribution, in its login shell), started the same way inside WSL.
5. **The service bundled with this program**, run in the window's own process, in a thread beside the GUI loop. Only reached when nothing else was found: on a fresh machine, the program alone is the whole application.

Only the PATH is searched. A service in a private virtual environment (`~/mrouteagent/venv`, say) is started with `start`. An address on another machine is only connected to, never started.

While a service is being started the window is already open and says what it runs; the panel replaces that page once the service answers. When it does not, the page says why, with the last lines of the service's log. A service started in step 3 or 4 writes its output to `serve.log` in the data directory of the system it runs in (created readable by you only), and it is detached from the window: closing the window leaves it running, so MCP, schedules and integrations keep working. The bundled service of step 5 logs into the same file on this machine, but it lives in the program's process: **quitting the program stops it**, while services from steps 2–4 are never stopped by the window. The window's own pages follow the system language (Chinese or English).

The first start of a new installation creates the access token `default` and writes it into the token file the window reads, so that first window signs in by itself.

## The tray

Closing the window hides it to a tray icon instead of exiting ([ADR 0118](../docs/adr/0118-桌面版托盘图标与关闭藏托盘.md)): the program keeps running in the tray, and so does the bundled service. The tray's menu has **Show panel** (one click on the icon does the same) and **Exit**; the labels follow the system language. The first time the window hides, a balloon notification says where the exit is — once. Where no tray can be created (a GNOME desktop without an extension, say), closing exits as it always did.

A second launch of the program does not open a second copy: it asks the running one, over a loopback port (the service port + 10), to show its window, and quits. If that port is taken by another program, the program simply starts as before, without single-instance.

## Install

```bash
pip install ./desktop            # the window only: steps 1–4, no bundled service
pip install .. ./desktop         # window + service in one environment: step 5 works too
mrouteagent-desktop
```

On Windows, `mrouteagent-desktopw` is the same program without a console window.

## Stand-alone executable

A build that needs no Python on the machine it runs on, and carries the service (step 5 out of the box):

```bash
pip install .. './desktop[build]'
python desktop/build.py --install
```

The build environment needs the service importable (`pip install ..`); `--no-service` keeps the old window-only build. The default is a directory under `desktop/dist/` that starts fast; `--onefile` packs everything into one file, which unpacks itself on every start and so opens slower. On Linux, `--install` puts the build into `~/.local/bin/mrouteagent-desktop` (the whole directory: the binary loads its `_internal/` next to itself), the icon into the icon theme and the menu entry into `~/.local/share/applications` (MRouteAgent Desktop / MRouteAgent 桌面版), overwriting an earlier one; run it again to update. On Windows, `--install` reports where the exe is: put it anywhere and make a shortcut to it; it needs no arguments. Expect the build to be large: the service and its runtime (including the speech-recognition runtime) come along.

On Linux the icon is not embedded in the binary (PyInstaller does that only on Windows and macOS); the menu entry's icon carries it. The script wraps the PyInstaller call: `--collect-all webview` because pywebview picks its backend dynamically, plus the web server packages it imports lazily (bottle, waitress, proxy_tools), plus the service (`mrouteagent`, `uvicorn`, `websockets`, `sherpa_onnx`) when it is bundled.

## Settings

With the service on this machine at the default address, nothing has to be configured. Otherwise put a `desktop.json` into the data directory (`~/.mrouteagent/desktop.json`, or `MROUTEAGENT_HOME`).

Where the window looks for `desktop.json` and for the token file, each on its own:

1. The data directory of the machine the window runs on.
2. On Windows, when the file is not there: the data directory inside WSL (the default distribution).

So with the service in WSL, both files can live in WSL next to the service, and Windows needs nothing but the program. In a `desktop.json` found inside WSL, `start` is a command of WSL:

```json
{ "url": "http://127.0.0.1:8730", "start": "sh ~/mrouteagent/start.sh" }
```

In a `desktop.json` on the Windows side the same would be `"start": "wsl -e sh -lc ~/mrouteagent/start.sh"`.

| Key | Option | Meaning |
| --- | --- | --- |
| `url`, `port` | `--url`, `--port` | Where the service listens. Default `http://127.0.0.1:8730`. |
| | `--token` | Access token to sign in with, instead of the token file. `MROUTEAGENT_TOKEN` works too. |
| `start` | `--start COMMAND` | Command to run when the service does not answer, before looking for an installed `mrouteagent`. |
| `start_timeout` | `--start-timeout` | Seconds to wait for a started service to answer. Default 60. |
| `width`, `height` | `--width`, `--height` | Initial window size. |

Options on the command line override the file.

## Notes

- The window uses the system web view (WebView2 on Windows, WebKit on macOS and Linux) through [pywebview](https://pywebview.flowrl.com/). Its page storage (the token, the theme, the layout of the chat page) is kept in `<data dir>/desktop`.
- How the automatic sign-in works: the window reads the token file, `<data dir>/token` (one line, the token; the terminal chat reads the same file), and writes it into the panel's own storage. Copy the token from the panel (**Settings → Access tokens**) into the file once; without it the panel shows its sign-in form. Before using it, the window asks the service whether the token is valid (`POST /api/auth/check`). A token the service rejects (401) is not put into the panel, so a token typed into the sign-in form is kept, and the token file it came from is emptied, so the next start does not try it again; put the right token into the file then. When the service cannot tell (no answer, another error), the token is used as before. An empty token file counts as none, so on Windows the one inside WSL is looked at next. The file holds a credential: keep it readable by your account only. The service itself never gives a token to a caller that does not present one; the window only reads the token file.
- Tested on Windows 11. The macOS and Linux builds have not been tried; where a tray cannot be created, they degrade to closing the window on exit.

## In WSL, with a Windows shortcut

The window can also run inside WSL and be shown on the Windows desktop by WSLg, so nothing has to be built or installed on Windows. WSLg does not pass the Windows input method to Linux programs, so text that needs one (Chinese, Japanese, Korean) cannot be typed in such a window; for that, use the Windows program above with the service in WSL. In the environment of the service:

```
pip install ./desktop 'pywebview[qt]'
```

Qt is used because it installs with pip alone; start it on Wayland, which WSLg provides, with the GPU off:

```
QT_QPA_PLATFORM=wayland QTWEBENGINE_CHROMIUM_FLAGS=--disable-gpu mrouteagent-desktop
```

Put that line into a script, and point a Windows shortcut at it through `wslg.exe`, which opens no console window:

```
"C:\Program Files\WSL\wslg.exe" -d Ubuntu --cd ~ -- /home/you/mrouteagent/desktop.sh
```

`desktop.json` is then read from the data directory inside WSL, and `start` is a command of that system, such as `sh ~/mrouteagent/start.sh`.
