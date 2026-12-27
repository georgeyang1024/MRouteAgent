# 产品方案：PowerShell 黑窗消除 + 排队信息自动整合 + 「agent团队」按可用自定义 agent 显隐 + 群时间线横向滚动条修复

项目代号：MRouteAgent
日期：2026-12-27
需求来源：老板群聊需求（由助手转述，3 项功能调整 + 2026-12-27 追加 1 项 bug 修复：群时间线信息行模型列表撑出横向滚动条）；需求文档 `docs/briefs/MRouteAgent-queue-prompt-team-brief.md`（数据分析师补录）。
调研依据：`docs/research/research-MRouteAgent-queue-prompt-team.md`（数据分析师，风险 R1–R9）
决策记录：`docs/pm/decision-log.md`（同目录，本轮记录追加在文末）
高保真原型：`docs/pm/prototype-queue-prompt-team.html`（离线可打开；7 态：新建对话弹窗四种显隐态 + 合并后历史 + 单条排队 + 多来源排队）
状态：交互体验师评审已回应（decision-log §7.3），产品方案定稿 → 待架构师访谈出 ADR（建议 0137 / 0138 / 0139）

> 本轮三项功能调整 + 第 4 项 bug 修复互不依赖，合在一轮交付。**第 2 项与现有 ADR 0013「不打断，不合并，各自成一轮」正面冲突**，本方案显式推翻「不合并、各自成一轮」，保留「不打断」（正常发送）与「显式插话可打断」（ADR 0036）；请架构师在 ADR 0138 里写明对 0013/0036 的修订关系。

---

## 1. 目标

1. **Windows 下不再弹黑窗**：MRouteAgent 服务（尤其桌面版拉起、无控制台运行的服务）启动的任何子进程——`powershell` 工具、后台 shell / `exec_run_then`、版本探测、`wsl.exe` 探测、`taskkill`、远程后端执行、`git` 调用——在 Windows 上不再闪出控制台黑窗。提示词不需要改，模型照常用 `powershell` 工具。
2. **排队消息自动整合**：一轮正在执行时，人发的消息、定时任务消息、`exec_run_then` 完成回送**自动排队，不打断正在运行的命令/轮次**；当前轮结束后，把期间积累的排队消息**按顺序整合为一条 user 消息再发给 LLM**，只跑一轮，而不是每条各自成一轮。
3. **「agent团队」按需显隐**：系统与当前项目都没有可用的自定义 agent 时，新建对话的 agent 下拉里**不出现**「👥 agent团队」；存在至少一个可用自定义 agent（即有通用 agent 之外其它可用 agent）时才显示。设置对话入口不提供该选项，保持现状。
4. **（2026-12-27 老板追加，bug 修复）模型切换显示统一为「开始模型 · 轮换次数 · 最终模型」**：群时间线/成员会话回复下方信息行里的模型列表过长（一轮换过多个模型时用 `, ` 拼成一串且 `nowrap`），把 `.messages` 撑出左右滑动条；老板定口径：改为显示**开始模型、中间轮换次数、最终模型**，且**后续所有模型切换显示都以这个为准**（不再列出全部中间模型）。

---

## 2. 用户与使用场景

**用户**：在本机面板 / TUI 上使用对话与定时任务、后台命令的人；桌面版（无控制台）用户。

| 场景 | 触发 | 期望结果 |
| --- | --- | --- |
| S1 Windows 桌面版用 PowerShell | 模型调用 `powershell` 工具（含后台 `ps1`、`exec_run_then` 的 `.ps1`），或服务探测版本/wsl | 不弹黑窗，命令正常返回输出 |
| S2 轮次进行中连发多条 | 模型正在跑一个长命令 / 长轮次时，人连发 2 条、定时任务到点 1 条、`exec_run_then` 回送 1 条 | 当前轮不被打断；结束后这 4 条按顺序合并为一条发给模型，只出一轮 |
| S3 排队时想撤回/插话 | 排队中撤回某条；或明确点「插话」 | 撤回按现有语义生效；插话仍立即停掉当前轮并把该条排到合并块首位 |
| S4 单条排队 | 运行中只发了 1 条 | 结束后原样成轮（与今天完全一致，不套合并壳） |
| S5 压缩进行中 | 压缩轮在跑时来了排队消息 | 压缩轮单独跑、不被合并；压缩结束后再合并排队消息 |
| S6 新目录无自定义 agent | 新建对话选了一个既无项目 agent 也无系统自定义 agent 的目录 | agent 下拉只有通用 agent，没有「👥 agent团队」 |
| S7 有自定义 agent 的目录 | 目录里有 1 个及以上加载成功的自定义 agent | agent 下拉首项恢复为「👥 agent团队」 |
| S8 网络抖动 / 设置对话 | `/agents` 请求失败或加载中；打开设置对话 | 失败时不误隐藏（保守显示）；设置对话弹窗不出现 agent团队（现状） |

---

## 3. 用户故事

1. 作为 Windows 桌面版用户，我希望模型调用 `powershell` 工具时不弹出黑窗，以免每次命令都闪一个窗口打断我的工作。
2. 作为 Windows 桌面版用户，我希望后台 PowerShell（`exec_run_then` 的 `.ps1`、后台 shell）同样不弹黑窗。
3. 作为用户，我希望服务启动时的版本探测、`wsl.exe` 探测、`taskkill`、远程后端执行与 `git` 调用在 Windows 上也不弹窗，以免启动或切目录时闪窗。
4. 作为用户，我希望文字让模型用 `powershell` 工具的提示词保持原样，不因修黑窗而改变模型的使用方式。
5. 作为用户，我在模型跑长命令时发消息，希望消息自动排队、**不要掐断**正在运行的命令，等这一轮自然结束后再处理。
6. 作为用户，我希望定时任务到点时若会话正忙，也自动排队不打断当前轮。
7. 作为用户，我希望 `exec_run_then` 程序运行完成后的回送若会话正忙，也自动排队不打断当前轮。
8. 作为用户，我希望当前轮结束后，我在它跑的时候发的多条消息、定时任务消息、回送回送的**全部排队消息合并成一条**再发给 LLM，而不是每条各跑一轮（省轮次、省等待、模型一次看到全部上下文）。
9. 作为用户，我希望合并后的消息仍能分清每条是谁发的、什么来源（人 / 定时任务 / 回送）、何时发的、原文是什么，以便模型按顺序逐条处理、我事后也能看懂。
10. 作为用户，我希望队列里只有一条排队消息时行为与今天完全一样（原样成轮，不套合并格式）。
11. 作为用户，我希望合并轮运行期间新到的消息进入下一批排队，在这一轮结束后再合并成下一轮。
12. 作为用户，我希望合并前仍能逐条撤回排队消息；合并开跑后不能撤回（与今天「已开始不能撤回」一致）。
13. 作为用户，我希望「插话」仍然立刻停掉当前轮并把我的消息优先送达，且它排在合并块第一条。
14. 作为用户，我希望压缩轮不被合并、也不被插话，压缩结束后再合并排队消息。
15. 作为用户，我希望合并轮附带的图片是各条排队消息图片的并集且去重，带图就按视觉模型规则走。
16. 作为用户，我希望统计数据（沟通次数、模型调用）对合并轮只记一次，不重复计数。
17. 作为用户，我希望 agent 团队成员会话、智能体任务追加消息、值守未处理队列的现有行为不被这一改动影响。
18. 作为用户，我希望服务重启后仍排队的会话照常按合并规则开跑，不丢消息。
19. 作为用户，我在一个系统与项目都没有可用自定义 agent 的目录新建对话时，不希望看到「👥 agent团队」这个无法建出任何成员的选项。
20. 作为用户，我在有至少一个可用自定义 agent 的目录新建对话时，希望照常看到「👥 agent团队」并可一键建群。
21. 作为用户，我希望坏掉的 agent YAML（加载失败）不算「有自定义 agent」，与建群只会拉入可用 agent 的口径一致。
22. 作为用户，我希望 `/agents` 加载中或请求失败时不要误隐藏 agent团队 选项（保守显示）。
23. 作为用户，我希望切换工作目录后，agent团队 选项跟着该目录的可用自定义 agent 出现 / 消失。
24. 作为用户，我希望设置对话弹窗、agent 胶囊与 `@` 补全里本来就没有的 agent团队 选项保持不出现（现状不变）。
25. 作为用户，我希望合并轮在我的对话历史里显示成 N 条可读子行（来源徽标 + 时间 + 各自正常排版），而不是看到 `<queued-messages>` 这类内部标记或英文 caller 值，且一条未闭合代码块不会吞掉其它条。
26. 作为用户，我希望忙碌时发 `/skill` 被合并后技能仍能正常加载，不静默失效。
27. 作为用户，我希望排队/插话/占位符的文案与实际行为一致，不出现「其它排队消息不动」「作为下一轮输入」这类误导说法。
28. 作为用户，我希望网络慢或切目录时 agent团队 不闪现、不出现空白选中，不因加载竞态误判。
29. 作为用户，我希望群聊和成员会话里一轮用过多个模型时，回复下方只紧凑显示「开始模型 →（轮换 N 次）→ 最终模型」（轮换 1 次只显示前后两个模型、不写次数），不会把对话撑出左右滑动条，悬停仍能看到完整模型序列。
30. 作为用户，我希望群聊里有人发消息或成员在跑/回话时，这个群会话在左侧会话列表里排到最前面，而不是停在它建群时的时间。

