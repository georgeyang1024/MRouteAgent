# 发布记录：MRouteAgent v0.7.1（Windows 无黑窗 / 排队消息合并为一条发给 LLM /「agent团队」按可用自定义 agent 显隐 / 模型切换显示统一 / 群会话排序修复）

- 日期：2026-12-27 · 记录人：产品经理
- 分支/基线：新分支 `feat/queue-prompt-team`（基于 `48655c6`，V0.7.0 之后）；本轮改动已提交并推送该分支
- 发布状态：**已部署**（2026-12-27，`deploy.sh` 安装 0.7.1 并重启 8731 服务）；**未打 tag / 未建 GitHub Release / 未构建发布资产**
- 版本号：**0.7.1**（已改 `pyproject.toml`、`desktop/pyproject.toml`、`src/mrouteagent/__init__.py`、`README.md` / `README.zh-CN.md` 标题；`frontend/package.json` 按既有约定不跟随）
- 对应验收：`docs/releases/acceptance-MRouteAgent-queue-prompt-team.md`（产品验收 PASS）；QA PASS（规格 0137 票 01–05）；安全 PASS（含复检二）；架构复检 PASS（含复检二）
- 需求/方案：`docs/briefs/MRouteAgent-queue-prompt-team-brief.md`、`docs/pm/plan-MRouteAgent-queue-prompt-team.md`、`docs/pm/decision-log.md` §7.0–§8、原型 `docs/pm/prototype-queue-prompt-team.html`
- ADR：`docs/adr/0137-Windows子进程不弹黑窗.md`、`docs/adr/0138-排队消息合并为一条发给LLM.md`、`docs/adr/0139-agent团队按可用自定义agent显隐.md`（`0013`/`0036` 文首修订块）
- 规格：`docs/specs/0137-queue-prompt-team.md`（票 01–05）

## 一、变更内容

### 1. Windows 子进程不弹黑窗（ADR 0137）
- 新 `src/mrouteagent/winproc.py::hidden_creationflags(group=False)`（`getattr` 取 `CREATE_NO_WINDOW` / 可选 `CREATE_NEW_PROCESS_GROUP`；不含 `DETACHED_PROCESS`；不判平台；非 Windows 返回 0）。
- 8 处启动点接入：`tools/shell.py::_run`（`group=True`）、`tools/bgshell.py::_register`（`group=True`）、`tools/shell.py::_version_of`、`wsl_available`、`kill_tree`、`computer_backends.py::_execute`/`_capture`（Windows 用 `creationflags` 取代 `start_new_session=True`）/`_opencode_executable`、`changes.py::_git`、`skills.py` 的 `git clone`。POSIX 参数与行为不变；提示词与 `powershell` 工具 schema 不改；`modelimport/homes.py` 与桌面启动器（ADR 0065）不动。

### 2. 排队消息合并为一条发给 LLM（ADR 0138，修订 ADR 0013/0036）
- 普通发送（人发 `panel`、定时任务 `schedule`、`exec_run_then` 回送 `delivery`）在会话忙时继续自动排队、不打断；普通对话（四项谓词：`source=='chat'`、`team_id==''`、`ext_source==''`、非值守 `assistant_session_id`）当前轮结束后的放行点（`_settle_next_turn` + `start()` 启动恢复）把当时全部 queued `chat` 行按发送顺序收拢为一条 `<queued-messages>` 合并块、只开一轮；队首为主行（复用 receipt），其余并入后删除（发 `withdrawn`；附件并集先 `link_attachments` 到主行、再对被删行 `unlink_attachments`，文件不删）；`meta.merged_from` 含主行共 N 条并由 `_decorate_task_view` 暴露 `task.merged_from`。
- 单条原样成轮不包裹；压缩轮永不参与合并；已合并行不可变、`withdraw` 返回 `None`、`interrupt` 按队列一轮处理；闭合标签只中和大小写不敏感的 `</queued-message>`/`</queued-messages>`，其余逐字保留；`/skill` 在 `Agent.run` 装配层按条命中并集去重挂载；团队/成员会话、接入会话、值守会话、task 追加消息、值守未处理队列不合并。
- 前端：合并子行按 `merged_from` 渲染（来源徽标 + 本地时间 + 各自 `MarkdownView`），`mergedEntries` 校验与回退；排队区 n=1/n≥2 两套文案与合并提示（`waitingTitleMerged`/`placeholderBusyMerged`/`waitingMergeHint`/`mergedSource.*`），`interjectHint` 对齐插话语义。

