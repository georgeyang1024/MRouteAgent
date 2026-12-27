# 需求说明：PowerShell 黑窗消除 + 排队信息自动整合 + 「agent团队」按可用自定义 agent 显隐 + 群时间线横向滚动条修复

项目代号：MRouteAgent（当前工作目录名）
提出：老板在群聊里的功能调整需求（2026-12-27，经助手转述，3 项功能调整 + 追加 1 项 bug 修复）
日期：2026-12-27
状态：需求成稿、方案已定稿（含交互体验师评审回应与老板追加的第 4 项 bug 修复），待架构师访谈产出 ADR（建议 0137 / 0138 / 0139）；本 brief 补齐原方案 D15 标注的缺口。
说明：本 brief 由数据分析师在助手安排下补录，产品经理同步了 UX 评审采纳项与第 4 项 bug 修复。方案已定稿，工程师/测试以本 brief + 定稿方案 + 规格文档为准；本 brief 不替代 ADR。

---

## 1. 老板原话（三项需求，逐字转述）

老板在群聊里提出：

> 安排调整这个仓库的功能：1. 提示词里面给 LLM 使用的 powershell 方法，在 Windows 里面运行总会弹出一个黑窗，2. 排队的信息（人发的、exec_run_then、定时器的），都应该自动插入（不要掐断正在运行的命令），正在执行的完成后，获取排队的信息，整合后再发给 LLM，就是自动排队，发给 LLM 之前整理好再发，3. 如果系统和项目，都没有自定义 agent，创建和设置对话时，不要出现 agent 团队（有通用 agent 和其它 agent 时，才能显示 agent 团队）

逐项解读（已与定稿方案对齐）：

1. **黑窗**：模型按提示词调用 `powershell` 工具时，Windows 上每次都会弹出一个控制台黑窗，需要消除。注意：提示词文案本身不改，修的是子进程启动方式。
2. **排队自动整合**：人发消息、exec_run_then 完成回送、定时任务到点，三类排队信息都应**自动排队、不掐断正在运行的命令**；正在执行的轮次完成后，把期间积累的排队信息**先整合好再发给 LLM**，而不是每条各自成一轮。
3. **「agent团队」显隐**：系统与当前项目都没有自定义 agent 时，创建（及设置）对话时**不要出现**「agent团队」选项；有通用 agent 之外其它可用 agent 时才显示。
4. **（追加，bug 修复）群时间线横向滚动条 → 模型切换显示统一**：老板随后在群聊指出「这个会话：rcpt_eba2ec80c475a1be，现在目前出现左右滑动条，是有问题的，也要修复它」；查明根因是群时间线/成员会话回复下方信息行的**模型列表**（一轮换过多个模型时用 `, ` 拼成一串且 `nowrap`）撑出对话列宽，把 `.messages` 撑出左右滑动条。老板进一步定口径：「rcpt_db223e0fff88ce10 这个撑出左右滑动条，这样修改：开始模型、中间轮换次数、最终模型，后续的模型切换显示都以这个为准」。即模型切换显示统一为「开始模型 →（轮换 N 次）→ 最终模型」（单模型只显示模型名，悬停看完整序列），并推广到接入查看器、任务详情/列表、后台活动弹窗等所有模型切换展示。
5. **（追加，bug 修复）群会话排不到最前**：老板再报「当前这个群会话，rcpt_898925ea95539beb，内部成员有消息、人也有发消息，但是在会话列表里面没有排到最前面，是有问题的，继续修复」。根因是群容器（`source='team'`）的 `sessions.updated_at` 只在建群时写入，群内新消息与成员轮状态都不更新它；修复为群消息与成员轮状态同步更新群容器 `updated_at`，旧库启动回填。另有口径补充：轮换 1 次只显示「开始模型 → 最终模型」，不写次数；轮换 ≥2 次才显示「轮换 N 次」。

---

## 2. 已定稿方案与依据链接

