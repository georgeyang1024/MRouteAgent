---
spec: 0137-queue-prompt-team
adr: 0137 / 0138 / 0139
triage: ready-for-agent
date: 2026-12-27
---

# 规格 0137：Windows 无黑窗 + 排队消息合并为一条发给 LLM + 「agent团队」按可用自定义 agent 显隐 + 模型切换显示统一

对应 ADR：`docs/adr/0137-Windows子进程不弹黑窗.md`（下称 ADR 0137）、`docs/adr/0138-排队消息合并为一条发给LLM.md`（下称 ADR 0138）、`docs/adr/0139-agent团队按可用自定义agent显隐.md`（下称 ADR 0139）；修订块已在 `docs/adr/0013-*.md`、`docs/adr/0036-*.md` 文首。
需求：`docs/briefs/MRouteAgent-queue-prompt-team-brief.md`（含老板追加第 4 项）
方案：`docs/pm/plan-MRouteAgent-queue-prompt-team.md`；决策：`docs/pm/decision-log.md` §7.0–§8；UX 评审：`docs/ux/ux-review-MRouteAgent.md`；调研：`docs/research/research-MRouteAgent-queue-prompt-team.md`
原型：`docs/pm/prototype-queue-prompt-team.html`（7 态）
术语：`GLOSSARY.md`「排队与对话」一节（自动排队 / 排队消息来源 / 合并块 / 合并轮 / 可用自定义 agent）
本地 triage：`ready-for-agent`（仓库无 `docs/agents/issue-tracker.md`，按本地约定落盘 `docs/specs/`；QA 票拆到 `.scratch/0137-queue-prompt-team/issues/`）

## Problem Statement

老板 2026-12-27 提出三项调整并追加一项 bug 修复：

1. **Windows 黑窗**：模型按提示词调用 `powershell` 工具时，Windows 上服务（尤其桌面版拉起的无控制台服务）启动的每个控制台子进程都会闪出一个黑窗，打断工作。根因是服务侧启动子进程缺 `CREATE_NO_WINDOW`（`shell.py:159-162`、`bgshell.py:273-276` 只有 `CREATE_NEW_PROCESS_GROUP`；另 6 处完全没设标志），提示词本身无问题。
2. **排队信息各自成轮**：轮次进行中的人发消息、定时任务到点、`exec_run_then` 完成回送各自排成一条任务行、各自跑一轮（ADR 0013 旧口径「不合并、各自成一轮」），轮次多、等待长、模型分多次处理同一批上下文。要求：自动排队不打断当前轮；当前轮结束后把期间积累的排队信息整合为**一条**再发给 LLM。
3. **agent团队假入口**：系统与当前项目都没有可用自定义 agent 时，新建对话下拉仍无条件显示「👥 agent团队」（`team.js:20-27`），建群只能拉入通用成员，选项形同虚设。
4. **群时间线横向滚动条**：群时间线/成员会话回复下方信息行的模型列表把一轮用过的全部模型用 `, ` 拼成一串且 `nowrap`（`team.js:258`），一轮换过 6 个模型时行宽 1127px，把 900px 对话列撑出左右滑动条（实测 `scrollWidth 1162 > clientWidth 936`）。老板定稿：模型切换显示统一为**开始模型 →（轮换 N 次）→ 最终模型**，后续所有模型切换显示都以此为准。

## Solution

- **黑窗**：新建 `src/mrouteagent/winproc.py`，纯函数 `hidden_creationflags(group=False)` 产出 Windows 隐藏标志；8 处启动点统一接入（各调用点保留自己的 `IS_WINDOWS` 判定与测试 monkeypatch 面）；绝不与 `DETACHED_PROCESS` 同用；提示词与工具 schema 不改。
- **合并轮**：普通发送照旧入队不打断；放行点（`_settle_next_turn` + `start()` 启动恢复）对满足四项会话谓词的「纯本机普通对话」会话，把当时全部 queued `chat` 行按发送顺序收拢为一条 `<queued-messages>` 合并块、只开一轮；单条原样成轮；合并子行在界面按 `meta.merged_from` 拆 N 条可读子行；`/skill` 在 `Agent.run` 装配层按条挂载并集。
- **agent团队显隐**：新建对话弹窗下拉仅当 cwd 的 `/agents` 成功返回且 ≥1 条 `ok===true` 自定义 agent 时显示「👥 agent团队」；`agentLoad` 三态 + seq/cwd 防竞态；隐藏即重置；fail-open。
- **模型显示统一（已实现）**：前端共享纯函数 `frontend/src/modelPath.js`（`modelPath` / `modelPathText` / `modelsLabel`），各处模型切换显示统一为「开始模型 →（轮换 N 次）→ 最终模型」（单模型原样显示，悬停看完整序列）——含模型切换折叠条与 TUI（见 §8，decision-log §7.6）。

## User Stories