### 3. 「agent团队」按可用自定义 agent 显隐（ADR 0139）
- `frontend/src/team.js::hasUsableAgent(items)`（`/agents` 返回至少一条 `ok===true`；坏 YAML 不计入；与 `agents.available` 同口径）+ `teamOptions(options, label, showTeam=true)`；`Chat.vue` 的 `agentLoad{seq,cwd,status}`、`loadAgents` 序号/cwd 防竞态、`showTeam` fail-open、隐藏即重置 `__team__`→通用 agent、`createSession` 守卫。只影响新建对话弹窗（保持原生 `<select>`）；设置对话弹窗、胶囊、`@` 补全不变；不改后端建群逻辑。

### 4. 模型切换显示统一（decision-log §7.5/§7.6/§7.7）
- 新 `frontend/src/modelPath.js`（`modelPath`/`modelPathText`/`modelsLabel`）：开始模型 →（轮换 N 次）→ 最终模型；**轮换 1 次只显示 `开始模型 → 最终模型`**（不写次数）；≥2 次才显示「轮换 N 次」；单模型原样；`title` 完整序列；轮换次数优先取 trace failover 次数，缺省取不同模型数减 1。
- 应用于：群时间线/成员会话信息行（`team.js::teamTaskMeta`，并保留 `.team-meta .stat.model` 换行兜底）、接入会话查看器（`turnBriefs.js`/`TurnBrief.vue`）、任务列表 `TaskList`、任务详情 `TaskDetail`、对话活动详情、模型切换折叠条 `util.js::modelSwitchSummary`、TUI `/activity` 模型行。会话信息去重清单与单步 `model_switch` 明细不变。

### 5. 群会话在会话列表排不到最前（追加 bug 修复，P0-6）
- `db.py::add_team_message` 写群消息后更新群容器 `sessions.updated_at`；`tasks.py::_publish` 的 `status` 分支对 `team_id` 会话同步更新群容器 `updated_at`（成员开始/结束/排队都顶到前面）；`db.py::_migrate` 启动幂等回填（最近群消息时间与成员任务时间最大值，`MAX(updated_at,…)` 不回退）。

### 6. 文档与术语
- `GLOSSARY.md`「排队与对话」新增 5 词条（自动排队、排队消息来源、合并块、合并轮、可用自定义 agent）；ADR 0013/0036 文首修订块；规格/方案/brief/decision-log 同步（含 UX 评审采纳项与追加口径）。

## 二、产物路径与校验值