本轮方案已定稿（老板确认「就行」），后续工作以以下文件为准：

- **产品方案（定稿）**：`docs/pm/plan-MRouteAgent-queue-prompt-team.md`——目标、30 条用户故事、P0（含 P0-4 文案、P0-5 模型显示统一/横向滚动条修复、P0-6 群会话排序修复）/P1/不做、交互流程、数据与接口、边界 E1–E23、可测试验收标准（AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC5-G1..G2 / AC-G1..G2）。
- **决策记录**：`docs/pm/decision-log.md` §七（逐条回应调研风险 R1–R9，产品决策 D1–D16；§7.3 交互体验师评审逐条回应 U1–U6；§7.4 老板追加第 4 项 bug 修复记录）。
- **原型**：`docs/pm/prototype-queue-prompt-team.html`（离线高保真；按 UX 评审 P1-3 修订后作为设计与验收参照）。
- **调研**：`docs/research/research-MRouteAgent-queue-prompt-team.md`（数据分析师：现状盘点、需求核对、外部参考、风险 R1–R9）。
- **交互体验评审**：`docs/ux/ux-review-MRouteAgent.md`（结论「建议先优化」；P0-1 合并块历史拆 N 条子行、P1-1 文案按 `waiting.length` 区分、P1-2 `/agents` 竞态、P1-3 原型控件对齐等，已按评审意见采纳写入方案/验收）。

三项互不依赖、合在一轮交付；第 2 项**显式推翻** ADR 0013「不打断，不合并，各自成一轮」中的「不合并、各自成一轮」，保留「不打断」与 ADR 0036「显式插话可打断」，请架构师在 ADR 0138 写明修订关系。

---

## 3. 背景与目标

1. **黑窗**：MRouteAgent 服务（尤其桌面版拉起、无控制台运行）启动的控制台子进程在 Windows 上会分配新控制台并闪出黑窗，打断用户。目标：服务内所有启动子进程的位置统一带隐藏标志，提示词与工具不变。
2. **排队整合**：现有排队是「一条消息 = 一条任务行 = 一轮」，人发、定时任务、exec_run_then 回送各跑一轮，轮次多、等待长、模型要分多次处理。目标：当前轮结束后，把期间积累的全部排队消息**整合为一条**再发给 LLM，只跑一轮，且不打断正在执行的命令。
3. **「agent团队」显隐**：新建对话弹窗的 agent 下拉无条件把「👥 agent团队」放首项；当系统与当前项目都没有可用自定义 agent 时，建群只会拉入通用 agent，选项形同虚设。目标：按当前工作目录的可用自定义 agent 有无决定是否显示。
4. **群时间线横向滚动条 → 模型切换显示统一（追加 bug 修复）**：`frontend/src/team.js:258` 把一轮用过的全部模型用 `, ` 拼成一个字符串，群时间线与成员会话回复下方信息行的模型 `stat` 继承 `.stat { white-space: nowrap }`；一轮换过 6 个模型时该行宽约 1127px，超出 900px 对话列，`.messages` 滚动区被撑出横向滚动条（实测 `scrollWidth 1162 > clientWidth 936`）。目标（老板定稿）：模型切换显示统一为 **开始模型 →（轮换 N 次）→ 最终模型**——轮换次数优先取 trace 的 failover 次数、缺省取不同模型数减 1（实现定稿 `frontend/src/modelPath.js`）；**轮换 1 次只显示 `开始模型 → 最终模型`（不写次数），≥2 次才显示「轮换 N 次」**；单模型原样显示；悬停看完整序列。群时间线/成员会话信息行、接入会话查看器、任务列表、任务详情、对话活动详情、模型切换折叠条、TUI `/activity` 均按此显示，群聊与成员会话不再出现左右滑动条。

一句话目标：**Windows 无黑窗；排队信息自动整合后一次发给 LLM；「agent团队」只在确有可用自定义 agent 时出现；群时间线与成员会话不再出现横向滚动条**，且现有单条排队、团队、任务、值守等行为不被误伤。

