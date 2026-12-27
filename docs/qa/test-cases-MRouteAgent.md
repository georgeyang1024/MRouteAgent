# 测试用例：Windows 无黑窗 + 排队消息合并 + agent团队显隐 + 模型切换显示统一

项目代号：MRouteAgent · 规格 0137 / ADR 0137 / 0138 / 0139 · 日期 2026-12-27
拆票：`.scratch/0137-queue-prompt-team/issues/01..05-*.md`（to-tickets，5 张 tracer-bullet 垂直切片）
验收口径：`docs/specs/0137-queue-prompt-team.md` §验收标准（AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC-G1..G2）+ 老板追加「轮换 1 次只显示开始 → 最终，≥2 次显示轮换 N 次」口径。
测试命令约定（README §Testing）：`~/mrouteagent/venv/bin/python -m pytest tests -q`、`cd frontend && npm test`、`cd frontend && npm run build`、`~/mrouteagent/venv/bin/python -m pytest desktop/tests -q`（desktop 单独跑）。

说明：下表把每条用例映射到实际测试函数/断言与票号、验收标准；覆盖正向、边界、异常与回归。

---

## TC-137-01 Windows 隐藏窗口标志纯函数与 8 处启动点（票 01 · AC1-W1..W5）

- **前置条件**：Linux（WSL）环境，monkeypatch 各模块 `IS_WINDOWS=True` 与 `subprocess.CREATE_NO_WINDOW`/`CREATE_NEW_PROCESS_GROUP`，fake `asyncio.create_subprocess_exec`/`subprocess.run`。
- **步骤 1（正向/纯函数）**：调用 `winproc.hidden_creationflags()` 与 `hidden_creationflags(group=True)`；再 monkeypatch 去掉 `subprocess` 常量重测。
- **预期**：默认含 `CREATE_NO_WINDOW`、不含 `CREATE_NEW_PROCESS_GROUP`/`DETACHED_PROCESS`；`group=True` 另含 `CREATE_NEW_PROCESS_GROUP`；常量缺失返回 0。
- **对应**：`tests/test_winproc.py`；票 01；AC1-W1。
- **步骤 2（正向/异步启动点）**：以 `IS_WINDOWS=True` 分别触发 `shell._run`、`bgshell._register`（含 `.ps1` 分支）、`computer_backends._execute`、`_capture`，断言 `creationflags` 与 `start_new_session` 参数。
- **预期**：`_run`/`_register` 的 flags 含 `CREATE_NO_WINDOW` + `CREATE_NEW_PROCESS_GROUP`，不含 `DETACHED_PROCESS`；`_execute`/`_capture` 带 `CREATE_NO_WINDOW` 且不再传 `start_new_session`。
- **对应**：`tests/test_winproc.py`；票 01；AC1-W1/AC1-W2/AC1-W3。
- **步骤 3（正向/同步启动点）**：触发 `shell._version_of`、`wsl_available`、`kill_tree`、`computer_backends._opencode_executable`、`changes._git`、`skills.install_system_skill` 的 git clone，断言 `creationflags`。
- **预期**：均含 `CREATE_NO_WINDOW`、不含 `DETACHED_PROCESS`。
- **对应**：`tests/test_winproc.py`；票 01；AC1-W3。
- **步骤 4（边界/回归/非 Windows）**：`IS_WINDOWS=False` 时重跑上述启动点，并运行 `tests/test_bgshell.py` 与提示词/schema 检查。
- **预期**：非 Windows 参数与改动前一致（异步 `start_new_session=True`、同步无 `creationflags`）；`test_bgshell.py` 全绿；`DEFAULT_SYSTEM_PROMPT`/`shell_notes()` 与 `powershell` 工具 schema 无变化。
- **对应**：`tests/test_winproc.py`、`tests/test_bgshell.py`、`tests/test_serve_server.py`；票 01；AC1-W4/AC1-W5。
- **步骤 5（人工确认项）**：Windows 桌面版或无控制台服务下执行 `powershell` 工具、后台 `.ps1`、`exec_run_then`。
- **预期**：均不弹黑窗；WSL 本环境无法执行，登记为人工确认项。
- **对应**：QA 报告遗留风险；票 01/05；AC1-W6。

## TC-137-02 合并轮内核与来源、顺序、附件、统计（票 02 · AC2-Q1..Q6/Q11）

