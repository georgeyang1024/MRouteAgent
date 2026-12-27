STATUS: DONE

本轮实现：三项功能调整（Windows 黑窗消除 / 排队消息合并为一条发给 LLM /「agent团队」按可用自定义 agent 显隐）+ 第 4 项模型切换显示统一与横向滚动条修复（2026-12-27）。工作区未提交 git。

## 对照文档
- 架构决策：`docs/adr/0137-Windows子进程不弹黑窗.md`、`docs/adr/0138-排队消息合并为一条发给LLM.md`、`docs/adr/0139-agent团队按可用自定义agent显隐.md`（ADR 0013/0036 已加修订块）
- 规格：`docs/specs/0137-queue-prompt-team.md`（票 01–05、AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC-G1..G2）
- 方案/决策：`docs/pm/plan-MRouteAgent-queue-prompt-team.md`、`docs/pm/decision-log.md` §七（含 §7.6 模型显示口径）
- 需求：`docs/briefs/MRouteAgent-queue-prompt-team-brief.md`；UX 评审：`docs/ux/ux-review-MRouteAgent.md`

## 代码改动
### 票 01 · Windows 黑窗（ADR 0137）
- `src/mrouteagent/winproc.py`（新）：纯函数 `hidden_creationflags(group=False)`（全 `getattr`、不含 `DETACHED_PROCESS`）。
- 8 处启动点接入：`tools/shell.py::_run`（group=True）、`tools/bgshell.py::_register`（group=True）、`tools/shell.py::_version_of`、`wsl_available`、`kill_tree`、`computer_backends.py::_execute/_capture/_opencode_executable`、`changes.py::_git`、`skills.py` git clone。

### 票 02/03 · 合并轮内核、/skill 与 API（ADR 0138）
- `src/mrouteagent/tasks.py`：`merge_texts`（`<queued-messages>` 合并块、只中和大小写不敏感闭合标签）、`_merged_from_of`、`_mergeable_session`（四项会话谓词）、`_merge_queued`（瞬时快照、compact/已合并行让路、≥2 条才合并、附件并集去重 + `link_attachments`/`unlink_attachments`）、`_drop_queued` + `withdraw`（已合并行返回 `None`）、`_settle_next_turn` 先收拢再放行、`start()` 启动恢复放行点合并。
- `src/mrouteagent/skills.py`：`_skill_pool`/`_requested_skills_wrap` 复用 + `attach_merged`（按条命中、并集去重、单块后缀）；`agent.py::run` 合并轮走 `attach_merged`。
- `src/mrouteagent/api.py::_decorate_task_view`：解析 `meta.merged_from` → `task["merged_from"]`（缺省 `[]`，坏数据容忍）。

### 票 04 · 前端（ADR 0138/0139，2026-12-27 续班完成）
- `frontend/src/team.js`：`teamOptions(options, label, showTeam = true)`；新增 `hasUsableAgent(items)`、`mergedEntries(task)`（校验 `{index,id,caller,created_at,text}`，坏数据整体返回 `null`，按 index 升序）。
- `frontend/src/views/Chat.vue`：`agentLoad = reactive({ seq, cwd, status })`；`loadAgents(cwd)` 带 seq/cwd 防竞态、切目录清旧候选并置 loading、失败置 error；`showTeam` fail-open 公式；`watch(showTeam)` 隐藏即重置 `__team__` → 通用 agent；`createSession` 仅在 `showTeam` 为真时按 team 提交；排队区标题/占位符按 `waiting.length` 取 n=1 / n≥2 两套文案，n≥2 显示合并提示。
- `frontend/src/components/ChatTurn.vue`：用户气泡按 `mergedEntries(task)` 渲染 N 条子行（来源徽标 `panel/schedule/delivery` + 本地时间 `fmtStamp(created_at)` + 各自 `MarkdownView`），缺失/坏数据回退 `turnText`。
- `frontend/src/i18n.js`（zh/en）：`waitingTitleMerged`、`placeholderBusyMerged`、`waitingMergeHint`、新 `interjectHint`、`mergedSource.{panel,schedule,delivery}`。
- `frontend/src/style.css`：`.merged-item/.merged-head/.merged-source/.merged-time`；`.team-meta .stat.model` 允许换行（防横向滚动条）。