---

## 4. 目标用户与使用场景

- 用户：在本机面板 / TUI 上使用对话、定时任务、后台命令的人；Windows 桌面版（无控制台）用户。
- 使用场景：
  - S1 Windows 桌面版用 PowerShell：模型调用 `powershell` 工具（含后台 `.ps1`、`exec_run_then` 的 `.ps1`）、服务探测版本 / `wsl.exe` → 不弹黑窗，命令正常返回。
  - S2 轮次进行中连发多条：长命令 / 长轮次运行中，人连发 2 条 + 定时任务到点 1 条 + exec_run_then 回送 1 条 → 当前轮不被打断；结束后 4 条按顺序合并为一条发给模型，只出一轮。
  - S3 排队时撤回 / 插话：撤回按现有语义生效；显式「插话」仍立即停掉当前轮并把该条排到合并块首位。
  - S4 单条排队：运行中只发了 1 条 → 结束后原样成轮，与今天完全一致，不套合并壳。
  - S5 压缩进行中：压缩轮在跑时来了排队消息 → 压缩轮单独跑、不被合并；压缩结束后再合并排队消息。
  - S6 新目录无自定义 agent：既无项目 agent 也无系统自定义 agent 的目录新建对话 → agent 下拉只有通用 agent，无「👥 agent团队」。
  - S7 有自定义 agent 的目录：有 ≥1 个加载成功的自定义 agent → 下拉首项恢复「👥 agent团队」。
  - S8 网络抖动 / 设置对话：`/agents` 失败或加载中 → 保守显示不误隐藏；设置对话弹窗不出现 agent团队（现状）。
  - S9 多模型信息行（追加第 4 项）：群聊或成员会话里一轮换过多个模型 → 回复下方显示「开始模型 →（轮换 N 次）→ 最终模型」（单模型只显示模型名），悬停看完整序列，对话区不出现左右滑动条；其它模型切换显示同口径。

---

## 5. 新术语说明（待架构师用 domain-modeling 写入 GLOSSARY.md / CONTEXT.md）

- **自动排队**：一轮正在执行时，人发消息、定时任务到点、exec_run_then 完成回送都自动进入该会话的排队，**不打断**正在运行的轮次 / 命令。只有用户显式点「插话」才打断当前轮（ADR 0036 保留）。排队在服务端（任务行 `status='queued'`），不是浏览器本地。
- **排队信息整合 / 合并轮（merged turn）**：当前轮结束后，在放行点把会话内当时全部 `mode='chat'` 且 `status='queued'` 的排队行按入队顺序（rowid 升序）收拢为**一条**下发给 LLM 的 user 消息所驱动的那一轮。合并文本用 `<queued-messages count="N">` 包裹，每条为一个 `<queued-message index caller time>` 元素，原文逐字保留（含 `[定时任务 id]`、`[程序运行完成 id]` 等既有前缀）；落库时复用队首任务为主行，其余并入后删除，主行 `meta.merged_from` 记录来源清单。**只有 ≥2 条才合并；只有 1 条时原样成轮、不包裹**（与今天零差异）。合并轮只记一次统计（沟通次数、模型调用）。
- **「agent团队」显隐判定**：「有自定义 agent」= 当前工作目录下 `/agents` 成功返回的候选中至少一条 `ok === true`。通用 agent（前端合成的 `main` 首项）不算；加载失败的坏 YAML（`ok=false`）不计入——与后端建群拉成员用的 `agents.available(cwd)` 完全同口径。`/agents` 未返回或请求失败时 **fail-open**（保持显示），只有成功返回且 0 个 `ok` 自定义 agent 才隐藏。
- 既有词不重新定义：通用 agent、系统 / 项目 agent、智能体任务（AgentTask）、排队、插话、回送消息、定时任务、值守、未处理队列、后台命令、exec_run_then、agent 团队、成员会话。