---

## 4. 范围

### 4.1 P0（必须完成，缺一不可）

#### P0-1 Windows 子进程统一带 `CREATE_NO_WINDOW`（需求 1）

- 规则：**Windows 上服务内所有启动子进程的位置**，`creationflags` 必须含 `CREATE_NO_WINDOW`（与 `CREATE_NEW_PROCESS_GROUP` 按位或）；**绝不与 `DETACHED_PROCESS` 同用**（ADR 0065 结论：两者互斥，DESKTOP 会令 NO_WINDOW 失效）。非 Windows 平台行为不变（`start_new_session=True` 照旧）。
- 统一一个辅助函数产出 Windows 隐藏标志（推荐放 `tools/shell.py` 或公共小模块；模型不拼字符串，只调用 helper），各启动点一律使用，不许散落硬编码。避免在无 Windows 的平台 import 时 AttributeError，用 `getattr(subprocess, "CREATE_NO_WINDOW", 0)` 一类写法（仓内 `modelimport/homes.py:68-71` 已有先例）。
- 覆盖的启动点（P0 清单，逐一核对）：

| # | 位置 | 说明 |
| --- | --- | --- |
| 1 | `tools/shell.py::_run`（:155-167） | 前台 `powershell()` / `bash()` / `wsl_bash()`；现仅 `CREATE_NEW_PROCESS_GROUP` |
| 2 | `tools/bgshell.py::_register`（:273-281） | 后台命令与 `exec_run_then`（含 `.ps1` 的 `-ExecutionPolicy Bypass -File` 分支 :364-368） |
| 3 | `tools/shell.py::_version_of`（:514-520） | 启动时版本探测，现无任何 flags |
| 4 | `tools/shell.py::wsl_available`（:59-63） | `wsl.exe -l -q` 探测，现无 flags |
| 5 | `tools/shell.py::kill_tree`（:78-82） | Windows `taskkill /F /T /PID`，现无 flags |
| 6 | `computer_backends.py::_execute`（:583）、`_capture`（:687）、`_opencode_executable`（:133） | 远程后端执行 / 模型列表 / 可执行探测；Windows 上补 `CREATE_NO_WINDOW`，POSIX 维持 `start_new_session` |
| 7 | `changes.py::_git`（:470）、`skills.py` 的 `git clone`（:319） | 刷仓库改动 / 安装技能时的 `git`，Windows 上补 `CREATE_NO_WINDOW` |
| 8 | `modelimport/homes.py`（:68-71） | 已有 `CREATE_NO_WINDOW`，保持不动，作为写法先例 |

- 桌面启动器 `desktop/mrouteagent_desktop/main.py`（ADR 0065）已正确，不动。
- 提示词（`DEFAULT_SYSTEM_PROMPT` / `shell_notes()`）**不改文案**，不向模型承诺进程窗口行为。
- 非 Windows / 服务跑在可见终端时：`CREATE_NO_WINDOW` 对已有控制台的父进程无副作用（子进程照常管道取输出）。

#### P0-2 排队信息自动整合（需求 2）

**术语（待架构师入 GLOSSARY）**：**合并轮**（merged turn）＝当前轮结束后，把会话内已排队的多条 `chat` 轮次按入队顺序整合成的一条 `user` 消息所驱动的那一轮。

**适用会话（四项谓词，访谈 Q1 定稿）**：合并只对同时满足 `sessions.source == 'chat'`、`team_id == ''`、`ext_source == ''`、`session_id != settings.assistant_session_id` 的「纯本机普通对话」生效；团队/成员会话、接入会话、值守会话均逐条成轮不合并。

**规则**：

- **R1 不打断**：运行中的轮次进行期间，一切普通发送（面板/TUI 输入、定时任务到点、`exec_run_then` 回送）一律进排队，不取消、不打断正在执行的命令/轮次。只有用户显式「插话」才停当前轮（ADR 0036 保留）。
- **R2 边界合并（落点定稿：`TaskManager` 放行点）**：合并只在 `_settle_next_turn` 做（选最老 queued 行；若它是 `compact` 或已带 `merged_from`，只放它、不合并；否则把该会话全部 queued `chat` 且未带 `merged_from` 的行收拢到最老一条并合删其余），并补 `start()` 启动放行点（启动恢复时只有 queued、没有 running 的普通会话先走同一合并步骤再逐条 `_settle`）；删并入行走从 `withdraw` 抽出的内部函数（发 `withdrawn`、清内存映射与在途流、**不** unlink 附件），不调用 `withdraw()` 避免递归放行。当前轮结束（成功 / 失败 / 超限 / 取消任一种终态）后，在「下一轮放行点」把该会话**当时全部** `mode='chat'` 且 `status='queued'` 的排队行按入队顺序（rowid 升序，即发送顺序）收拢为**一条**下发给 LLM 的 user 消息、只开一轮。收拢是一次瞬时快照，不引入额外攒窗等待，不延迟开跑。放行点包括：轮次终态后的放行、撤回后的放行、插话打断后的放行、服务重启恢复时的放行。
- **R3 单条不包裹**：同一放行点只有 1 条排队时，原样成轮，行为与今天完全一致（不套合并壳、`/skill` 等行为不变）。
- **R4 合并文案格式**（≥2 条时，发给 LLM 的 `instruction` 文本；**界面历史不直接渲染这段文本**，见 R8 / UX P0-1）：

