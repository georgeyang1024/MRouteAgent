# 调研：PowerShell 黑窗消除 + 排队信息自动整合 + 「agent团队」按可用自定义 agent 显隐

项目代号：MRouteAgent（= 当前工作目录名）
日期：2026-12-27
需求来源：老板在群聊里提出的三项功能调整（经助手转述）；本轮由数据分析师调研，**尚未创建 `docs/briefs/` 新 brief，也未改写 `stages/00-brief.md`**（仍为多电脑需求的 DONE 状态）。
作者：数据分析师 · 本轮只做调研分析，不含方案定稿、ADR 与实现。

> 术语对齐：`GLOSSARY.md` 目前只有 3 个词条（生成服务配置 / 已填写 / 可用），本需求涉及的术语主要在 `CONTEXT.md`（84 KB）里：通用 agent、系统 agent、项目 agent、智能体任务（AgentTask）、排队、插话、回送消息、值守、未处理队列、后台命令、exec_run_then、agent 团队。文中沿用这些词，不重新定义；新增概念（如「合并轮次」）留给产品经理与架构师在 ADR 里定名。

---

## 0. 一句话结论

三项调整的性质完全不同，风险也不同：① **PowerShell 黑窗**是纯进程启动标志缺失，仓内已有 `desktop/mrouteagent_desktop/main.py` 用 `CREATE_NO_WINDOW` 的现成先例，修复方向确定、只差「覆盖哪些启动点」的口径；② **排队信息自动整合**与现有 ADR 0013（「不打断，不合并，各自成一轮」）正面冲突，且涉及人发消息、定时任务、exec_run_then 回送、智能体任务追加消息、值守未处理队列五条不同的入队路径，须先在 ADR 里定死合并格式与边界，再动代码——这是本轮最大的一块；③ **「agent团队」显隐**是前端一个无条件前置的选项，`teamOptions()` 只被新建对话弹窗用，判定口径（按当前工作目录的 `/agents` 列表里是否有 `ok` 的自定义 agent）现成可用，但要确认坏 YAML 是否计入、cwd 切换时刷新时机。

---

## 1. 现状盘点（全部实读/实跑，行号可能随后续改动漂移）

### 1.1 工程与仓库状态

| 项 | 事实（本轮实测/实读） |
| --- | --- |
| 技术栈 | Python 3.10+ / FastAPI / SQLite（`src/mrouteagent/`）；前端 Vue 3 + Vite（`frontend/`，`node --test`）；`pyproject.toml` |
| 规模 | `src/mrouteagent/*.py` + 前端 + 测试合计约 29,148 行（`wc -l` 抽样）；最大文件 `frontend/src/views/Chat.vue` 4008 行、`src/mrouteagent/tasks.py` 2076 行、`api.py` 4008 行量级 |
| ADR | `docs/adr/` 共 137 个文件，最高编号 **0136**（`0136-电脑表单远端后端探测与弹窗交互修正.md`），本需求新 ADR 应从 **0137** 起 |
| 分支/工作区 | 当前在 `main`；`git status --short` 有 150 行改动，绝大多数是 Windows 检出 CRLF 造成的假 diff（与记忆 #88 一致），**勿回退他人未提交改动** |
| 仓库约定 | **没有 `AGENTS.md`**（glob 只找到各子目录 README）；约定靠 `CONTEXT.md`、`GLOSSARY.md`、`docs/adr/` 与 `stages/` |
| 测试基线（本轮实跑） | `~/mrouteagent/venv/bin/python -m pytest tests/test_bgshell.py -q` → **28 passed in 7.88s**；`frontend` `npm test` → **202 pass / 0 fail**。全量后端 `pytest tests -q` 本轮未重跑（约 6 分钟，记忆 #99：desktop/tests 须单独跑） |

### 1.2 第 1 项：PowerShell 黑窗