---

## 6. 核心范围

### 6.1 P0（必须完成，缺一不可）

1. **Windows 子进程统一带 `CREATE_NO_WINDOW`**：Windows 上服务内所有启动子进程的位置，`creationflags` 必须含 `CREATE_NO_WINDOW`（与 `CREATE_NEW_PROCESS_GROUP` 按位或），**绝不与 `DETACHED_PROCESS` 同用**（ADR 0065：两者互斥，`DETACHED_PROCESS` 会令隐藏失效）。非 Windows 行为不变。统一一个辅助函数产出标志，各启动点一律使用，不散落硬编码。用 `getattr(subprocess, "CREATE_NO_WINDOW", 0)` 一类写法避免无 Windows 平台 import 报错（仓内 `modelimport/homes.py:68-71` 已有先例）。覆盖：`tools/shell.py::_run`（前台 `powershell`/`bash`/`wsl_bash`）、`tools/bgshell.py::_register`（后台命令与 `exec_run_then`，含 `.ps1`）、`tools/shell.py::_version_of`、`tools/shell.py::wsl_available`、`tools/shell.py::kill_tree`、`computer_backends.py` 的 `_execute` / `_capture` / `_opencode_executable`、`changes.py` 的 `git` 调用、`skills.py` 的 `git clone`。桌面启动器 `desktop/mrouteagent_desktop/main.py` 已正确，不动；提示词与工具 schema 不改。
2. **排队信息自动整合（合并轮）**：普通发送（人、定时任务、exec_run_then 回送）一律自动排队、不打断；当前轮结束后的放行点把会话内全部 queued `chat` 行按顺序收拢为一条 `<queued-messages>` 合并块，只开一轮；单条原样成轮；压缩轮不参与合并；附件按顺序并集去重；合并轮运行期间新到的消息进下一批；插话仍硬打断且其消息为合并块第 1 条；合并前可逐条撤回、开跑后不可撤回；停止整块停、被并入条目不重跑。**仅限 `team_id` 为空的普通对话**：团队与成员会话、task 追加消息、值守未处理队列不动。
3. **合并块的历史展示（UX 评审 P0-1 采纳）**：合并轮在对话历史里**不原样渲染** `<queued-messages>` XML；按 `meta.merged_from` 拆成 N 条子行，分别 Markdown 渲染，带来源徽标 + 时间；发给模型的文本不变。
4. **「agent团队」按可用自定义 agent 显隐**：新建对话弹窗 agent 下拉首项「👥 agent团队」仅当当前 cwd 的 `/agents` 成功返回且 ≥1 条 `ok===true` 自定义 agent 时显示；加载中 / 失败时 fail-open 保持显示；切换 cwd 后重新判定，选中项被隐藏时重置为通用 agent。设置对话弹窗、agent 胶囊、`@` 补全维持不提供该选项（现状不变）。
5. **文案与排队区状态（UX 评审 P1-1 / P1-3 采纳）**：`placeholderBusy` / `interjectHint` / `waitingTitle` 等文案按 `waiting.length` 区分（1 条与 ≥2 条不同），插话文案与「插话后其余排队消息并入同一合并块」对齐；原型与真实控件对齐（原生 `<select>`），补合并后历史、加载中 / 失败、只有坏 YAML、单条排队等状态。
6. **模型切换显示统一为「开始模型 · 轮换次数 · 最终模型」（老板追加第 4 项，bug 修复，已落地）**：共享纯函数 `frontend/src/modelPath.js`（`modelPath` / `modelPathText` / `modelsLabel`；轮换次数优先取 trace failover 次数，缺省取不同模型数减 1；单模型原样显示，轮换 1 次只显示「开始模型 → 最终模型」、≥2 次才显示「轮换 N 次」；`title` 为完整序列），统一应用于：群时间线/成员会话信息行（`team.js::teamTaskMeta`）、接入会话查看器（`turnBriefs.js`/`TurnBrief.vue`）、任务列表 `TaskList`、任务详情 `TaskDetail`、对话活动详情与模型切换折叠条（`util.js::modelSwitchSummary`）、TUI `/activity` 模型行；单步逐条 `model_switch` 明细与会话信息去重清单不变。验证：`npm test` 216 passed（`modelPath.test.js` 5 条，含轮换 1 次省略次数段）、`tests/test_activity.py`、模板编译 0 错误、静态已同步、Chromium 实测群聊无横向滚动条（936/936）。初版「加换行 + title」由并行任务落盘，换行兜底保留。