```
[上一轮进行期间排队的 3 条消息，按发出的先后顺序合并如下；请在一次回复里逐条处理]

<queued-messages count="3">
<queued-message index="1" caller="panel" time="2026-12-27 10:01:02">
第一条原文（逐字保留）
</queued-message>
<queued-message index="2" caller="schedule" time="2026-12-27 10:01:10">
[定时任务 4]
（定时任务原文，逐字保留）
</queued-message>
<queued-message index="3" caller="delivery" time="2026-12-27 10:01:20">
[程序运行完成 exec_ps_123]
（回送原文，逐字保留）
</queued-message>
</queued-messages>
```

  - `caller` 取任务行原始 `caller` 值（`panel` / `schedule` / `delivery` / 其他调用方原值），不翻译、不合并同类项；`time` 为该条原始入队时间（本地时间 `YYYY-MM-DD HH:MM:SS`，与回送文案时间格式一致）；`index` 从 1 连续递增。
  - 原文**逐字保留**（含 `[定时任务 id]`、`[程序运行完成 id]` 等既有前缀、HTML/比较符/代码块/换行）；**只中和闭合标签**：把原文中大小写不敏感的 `</queued-message>`、`</queued-messages>` 替换为 `&lt;/queued-message&gt;` / `&lt;/queued-messages&gt;`，不做全量 XML 转义（避免把 `>>>`、`&` 变成实体伤模型理解）；`meta.merged_from[].text` 永远存未转义原文。
  - 外层代码块风格为 `<queued-messages>`（沿用 ADR 0104 Webhook 攒窗的 XML 包裹先例）。
- **R5 落库与统计**：合并时以**队首（最早）排队任务为主行**，复用它的 receipt/rowid：
  - 主行 `instruction` 改写为合并文本，`attachments` 为各条附件并集，`meta.merged_from` 固定为 N 条 `[{index: 1..N, id, caller, created_at, text}]`（按合并顺序，**含主行自身 index=1**，`text` 为未转义原文，供历史按条重建渲染与追溯；UX P0-1 采纳）；已合并行不可变（重启/再次放行不二次包裹，也不作并入行）；`_decorate_task_view` 解析并附 `task.merged_from`（缺省 `[]`），会话详情与任务详情走同一字段，前端不自行 parse `meta`（仍保留 E22 回退）；
  - 其余被并入的行按现有「撤回」同一路径删除（发布 `withdrawn` 状态事件让前端排队区即时移除、清理内存映射与在途流），**不**释放主行仍在用的附件引用；
  - 这一轮的状态事件、模型调用、统计（沟通次数 `exchange`、定时轮次、限额/时限/压缩阈值）**只记一次、记在主行**；被并入条目不出单独结果气泡、不单独统计；
  - 模型选择沿用主行当时会话的模型选择（与今天同）。
- **R6 插话 / 撤回 / 停止 / 压缩**：
  - **插话**（ADR 0036）：语义不变——立刻停掉正在跑的轮次、把该条提到队首；`interrupt` 把已合并行当作队列中的一轮（被插话打断即整块取消，不拆回、不重跑）；随后放行点的合并块以该条为第 1 条，其余同时排队的消息按顺序并入同一块，不另起一轮。压缩进行中仍拒绝插话。
  - **撤回**：合并前可逐条撤回（现行）；已合并行（带 `meta.merged_from`）`withdraw()` 返回 `None`（合并已形成即视为已开始，不可撤回，避免把 `<queued-messages>` 文本回填输入框）。
  - **停止**：停止正在跑的合并轮＝整块停止，被并入的条目不会自动重跑。
  - **压缩轮**：`mode='compact'` 永不参与合并；若最前面的未完成轮次是压缩轮，该放行点不合并，压缩结束后再按 R2 合并其余排队 `chat` 消息。
  - **重启恢复**：重启后仍 `queued` 的 `chat` 行在同一放行点合并（只合并一次；单条不包裹）。