1. 作为 Windows 桌面版用户，我希望模型调用 `powershell` 工具时不再弹出黑窗，以免每次命令都闪窗打断工作。
2. 作为 Windows 桌面版用户，我希望后台 PowerShell（后台命令、`exec_run_then` 的 `.ps1`）同样不弹黑窗。
3. 作为用户，我希望服务启动时的版本探测、`wsl.exe` 探测、`taskkill`、远程后端执行与 `git` 调用在 Windows 上也不弹窗。
4. 作为用户，我希望文字让模型用 `powershell` 工具的提示词保持原样，不因修黑窗而改变模型的使用方式。
5. 作为用户，我在模型跑长轮次时发消息，希望消息自动排队、不打断正在运行的命令，等这一轮自然结束后再处理。
6. 作为用户，我希望定时任务到点、`exec_run_then` 完成回送在会话忙时也自动排队，不打断当前轮。
7. 作为用户，我希望当前轮结束后，期间积累的全部排队消息合并成一条发给 LLM，只跑一轮。
8. 作为用户，我希望合并后的消息仍能分清每条是谁发的、什么来源、何时发的、原文是什么。
9. 作为用户，我希望队列里只有一条排队消息时行为与今天完全一致（原样成轮，不套合并壳）。
10. 作为用户，我希望合并轮运行期间新到的消息进入下一批，这一轮结束后再合并。
11. 作为用户，我希望合并前仍能逐条撤回排队消息；合并开跑后不能撤回。
12. 作为用户，我希望「插话」仍立刻停掉当前轮并把我的消息优先送达，它排在合并块第一条。
13. 作为用户，我希望压缩轮不被合并、也不被插话，压缩结束后再合并排队消息。
14. 作为用户，我希望合并轮附带的图片是各条排队消息图片的并集且去重，带图按视觉模型规则走。
15. 作为用户，我希望统计数据（沟通次数、模型调用）对合并轮只记一次。
16. 作为用户，我希望 agent 团队成员会话、接入会话、值守会话、智能体任务追加消息、值守未处理队列的行为不被这一改动影响。
17. 作为用户，我希望服务重启后仍排队的会话照常按合并规则开跑，不丢消息、不重复包裹。
18. 作为用户，我在忙碌时发 `/skill` 且被合并后，技能仍能正常加载，不静默失效。
19. 作为用户，我希望合并轮在我的对话历史里显示成 N 条可读子行（来源徽标 + 时间 + 各自正常排版），而不是内部 XML 标记或英文 caller 值，且一条未闭合代码块不吞掉其它条。
20. 作为用户，我希望排队/插话/占位符文案与实际行为一致，不出现「其它排队消息不动」「作为下一轮输入」这类误导说法。
21. 作为用户，我希望一个系统与项目都没有可用自定义 agent 的目录新建对话时，不出现「👥 agent团队」这个无法建出任何成员的选项。
22. 作为用户，我在有至少一个可用自定义 agent 的目录新建对话时，照常看到「👥 agent团队」并可一键建群。
23. 作为用户，我希望坏掉的 agent YAML 不算「有自定义 agent」，与建群只会拉入可用 agent 的口径一致。
24. 作为用户，我希望 `/agents` 加载中或失败时不要误隐藏 agent团队（保守显示）。
25. 作为用户，我希望切换工作目录后，agent团队 选项跟随该目录的可用自定义 agent 出现/消失，网络慢时旧目录的结果不覆盖新目录，也不出现空白选中。
26. 作为用户，我希望设置对话弹窗、agent 胶囊与 `@` 补全维持不出现 agent团队（现状不变）。
27. 作为用户，我希望群聊和成员会话里一轮用过多个模型时，回复下方紧凑显示「开始模型 →（轮换 N 次）→ 最终模型」，不把对话撑出左右滑动条，悬停仍能看到完整模型序列。
28. 作为用户，我希望接入会话查看器、任务详情、任务列表、后台活动弹窗里的模型切换显示与上面同一格式。
29. 作为用户，我希望长文本、长路径、长模型名、代码块不把页面撑出横向滚动条。

## Scope

### P0（本次开发票 01–05，缺一不可）

- **票 01**：`winproc.hidden_creationflags` + 8 处 Windows 启动点接入（ADR 0137 全部覆盖清单）。
- **票 02**：合并轮内核——四项会话谓词、放行点收拢（`_settle_next_turn` + `start()`）、合并文本与闭合标签中和、落库 `meta.merged_from`、内部删行函数、`withdraw`/`interrupt` 语义。
- **票 03**：`Agent.run` 装配层 `/skill` 按条挂载并集；`_decorate_task_view` 暴露 `task.merged_from`。
- **票 04**：前端——合并子行 `mergedEntries` + `ChatTurn.vue` 内联渲染、排队区与 n=1/n≥2 文案、agent团队显隐全套（`hasUsableAgent`/`teamOptions(showTeam)`/`agentLoad`/watch 重置）、`modelPath*` 各处统一（模型显示部分已由本轮落地，见 §8/§7.6，票 04 只核对其余项）。
- **票 05**：回归、文档与端到端验收（测试基线、GLOSSARY 术语核对、Windows 实机人工确认项登记）；追加 bug 修复随票 05 回归：P0-6 群会话 `updated_at` 排序（`db.py::add_team_message` / `tasks.py::_publish` / `_migrate` 回填，AC5-G1/G2）与 P0-5 的「轮换 1 次省略次数段」口径（AC4-B1/B2）。

### P1（不在本次实现票内，但不堵死）

- 排队区「本轮结束后将合并为一条发给模型」静态提示（仅 n≥2 显示）与排队项来源徽标：随票 04 的排队区改动一起做（改动面相同），实现优先级低于合并子行。
- 其余无。

### Out of Scope（本轮明确不做）

- 不改 agent 团队成员会话/群时间线的逐条成轮、群接力、群排队区、群撤回/插话/停止语义（`sessions.team_id` 非空不合并）。
- 不改智能体任务（`mode='task'`）追加消息送达（ADR 0126）、值守内存未处理队列与 Webhook 攒窗（ADR 0086/0104）、接入会话逐条成轮（`integration_turns(task_id)` 回执映射）。
- 不提供「合并开/关」设置项；不改压缩轮（`compact`）的触发与行为。
- 不改提示词文案（不写「无窗运行」承诺）；不改桌面启动器（ADR 0065 已正确）；不改非服务进程的启动方式（构建脚本、测试脚本、CI）。
- 不把新建对话下拉升级为自定义菜单（保持原生 `<select>`）；不改后端建群逻辑、不在后端拒绝无自定义 agent 的 `team:true` 请求。
- 不改会话信息「用过的模型」去重清单与单次 `model_switch` 事件条（from → to）；不改 `models` 数据产生与 `turn_event_counts` 的 `switches` 统计。
- 不做破坏性迁移/新表新列；不新增第三方依赖；不提交 git、不发布 Release（由老板另行决定）。

## Implementation Decisions

### 1. Windows 隐藏窗口标志（ADR 0137）

- 新 `src/mrouteagent/winproc.py`，只放纯函数：

```python
def hidden_creationflags(group: bool = False) -> int:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if group:
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return flags
```

  非 Windows 返回 0（全 `getattr`，import 不报错）；**不含 `DETACHED_PROCESS`**；函数不判平台，由调用点用各自模块已有的 `IS_WINDOWS` 判定（保持现有 monkeypatch 测试面）。
- 调用约定：异步子进程 `creationflags=hidden_creationflags(group=…)`（POSIX 照旧 `start_new_session=True`）；同步 `subprocess.run` Windows 加 `creationflags=hidden_creationflags()`（POSIX 不传，参数与改动前一致）。
- 覆盖清单（8 处，全部 P0）：