### 6.2 P1（写入方案，时间允许再做）

- 排队区「本轮结束后将合并为一条发给模型」的静态提示（仅当排队 ≥2 条时显示；不改变排队 / 撤回 / 插话操作）。
- 排队区多来源标识（人发 / 定时 / 回送来源徽标，与合并子行统一）。

### 6.3 明确不做（本轮范围外）

- 不改 agent 团队成员会话 / 群时间线的逐条成轮、群接力、群排队区、群撤回 / 插话 / 停止语义（`sessions.team_id` 非空的会话不合并）。
- 不改智能体任务（`mode='task'`）的追加消息送达（ADR 0126）、值守（assistant）内存未处理队列与其 Webhook 攒窗（ADR 0086 / 0104）。
- 不提供「合并开 / 关」设置项；不新增设置项、依赖或 UI 框架。
- 不改压缩轮（`compact`）的触发与行为；不改提示词文案（不写「无窗运行」之类承诺）；不改桌面启动器（ADR 0065 已正确）；不改非服务进程的启动方式（构建脚本、测试脚本、CI）。
- 不改后端建群逻辑；不因无自定义 agent 而在后端拒绝 `team:true` 请求（直接调接口仍可建出只有通用成员的群，与今天一致）。
- Windows 实机弹窗效果验证不在本环境（WSL）内完成，列为人工确认项。

---

## 7. 非功能要求与约束

- 沿用现有技术栈与目录约定：Python 3.10+ / FastAPI / SQLite（`src/mrouteagent/`）、前端 Vue 3 + Vite（`frontend/`）；测试用 `~/mrouteagent/venv/bin/python -m pytest tests -q` 与 `cd frontend && npm test` / `npm run build`（`python3` 无 pytest；`desktop/tests` 须单独跑，见记忆 #99）。
- **不推翻既有 ADR 的其它决定**：ADR 0013 的「排队在服务端、不打断、上一轮怎么结束都往下走、撤回是删除」保留，只推翻「不合并、各自成一轮」；ADR 0036 的插话语义保留；ADR 0116（agent 定义 / 锁定）、0121–0124（agent 团队）、0053（附件）、0065（桌面启动器隐藏窗口）不改。
- **合并块原文逐字保留**，只加包裹与来源标注，不做内容改写；合并不绕过任何权限 / 审批 / 附件校验（附件 id 校验在入队时已完成）；合并不改变命令、权限、输出截断、超时与终止逻辑。
- **「agent团队」显隐是纯前端展示逻辑**，不新增数据面；判定与建群口径一致（`agents.available`）。
- 黑窗修复只加进程创建标志，不新增对外监听或提权。
- 质量口径：合并后分得清各条来源与原文；重启后排队消息不丢、不重复合并；单条排队与今天零差异；无自定义 agent 时选项不出现且不误隐藏。
- **不引入超出必要范围的新依赖**；确需新增要在 ADR 里论证。
- 工作区有大量 Windows 检出的 CRLF 假 diff（`git status` 显示 150 行改动）；**不要擅自回退或提交他人未提交的改动**；提交前按 `git show HEAD:file` 的风格规范化行尾（记忆 #10）。

---

## 8. 可测试的验收标准