- **R7 附件**：合并轮附件＝各条附件按顺序并集、同 id 去重；带图即沿用 ADR 0053 规则（只由视觉模型作答）。
- **R8 历史与排队区展示（UX P0-1 采纳）**：
  - **历史气泡（P0）**：合并轮在对话历史/成员会话历史里**不渲染 R4 的原始 XML 文本**。界面按主行 `task.meta.merged_from` 渲染为 **N 条子行**（`index` 升序）：每条＝来源徽标（`panel`→「人发」、`schedule`→「定时任务」、`delivery`→「程序回送」，未知 caller 显示原值；中文/英文由 i18n 提供）+ 本地时间（`created_at`）+ 该条 `text` 用 `MarkdownView` **单独**渲染；不显示 `<queued-messages>` 外壳与 `caller=` 英文属性。因为每条独立 Markdown 渲染，一条未闭合 ``` 代码块不会吞掉其它条目。`meta.merged_from` 缺失/无法解析时回退为纯文本展示 `instruction`。
  - **历史里的助手回复/事件**不变；合并轮只出现一个 user 位置。
  - **排队区（合并前）**：各条排队消息照旧逐条显示（序号 + 截断文本 + 悬停看全文 + 撤回/插话），可逐条撤回/插话；合并开跑后其余行从排队区消失，只剩主行在跑。**P1**：排队项加来源徽标（与子行同一套映射），与合并子行一致。
  - **P1**：合并前且排队条数 ≥2 时，在排队区显示一行提示「本轮结束后将合并为一条发给模型」；**仅 1 条时不显示**（与 R3 一致）。
- **R9 `/skill` 与合并（UX P2-1 采纳推荐方案；挂载点定稿：`Agent.run` 装配层）**：`Agent.run` 发现 `task.meta.merged_from` 时，对每条 `text` 走 `skills.mentioned/attach`（同一技能池与系统开关约束），收集命中技能并集去重，把各 `<requested_skills>` 块附在合并块正文末尾，`skills_attached` 事件列出全部命中技能；落库 `instruction` 仍是 R4 纯合并块（不含技能全文），`merged_from[].text` 不改。单条成轮走现有 `skills.attach` 不变；远程会话（`computer_remote`）照旧不挂技能。

#### P0-3 「agent团队」按可用自定义 agent 显隐（需求 3）

- **判定口径**：当前对话框所选工作目录下，`/agents` 成功返回的候选中存在至少一个 `ok === true` 的自定义 agent 时显示「👥 agent团队」；否则不显示。与后端建群拉成员用的 `agents.available(cwd)`（只取加载成功者）**完全同口径**：
  - 通用 agent（前端合成的 `main` 第一项）**不算**自定义 agent；
  - 加载失败的坏 YAML（`ok=false`）**不计入**；
  - 同名被项目覆盖（shadowed）等现有清单语义不变。
- **位置**：只影响**新建对话弹窗**的 agent 下拉（`Chat.vue` 的 `dialogAgentOptions`，`team.js::teamOptions` 的调用方）；设置对话弹窗本就没有 agent团队 选项，**维持不提供**（不新增建群入口）；agent 胶囊弹层、`@` 补全维持不含 agent团队。
- **判定放在 `team.js` 纯函数**：`hasUsableAgent(items)`＝`(items || []).some(a => a && a.ok === true)`（入参为 `/agents` 原始 `items`，与 `agents.available` 同口径）；`teamOptions(options, label, showTeam = true)` 加第三参（缺省 true 保持旧调用兼容，false 不插 `__team__`）。`Chat.vue` 用 `agentLoad = { seq, cwd, status: 'loading'|'ready'|'error' }`，`showTeam = agentLoad.status !== 'ready' || hasUsableAgent(agentCandidates)`；`loadAgents(cwd)` 带自增 `seq`，回写前比对当前 cwd 与最新 seq 丢弃过期响应；切 cwd 清旧候选并置 `loading`；`watch(showTeam)` 在变隐藏且 `form.agent === TEAM_VALUE` 时重置 `MAIN_AGENT_NAME`（覆盖首次加载完成、失败重试成功、切目录三条路径）。
- **加载态 / 失败态（fail-open，UX P1-2 采纳）**：`/agents` 尚未返回或请求失败时，「agent团队」**保持显示**（不因拿不到清单而误隐藏）；只有该目录的 `/agents` **成功返回且 0 个 ok 自定义 agent** 才隐藏。切换 cwd 后新结果返回前按「显示」处理，返回后按结果。
- **竞态与一致性（UX P1-2 采纳）**：
  - `loadAgents` 带自增请求序号（或按当前 `form.cwd` 校验）：响应回来时若已不是当前 cwd 的最新请求则**丢弃**，A→B 切换时 A 的慢响应不得覆盖 B 的候选与判定；cwd 变化时立即进入 loading 态（fail-open 显示、旧候选不再参与判定）。
  - **隐藏即重置**：不论触发原因是切目录、首次加载完成、还是失败后重试成功，只要判定为「隐藏 agent团队」且此时 `form.agent === '__team__'`，立即重置为通用 agent（`MAIN_AGENT_NAME`）——原生 `<select>` 不出现空白选中，也不会在无可用自定义 agent 时仍按 `team:true` 提交建群。
- **清理**：隐藏时 `teamPickHint` 同步不显示（`v-if` 已按选中项判定，天然生效）。不新增 i18n 键。
- **不做**：不改后端建群逻辑；不在后端拒绝无自定义 agent 的 `team:true` 请求（直接调接口仍可建出只有通用成员的群，与今天一致）。

#### P0-4 现有忙碌态文案按 `waiting.length` 对齐新行为（UX P1-1 采纳，zh/en 同步改）

现有文案与新行为直接矛盾，随本轮回写（列入 P0）：

- `waitingTitle`：n=1 保持现状「排队中，等当前这一轮结束（{n} 条）」；n≥2「排队中，等当前这一轮结束（{n} 条，结束后合并为一条发送）」。
- `placeholderBusy`：n=1 保持现状；n≥2「agent 正在处理。现在发送的消息会排队，本轮结束后合并发给模型（Enter 发送）」。
- `interjectHint` 与 R6 对齐：「停掉当前这一轮，这条消息作为合并块第一条马上发送；其余排队消息按顺序一并发送」（压缩进行中仍不可插话，按现有禁用态）。
- zh / en 两份 i18n 同步改；遵循模板按 `waiting.length` 取 n=1 / n≥2 两套文案。验收 AC2-Q16。

#### P0-5 模型切换显示统一为「开始模型 · 轮换次数 · 最终模型」（老板追加第 4 项，bug 修复）

- **根因（已查明）**：`frontend/src/team.js:258` 把一轮用过的全部模型用 `, ` 拼成一个字符串；群时间线/成员会话回复下方信息行的模型 `stat` 沿用 `.stat { white-space: nowrap }`，一轮换过多个模型时该行宽可超 900px 列宽（实测 6 个模型 1127px），把 `.messages` 滚动区撑出横向滚动条（`scrollWidth > clientWidth`，如 1162 > 936）。例：群「调整功能」与成员会话 `s_c3b802087c2cb900` 的 `rcpt_db223e0fff88ce10`；老板报的 `rcpt_eba2ec80c475a1be` 同源。
- **老板定稿口径（2026-12-27；最终实现见 decision-log §7.6）**：模型切换显示统一为 —— **开始模型 →（轮换 N 次）→ 最终模型**，只有一个模型时原样显示：
  - 共享纯函数 `frontend/src/modelPath.js`：`modelPath(models, switches)`（返回 `{start, end, switches, all}`；`switches` 优先取 trace 里的 failover 次数，没给或为 0 时取不同模型数减 1；相邻相同模型视为同一模型）、`modelPathText(path, switchesLabel)`（单模型显示模型名本身；否则 `开始 → <轮换 N 次> → 最终`）、`modelsLabel(models, switches, switchesLabel)`（列表/表格/活动详情直接取文字）。
  - 鼠标悬停 `title` 给完整模型序列（`all`）；信息行保留 `.team-meta .stat.model` 可换行兜底。
- **「后续的模型切换显示都以这个为准」的适用范围（已全部落地）**：
  1. 群时间线/成员会话回复信息行（`team.js::teamTaskMeta` → `Chat.vue:3189/:3247`）；
  2. 接入会话查看器（`turnBriefs.js::briefLine` → `TurnBrief.vue:76/:104`，去掉罗列全部模型 + 单独轮换次数的显示）；
  3. 任务列表 `TaskList.vue`、任务详情 `TaskDetail.vue`、对话活动详情 `Chat.vue` 的模型字段；
  4. 模型切换折叠条 `util.js::modelSwitchSummary`（ChatTurn / TaskDetail 共用）：`模型切换：开始 →（轮换 N 次）→ 最终`；折叠条内逐条「轮换：from → to」保持为过程明细；
  5. TUI `/activity` 详情模型行（`tui/mrouteagent_tui/view.py:485-494`）。
  - 保持现状：单步展开的逐条 `model_switch` 明细；会话信息「用过的模型」去重清单。
- **口径补充（老板 2026-12-27 口播，decision-log §7.7）**：轮换 **1 次**（只有前后两个模型）只显示 `开始模型 → 最终模型`，**不写次数**；轮换 **≥2 次** 才显示 `开始模型 →（轮换 N 次）→ 最终模型`；单模型原样；`title` 完整序列。
- **状态**：已由本轮实现落盘（含初版「加换行 + title」由并行任务 `rcpt_8fa50ac1c70975be` 先行落盘、`style.css:1473` 兜底保留）；`npm test` 216 passed（`modelPath.test.js` 5 条，含 `switches=1` 省略次数用例）、`tests/test_activity.py`、改动 Vue 模板编译 0 错误、静态已同步运行服务、Chromium 实测群聊 `.messages` `scrollWidth == clientWidth`（936/936）。
- **范围**：不改 `models` 数据的产生与 `turn_event_counts` 的 `switches` 统计；不新增 API；不改结果/耗时/工具数/任务号等其它信息行。

#### P0-6 群会话在会话列表排不到最前（老板追加第 5 项，bug 修复）

- **根因**：会话列表按 `sessions.updated_at` 倒序；群容器（`source='team'`）的 `updated_at` 只在建群时写入，之后群内人发消息、成员回复、成员轮状态变化都不更新它，群会话被压在后面（老板报 `rcpt_898925ea95539beb`，属成员会话 `s_0ace5730c7a7ec87`，成员会话不进列表）。
- **修复（已落盘）**：`db.py::add_team_message` 写群消息后更新群容器 `updated_at`；`tasks.py::_publish` 的 `status` 分支对 `team_id` 会话同步更新群容器 `updated_at`；`db.py::_migrate` 启动回填（最近群消息时间与成员任务时间的最大值，`MAX(updated_at,…)` 幂等）。
- **验证**：新增 `tests/test_team.py` 两条用例（群活动把群会话排最前、迁移回填幂等）；`pytest tests/test_team.py tests/test_sessions.py -q` → 107 passed；线上库已回填。注意：8731 运行进程为旧代码，新群活动自动更新排序待下次部署/重启生效。
- **范围**：只改群容器 `updated_at` 的维护；不改会话列表其余排序、不改成员会话不进列表的现状。

### 4.2 P1（写入设计，时间允许再做）

- 排队区在排队条数 ≥2 时显示「本轮结束后将合并为一条发给模型」的静态提示（**仅 ≥2 条时显示**，n=1 不显示；不改变排队/撤回/插话操作）。
- 排队项来源徽标（人发 / 定时任务 / 程序回送，与合并子行同一套映射）+ 悬停看全文。

### 4.3 明确不做（本轮范围外）

- 不改 agent 团队成员会话/群时间线的逐条成轮与群接力、群排队区、群撤回/插话/停止语义（`sessions.team_id` 非空、`ext_source` 非空、值守会话均不合并）。
- 不改智能体任务（`mode='task'`）的追加消息送达（ADR 0126）。
- 不改值守（assistant）内存未处理队列与其 Webhook 攒窗（ADR 0086/0104）。
- 不提供「合并开/关」设置项：行为唯一，无需配置。
- 不改压缩轮（`compact`）的触发与行为。
- 不改提示词文案（不写「无窗运行」之类承诺）；不改桌面启动器（ADR 0065 已正确）。
- 不改非服务进程的启动方式（构建脚本、测试脚本、CI）。
- 不把新建对话弹窗的 agent 下拉升级为自定义下拉菜单：保持现有原生 `<select>`（只显示 `icon + label`，不在选项里展示描述/错误）。
- 不改历史对话现有的气泡布局与其他面板控件。
- 新增设置项、新增依赖、更换前端 UI 框架均不做。
- Windows 实机弹窗效果验证不在本环境（WSL）内完成，列为人工确认项（见 §9 验收）。

---

## 5. 交互与流程

### 5.1 PowerShell 黑窗修复流程（用户视角）

1. 模型按原提示词调用 `powershell` 工具 → 服务在 Windows 上以带 `CREATE_NO_WINDOW` 的子进程启动 PowerShell → 有输出回传、无窗口闪出。
2. 后台命令 / `exec_run_then`（含 `.ps1`）同样无窗；版本探测、`wsl.exe -l -q`、`taskkill`、远程后端执行、`git` 调用同样无窗。
3. 用户无感知，无需任何设置。

### 5.2 自动排队 + 合并发送流程

**面板 / TUI / 定时任务 / 回送共用同一流程**：

1. 会话正在跑一轮（模型在跑命令/工具）。
2. 人发消息、定时任务到点、`exec_run_then` 完成回送 → 各自作为一条 `queued` 排队行进入该会话队列；**不**打断正在跑的轮次。排队区逐条显示，可逐条撤回/插话。
3. 正在跑的轮次结束（任意终态）→ 放行点：会话内当时全部 `queued` 的 `chat` 行按顺序收拢：
   - 仅 1 条 → 原样开跑（与今天一致）；
   - ≥2 条 → 队首为主行，其余并入并删除，主行以 `<queued-messages>` 合并文本开跑一轮。
4. LLM 收到这一条合并消息，一次回复里逐条处理；**界面历史**按 `meta.merged_from` 渲染成 N 条子行（来源徽标 + 时间 + 各自 Markdown），不显示 `<queued-messages>` 壳（R8）。
5. 合并轮进行期间新到的消息 → 进入下一批排队，待该轮结束后再按 3 收拢。
6. 特殊路径：
   - 显式插话 → 立刻停当前轮 + 该条提到队首 → 放行点合并块以它为第 1 条；
   - 压缩轮在头 → 压缩轮单独跑 → 结束后再合并在它之后排队的 chat 消息；
   - 停止合并轮 → 整块停止，被并入条目不重跑；
   - 撤回仅对合并前排队行有效。

**示例时序（S2）**：轮次 A 运行中（长命令）→ 10:01:02 人发 m1、10:01:10 定时任务 m2、10:01:20 回送 m3、10:01:31 人发 m4 → A 在 10:01:40 结束 → 开一轮 B，LLM 收到 4 条合并块（index 1..4，caller 分别 panel/schedule/delivery/panel）→ B 只记 1 次沟通。

### 5.3 「agent团队」显隐流程

1. 打开新建对话弹窗 → 按当前 cwd 拉 `/agents`。
2. 结果成功：
   - 有 ≥1 个 `ok=true` 自定义 agent → 下拉首项「👥 agent团队」，随后「通用 agent」与各候选（原生 `<select>` 只显示 `icon + label`，坏 YAML 不额外标红，按现状）；
   - 0 个 `ok=true` 自定义 agent → 下拉只有「通用 agent」与现有候选（坏 YAML 同样按原生 option 列出），**无** agent团队、无 `teamPickHint`。
3. 结果未回 / 失败 → 保持显示 agent团队（fail-open，不误隐藏能力）；旧目录的慢响应被丢弃。
4. 切换目录 → 立即进入 loading（fail-open 显示）并重新拉 `/agents`：有↔无 时选项出现/消失；无论哪条路径导致选项隐藏，若 `form.agent === '__team__'` 立即重置为通用 agent。
5. 设置对话弹窗、agent 胶囊、`@` 补全：不出现 agent团队（现状）。

原型：`docs/pm/prototype-queue-prompt-team.html`（按 UX P1-3 修订，控件与现状一致：原生 `<select>`）展示 7 态：① 无可用自定义 agent（下拉无 agent团队）；② 有可用自定义 agent（agent团队首项）；③ 仅坏 YAML（不显示 agent团队）；④ 加载中/失败 fail-open（仍显 agent团队）；⑤ 合并后的历史（N 条子行 + 来源徽标 + 助手回复）；⑥ 单条排队不合并（无合并提示）；⑦ 运行中多来源排队（真实排队区样式 + n≥2 合并提示 + 插话/撤回）。

---

## 6. 数据结构与接口

### 6.1 合并轮（任务表与队列）

- **无需新表、无需新增必填列**。沿用 `tasks` 表：
  - 主行：`instruction` 为合并文本；`attachments` 为并集 JSON；`meta.merged_from = [{"index":1..N,"id","caller","created_at"(原始 epoch 秒),"text"(未转义原文)}, ...]`（**含主行自身 index=1**；已合并行不可变）；`caller` 保持主行原值；`mode='chat'` 不变；`_decorate_task_view` 解析后附 `task.merged_from`（列表，缺省 `[]`）。
  - 被并入行：按现有撤回路径删除（`tasks` 行删除、附件不 unlink、发布 `withdrawn` 状态事件）。
- **不需要新 API**；`POST /sessions/{id}/messages` 等发送入口与 `withdraw` / `interrupt` / `cancel` 的对外语义不变。
- **任务/会话读取接口统一带出解析后的 `task.merged_from`**（`_decorate_task_view` 解析，缺省 `[]`），供前端历史渲染；前端不自己 parse `meta`。
- **前端历史渲染（`ChatTurn.vue`）**：新增纯函数 `mergedEntries(task)`（解析 `task.merged_from`，校验字段，坏数据返回 `null`，供 node 单测）；`ChatTurn.vue` 用户气泡内按 N 条内联 `v-for` 子行（来源徽标 + 本地时间 + `MarkdownView` 渲染 `text`），不新建独立组件；缺失/解析失败 → 回退用 `MarkdownView` 渲染 `instruction` 原文。
- **前端排队区**：合并前渲染不变（每条 `queued` 行，可撤回/插话）；被并入行收到 `withdrawn` 事件后移出列表（现有撤回事件路径即可复用）；排队条数 ≥2 时显示合并提示（P1）。
- **i18n（zh/en）**：按 §4.2 更新 `waitingTitle`（n=1/n≥2 两套）、`placeholderBusy`（n≥2 合并语义）、`interjectHint`（对齐 R6）；新增来源徽标词条（人发/定时任务/程序回送，未知 caller 显示原值）。

### 6.2 Windows 隐藏窗口标志

- 新建独立小模块 `src/mrouteagent/winproc.py`，只放纯函数 `hidden_creationflags(group: bool = False) -> int`：Windows 返回 `getattr(subprocess, "CREATE_NO_WINDOW", 0) | (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if group else 0)`，非 Windows 返回 `0`（不自己判平台、不做 `DETACHED_PROCESS`）。各调用点保留自己的 `IS_WINDOWS`：`if IS_WINDOWS: kwargs["creationflags"] = hidden_creationflags(group=True/False)`；`shell.py:159` / `bgshell.py:273` 用 `group=True`；`wsl_available`/`kill_tree`/`_version_of`/`computer_backends._opencode_executable`/`changes._git`/`skills` git clone 用 `group=False`；`computer_backends._execute`/`_capture` 在 Windows 分支用 `creationflags=hidden_creationflags()` 取代 `start_new_session=True`（POSIX 照旧）；`modelimport/homes.py` 与桌面启动器不动。
- 无对外接口变化。

### 6.3 「agent团队」显隐

- 前端纯函数（`frontend/src/team.js`，已定稿）：`hasUsableAgent(items)`＝`items.some(a => a && a.ok === true)`；`teamOptions(options, label, showTeam = true)`（缺省 true，false 不插 `TEAM_VALUE`）。判定输入：`/agents?cwd=…` 成功返回的原始 `items`（`[{name, ok, ...}]`），`main` 合成项不在 `items` 里。
- `Chat.vue`：`agentLoad = { seq, cwd, status: 'loading'|'ready'|'error' }`；`showTeam = agentLoad.status !== 'ready' || hasUsableAgent(agentCandidates)`；`seq`+`cwd` 防竞态；`watch(showTeam)` 隐藏即重置 `TEAM_VALUE`。
- 不新增后端接口；`GET /agents?cwd=…` 现有返回已足够（`ok` 字段现成）。
- 加载态/失败态记录（UX P1-2）：`Chat.vue` 需区分「该 cwd 有成功结果」与「未成功（未回/失败）」——成功且无 ok 才隐藏；未成功按显示。`loadAgents` 带自增请求序号（或按当前 `form.cwd` 校验），过期响应丢弃；隐藏条件成立时若 `form.agent === '__team__'` 立即重置为 `MAIN_AGENT_NAME`。
- 真实控件是原生 `<select>`（`Chat.vue:3509`），本轮**不**升级为自定义下拉菜单；选项只显示 `icon + label`。

---

## 7. 边界与异常

| # | 边界/异常 | 处理 |
| --- | --- | --- |
| E1 | 合并原文里含 `</queued-message>` 等标签字样 | 仅中和闭合标签（大小写不敏感的 `</queued-message>`、`</queued-messages>` → `&lt;/…&gt;`），其余逐字保留；`merged_from[].text` 存原文；测试覆盖 |
| E2 | 队列中只有 1 条 | 不包裹，原样成轮（R3） |
| E3 | 放行点竞态：放行瞬间又有新消息入队 | 单线程事件循环内快照；快照后到达的算下一批，不丢失、不重复合并 |
| E4 | 放行时最前是压缩轮 | 不合并，压缩结束后的放行点再合并 chat 排队 |
| E5 | 合并轮运行中被停止/取消 | 整块取消，被并入条目不自动重跑（与今天取消语义同） |
| E6 | 合并轮运行中服务重启 | 按重启恢复现状：运行中的轮次标失败/重启原因收尾，排队消息在重启后的放行点按 R2 合并（不重复包裹已合并过的主行） |
| E7 | 被并入行的附件 | 先并入主行附件并集，再删行；不得 unlink 主行仍在引用的附件；未被任何主行引用的附件引用计数正确 |
| E8 | 被并入行是定时任务一次性的 / 回送 | 删除任务行不影响定时任务自身的 `next_run` / `exec_run_then` 的 `delivered` 标记（它们发生在入队时） |
| E9 | 被并入行来自不同 caller / 带 `/skill` | caller 原值记录；合并轮对所有以已知 `/skill` 名开头的条目挂载技能并集（R9） |
| E10 | 团队会话 / 成员会话 / 接入会话 / 值守会话 | 四项谓词（`source == 'chat'`、`team_id == ''`、`ext_source == ''`、`session_id != settings.assistant_session_id`）不全满足即**不合并**：团队/成员会话逐条成轮与群时间线、接力、群撤回/插话/停止维持现状；接入会话逐条成轮（保住 `integration_turns(task_id)` 回执映射）；值守会话含 `hold()` 保持轮维持现状 |
| E11 | 智能体任务追加消息、值守未处理队列 | 不在合并范围，行为不变 |
| E12 | 统计口径 | 合并轮只记 1 次沟通、只记主行模型调用；被并入行无统计痕迹 |
| E13 | `/agents` 请求失败或未回 | agent团队 保持显示（fail-open），不误隐藏 |
| E14 | 项目与系统均无自定义 agent，或仅有坏 YAML | 隐藏 agent团队；坏 YAML 仍按现状列在候选中（原生 option，不额外标红） |
| E15 | 选项隐藏而 `form.agent === '__team__'`（切目录、首次加载完成、失败后重试成功任一触发） | 立即重置为通用 agent，不出现空白选中、不按建群提交 |
| E21 | 快速切 cwd：A 的 `/agents` 慢响应晚于 B 到达 | `loadAgents` 序号/`cwd` 校验，过期响应丢弃，不得覆盖 B 的候选与判定 |
| E22 | 主行 `meta.merged_from` 缺失/损坏/为空 | 前端回退为纯文本（MarkdownView）渲染 `instruction`，不报错、不丢消息 |
| E23 | 长文本/长路径/长模型名/代码块撑出页面级横向滚动条 | 合并子行与气泡内长词可断（`overflow-wrap`/`word-break`），代码块只在自身内部横向滚动；模型切换显示统一为「开始模型 →（轮换 N 次）→ 最终模型」（P0-5），信息行保留换行兜底与完整序列 `title`；页面/时间线不得出现左右滑动条（老板报的 `rcpt_eba2ec80c475a1be` / `rcpt_db223e0fff88ce10` 滑动条问题） |
| E16 | Windows 上 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 同用 | 禁止（互斥，会使隐藏失效）；测试断言 flags 不含 `DETACHED_PROCESS` |
| E17 | 非 Windows 平台 | flags 为 0 / 不传，`start_new_session` 与全部现有行为不变 |
| E18 | 服务跑在可见终端（非桌面版） | `CREATE_NO_WINDOW` 无副作用，输出经管道返回不变 |
| E19 | 合并后对话历史里的展示 | **不直接渲染合并块原文**：按 `meta.merged_from` 渲染 N 条子行（来源徽标 + 时间 + 各自 Markdown），无 `<queued-messages>` 壳与英文 caller 属性；仅当 `merged_from` 缺失时回退原文（UX P0-1 采纳） |
| E20 | 手动编辑/重命名等其它入口 | 不改动 |

---

## 8. 安全与隐私要点

- 黑窗修复只加进程创建标志，不改变命令、权限、输出截断、超时与终止逻辑；不新增任何对外监听或提权。
- 合并轮不绕过任何权限/审批/附件校验（附件 id 校验在入队时已完成）；用户原文不做内容改写，只加包裹与来源标注。
- 「agent团队」显隐是纯前端展示逻辑，不新增数据面；后端建群逻辑不变、不放松任何校验。

---

## 9. 可测试的验收标准（逐条可验证）

**需求 1 · PowerShell 黑窗**

- AC1-W1：Windows 分支下，`shell.py::_run` 启动的进程 `creationflags` 含 `CREATE_NO_WINDOW` 且含 `CREATE_NEW_PROCESS_GROUP`，不含 `DETACHED_PROCESS`（Linux 上用 monkeypatch `IS_WINDOWS=True` + fake subprocess 断言，参照 `desktop/tests/test_desktop.py:256-273`）。
- AC1-W2：`bgshell.py::_register` 同样断言（覆盖普通后台命令与 `.ps1` 的 `exec_run_then` 分支）。
- AC1-W3：`_version_of`、`wsl_available`（`wsl.exe -l -q`）、`kill_tree`（`taskkill`）、`computer_backends._execute`/`_capture`/`_opencode_executable`、`changes._git`、`skills` 的 `git clone` 在 Windows 分支均带 `CREATE_NO_WINDOW`。
- AC1-W4：非 Windows 分支调用参数与改动前完全一致（无 `creationflags`、异步用 `start_new_session=True`）；现有 `tests/test_bgshell.py`（28 条）与相关测试全绿。
- AC1-W5：提示词文本（`DEFAULT_SYSTEM_PROMPT`、`shell_notes`）与 `powershell` 工具对外 schema 无变化（现有快照/文案测试不改）。
- AC1-W6（人工确认，WSL 环境不可替代）：Windows 实机（桌面版或无控制台服务）跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不再弹黑窗。交付说明中列为待人工确认项。

**需求 2 · 排队自动整合**

- AC2-Q1：模型正在跑的轮次里，经 `send` 入队 3 条（`caller=panel` 2 条、`caller=schedule` 1 条）且另经 `deliver` 入队 1 条（`caller=delivery`），当前轮不被打断（未被 cancel，正常结束）；结束后**只开跑一轮**，该轮发给 LLM 的 user 消息是一条 `<queued-messages count="4">` 合并块，4 个 `queued-message` 的 `index`=1..4、`caller` 与入队顺序一致、`time` 为各自入队时间、原文逐字保留（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀）。
- AC2-Q2：当前轮结束后队列只有 1 条 → 该条原文原样成轮，消息里不含 `<queued-messages>`；`/skill` 单条行为不变。
- AC2-Q3：合并落库：只剩主行 receipt；其余行已删除；被并入行各发布一次 `withdrawn` 状态事件；主行 `meta.merged_from` 含 4 条来源记录（含主行 index=1，各带 `index`/`id`/`caller`/`created_at`/`text`），且 `task.merged_from` 由接口解析后给出；本轮 `exchange` 只记 1 次，模型调用事件只发生在主行。
- AC2-Q4：合并轮运行中再发 2 条 → 进下一批排队；合并轮结束后再合并为一条下一轮（不丢不重）。
- AC2-Q5：3 条排队消息各带附件（含重复图片 id）→ 合并轮 `attachments` 为按序并集去重；被并入行的附件未被 unlink 掉（主行可正常带图调用）。
- AC2-Q6：压缩轮在队首时放行 → 压缩轮单独成轮、不被合并；压缩结束后的放行点再合并排队 chat 消息。
- AC2-Q7：运行中发消息并调用 `interrupt` → 当前轮被取消，放行点合并块第 1 条为该插话消息，其余同时排队消息按序并入；压缩进行中插话仍被拒（现有行为）。
- AC2-Q8：合并前对某条调用 `withdraw` → 删除该条，随后合并块不含它；已合并行（带 `meta.merged_from`）调用 `withdraw` 返回 `None`（不把合并文本回填输入框）；`interrupt` 打到已合并行时整块取消、不拆回、不重跑。
- AC2-Q9：合并只对四项谓词同时满足的纯本机普通对话生效（`source == 'chat'`、`team_id == ''`、`ext_source == ''`、`session_id != settings.assistant_session_id`）；团队/成员会话、接入会话（`integration_turns` 回执映射保持逐条轮）、值守会话（含 `hold()` 保持轮）不合并、逐条成轮不变；`mode='task'` 追加消息仍按 ADR 0126 读入（`caller_message`）；值守未处理队列相关的现有测试全部保持通过。
- AC2-Q10：重启场景：会话有 queued chat 行重启后，`start()` 启动放行点按 R2 合并（≥2 条合并、1 条不包裹；只有 queued、没有 running 的会话也被覆盖；已带 `merged_from` 的行不二次合并）。
- AC2-Q11：原文含 `</queued-message>` / `</queued-messages>`（含大小写变体）时被替换为 `&lt;/…&gt;`，其余内容（`<div>`、`a > b`、`&`、代码块、换行、既有前缀）逐字保留；`meta.merged_from[].text` 存未转义原文。
- AC2-Q12：前端排队区：合并前逐条显示且可撤回/插话；合并后只剩主行在跑（被并入行从列表消失）；排队条数 ≥2 时显示合并提示（P1），=1 条时不显示。
- AC2-Q13（UX P0-1）：合并轮在（成员/普通）对话历史里渲染为 N 条子行（各带来源徽标 + 本地时间，原文各自 `MarkdownView` 渲染）；历史 DOM 文本中不出现 `<queued-message`、`caller="` 等内部标记；一条含未闭合 ``` 的原文不影响其它子行的渲染；`meta.merged_from` 缺失时回退显示 `instruction` 原文不报错。
- AC2-Q14（UX P2-1）：合并轮中每条以已知 `/skill-name` 开头的原文都被 `Agent.run` 装配层命中挂载（并集去重），技能说明附在合并块末尾 `<requested_skills>`，`skills_attached` 事件列出全部；落库 `instruction` 与 `merged_from[].text` 不含技能全文；原文逐字保留；单条成轮与远程会话行为不变。
- AC2-Q15（E23）：长文本/长代码行/长模型名/长路径下，对话与群时间线页面不出现页面级横向滚动条（长代码只在自身 `<pre>` 内横向滚动）。
- AC2-Q16（UX P1-1）：zh/en 两份 i18n 的 `waitingTitle`、`placeholderBusy`、`interjectHint` 按 §4.2 更新，并有测试断言 n=1 与 n≥2 文案差异及 `interjectHint` 与 R6 一致。