| # | 位置 | 做法 |
| --- | --- | --- |
| 1 | `tools/shell.py::_run`（:159-162，前台 `powershell`/`bash`/`wsl_bash` 共用） | Windows `group=True`；POSIX `start_new_session=True` 不变 |
| 2 | `tools/bgshell.py::_register`（:273-276，后台命令与 `exec_run_then` 含 `.ps1` 分支 :364-368） | 同上 `group=True` |
| 3 | `tools/shell.py::_version_of`（:514-520） | Windows 加 `creationflags=hidden_creationflags()`；非 Windows 不传（行为不变） |
| 4 | `tools/shell.py::wsl_available`（:59-63，`wsl.exe -l -q`） | 同步站点加 `creationflags=hidden_creationflags()` |
| 5 | `tools/shell.py::kill_tree`（:78-82，`taskkill /F /T /PID`） | 同上 |
| 6 | `computer_backends.py::_execute`（:583-587）、`_capture`（:687-690） | Windows 分支用 `creationflags=hidden_creationflags()` **取代** `start_new_session=True`；POSIX 保持 `start_new_session=True` |
| 7 | `computer_backends.py::_opencode_executable`（:133） | 同步站点加 `creationflags` |
| 8 | `changes.py::_git`（:470）、`skills.py` 的 `git clone`（:319） | 同步站点加 `creationflags` |
| — | `modelimport/homes.py:68-71`、`desktop/mrouteagent_desktop/main.py`（ADR 0065） | 已正确，**不动** |

- 提示词（`DEFAULT_SYSTEM_PROMPT`、`shell_notes()`）与 `powershell` 工具 schema 不改；命令、输出截断、超时、终止逻辑、权限与审批不变；服务跑在可见终端时 `CREATE_NO_WINDOW` 无副作用。

### 2. 合并轮——范围、时机与文本（ADR 0138）

**适用会话（四项谓词，同时满足才合并）**：`sessions.source == 'chat'`、`sessions.team_id == ''`、`sessions.ext_source == ''`、`session_id != settings.assistant_session_id`（值守会话 `assistant.py:560` 也是 `source="chat"`、`team_id`/`ext_source` 都空，必须用设置排除）。团队会话、团队成员会话、接入会话（保 `integration_turns(task_id)` 回执映射）、值守会话（含 `hold()` 保持轮与 ADR 0104 攒窗）、智能体任务追加消息（ADR 0126）、值守未处理队列一律逐条成轮不合并。只合并 `mode == 'chat'` 且 `status == 'queued'` 的行。

**放行点与时机**：合并只发生在 `TaskManager` 放行点——
- `_settle_next_turn(session_id)`（`tasks.py:1091-1098`，由 `_finish` :1911、`withdraw` :836 调用）；
- `start()` 启动恢复（`tasks.py:457-462` 现在只逐条 `_settle`，不经 `_settle_next_turn`）：对「有待放行 queued `chat` 行的普通对话会话」在逐条 `_settle` 前先跑同一合并步骤。

放行点取**瞬时快照**（该会话当时全部符合条件的 queued `chat` 行，按 rowid 升序=发送顺序；插话已通过交换 rowid 提到最前）：
- 最老一条是 `compact` → 只放它，不合并；它结束后的放行点再合并其后的 `chat` 行。
- 最老一条已带 `meta.merged_from` → 只放它，不合并也不并入别行（已合并行不可变）。
- 只有 1 条 → 原样成轮，不包裹不改写，行为与今天完全一致。
- ≥2 条 → 最老一条为主行，其余并入后删除，主行以合并文本开跑一轮。

快照后到达的新消息进下一批；合并轮运行期间新到的消息也进下一批；不引入攒窗时长与配置项，不延迟开跑。

**合并文本（发给 LLM 的 `instruction`，ADR 0138 §3）**：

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

- `caller` 取任务行原始值（`panel` / `schedule` / `delivery` / 其它原值，不翻译）；`time` 为该条 `created_at` 本地时间 `YYYY-MM-DD HH:MM:SS`；`index` 从 1 连续递增。
- **转义只中和闭合标签**：原文逐字保留（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀、换行、代码块、`<div>`、`a > b`、重定向符）；唯一改写是把原文中大小写不敏感的 `</queued-message>`、`</queued-messages>` 替换为 `&lt;/queued-message&gt;`、`&lt;/queued-messages&gt;`；不做全量 XML 转义。`meta.merged_from[].text` 永远存未转义原文。

### 3. 合并轮——落库、统计与删除路径（ADR 0138 §4）

- **主行**（队首，复用 receipt/rowid/`created_at`）：`instruction` 改写为合并文本；`attachments` 为各条附件按序并集去重（保留原 id；带图按 ADR 0053 只由视觉模型作答）；`meta` 保留原有键并写入 `merged_from = [{"index": 1..N, "id": <回执>, "caller": <原值>, "created_at": <原始 epoch 秒>, "text": <原文未转义>}, ...]`，**含主行自身（index=1）**，共 N 条；`caller` 保持主行原值，`mode='chat'` 不变。
- **被并入行**：走从 `withdraw`（`tasks.py:812-838`）抽出的内部删行函数删除——发布一次 `withdrawn` 状态事件、清理 `_session_of`/`_stream_text`/`_done`；**不调用 `withdraw()`**（避免递归触发放行点）。**附件引用（实现定稿，2026-12-27 回写）**：不删图片文件；并集 `attachments` 先 `link_attachments(attachments, 主行 id)`，再对被删行 `unlink_attachments` 解除其引用（主行继续引用、文件保留、被删回执号不永久占用附件）；`_drop_queued` 自身不碰附件。
- **统计只记一次**：沟通次数（`exchange`，`is_exchange` `tasks.py:356-365`）、模型调用事件、定时/限额/压缩阈值都只记主行；被并入行不出单独结果气泡、不单独统计。
- **API 暴露**：`_decorate_task_view`（`api.py:2306-2325`）解析 `meta.merged_from` 并附 `task.merged_from`（列表，缺省 `[]`，坏数据容忍）；会话详情轮次列表（`api.py:872-877` 走 `_decorate_task_view`）与任务详情（`api.py:2331` `_task`）、任务列表（`api.py:2206` `_decorate_task_view(r)`）同一字段；前端不再自己 parse `meta` 字符串（E22 回退仍保留）。
- 不新增表、列、必填字段与对外 API。

### 4. 合并轮——撤回、插话、停止、压缩与重启（ADR 0138 §5）

- **撤回**：合并形成前照旧（`DELETE /tasks/{id}` → `withdraw` 删行、文字回输入框 `Chat.vue:2737-2752`、附件按现有宽限规则）。**已带 `meta.merged_from` 的合并行 `withdraw()` 返回 `None`**（API `withdraw_task` `api.py:2363-2370` 现会把 `None` 转 409——已合并行也落这个 409，前端按「已开始不能撤回」处理）；前端排队区对合并行不提供撤回。
- **插话**（ADR 0036 修订块）：仍停当前轮 + 提到队首（`interrupt` `tasks.py:840-882` 交换 rowid）；放行点合并块以它为 `index=1`，其余同时排队消息按序并入同一块；压缩进行中仍拒（`TurnNotInterruptible`）。**对已合并但尚未开跑的行 `interrupt()` 按队列中的一轮处理（不拆回、不重排）；它作为队首被插话打断时整块取消，被并入条目不重跑**。
- **停止**：停止正在跑的合并轮＝整块停止，被并入条目不自动重跑；未读追加消息按 ADR 0126 丢弃。
- **压缩轮**：`mode='compact'` 永不参与合并；压缩轮在最前时该放行点不合并。
- **重启**：仍 `queued` 的普通对话 `chat` 行在重启后的放行点按 §2 合并；已带 `merged_from` 的主行不二次包裹。