- **前置条件**：`Database` + `FakeLLM` + `TaskManager`；普通会话 `source='chat'`、`team_id=''`、`ext_source=''`、非值守会话。
- **步骤 1（正向/四来源合并）**：长 `SLOW` 轮运行中，经 `send`（panel×2）、`scheduler`/`deliver`（schedule、delivery）入队 4 条；等待当前轮结束，断言 LLM 收到的 user 消息与 DB 行。
- **预期**：当前轮不打断；结束后只开一轮，user 消息为 `<queued-messages count="4">`、`index=1..4`、`caller` 与顺序一致、`time` 为各自入队本地时间、原文（含 `[定时任务 id]`、`[程序运行完成 id]` 前缀）逐字保留。
- **对应**：`tests/test_merge_turn.py::test_waiting_messages_from_every_source_are_folded_into_one_turn`；票 02；AC2-Q1。
- **步骤 2（边界/单条）**：队列仅 1 条时待放行。
- **预期**：原样成轮，不含 `<queued-messages>`，无 `meta.merged_from`。
- **对应**：`tests/test_merge_turn.py::test_a_single_waiting_message_runs_exactly_as_typed`；票 02；AC2-Q2。
- **步骤 3（正向/落库与统计）**：四来源合并结束后查 tasks 行、事件、`exchange`、模型调用事件、API `task.merged_from`。
- **预期**：只剩主行，并入行各发一次 `withdrawn`；`meta.merged_from` 含主行共 4 条且 5 键齐全；`exchange == 1`，模型调用事件只在主行；接口 `task.merged_from` 与之一致、普通轮为 `[]`。
- **对应**：`tests/test_merge_turn.py::test_waiting_messages_from_every_source_are_folded_into_one_turn`；票 02/03；AC2-Q3。
- **步骤 4（正向/下一批）**：合并轮运行中再发 2 条，等该轮结束。
- **预期**：新消息不进本轮，结束后作为下一批合并为一条下一轮，不丢不重。
- **对应**：`tests/test_merge_turn.py::test_messages_sent_while_the_merged_turn_runs_form_the_next_batch`；票 02；AC2-Q4。
- **步骤 5（正向/附件）**：3 条各带附件（含重复图片 id）并合并。
- **预期**：主行 `attachments` 按序并集去重，`link_attachments` 归主行、被删行 `unlink_attachments` 不删文件；合并轮正常带图发出。
- **对应**：`tests/test_merge_turn.py::test_attachments_of_merged_messages_are_a_union_without_duplicates`；票 02；AC2-Q5。
- **步骤 6（正向/压缩轮）**：队首为 `compact` 时放行。
- **预期**：压缩轮单独成轮不参与合并；其后放行点再合并排队 `chat` 消息。
- **对应**：`tests/test_merge_turn.py::test_a_compaction_at_the_head_runs_alone_and_the_chat_messages_merge_afterwards`；票 02；AC2-Q6。
- **步骤 7（异常/闭合标签注入）**：原文含 `</queued-message>`、`</QUEUED-MESSAGES>`、`<div>`、`a > b`、`&`、代码块、换行。
- **预期**：仅大小写不敏感的闭合标签被中和为 `&lt;/…&gt;`，其余逐字保留；`merged_from[].text` 存未转义原文。
- **对应**：`tests/test_merge_turn.py::test_the_merged_block_keeps_every_message_verbatim_and_only_neutralises_closing_tags`；票 02；AC2-Q11。

## TC-137-03 撤回、插话、停止、谓词排除与重启（票 02 · AC2-Q7..Q10）

- **前置条件**：同 TC-137-02；另可构造团队/成员/接入/值守会话与 `TestClient`。
- **步骤 1（正向/插话）**：运行中 `send(..., interrupt=True)` 或 `interrupt(receipt)`，观测合并块与当前轮状态。
- **预期**：当前轮被取消，插话消息为合并块 `index=1`，其余同时排队消息按序并入；压缩进行中插话仍 `TurnNotInterruptible`/409。
- **对应**：`tests/test_sessions.py`（6 条按 ADR 0138 更新断言）、`tests/test_merge_turn.py`；票 02；AC2-Q7。
- **步骤 2（正向/撤回与不可撤回）**：合并前 `withdraw` 某条；合并形成后对主行 `withdraw()` 及 API `DELETE /api/tasks/{id}`；再对新到消息触发放行点。
- **预期**：合并前撤回不入块；已合并行 `withdraw()` 返回 `None`、API 409，不回填输入框；已合并行不可变、不二次包裹。
- **对应**：`tests/test_merge_turn.py::test_a_message_taken_back_before_the_merge_is_not_in_the_block`、`::test_a_merged_row_cannot_be_taken_back_and_the_next_turn_is_not_merged_again`、`::test_taking_back_a_merged_row_over_the_api_is_a_conflict`；票 02；AC2-Q8。
- **步骤 3（边界/四项谓词）**：分别用 `source='team'`、团队成员 `team_id` 非空、接入 `ext_source` 非空、值守 `assistant_session_id` 会话排队 2 条后放行。
- **预期**：均逐条成轮不合并；`tests/test_integrations.py`、`tests/test_assistant.py`、`tests/test_team.py` 回归全绿。
- **对应**：`tests/test_merge_turn.py::test_an_assistant_session_does_not_merge` 等 4 条；票 02；AC2-Q9。
- **步骤 4（正向/重启放行）**：停服务后重启，验证只有 queued 无 running 的普通会话、单条、已带 `merged_from` 的三种情形。
- **预期**：≥2 条在 `start()` 合并、1 条不包裹、已合并行不二次包裹；团队容器重启不合并。
- **对应**：`tests/test_merge_turn.py::test_a_restart_merges_rows_left_queued_without_a_running_turn`、`::test_a_merged_row_left_queued_is_not_wrapped_again_on_a_restart`、`::test_a_team_container_session_does_not_merge_on_a_restart`；票 02；AC2-Q10。

