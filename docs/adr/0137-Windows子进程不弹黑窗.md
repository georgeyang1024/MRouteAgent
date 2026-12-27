# Windows 子进程不弹黑窗

日期：2026-12-27 · 状态：已定 · 承接 ADR 0065、ADR 0119、ADR 0134/0135

## 背景与待决问题

老板 2026-12-27 反馈：提示词里给 LLM 用的 PowerShell 方法在 Windows 里运行总会弹出一个黑窗。核对代码后事实是：提示词只让模型调用 `powershell` 工具（`shell_notes()` 与 `DEFAULT_SYSTEM_PROMPT`），弹窗的不是提示词，而是**服务进程在 Windows 上没有控制台时，启动控制台子进程被系统分配了一个可见控制台**。

- `tools/shell.py:159-162`（`_run`，前台 `powershell`/`bash`/`wsl_bash` 共用）与 `tools/bgshell.py:273-276`（`_register`，后台命令与 `exec_run_then` 的 `.ps1` 分支）在 Windows 上只设了 `CREATE_NEW_PROCESS_GROUP`，缺 `CREATE_NO_WINDOW`。
- 另有 6 处启动子进程完全没带任何隐藏标志：`shell.py:59-63`（`wsl.exe -l -q` 探测）、`shell.py:78-82`（`taskkill`）、`shell.py:514-520`（版本探测 `_version_of`）、`computer_backends.py:133`（`_opencode_executable`）、`computer_backends.py:583-587`（`_execute`）与 `:687-690`（`_capture`，两者现写死 `start_new_session=True`，该参数在 Windows 上被忽略）、`changes.py:470`（`git`）、`skills.py:319`（`git clone`）。
- 仓内已有两处先例：`desktop/mrouteagent_desktop/main.py:99-140`（ADR 0065，注释写明 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 互斥，一起用时隐藏失效）与 `modelimport/homes.py:68-71`（`getattr(subprocess, "CREATE_NO_WINDOW", 0)` 跨平台写法）。

## 决定

### 1. 统一一个纯函数产出隐藏标志

新建小模块 `src/mrouteagent/winproc.py`，只放一个纯函数：

```python
def hidden_creationflags(group: bool = False) -> int:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if group:
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return flags
```

- **不含 `DETACHED_PROCESS`**，任何地方都不得把 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 同用（ADR 0065）。
- **函数本身不判断平台**（不用全局 `IS_WINDOWS`）：由调用点用各自模块已有的 `IS_WINDOWS` 判定后决定是否传 `creationflags`。各模块的 `IS_WINDOWS` 是现有测试的 monkeypatch 面（`shell.py:28`、`bgshell.py` 从 shell 复用），保持不动。
- 只用 `getattr` 取值，非 Windows 平台 import 不报 `AttributeError`（与 `homes.py:68-71` 同写法）。

### 2. 调用约定

| 场景 | Windows | 非 Windows |
| --- | --- | --- |
| 异步子进程（只建进程组即可） | `creationflags=hidden_creationflags(group=True)` | `start_new_session=True` |
| 异步子进程（不需要进程组） | `creationflags=hidden_creationflags(group=False)` | `start_new_session=True` |
| 同步 `subprocess.run` | `creationflags=hidden_creationflags(group=False)` | 不传 `creationflags`（参数与改动前一致） |

### 3. 覆盖清单（P0 全部纳入）

| # | 位置 | 做法 |
| --- | --- | --- |
| 1 | `tools/shell.py::_run`（:159-162） | `group=True`，保留 `CREATE_NEW_PROCESS_GROUP` |
| 2 | `tools/bgshell.py::_register`（:273-276，含 `.ps1` 的 `exec_run_then` 分支） | `group=True` |
| 3 | `tools/shell.py::_version_of`（:514-520） | Windows 加 `hidden_creationflags()`；非 Windows 仍不传 `start_new_session`（行为不变） |
| 4 | `tools/shell.py::wsl_available`（:59-63） | 同步 `subprocess.run` 加 `creationflags` |
| 5 | `tools/shell.py::kill_tree`（:78-82） | 同步 `taskkill` 加 `creationflags` |
| 6 | `computer_backends.py::_execute`（:583-587）、`_capture`（:687-690） | Windows 分支用 `creationflags=hidden_creationflags()` 取代 `start_new_session=True`；POSIX 保持 `start_new_session=True` |
| 7 | `computer_backends.py::_opencode_executable`（:133） | 同步 `subprocess.run` 加 `creationflags` |
| 8 | `changes.py::_git`（:470）、`skills.py` 的 `git clone`（:319） | 同步 `subprocess.run` 加 `creationflags` |
| — | `modelimport/homes.py:68-71`、`desktop/mrouteagent_desktop/main.py` | 已有正确写法，**不动** |

### 4. 不改的东西