**需求 3 · agent团队显隐**

- AC3-T1：cwd 的 `/agents` 成功返回且无 `ok=true` 候选（空列表、或全为 `ok=false` 坏 YAML）→ 新建对话弹窗 agent 下拉**无**「👥 agent团队」；坏 YAML 候选项仍按现状列出并标错。
- AC3-T2：cwd 有 ≥1 个 `ok=true` 自定义 agent → 下拉首项为「👥 agent团队」，其后为「通用 agent」与各候选。
- AC3-T3：`/agents` 尚未返回或请求失败 → 「👥 agent团队」仍显示（fail-open），不因网络失败隐藏。
- AC3-T4：cwd 从「有可用自定义 agent」切到「无」→ 选项消失且 `form.agent` 不再是 `__team__`；反向切换 → 出现。
- AC3-T5：设置对话弹窗、agent 胶囊弹层、`@` 补全中仍不出现 agent团队（现状保持，加断言）。
- AC3-T6：`frontend` `npm test` 全绿，含更新后的 `frontend/tests/team.test.js`（`teamOptions` 新签名/开关断言）与新增判定用例。
- AC3-T7（UX P1-2）：首次加载 fail-open 窗口内用户选中 `__team__`，随后 `/agents` 成功返回且 0 个 `ok=true` 自定义 agent → 选项消失且 `form.agent` 被重置为通用 agent；提交时不会带 `team:true`。
- AC3-T8（UX P1-2）：快速 A→B 切 cwd，A 的 `/agents` 慢响应晚于 B 到达 → 被丢弃，B 的候选与 agent团队 显隐判定不受 A 影响。
- AC3-T9（UX P1-2）：失败后重试成功返回 0 个 ok 自定义 agent → 选项隐藏并重置（与首次成功同口径）。
- AC3-T10（UX P1-3）：新建对话弹窗 agent 下拉仍是原生 `<select>`（不引入自定义下拉菜单）；选项文案仅 `icon + label`。