### 5. `/skill` 与合并：`Agent.run` 装配层按条挂载（ADR 0138 §6）

- `Agent.run`（`agent.py:1333-1339` 现为 `skills.attach(task["instruction"], ...)`）检测 `task.meta.merged_from`：对每一条 `text` 用同一技能池与开关约束（`skills.mentioned`/`skills.attach`，`skills.py:508-538`；含会话/系统技能开关、`system_off`、`computer_remote` 不挂载）找出命中技能，**并集去重**，把各自 `<requested_skills>` 块汇总附在合并块正文末尾；`skills_attached` 事件列出全部命中技能。
- 落库 `instruction` 仍是 §2 纯合并块，`merged_from[].text` 不改；单条成轮走现有 `skills.attach` 不变；`TaskManager` 合并时不解析技能、不调 `skills`。

### 6. 界面展示——合并子行、排队区与文案（ADR 0138 §7；UX P0-1/P1-1）

- **历史气泡**：合并轮的用户气泡**不渲染 `<queued-messages>` 文本**。新增纯函数 `mergedEntries(task)`（放 `frontend/src/team.js` 或新 `merged.js`，与 Vue 解耦供 `node --test`）：入参任务对象，读解析后的 `task.merged_from`（API 字段，非 `meta` 原串），校验每条 `{index,id,caller,created_at,text}` 形状（index 为正整数、text 非空字符串），坏数据返回 `null`；返回按 `index` 升序的条目数组。`ChatTurn.vue` 用户气泡（`ChatTurn.vue:45-49`）内联 `v-for` 子行：来源徽标（`panel`→人发、`schedule`→定时任务、`delivery`→程序回送，未知 caller 显示原值；zh/en i18n 新词条）+ 本地时间（`created_at`）+ 该条 `text` 单独 `MarkdownView` 渲染（一条未闭合 ``` 不吞其它条）；`mergedEntries` 返回 `null` 时回退为 `MarkdownView` 渲染 `instruction`。不新建组件。
- **排队区**（`Chat.vue:3276-3284`）：合并形成前逐条显示（序号 + `turnText` 截断 + 插话/撤回）；合并形成后其余行因 `withdrawn` 事件消失、只剩主行（前端 `reloadSession` 监听 `status` 事件，`Chat.vue:2272`）；静态合并提示仅 `waiting.length >= 2` 显示，n=1 不显示。
- **文案**（`i18n.js` zh :909-913 / en :142-145，双语同步）：`waitingTitle` n=1 保持「排队中，等当前这一轮结束（{n} 条）」、n≥2「排队中，等当前这一轮结束（{n} 条，结束后合并为一条发送）」；`placeholderBusy` n=1 保持、n≥2「agent 正在处理。现在发送的消息会排队，本轮结束后合并发给模型（Enter 发送）」；`interjectHint` →「停掉当前这一轮，这条消息作为合并块第一条马上发送；其余排队消息按顺序一并发送」；新增来源徽标词条（`mergedSource.panel/schedule/delivery`，en `Sent`/`Scheduled`/`Program` 一类，未知 caller 显示原值）；模板按 `waiting.length` 取两套。
- **长文本防撑出**（E23/AC2-Q15）：合并子行、气泡内长词/长路径/长代码只在自身内换行或横向滚动（`.md` 已有 `word-break: break-word`；`.md pre` 已有 `overflow: auto`），不产生页面级横向滚动条。

### 7. 「agent团队」显隐（ADR 0139）

- **判定口径**：cwd 的 `/agents?cwd=…` **成功返回**的 `items` 中至少一条 `ok === true` 才显示；通用 agent（前端合成首项）不算；坏 YAML（`ok=false`）不计入——与建群 `agents.available(cwd)`（`agents.py:272-275`）完全同口径；坏 YAML 候选仍按现状列在下拉（原生 option，不额外标红）。
- **纯函数（`frontend/src/team.js`）**：`hasUsableAgent(items)`＝`(items || []).some(a => a && a.ok === true)`（入参 `/agents` 原始 `items`）；`teamOptions(options, label, showTeam = true)` 第三参缺省 `true` 保持旧调用与既有测试兼容，为假不插 `__team__` 项。
- **`Chat.vue` 加载态与竞态**：`agentLoad = { seq, cwd, status: 'loading'|'ready'|'error' }`；`loadAgents(cwd)`（`Chat.vue:860-866`）每次自增 `seq` 并记 `cwd`，响应回来时 `seq` 非最新或 `cwd` 不是当前 `form.cwd` 就丢弃（A→B 慢响应不覆盖 B）；成功写 `agentCandidates`、`status='ready'`；失败清空、`status='error'`；切 cwd 立即 `status='loading'` 并清旧候选。
- **fail-open**：`showTeam = agentLoad.status !== 'ready' || hasUsableAgent(agentCandidates)`——加载中/失败保持显示；只有当前 cwd 成功返回且 0 条 `ok===true` 才隐藏。
- **隐藏即重置**：`watch(showTeam)`，变假且 `form.agent === TEAM_VALUE` 时立即重置 `MAIN_AGENT_NAME`（覆盖切 cwd、首次加载完成、失败重试成功三条路径）；`teamPickHint`（`Chat.vue:3533`）随重置消失。
- **位置与边界**：只影响新建对话弹窗（`dialogAgentOptions` `Chat.vue:844`，模板 `:3509-3510` 原生 `<select>`）；设置对话弹窗（`:3791-3796` 用 `agentOptions`）、agent 胶囊弹层、`@` 补全维持不含；不升级下拉控件；不改后端建群逻辑。

### 8. 模型切换显示统一（老板第 4 项，decision-log §7.5/§7.6；已实现）

- **纯函数（已落地 `frontend/src/modelPath.js`，可 `node --test`）**：`modelPath(models, switches)` 返回 `{start, end, switches, all}`（`switches` 优先取 trace failover 次数，没给或为 0 时取不同模型数减 1；相邻相同模型视为同一模型；空/坏输入返回 `null`）；`modelPathText(path, switchesLabel)`（单模型显示模型名本身；否则 `开始 → <轮换 N 次> → 最终`）；`modelsLabel(models, switches, switchesLabel)`（列表/表格/活动详情直接取文字）。不改输入数组。
- **适用范围（已全部统一，同一函数同一文案）**：
  1. 群时间线/成员会话信息行：`team.js::teamTaskMeta`（`Chat.vue:3189/:3247` 渲染；`.team-meta .stat.model` 换行兜底与 `title` 完整序列保留）。
  2. 接入会话查看器：`turnBriefs.js::briefLine` → `TurnBrief.vue:76/:104`（去掉原先罗列全部模型 + 单独「轮换 N 次」的显示）。
  3. 任务列表 `TaskList.vue`、任务详情 `TaskDetail.vue`、对话活动详情 `Chat.vue` 的模型字段。
  4. 模型切换折叠条 `util.js::modelSwitchSummary`（ChatTurn / TaskDetail 共用）：`模型切换：开始 →（轮换 N 次）→ 最终`；折叠条内逐条「轮换：from → to」保持为过程明细。
  5. TUI `/activity` 详情模型行（`tui/mrouteagent_tui/view.py:485-494`）。
- **保持现状**：单步展开的逐条 `model_switch` 明细；会话信息「用过的模型」去重清单（`api.py` `session_info.models`）；`models` 数据产生与 `turn_event_counts` 统计；不新增 API。

## 施工图（开发票 01–05）

> 行号以 2026-12-27 工作区为准（含并行任务未提交改动）；实现时如有漂移以附近函数/注释为准。每票只改列出的区域；所有文件编辑后保持仓库既有行尾风格（CRLF/LF 按 `git show HEAD:file`，记忆 #10）。

### 票 01 — winproc 与 Windows 启动点（ADR 0137）

- 新 `src/mrouteagent/winproc.py`：模块 docstring 注明 ADR 0137；只放 `hidden_creationflags(group: bool = False) -> int`（实现见 §1）。
- `src/mrouteagent/tools/shell.py`：
  - 顶部 import `from ..winproc import hidden_creationflags`（相对导入层级按包结构）。
  - `_run` :155-167：Windows 分支改 `kwargs["creationflags"] = hidden_creationflags(group=True)`；POSIX `start_new_session=True` 不变。
  - `_version_of` :514-520：`asyncio.create_subprocess_exec` 加 `**({"creationflags": hidden_creationflags()} if IS_WINDOWS else {})`（或等价条件 kwargs；非 Windows 参数与改动前完全一致）。
  - `wsl_available` :59-63：`subprocess.run(...)` Windows 加 `creationflags=hidden_creationflags()`。
  - `kill_tree` :78-82：`taskkill` 的 `subprocess.run` Windows 加 `creationflags=hidden_creationflags()`。
- `src/mrouteagent/tools/bgshell.py`：`_register` :273-281 Windows 分支改 `hidden_creationflags(group=True)`（`.ps1` 分支共用 `_register`，无需单改）。
- `src/mrouteagent/computer_backends.py`：`_execute` :583-587、`_capture` :687-690——Windows 分支 `creationflags=hidden_creationflags()` 取代 `start_new_session=True`（POSIX 不变）；`_opencode_executable` :133 的 `subprocess.run` Windows 加 `creationflags`（POSIX 不传）。
- `src/mrouteagent/changes.py`：`_git` :470 `subprocess.run` Windows 加 `creationflags=hidden_creationflags()`（POSIX 不传）。
- `src/mrouteagent/skills.py`：`git clone` :319 `subprocess.run` 同上。
- 测试：新 `tests/test_winproc.py`（monkeypatch 各模块 `IS_WINDOWS=True` + fake `asyncio.create_subprocess_exec`/`subprocess.run`，断言 `creationflags` 含 `CREATE_NO_WINDOW`、`_run`/`_register` 另含 `CREATE_NEW_PROCESS_GROUP`、不含 `DETACHED_PROCESS`；非 Windows 断言参数与改动前一致）；`winproc.hidden_creationflags` 的纯函数用例（`group` 两种、非 Windows 全 0）；现有 `tests/test_bgshell.py`（28 条）全绿。

### 票 02 — 合并轮内核（ADR 0138 §1–§5）

- `src/mrouteagent/tasks.py`：
  - 新增谓词 `_mergeable_session(session_id) -> bool`：取 session 行与 `settings.assistant_session_id`（`db.get_setting("assistant_session_id")`，`defaults.py:133`），四项谓词同时满足才 True。
  - 新增纯函数 `merge_texts(rows) -> str`：按 §2 格式拼合并块（含闭合标签中和：大小写不敏感 `re.sub(r"</queued-messages?>", …, text, flags=re.I)`）；单测可覆盖（新 `tests/test_merge_turn.py`）。
  - 新增 `TaskManager._merge_queued(session_id) -> None`：四项谓词 + 快照（`SELECT * FROM tasks WHERE session_id=? AND mode='chat' AND status='queued' ORDER BY rowid`）；队首 `compact` 或已带 `merged_from` → 只 `_settle(队首)`；1 条 → 只 `_settle`；≥2 条 → 主行 `update_task(instruction=merge_texts(rows), attachments=并集去重, meta=原键+merged_from)` 后逐条调用内部删行函数，最后 `_settle(主行)`。
  - 从 `withdraw`（:812-838）抽出 `_drop_queued(receipt, *, settle_next: bool) -> dict | None`（发布 `withdrawn`、`queue.remove`、清 `_session_of`/`_stream_text`/`_done`、`DELETE FROM tasks`，删行本身不碰附件；合并处先 link 主行再解除并入行引用）；`withdraw` 改为「先判 `meta.merged_from` → 返回 `None`；否则 `_drop_queued(receipt, settle_next=True)`」；`_merge_queued` 对并入行调 `_drop_queued(receipt, settle_next=False)`（不递归放行）。
  - `_settle_next_turn`（:1091-1098）改为：先 `_merge_queued(session_id)`，再按原逻辑 `SELECT id ... ORDER BY rowid LIMIT 1` `_settle`（合并后队首即主行）。
  - `start()`（:439-462）：在逐条 `_settle` 前，对「有待放行 queued `chat` 行的普通对话会话」（按 `session_id` 去重后逐个）先 `_merge_queued(session_id)`；再走原 `_settle` 循环与 `_pump`。
  - `interrupt`（:840-882）不改交换逻辑；已合并行作为普通 queued 行参与（`head["id"] == receipt` 分支不变）；被打断即整块取消（`_finish` 的 `cancelled` 路径已丢弃未读消息）。
  - `_finish`（:1880-1918）不改（合并轮的 `exchange`/模型调用自然只记主行）。
- 测试：新 `tests/test_merge_turn.py`（AC2-Q1..Q11 的核心；见 Testing Decisions）。

### 票 03 — `/skill` 装配与 `task.merged_from` 暴露（ADR 0138 §4/§6）

- `src/mrouteagent/agent.py`：`run` :1333-1339 的技能挂载段改为——`mode == "chat"` 且非 `computer_remote` 时：若 `task.meta.merged_from` 是非空列表，对每条 `entry["text"]` 调 `skills.attach(entry["text"], ...)`（同一 `session_options`/`system_off` 约束），收集 `blocks`/`used` 并集去重（按技能 `name` 去重）；有命中则把汇总的 `<requested_skills>` 块附在 `task["instruction"]`（合并块正文）末尾；`emit("skills_attached", …)` 列出全部命中技能（`skills_attached` 事件现有形状不变）。单条（无 `merged_from`）走现有路径不变。
- `src/mrouteagent/api.py`：`_decorate_task_view`（:2306-2325）加一段——`raw = meta.get("merged_from")`；`isinstance(raw, list)` 且每条是含 `index/id/caller/created_at/text` 的 dict 时 `task["merged_from"] = raw`，否则 `task["merged_from"] = []`。会话详情/任务详情/任务列表已走该函数，无需另改调用点。
- 测试：`tests/test_merge_turn.py` 补 AC2-Q14（FakeLLM 断言合并轮的 user 消息带 `<requested_skills>`、`skills_attached` 列全部；`instruction` 落库不含技能全文）；`tests/test_chat_agent.py` 现有 `/skill` 单条用例全绿；`tests/test_tasks_api.py`（或同等）断言任务详情含 `merged_from`（缺省 `[]`）。

### 票 04 — 前端（合并子行、排队文案、agent团队显隐；模型显示统一已落地，见 §8）

- `frontend/src/team.js`：
  - `teamOptions`（:20-27）加第三参 `showTeam = true`；为假返回 `[...(options || [])]`。
  - 新增 `hasUsableAgent(items)`（§7）。
  - `teamTaskMeta`（:253-262）模型字段已改用 `modelPath`（§8，已落地）。
  - 新增 `mergedEntries(task)`（§6；可放此文件或新 `merged.js`，不依赖 Vue）。
（已落地）`frontend/src/modelPath.js` 取代规格早前的 `modelSummary` 占位：（`modelPath`/`modelPathText`/`modelsLabel`，单测 `frontend/tests/modelPath.test.js` 5 条已过，含 `switches==1` 省略次数段）；`util.js::modelSwitchSummary` 折叠条同步改为 `开始 →（轮换 N 次）→ 最终`。
- `frontend/src/views/Chat.vue`：
  - `agentCandidates`/`agentsReady` 区（:838-866）改 `agentLoad = reactive({ seq: 0, cwd: '', status: 'loading' })`；`loadAgents` 按 §7 重写；`dialogAgentOptions`（:844）改 `teamOptions(agentOptions.value, t('chat.teamName'), showTeam.value)`；`showTeam` computed 按 fail-open 公式；`watch(showTeam)` 隐藏即重置（§7）。`:928`、`:1002`、`:1419` 等既有 `agentsReady` 调用点改为 `agentLoad.status` 判定。
  - 排队区（:3276-3284）：标题与输入占位符按 `waiting.length` 取两套文案；`interjectHint` 换新文案；静态合并提示 `v-if="waiting.length >= 2"`（P1，可同票落地）。
  - 信息行模型 `stat`（:3186、:3244）：已改 `modelPathText` 结果（`title` 完整序列 `all` 保留）。
  - 后台活动弹窗 `actModels`（:3766）：已改 `modelsLabel` 同格式。
- `frontend/src/components/ChatTurn.vue`：用户气泡（:45-49）改 `mergedEntries` 分支渲染（§6）。
- `frontend/src/turnBriefs.js`：`briefLine`（:55-70）的 models 摘要已改 `modelPath`（`TurnBrief.vue:76/:104` 渲染已调整；去掉罗列全部模型 + 单独轮换次数）。
- `frontend/src/views/TaskDetail.vue:219`、`TaskList.vue:240`：`join(' → ')` → `modelsLabel`（已落地）。
- `frontend/src/i18n.js`：zh/en 同步改 `waitingTitle`/`placeholderBusy`/`interjectHint`（n=1/n≥2 两套）；新增 `mergedSource.panel/schedule/delivery` 与来源徽标 title；`modelPath` 复用 `common.switches`（`轮换 {n} 次` / `{n} failovers`）已到位。
- 测试：`frontend/tests/team.test.js`（`teamOptions` 新签名、`hasUsableAgent`、`teamTaskMeta` 新形状、`mergedEntries` 校验与回退）、`frontend/tests/modelPath.test.js`（已过 5 条：单模型/多模型折叠/轮换 1 次省略次数段/显式 failover 优先/坏输入）；`Chat.vue` 模板 `@vue/compiler-sfc` 编译 0 错误。

### 票 05 — 回归、文档与端到端验收

- 回归：`~/mrouteagent/venv/bin/python -m pytest tests -q` 全量（基线约 1003 passed/3 skipped，以本轮实跑为准）；`cd frontend && npm test`（基线 205 pass）与 `npm run build`；`~/mrouteagent/venv/bin/python -m pytest desktop/tests -q` **单独跑**（记忆 #99）。
- 文档：`docs/pm/plan-MRouteAgent-queue-prompt-team.md` 与 brief 已在位；核对 `GLOSSARY.md` 5 词条与 ADR 0138 引用一致（架构师已写入，不改写）；README 不需改（无新用户可见设置/接口）。
- Windows 实机人工确认项登记进 QA 报告（AC1-W6）：桌面版或无控制台服务下跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不弹黑窗。
- QA 拆票与报告：按本规格票 01–05 拆 `.scratch/0137-queue-prompt-team/issues/NN-*.md`；逐票测试并给出含实际命令与输出的 PASS 报告（`docs/qa/test-report-*.md`、`stages/05-qa.md` 首行 `STATUS: PASS`）；通知安全工程师与对抗与风控复核。本阶段不部署、不提交 git。

## 验收标准（QA 逐条验证）

> 口径来源：方案 §9（AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC-G1..G2）+ ADR 0137/0138/0139。编号沿用方案，QA 照此逐条测。

**需求 1 · PowerShell 黑窗（ADR 0137）**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC1-W1 | Windows 分支下 `_run` 的 `creationflags` 含 `CREATE_NO_WINDOW` 与 `CREATE_NEW_PROCESS_GROUP`、不含 `DETACHED_PROCESS`（Linux monkeypatch + fake subprocess）。 |
| AC1-W2 | `bgshell._register` 同样断言（覆盖后台命令与 `.ps1` 的 `exec_run_then`）。 |
| AC1-W3 | `_version_of`、`wsl_available`、`kill_tree`、`computer_backends._execute/_capture/_opencode_executable`、`changes._git`、`skills` git clone 在 Windows 分支均带 `CREATE_NO_WINDOW`（`_execute`/`_capture` 不再传 `start_new_session`）。 |
| AC1-W4 | 非 Windows 分支调用参数与改动前完全一致；现有 `tests/test_bgshell.py` 全绿。 |
| AC1-W5 | 提示词文本与 `powershell` 工具 schema 无变化（相关测试不改）。 |
| AC1-W6（人工确认） | Windows 实机（桌面版或无控制台服务）跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不再弹黑窗；登记进交付说明与 QA 报告。 |

**需求 2 · 排队合并（ADR 0138）**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC2-Q1 | 运行中经 `send` 入队 3 条（panel×2、schedule×1）+ `deliver` 入队 1 条（delivery），当前轮不被打断；结束后只开一轮，user 消息为 `<queued-messages count="4">`，index=1..4、caller 与顺序一致、time 为各自入队时间、原文逐字（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀）。 |
| AC2-Q2 | 队列只有 1 条 → 原样成轮，不含 `<queued-messages>`；单条 `/skill` 行为不变。 |
| AC2-Q3 | 落库：只剩主行；其余行删除且各发一次 `withdrawn`；主行 `meta.merged_from` 含 4 条（含主行 index=1，各带 `index/id/caller/created_at/text`），`task.merged_from` 由 API 解析给出；`exchange` 只记 1 次；模型调用事件只在主行。 |
| AC2-Q4 | 合并轮运行中再发 2 条 → 下一批；结束后再合并为一条下一轮（不丢不重）。 |
| AC2-Q5 | 3 条各带附件（含重复图片 id）→ 合并轮 `attachments` 按序并集去重并挂到主行（`link_attachments`）；并入行附件引用被解除（`unlink_attachments`）但文件不删，`attachments.task_ids == [主行]`（主行可正常带图）；`tests/test_merge_turn.py` 直接断言。 |
| AC2-Q6 | 压缩轮在队首放行 → 压缩轮单独成轮；其结束后的放行点再合并排队 chat 消息。 |
| AC2-Q7 | 运行中 `interrupt` → 当前轮被取消，合并块第 1 条为插话消息，其余按序并入；压缩进行中插话仍 409。 |
| AC2-Q8 | 合并前 `withdraw` 删除该条且合并块不含它；已合并行（带 `merged_from`）`withdraw` 返回 `None`（API 409），不把合并文本回填输入框；`interrupt` 打到已合并行按队列一轮处理、打断即整块取消不拆回。 |
| AC2-Q9 | 四项谓词判定：`source=='chat'`、`team_id==''`、`ext_source==''`、非值守会话；团队/成员会话、接入会话（`integration_turns` 回执映射保持逐条）、值守会话（`hold()` 保持轮）不合并；task 追加消息（ADR 0126）与值守未处理队列现有测试全绿。 |
| AC2-Q10 | 重启：仍 queued 的普通对话 chat 行在 `start()` 启动放行点按规则合并（≥2 条合并、1 条不包裹；已带 `merged_from` 不二次包裹；只有 queued 没有 running 的会话也被覆盖）。 |
| AC2-Q11 | 原文含 `</queued-message>` / `</queued-messages>`（含大小写变体）→ 被中和为 `&lt;/…&gt;`；其余（`<div>`、`a > b`、`&`、代码块、换行、既有前缀）逐字保留；`merged_from[].text` 存未转义原文。 |
| AC2-Q12 | 排队区：合并前逐条显示可撤回/插话；合并后只剩主行在跑；n≥2 显示合并提示（P1），=1 不显示。 |
| AC2-Q13 | 历史渲染：合并轮用户气泡按 `merged_from` 渲染 N 条子行（来源徽标 + 本地时间 + 各自 Markdown）；DOM 中不出现 `<queued-message`、`caller="`；一条未闭合 ``` 不影响其它子行；`merged_from` 缺失回退渲染 `instruction` 不报错。 |
| AC2-Q14 | 合并轮中每条以已知 `/skill-name` 开头的原文都被挂载（并集去重），`<requested_skills>` 附合并块末尾，`skills_attached` 列全部；落库 `instruction` 与 `merged_from[].text` 不含技能全文；单条与远程（`computer_remote`）行为不变。 |
| AC2-Q15 | 长文本/长代码行/长模型名/长路径下，对话与群时间线无页面级横向滚动条（长代码只在 `<pre>` 内横滚）。 |
| AC2-Q16 | zh/en 的 `waitingTitle`、`placeholderBusy`、`interjectHint` 按 n=1/n≥2 与插话新语义更新并有断言。 |