- 提示词（`DEFAULT_SYSTEM_PROMPT`、`shell_notes()`）与 `powershell` 等工具 schema 不改：不向模型承诺进程窗口行为，模型的用法不变。
- 命令、输出截断、超时、终止逻辑、权限与审批不变；不新增对外监听、不新增依赖；不改非服务进程的启动方式（构建脚本、测试脚本、CI）。
- 服务跑在可见终端里时 `CREATE_NO_WINDOW` 无副作用（子进程照常经管道取输出）。

### 5. 测试口径

- 参照 `desktop/tests/test_desktop.py:256-273`：在 Linux 上 monkeypatch 对应模块的 `IS_WINDOWS=True`，用假 `subprocess.run` / `asyncio.create_subprocess_exec` 断言 `creationflags` 含 `CREATE_NO_WINDOW`（`_run`、`_register` 还要含 `CREATE_NEW_PROCESS_GROUP`）、**不含** `DETACHED_PROCESS`。
- 非 Windows 分支：断言调用参数与改动前完全一致（`_run`/`_register` 是 `start_new_session=True`；同步站点无 `creationflags`）。
- 现有 `tests/test_bgshell.py`（28 条）及相关测试保持全绿；提示词/工具 schema 文案测试不改。
- **Windows 实机弹窗效果不在本环境（WSL）内验证**，列为交付说明里的「待人工确认项」（桌面版或无控制台服务下跑 `powershell` 工具、后台 `.ps1`、`exec_run_then`）。

## 谁拍的板与依据

- 老板 2026-12-27 消息第 1 项：「提示词里面给llm使用的powershell方法，在windows里面运行总会弹出一个黑窗」。
- 事实依据：`tools/shell.py:159-162`、`tools/bgshell.py:273-276` 只设 `CREATE_NEW_PROCESS_GROUP`；6 处探测/`git`/`taskkill`/远程后端启动无任何隐藏标志；ADR 0065 已记录 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 互斥的实证；`desktop/mrouteagent_desktop/main.py:99-140` 与 `modelimport/homes.py:68-71` 是现成先例。
- 产品方案 `docs/pm/plan-MRouteAgent-queue-prompt-team.md` §4.1 P0-1（D2/D3）、调研 `docs/research/research-MRouteAgent-queue-prompt-team.md` §1.2/§4 R7。辅助函数落点与调用约定由架构师在 2026-12-27 访谈中定稿（`winproc.hidden_creationflags(group)` + 各点保留自己的 `IS_WINDOWS`）。

## Considered Options

- **只修 `powershell()` 前台调用（加在 `_run` 里硬编码）**：只解决老板立刻看到的那一处；后台 `.ps1`、`exec_run_then`、版本探测、`wsl.exe` 探测、`taskkill`、远程后端、`git` 在同类无控制台服务下仍会闪窗，也留下散落的硬编码。否决。
- **统一用 `IS_WINDOWS` 全局变量放在 `winproc.py` 里自己判平台**：看起来少一个 if，但现有测试都是 monkeypatch 各模块的 `IS_WINDOWS`，集中判定会让测试面分裂，也让 `shell.py`/`bgshell.py` 里已有的 `IS_WINDOWS` 出现两套口径。否决。
- **用 `DETACHED_PROCESS | CREATE_NO_WINDOW`**：ADR 0065 已实证二者互斥，`CREATE_NO_WINDOW` 被忽略、子进程自弹可见控制台。禁止。
- **Windows 上给 `subprocess.run` 站点也加 `CREATE_NEW_PROCESS_GROUP`**：同步探测/`git` 不需要新建进程组，多一个标志没有收益；需要进程组的只有 `_run`/`_register` 两处异步站点（`group=True`）。否决。
- **改提示词让模型自己加无窗参数或改用别的工具**：提示词不该承诺进程窗口行为，且模型控制不了服务进程的创建标志；工具 schema 变动还会牵动提示词缓存与既有测试。否决。
- **给 `computer_backends` 继续保留 `start_new_session=True` 并叠加 `creationflags`**：`start_new_session` 在 Windows 上被忽略且语义与 Windows 进程组无关，留着只会误导；Windows 分支改用 `creationflags`，POSIX 分支保持 `start_new_session=True`。否决叠加写法。
- **引入第三方跨平台子进程库**：为两个整数标志引依赖不值得。否决。

## Consequences

- Windows 上服务内所有子进程都落在隐藏控制台里，桌面版/无控制台服务不再闪窗；服务跑在可见终端时行为不变。
- 以后新增子进程启动点必须走 `winproc.hidden_creationflags`，不得再硬编码 `CREATE_NEW_PROCESS_GROUP` 或漏标志（规格里写明此约定）。
- `modelimport/homes.py:68-71` 的局部写法暂保留不动（已正确）；后续可顺手统一，不在本轮。
- 非 Windows 调用参数零变化，现有后端测试不因本篇改写（新增断言另加测试）。
- Windows 实机效果需人工确认（WSL 环境无法替代），交付说明中列出。