### 第 4 项 · 模型切换显示口径 + 横向滚动条（2026-12-27）
- `frontend/src/modelPath.js`（新）：`modelPath` / `modelPathText` / `modelsLabel` —— 单模型原样；轮换 1 次只显示「开始 → 最终」；轮换 ≥2 次显示「开始 → 轮换 N 次 → 最终」；次数优先取 trace failover 数，缺省取模型数减 1。
- 应用：`team.js::teamTaskMeta`（群/成员时间线信息行）、`turnBriefs.js` + `TurnBrief.vue`、`TaskList.vue`、`TaskDetail.vue`、`Chat.vue` 活动详情、`util.js::modelSwitchSummary`（`modelSwitchCount`，≥2 次才写次数）、`tui/mrouteagent_tui/view.py::activity_detail`。

### 测试
- 新增 `tests/test_winproc.py`（16 条）、`tests/test_merge_turn.py`（17 条）；更新 `tests/test_sessions.py` 6 条旧排队/插话断言；`tests/test_computer_backends.py` 的 `stub_env` PATH 收紧（环境基线）；`tests/test_activity.py` 模型显示断言。
- 前端测试：新增 `frontend/tests/modelPath.test.js`（5 条）、`frontend/tests/util.test.js`（3 条）、`frontend/tests/queueCopy.test.js`（1 条）；更新 `team.test.js`、`turnBriefs.test.js`。`util.js` 的每秒 `setInterval` 加 `unref`，node 测试导入不再挂住进程。
- 工作区 `frontend/node_modules` 补齐 Linux 版 `@rollup/rollup-linux-x64-gnu` 与 `@esbuild/linux-x64`（从 `~/mrouteagent/src/frontend/node_modules` 复制，版本一致），`npm run build` 在工作区可直接跑通。

## 自测命令与实际结果
- 全量后端：`~/mrouteagent/venv/bin/python -m pytest tests -q` → **1134 passed, 3 skipped in 554.89s**
- 桌面端（单独跑）：`~/mrouteagent/venv/bin/python -m pytest desktop/tests -q` → **62 passed in 4.93s**
- 关键子集：`pytest tests/test_merge_turn.py tests/test_winproc.py tests/test_sessions.py tests/test_team.py tests/test_activity.py -q` → **146 passed, 1 skipped in 125.87s**
- 前端：`cd frontend && npm test` → **216 passed**；`cd frontend && npm run build` → 成功（`index-DtRlQ1LM.js`）
- 模板编译：`Chat.vue`、`ChatTurn.vue`、`TaskList.vue`、`TaskDetail.vue`、`TurnBrief.vue` `@vue/compiler-sfc` 0 错误
- 浏览器实测（Chromium 无头，服务 8731）：群聊页 `.messages` `scrollWidth == clientWidth`（936/936），模型信息行显示 `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free → 轮换 4 次 → lm-studio/muse-glimmer-1.5-30b-ud`；新建对话弹窗原生 select 首项为「👥 agent团队」（本机有系统自定义 agent）
- 静态资源已同步到运行服务的 `site-packages/mrouteagent/static`（`index-DtRlQ1LM.js`，仅前端、未重启，未部署后端改动）

## 追加修复：群会话在会话列表排不到最前（2026-12-27）
- 根因：列表按 `sessions.updated_at` 倒序（`api.py` `/api/sessions`、前端 `mergeSessions`），群容器 `source='team'` 的 `updated_at` 只在建群时写入，群内新消息与成员轮状态都不更新它。
- 修复：`db.add_team_message` 写入群消息后同时 `UPDATE sessions SET updated_at=now`；`tasks.py::_publish` 的 `status` 分支若任务所在会话有 `team_id`，同时 bump 群容器；`db._migrate` 启动时对 `source='team'` 按最近 `team_messages.created_at` 与成员任务 `COALESCE(finished_at, started_at, created_at)` 取 MAX 回填（幂等，旧库无 `tasks` 表时跳过该子查询）。
- 测试：`tests/test_team.py::test_team_activity_puts_the_group_first_in_the_session_list`、`test_migration_bumps_stale_team_session_updated_at`；`pytest tests/test_team.py tests/test_sessions.py -q` → 107 passed。
- 线上 DB 已用同一条回填 SQL 把「调整功能」`s_dc0a53e8571de223` 的 `updated_at` 更新到最近活动（接口 `/api/sessions?source=team` 已排第一）；后端新代码需下次重启/部署才对后续群活动生效。

## 已知边界 / 未完成
- Windows 实机黑窗弹窗（AC1-W6）无法在 WSL 验证，须人工确认。
- 后端改动未部署（仅前端静态已同步）；未 git 提交；工作区含前序未提交改动（@ 点名等），未回退。