**需求 3 · agent团队显隐（ADR 0139）**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC3-T1 | cwd `/agents` 成功返回且无 `ok=true`（空或全坏 YAML）→ 新建对话下拉无「👥 agent团队」；坏 YAML 候选仍按现状列出（原生 option，不额外标红）。 |
| AC3-T2 | cwd 有 ≥1 个 `ok=true` → 下拉首项「👥 agent团队」，其后通用 agent 与各候选。 |
| AC3-T3 | `/agents` 未返回或失败 → 仍显示（fail-open）。 |
| AC3-T4 | cwd 有↔无 切换 → 选项出现/消失且 `form.agent` 相应处理。 |
| AC3-T5 | 设置对话弹窗、agent 胶囊、`@` 补全不出现 agent团队。 |
| AC3-T6 | `npm test` 全绿（`teamOptions` 新签名、`hasUsableAgent`、坏数据不抛错）。 |
| AC3-T7 | fail-open 窗口选中 `__team__` 后结果 0 个 ok → 选项消失、重置通用 agent、不以 `team:true` 提交。 |
| AC3-T8 | A→B 快速切 cwd，A 慢响应晚到 → 丢弃，B 判定不受影响。 |
| AC3-T9 | 失败重试成功返回 0 个 ok → 隐藏并重置（与首次成功同口径）。 |
| AC3-T10 | 新建对话下拉仍是原生 `<select>`（不引入自定义菜单）；选项仅 `icon + label`。 |