详细逐条口径以定稿方案 `docs/pm/plan-MRouteAgent-queue-prompt-team.md` §9 为准（AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC5-G1..G2 / AC-G1..G2）。本 brief 汇总如下，工程师 / 测试照此测：

**需求 1 · PowerShell 黑窗**

- AC1：Windows 分支下，`shell.py::_run`、`bgshell.py::_register`、`_version_of`、`wsl_available`、`kill_tree`、`computer_backends`（`_execute` / `_capture` / `_opencode_executable`）、`changes.py` 的 `git`、`skills.py` 的 `git clone` 均带 `CREATE_NO_WINDOW` 且含 `CREATE_NEW_PROCESS_GROUP`、不含 `DETACHED_PROCESS`（Linux 上用 monkeypatch `IS_WINDOWS=True` + fake subprocess 断言，参照 `desktop/tests/test_desktop.py:256-273`）。
- AC2：非 Windows 分支调用参数与改动前完全一致（无 `creationflags`、异步用 `start_new_session=True`）；现有 `tests/test_bgshell.py`（28 条）与相关测试全绿；提示词文本与 `powershell` 工具 schema 无变化。
- AC3（人工确认，WSL 不可替代）：Windows 实机（桌面版或无控制台服务）跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不再弹黑窗。交付说明中列为待人工确认项。

**需求 2 · 排队自动整合**