**需求 4 · 群时间线信息行模型列表横向滚动条（bug 修复，P0-5）**

- AC4-B1（纯函数单测，已过 5 条）：`frontend/tests/modelPath.test.js`——`modelPath` 对 `[]`/null/坏元素返回 `null`；单模型 `{start,end,switches:0}` 原样；`switches==1` 只显示 `开始模型 → 最终模型`（省略次数段）；`switches>=2` 显示 `开始模型 →（轮换 N 次）→ 最终模型`（switches 优先取显式 failover 次数，缺省取不同模型数-1）；`modelsLabel` 直接出文字；不修改输入。
- AC4-B2（入口统一，已落地）：群时间线/成员会话信息行、接入会话查看器（TurnBrief）、任务列表、任务详情、对话活动详情、模型切换折叠条（`modelSwitchSummary`）、TUI `/activity` 模型行均按「开始模型 →（轮换 N 次）→ 最终模型」显示（单模型原样）；不再出现全部模型逗号/箭头拼接清单；单步逐条 `model_switch` 明细与会话信息去重清单不变。
- AC4-B3（布局，已实测）：群聊与成员会话多模型下信息行模型 `stat` 不撑宽，`.messages` 滚动区 `scrollWidth == clientWidth`（Chromium 实测 936/936），无页面级横向滚动条；长模型名有换行兜底；`title` 可看完整序列。
- AC4-B4（回归，已实测）：前端 `npm test` 全绿（216 passed，含 `modelPath.test.js` 5 条与 `queueCopy.test.js`）；`tests/test_activity.py`；改动 Vue 模板编译 0 错误；E23 / AC2-Q15 的通用防回归（合并子行、长文本/路径/代码块不撑出页面级横向滚动条）仍成立。