**需求 4 · 模型切换显示统一（老板第 4 项）**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC4-B1（已过 5 条） | `frontend/tests/modelPath.test.js`：单模型原样显示（`{start,end,switches:0}`）；`switches==1` 只显示 `开始模型 → 最终模型`（省略次数段，老板 2026-12-27 口播补充）；`switches>=2` 显示 `开始模型 →（轮换 N 次）→ 最终模型`（switches 优先取 trace failover 次数，缺省取不同模型数-1）；空/坏输入返回 null；`title`（`all`）为完整序列；不改输入。 |
| AC4-B2（已落地） | 群时间线/成员会话信息行、接入会话查看器（TurnBrief）、任务列表、任务详情、对话活动详情、模型切换折叠条（`modelSwitchSummary`）、TUI `/activity` 模型行均按「开始模型 →（轮换 N 次）→ 最终模型」显示（单模型原样）；不再出现全部模型逗号/箭头拼接清单；单步逐条 `model_switch` 明细与会话信息去重清单不变。 |
| AC4-B3（已实测） | 群聊与成员会话多模型下 `.messages` `scrollWidth == clientWidth`（Chromium 实测 936/936）；无页面级横向滚动条；长模型名有换行兜底；`title` 可看全序列。 |
| AC4-B4（已实测） | 前端 `npm test` 全绿（216 passed，含 `modelPath.test.js` 5 条与 `queueCopy.test.js`）；`tests/test_activity.py`；改动 Vue 模板编译 0 错误；AC2-Q15 通用防回归仍成立。 |