## TC-137-04 /skill 装配与 merged_from 暴露（票 03 · AC2-Q14）

- **前置条件**：项目目录含两个 `SKILL.md`，`FakeLLM` 捕获 user 消息与 `skills_attached` 事件。
- **步骤 1（正向/并集挂载）**：合并轮中两条原文分别以 `/skill-a`、`/skill-b` 开头（另含重复 `/skill-a`）；运行合并轮。
- **预期**：`<requested_skills>` 附在合并块末尾且每技能仅一次、`skills_attached` 列出全部命中；落库 `instruction` 与 `merged_from[].text` 不含技能全文。
- **对应**：`tests/test_merge_turn.py::test_skills_named_in_merged_messages_are_all_attached_once`、`::test_a_merged_turn_without_a_named_skill_attaches_nothing`；票 03；AC2-Q14。
- **步骤 2（回归/单条与远程）**：单条 `/skill` 与 `computer_remote` 场景运行。
- **预期**：单条行为不变、远程不挂载技能。
- **对应**：`tests/test_chat_agent.py`、`tests/test_tasks_remote.py`；票 03；AC2-Q14。

## TC-137-05 前端合并子行、排队区、文案与长文本防溢出（票 04 · AC2-Q12/Q13/Q15/Q16）

- **前置条件**：`frontend/` 下 Node 22；`mergedEntries`、`i18n.js`、`ChatTurn.vue`、`Chat.vue`、`style.css` 可读。
- **步骤 1（纯函数/正反）**：`node` 调 `mergedEntries(task)`：升序排序、缺字段/坏数据返回 `null`；`ChatTurn.vue` 按 N 条子行渲染并回退。
- **预期**：每条子行带来源徽标（`panel`→人发、`schedule`→定时任务、`delivery`→程序回送，未知显示原值）+ 本地时间 + 各自 `MarkdownView`；DOM 无 `<queued-message` / `caller="`；未闭合 ``` 不吞其它条；坏数据回退渲染 `instruction` 不报错。
- **对应**：`frontend/tests/team.test.js`、代码证据 `ChatTurn.vue:45/57-60`；票 04；AC2-Q13。
- **步骤 2（排队区与文案）**：`waiting.length` 为 1 与 ≥2 两种状态，检查标题、占位符、插话提示、合并提示；zh/en 双语断言。
- **预期**：n=1 用 `waitingTitle`/`placeholderBusy` 且不显示合并提示；n≥2 用 `waitingTitleMerged`/`placeholderBusyMerged` 并显示 `waitingMergeHint`；`interjectHint` 为新合并块语义；`mergedSource.*` 双语齐备。
- **对应**：`frontend/tests/queueCopy.test.js`、`Chat.vue:2033/3304-3305`；票 04；AC2-Q12/AC2-Q16。
- **步骤 3（边界/横向滚动条）**：长文本、长代码行、长模型名、长路径下观察页面与 `.messages`。
- **预期**：仅长代码在 `<pre>` 内横滚，无页面级横向滚动条（Chromium 936/936）。
- **对应**：`frontend/src/style.css`、`frontend/src/style.css` 中 `.team-meta .stat.model` 与 `.merged-item`；票 04；AC2-Q15。

## TC-137-06 agent团队显隐、竞态与原生 select（票 04 · AC3-T1..T10）

- **前置条件**：`team.js`、`Chat.vue`、`i18n.js`；可构造 `/agents` 返回数组。
- **步骤 1（正向/判定口径）**：`hasUsableAgent` 对空、全坏 YAML、含 `ok=true`、null/坏元素求值；`teamOptions` 新旧签名。
- **预期**：仅成功返回含 ≥1 条 `ok=true` 为真；`teamOptions(..., false)` 不插 `__team__`，缺省仍插（旧调用兼容）。
- **对应**：`frontend/tests/team.test.js`；票 04；AC3-T1/AC3-T2/AC3-T6。
- **步骤 2（异常/fail-open 与失败重试）**：`agentLoad.status` 为 `loading`/`error` 及失败重试成功返回 0 个 ok。
- **预期**：加载/失败保持显示（fail-open），`ready` 且 0 个 ok 时隐藏并把 `form.agent` 从 `__team__` 重置为 `MAIN_AGENT_NAME`，不以 `team:true` 提交。
- **对应**：`Chat.vue:855/859/867-884`、代码证据；票 04；AC3-T3/AC3-T7/AC3-T9。
- **步骤 3（边界/切目录竞态）**：A→B 快速切 cwd，A 慢响应晚到。
- **预期**：`seq`/`cwd` 校验丢弃过期响应，B 判定不受影响；切目录立即清旧候选、置 `loading`。
- **对应**：`Chat.vue:869-882`；票 04；AC3-T4/AC3-T8。
- **步骤 4（回归/范围）**：检查设置对话弹窗、agent 胶囊、`@` 补全与新建对话下拉控件。
- **预期**：前三者不含 agent团队；新建对话仍是原生 `<select>`，选项仅 `icon + label`（AC3-T10）；`npm test` 全绿（216 passed）。
- **对应**：`frontend/tests/team.test.js`、`npm test`、Chromium 实测；票 04；AC3-T5/AC3-T6/AC3-T10。

## TC-137-07 模型切换显示统一与轮换 1 次口径（票 04 · AC4-B1..B4）

- **前置条件**：`modelPath.js`、`util.js`、`tui/mrouteagent_tui/view.py` 与各复用点。
- **步骤 1（正向/单模型、1 次、≥2 次）**：`modelPath`/`modelPathText`/`modelsLabel` 分别输入 1、2、3、5 个模型，以及显式 `switches=1/2/3`。
- **预期**：单模型原样；轮换 1 次仅 `开始模型 → 最终模型`（不写「轮换 1 次」，例：`open-go/muse-ember-1.1-free → cpa/gpt-5.6-luna`）；≥2 次显示 `开始模型 → 轮换 N 次 → 最终模型`；`switches` 优先取 trace failover 次数；空/坏输入返回 `null`；`title`（`all`）为完整序列，不改输入。
- **对应**：`frontend/tests/modelPath.test.js`（5 条）、`node` 纯函数实测；票 04；AC4-B1。
- **步骤 2（正向/统一范围）**：群/成员时间线信息行、`TurnBrief`、`TaskList`、`TaskDetail`、活动详情、`modelSwitchSummary` 折叠条、TUI `/activity` 逐点核对。
- **预期**：7 处均按同一口径显示（1 次省略次数）；单步 `model_switch` 明细与会话去重清单不变；不新增 API。
- **对应**：`frontend/tests/util.test.js`、`tests/test_activity.py`、代码证据；票 04；AC4-B2。
- **步骤 3（回归/布局与测试）**：Chromium 检查群聊 `.messages` `scrollWidth == clientWidth`，运行 `npm test`、`npm run build`、4 个改动 Vue 模板编译。
- **预期**：936/936 无横向滚动条，长模型名换行兜底，`title` 可看全序列；`npm test` 216 passed；`npm run build` 成功；模板编译 0 错误；`tests/test_activity.py` 8 passed/1 skipped。
- **对应**：实测输出与 QA 报告 §三；票 04/05；AC4-B3/AC4-B4。

## TC-137-08 全量回归、术语与 ADR 修订关系（票 05 · AC-G1/AC-G2）

- **前置条件**：工作树含本轮全部改动，`~/mrouteagent/venv/bin/python`、`frontend/node_modules`。
- **步骤 1（回归）**：`pytest tests -q`、`pytest desktop/tests -q`（分开跑）、`cd frontend && npm test`、`npm run build`。
- **预期**：1134 passed/3 skipped、62 passed、216 passed、build 成功；无新增依赖（`pyproject.toml`、`frontend/package.json`、`package-lock` 未改）。
- **对应**：QA 报告 §三实测输出；票 05；AC-G1。
- **步骤 2（文档核对）**：核对 `GLOSSARY.md` 5 词条、ADR 0138 文首修订关系与 `docs/adr/0013`、`0036` 文首修订块。
- **预期**：术语一致（自动排队/排队消息来源/合并块/合并轮/可用自定义 agent）；ADR 0138 文首写明修订 0013/0036；两文修订块在位。
- **对应**：文件证据；票 05；AC-G2。