**需求 5 · 群会话排到最前（bug 修复，P0-6）**

- AC5-G1：群容器会话在有人发群消息、成员回复落群时间线时更新 `updated_at`，会话列表（按 `updated_at` 倒序）把该群会话排到最前；成员轮开始/结束/排队也更新群容器 `updated_at`。
- AC5-G2：旧库启动回填幂等（`_migrate` 对 `source='team'` 取最近群消息时间与成员任务时间最大值更新，`MAX(updated_at,…)` 不倒退）；普通会话排序与成员会话不进列表的现状不变。

**整体回归**

- AC-G1：后端 `~/mrouteagent/venv/bin/python -m pytest tests -q` 与 `desktop/tests -q` 分两组全绿（记忆 #99 的测试耦合约束）；前端 `npm test` 全绿、`npm run build` 成功。
- AC-G2：术语更新入 `GLOSSARY.md`（「合并轮」等，由架构师落盘）；ADR 0138 显式写明对 ADR 0013（不合并→合并）、0036（插话保留）的修订关系。

---

## 10. 待架构师访谈定稿的点

1. 合并实现口：在 `TaskManager` 放行点（`_settle_next_turn` / `_settle`）改写任务行并删并，还是把合并下沉到 `Agent.run` 装配时？本方案按「TaskManager 放行点改写主行、删并入行」写验收（AC2-Q3 固定此口径）；若架构师选其它口，需同步改 AC2-Q3 与 E7。
2. `CREATE_NO_WINDOW` 辅助函数的落点与签名；`computer_backends`/`changes`/`skills` 是否全部纳入 P0（本方案已列入）。
3. ~~合并块转义~~ 已定稿（访谈 Q4）：只中和闭合标签，其余逐字保留；`caller` 原始值 + 本地时间。
4. ~~`meta.merged_from` 键名与 `/skill` 挂载位置~~ 已定稿（访谈 Q3/Q5）：N 条含主行 index=1，`_decorate_task_view` 附 `task.merged_from`；`/skill` 在 `Agent.run` 装配层按条挂载。
5. 「合并轮」术语入 `GLOSSARY.md` 的措辞。
6. ~~`teamOptions` 签名与历史子行组件~~ 已定稿（访谈 Q7）：`hasUsableAgent(items)` + `teamOptions(options,label,showTeam=true)`；`agentLoad` 三态 + seq/cwd；`mergedEntries(task)` 纯函数 + `ChatTurn.vue` 内联渲染。
7. ADR 编号拆分：建议 0137 黑窗 / 0138 排队合并 / 0139 agent团队显隐（当前最高 0136，见调研 §1.1）。

---

## 11. 交付物

- `docs/pm/plan-MRouteAgent-queue-prompt-team.md`（本文件）
- `docs/pm/decision-log.md`（本轮追加：调研风险逐条回应、产品自定决策、交互体验师意见回应、第 4 项 bug 修复记录、架构师访谈答复）
- `docs/pm/prototype-queue-prompt-team.html`（离线高保真静态原型，7 态）
- `stages/02-pm-plan.md`（本阶段结论，首行 `STATUS: DONE`）
- 后续：`docs/adr/0137-*`、`0138-*`、`0139-*`、规格文档（to-spec）、设计/实现/测试由后续成员完成