**需求 5 · 群会话排到最前（追加 bug 修复，P0-6）**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC5-G1 | 群容器会话在有人发群消息、成员回复落群时间线时更新 `updated_at`（`db.py::add_team_message`），会话列表（按 `updated_at` 倒序）把该群会话排到最前；成员轮开始/结束/排队也经 `tasks.py::_publish` 的 `status` 分支更新群容器 `updated_at`。测试：`tests/test_team.py::test_team_activity_puts_the_group_first_in_the_session_list`。 |
| AC5-G2 | 旧库启动回填幂等：`db.py::_migrate` 对 `source='team'` 取最近 `team_messages.created_at` 与成员任务 `COALESCE(finished_at, started_at, created_at)` 最大值，`MAX(updated_at,…)` 不倒退；普通会话排序与成员会话不进列表的现状不变。测试：`tests/test_team.py::test_migration_bumps_stale_team_session_updated_at`。 |

**整体回归**

| 编号 | 验收标准（可验证） |
| --- | --- |
| AC-G1 | 后端 `pytest tests -q` 与 `pytest desktop/tests -q` 分两组全绿；前端 `npm test` 全绿、`npm run build` 成功；无新增依赖。 |
| AC-G2 | 术语（自动排队/排队消息来源/合并块/合并轮/可用自定义 agent）在 `GLOSSARY.md` 与 ADR 0138/0139 引用一致；ADR 0138 文首写明对 ADR 0013/0036 的修订关系；`docs/adr/0013`、`0036` 文首修订块在位。 |