- AC4：当前轮进行中经 `send` 入队 3 条（`caller=panel` 2 条、`caller=schedule` 1 条）且经 `deliver` 入队 1 条（`caller=delivery`），当前轮不被打断、正常结束；结束后**只开跑一轮**，发给 LLM 的 user 消息是一条 `<queued-messages count="4">` 合并块，4 个 `queued-message` 的 `index`=1..4、`caller` 与入队顺序一致、`time` 为各自入队时间、原文逐字保留（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀）；原文含 `</queued-message>` 时仍可正确解析、不产生注入式结构。
- AC5：队列只有 1 条时原样成轮，消息里不含 `<queued-messages>`；单条 `/skill` 行为不变。
- AC6：合并落库：只剩主行 receipt，其余行已删除并各发布一次 `withdrawn` 状态事件；主行 `meta.merged_from` 含 4 条来源记录；本轮 `exchange` 只记 1 次，模型调用事件只发生在主行；附件为按序并集去重（先 link 主行、再解除并入行引用，文件不删）。
- AC7：合并轮运行中再发 2 条 → 进下一批排队；合并轮结束后再合并为一条下一轮（不丢不重）。合并前对某条 `withdraw` → 删除该条、随后合并块不含它；合并开跑后再 `withdraw` 返回空。
- AC8：压缩轮在队首时放行 → 压缩轮单独成轮、不被合并；压缩结束后的放行点再合并排队 chat 消息。运行中 `interrupt` → 当前轮被取消，放行点合并块第 1 条为该插话消息，其余同时排队消息按序并入；压缩进行中插话仍被拒。
- AC9：`sessions.team_id` 非空的成员 / 群相关会话不合并（逐条成轮不变）；`mode='task'` 追加消息仍按 ADR 0126 读入；值守未处理队列现有测试全部保持通过。重启场景：仍 queued 的 chat 行在重启后的放行点按合并规则处理（≥2 条合并、1 条不包裹，不重复包裹已合并过的主行）。
- AC10：合并轮在对话历史里按 `meta.merged_from` 拆成 N 条子行分别渲染（来源徽标 + 时间），不出现 `<queued-message` 字样；单条原文各自正常 Markdown 渲染；前端排队区合并前逐条显示且可撤回 / 插话，合并后只剩主行在跑。
- AC10a（UX 采纳）：`meta.merged_from` 每条含 `index/id/caller/created_at/text`，一条未闭合 ``` 不影响其它子行；缺失时回退渲染 `instruction` 原文；合并轮对每条以已知 `/skill-name` 开头的原文挂载技能并集（`skills_attached` 列出）；zh/en 文案按 `waiting.length` 区分（n=1/n≥2），`interjectHint` 对齐插话语义；合并子行/气泡/群时间线在长文本、长路径、长模型名、代码块下不撑出页面级横向滚动条。

**需求 3 · 「agent团队」显隐**

- AC11：cwd 的 `/agents` 成功返回且无 `ok=true` 候选（空列表或全为 `ok=false` 坏 YAML）→ 新建对话弹窗 agent 下拉无「👥 agent团队」；坏 YAML 候选项仍按现状列出并标错。cwd 有 ≥1 个 `ok=true` 自定义 agent → 下拉首项为「👥 agent团队」。
- AC12：`/agents` 尚未返回或请求失败 → 「👥 agent团队」仍显示（fail-open）；切目录后选项按新结果出现 / 消失且选中的 `__team__` 被重置；请求带序号防竞态（旧结果不覆盖新目录），隐藏即重置（含首次加载窗口选中 `__team__` 后结果 0 个可用、失败后重试成功 0 个可用）；设置对话弹窗、agent 胶囊、`@` 补全中仍不出现 agent团队；新建对话下拉保持原生 `<select>`（只显示 icon + label）。
- AC13：`frontend` `npm test` 全绿，含更新后的 `frontend/tests/team.test.js`（`teamOptions` 新签名 / 开关断言）与新增判定用例；`npm run build` 成功。

**需求 4 · 群时间线信息行模型列表横向滚动条（bug 修复）**

- AC16：`modelPath`/`modelPathText`/`modelsLabel`（`frontend/src/modelPath.js`）单测通过（`modelPath.test.js`）：单模型原样显示；多模型折叠为 `开始模型 →（轮换 N 次）→ 最终模型`（轮换次数优先取 trace failover 次数，缺省取不同模型数减 1）；`title` 为完整序列；坏输入返回 null；不改输入。
- AC17：各处模型切换显示统一、单模型原样、**轮换 1 次省略次数段**（只显示 `开始模型 → 最终模型`）：群时间线/成员会话信息行、接入会话查看器（TurnBrief）、任务列表、任务详情、对话活动详情、模型切换折叠条（`modelSwitchSummary`）、TUI `/activity` 模型行均按该格式显示，不再出现全部模型用逗号/箭头拼接的清单；单步逐条 `model_switch` 明细与会话信息去重清单不变。
- AC18：群聊与成员会话多模型下 `.messages` 滚动区 `scrollWidth == clientWidth`（Chromium 实测 936/936），无页面级横向滚动条；长模型名有换行兜底；前端 `npm test` 全绿（216 passed）；修复静态资源同步运行中服务。

**需求 5 · 群会话排到最前（追加 bug 修复）**

- AC19：群容器会话随群时间线新消息（人发/成员回复/提示）与成员轮状态（开始/结束/排队）更新 `updated_at`，会话列表按倒序把群会话排到最前；旧库启动回填幂等（`MAX(updated_at,…)` 不倒退）；普通会话排序与成员会话不进列表的现状不变。

**整体回归**

- AC14：后端 `~/mrouteagent/venv/bin/python -m pytest tests -q` 与 `desktop/tests -q` 分两组全绿；前端 `npm test` 全绿、`npm run build` 成功。
- AC15：术语「合并轮」等入 `GLOSSARY.md`（由架构师落盘）；ADR 0138 显式写明对 ADR 0013（不合并→合并）、0036（插话保留）的修订关系；ADR 0137（黑窗）、0139（显隐）登记；规格文档与 to-tickets 拆票、逐票 PASS 的 QA 报告（含实际命令与输出）、`stages/` 各阶段 `STATUS: DONE`。

---

## 9. 假设与待明确（架构师用 grill-with-docs 拷问产品经理，在 ADR 中定稿）

- **合并实现口**：定稿方案按「TaskManager 放行点改写主行、删并入行」写验收（AC2-Q3 / AC6）；若架构师选其它口，需同步改验收与边界 E7。合并时机＝放行点瞬时快照，不攒窗（D8）。
- **黑窗辅助函数落点与签名**；`computer_backends` / `changes` / `skills` 是否全部纳入 P0（方案已列入）。
- **合并块的确切包裹标签 / 转义方式**、`caller` 取值集合与 `time` 时区口径（方案用原始 caller 值 + 本地时间）。
- **`meta.merged_from` 的确切键名与是否计入主行自身**。
- **「合并轮」术语入 `GLOSSARY.md` 的措辞**。
- **`teamOptions` 新签名**（加 `showTeam` 参数还是新导出 `hasUsableAgent(options)`）；加载态 / 失败态标志在 `Chat.vue` 的承载方式。
- **ADR 编号拆分**：建议 0137 黑窗 / 0138 排队合并 / 0139 agent团队显隐（当前最高 0136，见调研 §1.1）。
- 以上假设如与老板真实意图不符，以 ADR / 方案定稿为准，但必须满足 AC1–AC15。

---

## 10. 团队分工与工作流

按本项目既有工作流（见记忆 #127 / #123）：

1. 数据分析师：调研现状与风险，产出 `docs/research/research-MRouteAgent-queue-prompt-team.md`；补本 brief 与 `stages/00-brief.md`。
2. 产品经理：基于老板原话与调研出定稿方案（`docs/pm/plan-MRouteAgent-queue-prompt-team.md` + `decision-log.md` §七），明确 P0/P1 取舍与验收口径；统筹交互体验评审结论并回填 §7.3；登记老板追加的第 4 项 bug 修复（§7.4，P0-5 / AC4-B1..B4）并同步 brief。
3. 交互体验师：评审方案与原型，产出 `docs/ux/ux-review-MRouteAgent.md`。
4. 架构师：用 grill-with-docs / grilling / domain-modeling 拷问产品，定 ADR 0137 / 0138 / 0139，更新 `GLOSSARY.md` / `CONTEXT.md` 术语。
5. 产品经理：用 to-spec 产出规格文档（`docs/specs/`，施工图写精确 file:line）。
6. 设计师 / 开发工程师：按 ADR + 规格 + ui-spec 实现（先确认分支口径，避免回退他人未提交改动）。
7. 测试工程师：用 to-tickets 拆票，逐票验收，产出含实际命令与输出的 PASS 报告。
8. 安全工程师 + 对抗与风控：审查（本轮三项均为功能调整，无新增对外数据面 / 外发，见 decision-log D16）。
9. 架构师复核 → 产品经理验收发布 → 助手汇总回报。

注意：群成员回复自动接力限 3 跳（ADR 0124），长链路需老板 / 助手适时推进。

---

## 11. 交付物与收尾

- `docs/briefs/MRouteAgent-queue-prompt-team-brief.md`（本文件，补齐 D15 缺口）
- `stages/00-brief.md`（本轮需求，首行 `STATUS: DONE`）
- `docs/research/research-MRouteAgent-queue-prompt-team.md`、`docs/pm/plan-MRouteAgent-queue-prompt-team.md`、`docs/pm/decision-log.md`、`docs/pm/prototype-queue-prompt-team.html`、`docs/ux/ux-review-MRouteAgent.md`
- 第 4 项 bug 修复（追加入口）：初版（`Chat.vue` 两处模型 `stat` 加 `model` 类与 `title`、`style.css` `.team-meta .stat.model` 换行）已由并行任务落盘并在未提交工作区；按老板新口径的「开始模型 →（轮换 N 次）→ 最终模型」统一改造由本轮实现/验收覆盖（`modelPath*` 纯函数 + 各处统一，decision-log §7.6）。
- 后续：`docs/adr/0137-*`、`0138-*`、`0139-*`、规格文档、实现与测试由后续成员完成；本轮不提交 git、不发布 Release（是否提交 / 发布由老板另行决定）。