**根因定位（实读）**：提示词本身不启动窗口——它只告诉模型用 `powershell` 工具（`shell_notes()` `src/mrouteagent/tools/shell.py:459-482` 注入 `<environment>` 的 `{shell}` 段；`DEFAULT_SYSTEM_PROMPT` 在 `src/mrouteagent/defaults.py:147-197`）；真正弹窗的是 Windows 上以控制台进程启动 PowerShell 时分配新控制台。`_run()`（`shell.py:155-167`）在 Windows 上只设：

```python
kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
```

未加 `CREATE_NO_WINDOW`。`powershell()`（`shell.py:372-379`）走 `_run([exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PS_PREFIX + command], ...)`；`bash()`（:364）与 `wsl_bash()`（:367）共用 `_run`。同类未加标志的启动点：

| 启动点 | 位置 | 说明 |
| --- | --- | --- |
| `tools/shell.py::_run` | :155-167 | 前台 `powershell`/`bash`/`wsl_bash` 全部走这里 |
| `tools/bgshell.py::_register` | :273-281 | 后台命令与 `exec_run_then`（含 `.ps1` 分支 :364-368 的 `-ExecutionPolicy Bypass -File`） |
| `tools/shell.py::_version_of` | :514-520 | 启动时版本探测，无任何 creationflags |
| `tools/shell.py::wsl_available` | :59-63 | `subprocess.run(["wsl.exe", "-l", "-q"], ...)` 无 flags |
| `tools/shell.py::kill_tree` | :78-82 | Windows 上 `taskkill /F /T /PID` 的 `subprocess.run` 无 flags |
| `computer_backends.py::_execute` / `_capture` | :583、:687 | 远程后端执行/模型列表，现写死 `start_new_session=True`（Windows 上此参数会被忽略，是否需要同等处理未验证） |