## Testing Decisions

- **只测外部行为**：经 `TaskManager.send`/`deliver`/`withdraw`/`interrupt`/`cancel` 与 HTTP API 的状态码、响应 JSON、DB 行（`tasks.instruction/meta`）、SSE/事件（`withdrawn`、`skills_attached`、`status`）、FakeLLM 收到的 user 消息断言；不测私有函数内部结构（纯函数 `merge_texts`/`hidden_creationflags`/`hasUsableAgent`/`teamOptions`/`mergedEntries`/`modelPath*` 用单元测试锁定形状）。
- **测试接缝**：沿用 `tests/conftest.py` 的 `FakeLLM`/`add_model`/`sse` 夹具与 `TestClient(create_app(state))`（参照 `tests/test_sessions.py:759` 排队用例、`:1121` 压缩不插话用例、`tests/test_bgshell.py` 的 `deliver` 接线、`tests/test_team.py` 的团队不合并回归）；黑窗 flags 断言参照 `desktop/tests/test_desktop.py:256-273` 的 monkeypatch 范式。
- **测试文件**：
  - `tests/test_winproc.py`（新）：票 01 的 flags 矩阵 + 非 Windows 不变。
  - `tests/test_merge_turn.py`（新）：AC2-Q1..Q14 核心（4 来源合并、单条不包裹、落库与 `withdrawn`、附件并集、下一批、撤回/插话/停止、四项谓词排除、重启合并、闭合标签中和、`/skill` 并集、`task.merged_from`）。
  - `tests/test_chat_agent.py`/`tests/test_tasks_api.py`/`tests/test_sessions.py`/`tests/test_team.py`/`tests/test_bgshell.py`/`tests/test_integrations.py`/`tests/test_assistant*.py`：回归（单条 `/skill`、任务详情字段、压缩不插话、团队不合并、`deliver` 接线、接入回执映射、值守行为）。
  - 前端 `frontend/tests/team.test.js`、`frontend/tests/modelPath.test.js`（已过）、`mergedEntries` 用例；`npm run build`。
- **测试注意**：`tests` 与 `desktop/tests` 不可同一 pytest 进程（记忆 #99）；`pyproject.toml` 已设 `pythonpath=["src"]`，pytest 用 `~/mrouteagent/venv/bin/python -m pytest`（`python3` 无 pytest）；工作区有大量未提交改动（含并行任务的 `Chat.vue`/`style.css` 与本组 PM/UX 文档），**工程师实现前先确认分支口径、不要回退他人未提交改动**；编辑保持既有行尾风格（记忆 #10）。

## Further Notes

- **ADR 0138 相对方案字面的偏离（已按访谈定稿，本规格以 ADR 为准）**：①适用范围收窄为四项会话谓词（排除值守/接入会话）；②`start()` 启动恢复也是放行点；③转义定为「只中和闭合标签」；④`merged_from` 含主行共 N 条且 `_decorate_task_view` 暴露解析字段；⑤已合并行 `withdraw` 返回 `None`、`interrupt` 按队列一轮处理。方案 AC2-Q8/Q9/Q10/Q11/Q13 与 E1/E10 已按 ADR 口径回写（2026-12-27），QA 以本规格「验收标准」表为唯一拆票依据。
- **第 4 项（模型显示统一）不单独立 ADR**：显示口径与适用范围见 decision-log §7.5/§7.6 与本规格 §8/AC4-B1..B4；初版「加换行 + title」已由并行任务落盘（`Chat.vue:3186/:3244`、`style.css:1473`）；最终形态按 decision-log §7.6/§7.7 以 `modelPath*` 统一各处显示（含折叠条与 TUI；轮换 1 次省略次数段），`npm test` 216 passed（`modelPath.test.js` 5 条）、Chromium `scrollWidth == clientWidth` 936/936。
- **Windows 实机黑窗效果**不在本环境（WSL）内验证，列 AC1-W6 人工确认项，交付说明与 QA 报告登记。
- 本轮不提交 git、不发布 Release（由老板另行决定）；部署按 `~/mrouteagent/deploy.sh` 既有流程另行执行。