| 产物 | 路径 | 大小 | sha256 |
| --- | --- | --- | --- |
| 前端构建 JS | `src/mrouteagent/static/assets/index-DtRlQ1LM.js` | 747,974 B | `5f1eb955b7d1499bf1143dac53a26ee1e3f44e829077f35314f8c1c9652db81b` |
| 前端构建 CSS | `src/mrouteagent/static/assets/index-bWOsgxb-.css` | 105,611 B | `bb83b78df88fb34f1a373f7af916effc651f5a38e69ed10bb612431ce18f746d` |
| 前端终端 JS/CSS | `src/mrouteagent/static/assets/Terminal-DQjAmHaG.js`、`Terminal-DQnG6-hG.css` | — | （本构建同产） |
| 后端改动 | `src/mrouteagent/winproc.py`（新）、`tasks.py`、`skills.py`、`agent.py`、`api.py`、`db.py`、`tools/shell.py`、`tools/bgshell.py`、`computer_backends.py`、`changes.py` | — | 工作区未提交；无打包资产 |
| 前端改动 | `frontend/src/modelPath.js`（新）、`team.js`、`views/Chat.vue`、`components/ChatTurn.vue`、`components/TurnBrief.vue`、`turnBriefs.js`、`util.js`、`i18n.js`、`style.css`、`views/TaskList.vue`、`views/TaskDetail.vue`、`tui/mrouteagent_tui/view.py` | — | 同上 |
| 测试 | `tests/test_winproc.py`（16）、`tests/test_merge_turn.py`（17）、`tests/test_team.py`（+2）、`tests/test_sessions.py`（6 条旧断言更新）、`tests/test_computer_backends.py`（环境隔离）；`frontend/tests/modelPath.test.js`（5）、`queueCopy.test.js`、`team.test.js` 等 | — | 随工作区 |
| 验收/阶段 | `docs/releases/acceptance-MRouteAgent-queue-prompt-team.md`、`stages/08-acceptance.md`、`stages/09-release.md`、`stages/04..07-*.md` | — | — |

> 前端静态资源与后端改动均已部署到运行中的 8731 服务（0.7.1，2026-12-27 部署并重启）；线上库已执行群会话 `updated_at` 回填。

## 三、验证证据（实跑）

- QA 复检：`pytest tests -q` → **1134 passed, 3 skipped**（554.89s）；`pytest desktop/tests -q` → **62 passed**；`cd frontend && npm test` → **216 passed**；`npm run build` 成功（`index-DtRlQ1LM.js`）；4 个改动 Vue 模板编译 0 错误；Chromium 无头实测群聊 `.messages` 936/936 无横向滚动条。
- 工程师（票 01–03）：`test_winproc.py` 16 条、`test_merge_turn.py` 17 条、`test_sessions.py` 47 passed、`test_computer_backends.py` 18 passed、关键子集 350 passed/1 skipped。
- 安全复检（含复检二）：`test_winproc.py`+`test_merge_turn.py` 33 passed、`test_team.py`+`test_sessions.py` 107 passed；无 XSS/注入/密钥/依赖新增面；3 条低危/信息项不阻塞。
- 架构复检（含复检二）：ADR 0137/0138/0139 逐条符合；1 条次要（规格 AC4-B1/B4 旧数字）已验收前更正；4 条建议不阻塞。
- 线上回填实测：`/api/sessions?source=team` 第一条为「调整功能」（`updated_at` 已顶到最新）。

## 四、遗留与待人工确认（如实带入）

1. **AC1-W6（人工确认）**：Windows 实机（桌面版或无控制台服务）下跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不再弹黑窗——本环境 WSL 不可验证，需实机确认。
2. **部署**：2026-12-27 已 `deploy.sh` 部署 0.7.1（后端 + 前端静态）并重启 8731，部署前备份 `~/.mrouteagent/data.db.before-upgrade-20261227-*`。
3. **git / tag / Release**：已提交并推送到新分支 `feat/queue-prompt-team`；**未打 tag、未发 GitHub Release、未构建四资产**（如需发 V0.7.1 按 V0.7.0 流程另发：合入 main 后打附注 tag + 构建四资产）。
4. **安全/架构非阻塞项**：`body.caller` 未校验枚举/长度（建议 `[A-Za-z0-9:_-]{0,64}` 白名单）、合并块无条数/字节上限（超限机制兜底）、`_publish` 每事件 `team_id` 查询可缓存、`skills.py:324` 用 `sys.platform` 与模块 `IS_WINDOWS` 的一致性。
5. `npm run build` 需工作区具备 Linux 版 rollup/esbuild 包（本轮已在 `frontend/node_modules` 补齐；干净环境沿用 `~/mrouteagent/src` 构建方式）。

## 五、结论

验收 PASS、三路检查 PASS（含复检二），产物与校验值如上。**当前状态：已验收、已部署 0.7.1、已推送新分支 `feat/queue-prompt-team`；未打 tag、未发 GitHub Release。**