**仓内已有先例（最有力的证据）**：`desktop/mrouteagent_desktop/main.py:99-107` 的 `start_service` 只用 `CREATE_NO_WINDOW`，注释（:99-102）明写「Windows 上它和 `DETACHED_PROCESS` 一起用会被系统忽略（文档规定两者互斥），cmd.exe 便不带控制台，它启动的 wsl.exe 这类控制台程序只好自己新建一个控制台，黑窗就是这么来的（ADR 0065）」；`spawn_detached`（:136）用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`。`src/mrouteagent/modelimport/homes.py:68-71` 已用 `getattr(subprocess, "CREATE_NO_WINDOW", 0)` 的跨平台写法拉 `wsl.exe -l -q`。`desktop/tests/test_desktop.py:256-273` 有现成的 Linux 上 monkeypatch `CREATE_NO_WINDOW` 断言 flags 的测试范式。

**待确认**：黑窗只在服务本身以无控制台方式运行（桌面版拉起、服务管理器）时出现；若服务跑在可见的终端里，子进程继承父控制台不会新弹——本轮未在 Windows 实机复现（WSL 环境），机制结论来自代码 + ADR 0065 注释 + 外部资料（见 §3），标注「未实机验证」。另：`CREATE_NO_WINDOW` 对父进程已有控制台时是 no-op（外部资料 §3），所以加标志不影响前台交互式使用。

### 1.3 第 2 项：排队信息自动整合

**现有排队机器（实读）**：

- `TaskManager.send(session_id, text, caller="panel", interrupt=False, ...)`（`src/mrouteagent/tasks.py:637-671`）是人发消息、定时任务、回送的统一入口；`_enqueue`（:793-805）建一条 `status='queued'` 的对话任务，`_settle`（:1141-1186）按 rowid 判定「同会话有更早未结束的轮次就 hold 住、不进运行队列」，`_settle_next_turn`（:1091-1098）只放最老的那一条，`_pump`（:1513-1533）按并发上限起跑。`TURN_MODES = ("chat", "compact")`（:353）。
- `Agent.run`（`src/mrouteagent/agent.py` 约 :1340-1365）把 `task["instruction"]` 作为单条 user 消息装配；聊天轮的附件走 `task["attachments"]`（:1340-1342）。**没有任何把多条 queued 任务合并成一条指令的逻辑**——一条排队消息 = 一条 `tasks` 行 = 一轮。
- **现有 ADR 与诉求正面冲突**：`docs/adr/0013-对话进行中发出的消息排队.md:10` 明写「不打断，不合并。排队的消息不会插进当前这一轮的上下文……多条排队的消息也不合并成一条，各自成一轮」；`docs/adr/0036-排队的消息可以立即插话.md:11` 是「提到队首 + 停掉正在进行的这一轮」的硬打断。ADR 0013 的 Considered Options 里「多条排队消息合并成一条再发」被否决，理由是「合并后分不清各条的结果，撤回其中一条也变复杂」。
- **五条入队来源**：
  1. 人发消息：面板/TUI → `send`（caller=`panel`）。TUI 一轮进行中发送即插话（ADR 0036）。
  2. 定时任务：`src/mrouteagent/schedules.py:268` `send(row["session_id"], f"[定时任务 {row['id']}]\n{row['prompt']}", caller=SCHEDULE_CALLER)`，`SCHEDULE_CALLER = "schedule"`（:33）。
  3. exec_run_then 回送：`src/mrouteagent/tools/bgshell.py:75-101` `_deliver()` 拼 `[程序运行完成 {id}]\n要接着做的事：…\n完成时间：…\n结果码：…` 后调 `deliver(session_id, text, caller=DELIVERY_CALLER)`（`DELIVERY_CALLER = "delivery"`，:71；`deliver` 在 `app.py` 接线为 `TaskManager.send`）。只投递一次（`entry.delivered` 守卫）。
  4. 智能体任务追加消息：`TaskManager.send_message`（`tasks.py:1235-1279`）写 `task_messages` 表（`db.py:1950-1975` `queued_task_messages`/`count`/`take`/`discard`）；`Agent` 在启动时（`agent.py:1350`）和每步边界（`drain_messages` :1664-1687）用 `take_queued_messages` 把多条各作一条 user 消息（带 `[Message from the caller]` 标记）读进同一轮。**这是唯一已有的「多条合进一轮」先例，但只限 mode=`task`，且是步间送达、不是「等当前轮结束再整合」**。
  5. 值守：`src/mrouteagent/assistant.py:505-515` `tick()` 的未处理队列 `_drain_one()`（内存队列，ADR 0086/0104）；ADR 0104 §12-13 已有 Webhook 指令/事件「攒窗合成一轮」的先例（包成 `<webhook-instructions>` / `<webhook-events>`）。
  6. agent 团队：`_send_to_team_session`（`tasks.py:683-748`）落群时间线 user 行，再经 `team_dispatch` 投到成员会话；成员会话内部同样走 `_settle` 的同会话排队。群排队展示见 `frontend/src/team.js:339-355` `teamQueueView`，撤回/插话见 `tasks.py:923-960` `team_withdraw_message`/`team_interject_message`。
- **撤回/插话/停止语义（实读）**：`withdraw`（`tasks.py:815-836`）删除整条 queued 任务行、面板把文字放回输入框；`interrupt`（:838-884）交换 rowid/created_at 把该条提到队首并 `cancel` 当前轮；`cancel`（`tasks.py` `_finish` :1880-1918）结束时对 `cancelled` 丢弃未读 `task_messages`，`_finish` 末尾调 `_settle_next_turn` 放下一条、再对未读追加消息 `_reopen`。前端排队区在 `frontend/src/views/Chat.vue` 约 :3260-3290（撤回/插话按钮），群排队区 :3272 附近。

**与诉求的差距**：诉求要「不掐断正在运行的命令，正在执行的完成后，获取排队的信息，整合后再发给 LLM」。现状是：当前轮结束后只放最老的一条排队消息（`_settle_next_turn` 取 `ORDER BY rowid LIMIT 1`），其余继续等下一轮；多来源（人/定时/回送）各自成一轮。整合需要新的「合并轮次」概念：当前轮终态时，把同会话全部已排队的 chat 任务收拢成一条合并指令（或多条 user 消息），并决定旧行是删除还是保留为来源记录。压缩（`compact`）轮的合并边界、附件归属、撤回某一条后合并内容如何变化、插话在合并语义下如何表现（是否仍硬打断）、团队成员会话与值守未处理队列是否同口径——全部未定。

### 1.4 第 3 项：「agent团队」显隐

- `frontend/src/team.js:20-27` `teamOptions(options, label)` **无条件**把 `{ name: '__team__', label: '👥 agent团队', ... }` 放在首位。全局搜索确认它**只被一处使用**：`frontend/src/views/Chat.vue:844` `dialogAgentOptions`（新建对话弹窗的 agent 下拉，模板 :3509）。设置对话的 agent 下拉（`Chat.vue:3791-3794`，`v-if="!isTeam"`）用的是 `agentOptions`，**不含** agent团队；agent 胶囊（:3434）与 `@` 补全（:3319）也用 `agentOptions`。老板说的「创建和设置对话时」中，设置对话入口目前根本没有该选项——需 PM 确认：是指新建弹窗 + 设置弹窗都要按口径显隐（即设置弹窗也应有建群入口？），还是仅新建弹窗按口径隐藏、设置弹窗维持现状。**这是需求表述与现状不完全吻合的一处**。
- 判定数据现成：`loadAgents(cwd)`（`Chat.vue:852-866`）调 `GET /agents?cwd=…`，结果进 `agentCandidates`；`agentOptions`（:834-843）把 `a.ok` 映射为 `status: 'ok' | 'error'`，通用 agent 是前端合成的第一项（`MAIN_AGENT_NAME`，不算自定义 agent）。后端 `api.py:1062-1075` `list_agents` 调 `agents.list_agents(here)`（`src/mrouteagent/agents.py:230-269`）：项目各层 `.agents/agents` 在前、系统目录在后，**坏 YAML 也照样列出并标 `ok: False` + `errors`**；`agents.available(cwd)`（:272-275）只返回 `ok` 的。建群时 `api.py:933-938` 用 `agents.available(cwd)` 全量拉入成员，**坏 YAML 不会进群**。故「有通用 agent 和其它 agent 时才显示」与建群实际成员口径一致的判定是：`agentCandidates` 里至少一条 `ok === true`（且 source 为 project/system，即所有候选天然如此）。坏 YAML 建议**不计入**，与建群口径一致（否则显示了却建不出任何成员）。
- 刷新时机已核：`loadAgents` 在 `Chat.vue:386`（会话切换）、`:409`（新建弹窗 cwd 变化）、`:1419`（打开会话）调用，新建弹窗改 cwd 会刷新候选。未验证：`loadAgents` 失败时 `agentCandidates` 被清空（:857），若按「无 ok 候选即隐藏」，网络失败会误隐藏——需 PM 定失败态口径（保守显示 vs 隐藏）。
- i18n：`frontend/src/i18n.js:221-222`（en）与 `:988-989`（zh）有 `teamName`/`teamPickHint`；隐藏后 `teamPickHint` 随之不显示，无需新增文案（除非要加「无自定义 agent 时不显示」说明）。

---

## 2. 需求要点核对

| # | 诉求（老板原话转述） | 现状核对 | 结论 |
| --- | --- | --- | --- |
| 1 | 提示词里给 LLM 用的 PowerShell 方法在 Windows 里总弹黑窗 | 提示词只指引用 `powershell` 工具；弹窗源于 `_run`（`shell.py:155-167`）与 `bgshell._register`（:273-281）缺 `CREATE_NO_WINDOW`。`_version_of`、`wsl_available`、`kill_tree`、`computer_backends` 同样缺 | 修复方向确定；需定覆盖范围（前台/后台/exec/版本探测/探测类 `subprocess.run` 是否全覆盖） |
| 2 | 排队信息（人发的、exec_run_then、定时器）自动插入，不要掐断正在运行的命令；正在执行的完成后获取排队信息，整合后再发给 LLM | 现状：三者经 `TaskManager.send` 各自成一条 queued 任务、各自一轮（ADR 0013「不打断，不合并」；`_settle_next_turn` 只放最老一条）。exec_run_then 回送只投一次、定时任务带 `[定时任务 …]` 前缀、回送带 `[程序运行完成 …]` 格式 | **与既有 ADR 正面冲突**，须新 ADR 修订 0013/0036 并定合并格式、来源标注、撤回/插话/停止/压缩语义；智能体任务追加消息（ADR 0126）与值守 Webhook 攒窗（ADR 0104 §12-13）可作先例 |
| 3 | 系统和项目都没有自定义 agent 时，创建和设置对话时不要出现 agent团队；有通用 agent 和其它 agent 时才显示 | 新建弹窗 `teamOptions` 无条件前置（`team.js:20-27`，仅 `Chat.vue:844` 使用）；设置对话下拉（:3791）本就没有该选项；`/agents` 已返回 `ok` 标记，建群用 `agents.available`（只取 `ok`） | 判定口径现成（候选里有 `ok` 的自定义 agent）；需定坏 YAML 是否计入、失败态、设置对话是否要补入口 |

---

## 3. 外部参考（含 URL）

1. **Python `CREATE_NO_WINDOW` 语义**：`CREATE_NO_WINDOW`（0x08000000，Python 3.7+）隐藏控制台程序的窗口；`CREATE_NEW_PROCESS_GROUP`（0x00000200）建新进程组防 Ctrl+C。来源：https://www.pythontutorials.net/blog/cross-platform-subprocess-with-hidden-window
2. **两者互斥陷阱的实证**：Google Artemis issue #172 实测表证明 `DETACHED_PROCESS | CREATE_NO_WINDOW` 时 `CREATE_NO_WINDOW` 被忽略、子进程自弹可见控制台；`CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` 时子进程继承无窗控制台、无黑窗。来源：https://github.com/google/artemis/issues/172 —— 与本仓 ADR 0065 结论一致，`desktop/mrouteagent_desktop/main.py:136` 的组合正是此解。
3. **同类产品黑窗批量治理**：Hermes Agent #54220 跟踪「Windows 桌面 GUI 下 cmd/conhost/git/powershell 启动闪窗」，其 `windows_hide_flags()` 返回 `CREATE_NO_WINDOW`，守护进程用 `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`。来源：https://github.com/NousResearch/hermes-agent/issues/54220
4. **队列合并的业界做法**：Substructure「Conversations」文档提供 `queue: "merge"`——「把在当前轮期间到达的消息合并成下一个轮次的一条」；Cloudflare Agents 的 `messageConcurrency: "merge"` 折叠重叠提交的尾部 user 消息。来源：https://substructure.ai/docs/conversations 、http://developers.cloudflare.com/agents/api-reference/chat-agents 。另有 osaurus #2988 提出按渠道选 `merge`/`queue`/`interrupt` 三策略。来源：https://github.com/osaurus-ai/osaurus/issues/2988 —— 与本需求「不掐断、完成后整合」同构，可作 ADR 讨论的外部参照；但本仓已有 ADR 0013/0036 的明确反合并立场，须由 ADR 显式推翻，而非默默改行为。

> 未做外部检索的项：值守未处理队列的合并先例用的是本仓 ADR 0104（内部证据更直接）；「agent团队显隐」是纯前端条件渲染，无需外部标准。

---

## 4. 风险与建议

| # | 风险 | 依据 | 建议 |
| --- | --- | --- | --- |
| R1 | 合并后「分不清各条结果」——ADR 0013 否决合并的核心理由 | `0013` Considered Options | 合并格式必须保留来源标注（发送方/类型/时间），并在处理过程里能回溯到原始排队消息；否则撤回/审计/统计口径全部失真 |
| R2 | 合并边界不清：当前轮结束后「等多久」才收拢？新消息还在陆续到达时，合并轮可能漏收或抢跑 | `_settle_next_turn` 是同步放行，无窗口概念 | ADR 需定收拢时机：当前轮终态瞬间快照，还是短暂攒窗（如 ADR 0104 的攒窗）；以及合并轮开始后新到达的消息进下一合并轮还是追加 |
| R3 | 插话/撤回/停止与合并的交互语义未定义：插话某一条时整组如何动？撤回一条后已合并的指令是否重算？ | `interrupt`（`tasks.py:838-884`）靠交换 rowid 实现；`withdraw` 删整行 | 明确：插话仍硬打断（0036 不变）且插话的那条单独成轮、其余仍排队；撤回只影响未合并的排队条目，合并轮一旦开始不可撤回（同现状「已开始不能撤回」） |
| R4 | 压缩轮与合并冲突：压缩在替换整段历史，合并消息插进去会破坏快照 | ADR 0036「压缩上下文时不能插话」；`TURN_MODES` 含 `compact` | 合并只针对 `chat` 轮；当前轮是 `compact` 时排队消息照旧各自等，合并在压缩结束后重新评估 |
| R5 | 附件归属：多条排队消息各自带图片，合并成一条后 `attachments` 如何处理 | `agent.py:1340-1342` 按任务读附件 | 合并时附件并集去重、仍走视觉模型限制；或合并轮只合并无附件消息——须定 |
| R6 | 团队/值守是否同口径：成员会话内部排队、值守未处理队列都是另一套机器 | `team_dispatch`、`assistant.py:505` `tick` | ADR 需声明适用范围：只改普通对话，还是团队成员轮与值守也合并；不声明则实现者会各自发挥 |
| R7 | 黑窗修复误伤：`CREATE_NO_WINDOW` 与 `start_new_session`/`DETACHED_PROCESS` 混用、或对 `computer_backends` 远程后端误加 | `computer_backends.py:583` 现写死 `start_new_session=True`；Artemis issue #172 | 只在 Windows 分支 OR 进 `CREATE_NEW_PROCESS_GROUP`，绝不与 `DETACHED_PROCESS` 同用；`computer_backends`（远程后端本地执行）列为待 PM/架构师裁决项，本轮未实机验证 |
| R8 | 前端误隐藏：`/agents` 失败/加载中时 `agentCandidates` 为空 | `Chat.vue:857` catch 清空 | 失败态口径：建议加载完成前保持现状显示（`agentsReady` 已有标志），仅在成功返回且无 `ok` 候选时隐藏；由 PM 定稿 |
| R9 | `GLOSSARY.md` 只有 3 个词条，新增概念无处对齐 | 实读 `GLOSSARY.md` | 架构师在 ADR 里用 domain-modeling 补「合并轮次/自动排队整合」等词条进 `GLOSSARY.md`/`CONTEXT.md`，避免实现者各造词 |

---

## 5. 对下一步方案的具体建议（供产品经理与架构师访谈 ADR 时参考）

1. **先建 brief**：本轮未创建 `docs/briefs/` 新文档。建议产品经理新建 `docs/briefs/MRouteAgent-queue-prompt-team-brief.md` 并更新 `stages/00-brief.md`（首行 `STATUS: DONE`），把本调研 §1.3 的五条入队来源与 §1.4 的「设置对话入口现状」写进去，作为 ADR 0137+ 的输入。
2. **ADR 拆分建议**：三项独立成文——0137 PowerShell 黑窗（小、可先行）；0138 排队信息自动整合（修订 ADR 0013/0036 的「不合并」决定，声明团队/值守/压缩/附件边界）；0139 「agent团队」显隐（前端判定 + 设置对话入口口径）。不要把三项塞进一个 ADR。
3. **0137 访谈要点**：覆盖点清单（`_run`、`_register`、`_version_of`、`wsl_available`、`kill_tree`、`computer_backends`）；统一一个 Windows flags 辅助函数（参照 `homes.py:68` 的 `getattr` 写法）；测试用 `desktop/tests/test_desktop.py:256-273` 的 monkeypatch 范式在 Linux 上断言 `creationflags` 含 `CREATE_NO_WINDOW` 且不含 `DETACHED_PROCESS`；提示词文案 `shell_notes` 是否需要补一句「powershell 无窗运行」（建议不补——提示词不该承诺进程行为）。
4. **0138 访谈要点**：合并格式（建议沿用 ADR 0104 的 XML 包裹风格：`<queued-messages>` 内按来源/时间排序的条目，保留 `[定时任务 id]`、`[程序运行完成 id]` 等既有前缀）；收拢时机（终态瞬间快照 vs 攒窗，及攒窗时长）；合并后原始排队任务行是删除、标记 merged 还是保留为来源记录（影响 `withdraw`、统计 `exchange` 标记、重启恢复）；插话/撤回/停止在合并语义下的确切行为；附件并集规则；团队成员轮与值守未处理队列是否同口径；`Agent.run` 是拼一条合并指令还是多条 user 消息（影响缓存与处理过程展示）；前端排队区是否改为「下一轮将合并 N 条」的提示。
5. **0139 访谈要点**：判定函数放在 `team.js`（如 `hasCustomAgent(options)`）还是 `Chat.vue` 的 computed；`ok` 口径（坏 YAML 不计入，与 `agents.available` 一致）；失败/加载中不隐藏；新建弹窗 cwd 切换时刷新（已核 `:409`）；设置对话下拉是否补 agent团队入口——若补，`teamCreateBody` 语义（建群而非切 agent）需重新确认。
6. **回归范围**：后端 `tests/test_sessions.py`（`test_api_queues_a_message_and_takes_it_back` :759、`test_compaction_in_progress_is_not_interrupted` :1121）、`tests/test_bgshell.py`（28 条，含 exec_run_then 投递）、`tests/test_tasks.py`、`tests/test_team.py`（排队/撤回/插话）、`tests/test_agents_api.py`；前端 `frontend/tests/team.test.js`（`teamOptions` 断言 :17-24 需按新口径改）。全量后端须分两组跑（`pytest tests -q` 与 `pytest desktop/tests -q`，记忆 #99）。

---

## 6. 未验证清单

- 黑窗在 Windows 实机上的复现与修复效果（本轮在 WSL 环境，只能凭代码 + ADR 0065 + 外部资料推断）。
- `computer_backends.py` 的 `_execute`/`_capture` 在 Windows 上是否需要 `CREATE_NO_WINDOW`（其 `start_new_session=True` 在 Windows 的实际行为未验证）。
- 新建弹窗改 cwd 后 `loadAgents` 是否总能及时刷新候选（已核 `:409` 调用，但未在浏览器实测）。
- TUI 一轮进行中发送即插话（ADR 0036）是否随合并语义调整（本轮未读 `tui/` 代码）。
- `docs/briefs/` 新 brief 与 `stages/00-brief.md` 更新（按本轮职责未做，留给下一棒）。

## 7. 测试基线（本轮实跑）

| 命令 | 结果 |
| --- | --- |
| `~/mrouteagent/venv/bin/python -m pytest tests/test_bgshell.py -q` | 28 passed in 7.88s |
| `frontend` `npm test` | 202 pass / 0 fail（约 2.5s） |
| 全量 `pytest tests -q` | 本轮未重跑（记忆基线：约 1003 passed/3 skipped，2026-12-19；desktop/tests 须单独跑） |
