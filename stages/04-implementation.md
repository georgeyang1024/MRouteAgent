STATUS: DONE

本轮实现：多电脑（电脑设置 / 电脑绑定 / 电脑传输），分支 `feat/computers`（基于与 `origin/main` 0.6.1 相同的树）。

## 对照文档
- 架构决策：`docs/adr/0130-多电脑-电脑绑定与电脑传输.md`
- 规格：`docs/specs/0130-多电脑-电脑绑定与电脑传输.md`（票 01–09、AC1–AC16）
- 方案/决策：`docs/pm/plan-MRouteAgent.md`、`docs/pm/decision-log.md`
- 设计：`docs/design/ui-spec.md`、`frontend/src/computers.css`、`frontend/src/assets/computer-monitor.svg`
- 需求：`docs/briefs/MRouteAgent-computers-brief.md`

## 代码改动
### 后端（票 01–07、09）
- `src/mrouteagent/db.py`：新增 `computers` 表、`tokens.computer` 迁移列、`create_token/update_token` 的 computer 位、电脑 CRUD 方法；群时间线查询补任务 meta 并派生电脑视图。
- `src/mrouteagent/computers.py`（新）：电脑校验（id/url/backend/workdir/token 掩码）、`instance_id`、绑定视图、`bound_agents`、测试连接（握手/自指/后端/工作目录）、连接与派发状态回写、输出目录安全解析、远端装配 `remote_assembled`（随轮定义、远端模型/技能/MCP/开关）、远端模型解析。
- `src/mrouteagent/computer_transport.py`（新）：`ComputerClient`、上下文文本转写、`[文件 …]` 输入解析/重写、`run_remote_turn` 派发/轮询/取消/输出取回/状态回写、`/api/computer/*` 全部路由（hello/probe/tasks/status/cancel/inputs/outputs/release）、幂等、防环/自指、输出扫描与上限、工作区清扫、遗留任务取消。
- `src/mrouteagent/auth.py`：`has_computer` / `computer_only`。
- `src/mrouteagent/app.py`：最外层 `ComputerGate`（电脑端点强制 computer 位、带 Origin 一律 403、电脑专用令牌拒绝其它 API/MCP/登录）。
- `src/mrouteagent/api.py`：`/api/computers` 管理 API 与测试连接、任务产物下载、令牌接口 computer 位、任务/会话/agent/团队接口的电脑视图字段、`computer_transport.register`。
- `src/mrouteagent/tasks.py`：`_run_one` 单接缝派发（未绑定/值守钳制/compact 走原路径）、远程轮本地会话历史写回、`enqueue_remote`、重启遗留远程取消、清扫接入、测试替身兼容。
- `src/mrouteagent/agents.py`：`computer` key 解析/装配、`SCENARIO_CLAMPS` 值守钳制、列表返回 computer。
- `src/mrouteagent/agent.py`：远端任务装配、随轮 `extra_system`（`<agent_team>`）、远端模型选择/钉死缺失失败、远端 warning 回写；顺带修复钉死模型满载时误清空 pinned 导致既有 `test_agent`/`test_team_fallback` 失败（基线预存问题）。
- `tests/computer_fixtures.py`（新）：电脑测试共用的双实例/等待辅助。

### 前端（票 08）
- `frontend/src/computerForm.js`（新）：表单校验、创建/更新/测试载荷、状态与失败码映射、产物 URL、后端标签。
- `frontend/src/views/ComputersSettings.vue`（新）：电脑设置页（列表/状态/绑定 agent/启停/测试连接/添加编辑弹窗/删除确认/空状态/准备说明/电脑专用令牌示意/公网 http 警告）。
- `frontend/src/views/Settings.vue`：新增「电脑设置」子页；`frontend/src/main.js`：引入 `computers.css`。
- `frontend/src/views/SystemSettings.vue`：令牌表「电脑」列/新建勾选/电脑专用提示。
- `frontend/src/agentForm.js`、`frontend/src/components/AgentEditor.vue`、`frontend/src/views/AgentSettings.vue`：agent「运行电脑」字段、下拉、未知/值守/上下文提示与列表/详情徽标。
- `frontend/src/team.js`、`frontend/src/views/Chat.vue`、`frontend/src/components/ChatTurn.vue`：团队成员胶囊/时间线/进行中行与对话轮次显示执行电脑；`TaskList.vue`、`TaskDetail.vue`：任务列表/详情执行电脑、远程任务 id、产物下载与远端统计。
- `frontend/src/i18n.js`：中英新增全部电脑相关文案与提示。
- `frontend/src/api.js`：权限检查带 `computer` 标志。

### 文档
- `README.md` / `README.zh-CN.md`：单机前提补充多电脑、电脑设置/电脑专用令牌/公网部署安全/文件与上下文边界/不支持项。

## 回归归因与修复
全量失败最初 28 条：在干净基线 `/tmp/mra-base`（`git archive HEAD`，与改动前 HEAD `aae9568` 相同）同文件复跑，只有 2 条预存失败：
- `tests/test_agent.py::test_a_full_pinned_model_is_waited_for_in_place`
- `tests/test_team_fallback.py::test_member_pinned_busy_falls_back_to_team_model`
其余 26 条为本轮回归，根因是 `TaskManager._remote_target` 直接调用测试替身没有的 `_selected_agent`；已改为有则调用、无则按 session/task 字段推导。两条基线预存失败根因是 `_loop` 在 pinned 模型满载时提前清空 `pinned_id`（应由 `_take_call_slot` 原地等待或回退团队模型），已一并在 `agent.py` 修正。

## 自测命令与结果
- 新后端测试：
  - `~/mrouteagent/venv/bin/python -m pytest tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py -q` → 16 passed
- 既有子集：
  - `tests/test_agents.py tests/test_agents_api.py tests/test_tokens.py -q` → 79 passed（3 处既有断言按 ADR 0130 有意更新）
- 全量后端：
  - `~/mrouteagent/venv/bin/python -m pytest tests -q --tb=short` → **1075 passed, 3 skipped**（8 分钟）
- 桌面端（单独跑）：
  - `~/mrouteagent/venv/bin/python -m pytest desktop/tests -q` → 62 passed
- 前端：
  - `cd frontend && npm test` → 205 passed
  - `cd frontend && npm run build` → 成功（vite build）
- 未引入第三方依赖（`pyproject.toml` / `frontend/package.json` 无新增）。

## 已知边界（按 ADR/规格）
- 值守（assistant）位置钳制为不跨机；`compact` 恒本机。
- P0 仅 `mrouteagent` 后端；`codex/claude/dsh/pi` 置灰标后续支持。
- 图片附件跨机、目录同步、断点续传、远程进度流、运行中追加消息为 P1，按规格明确失败或不支持。
- 项目级上下文、记忆、临时目录不随轮下发；远端任务/费用归远端，本机只记 `computer_stats`。
- 未部署、未提交 git（由助手/老板另行决定）。

## 架构复检修复（FAIL → 重新提交）
- **M1 产物取回失败不再释放远端工作区**：`computer_transport.run_remote_turn` 仅在 `_fetch_outputs` 无错误时才调用 `release` 并记 `computer_released=True`；校验/下载/本机写盘失败时保留远端 `outputs/` 供 7 天清扫与排查，本地任务落失败码（`checksum`/`transfer`/`too_large`/`bad_path`）。补测试 `test_output_fetch_failure_keeps_remote_workspace`。
- **M2 `timeout_s: 0` 在远端真正不限时**：提交载荷的 `deadline_s=0` 在远端任务 meta 记为 `computer_deadline: null`；`TaskManager._time_limit` 优先读取 `meta.computer_deadline`（`null` → 0 不限，不再回落到远端 `task_timeout_s`）；控制器在 `time_limit<=0` 时取消 24h 轮询总上限。补测试 `test_remote_timeout_zero_is_unlimited_not_remote_default`（远端默认 1s、实际睡 1.2s 仍成功）。
- **S2 远程任务追加消息明确拒绝**：`TaskManager.send_message` 对 `meta.computer_id`/`computer_remote` 任务抛 `TaskMessageError`（P1 不支持，不再静默滞留或复用幂等键重开）。补测试 `test_appending_messages_to_remote_task_is_refused`。
- **S3 非 MRouteAgent HTTP 404 归 `incompatible`**：`ComputerClient.hello` 将 404 `not_found` 转为 `incompatible`（文案不再误成「电脑不存在」）。补测试 `test_non_mrouteagent_server_is_incompatible`。
- **S4 预读上限**：`/api/computer/*` JSON 体限 1 MB、输入上传限 50 MB，均按 `Content-Length` 与流式分块双检查，超限 413 `too_large`。补测试 `test_request_body_and_input_upload_limits`。
- **S5 路径/目录加固**：`task_output_dir` 的 task_id 改为全匹配并拒绝 `.`/`..`；`prepare_inputs` 检查输入路径**每一段**是否为符号链接；`normalize_workdir` 拒绝 `/` 与 `C:\` 根目录（前端校验同步）。补测试（根目录、父目录 symlink、task_id）。
- **S1**：按架构意见 P0 接受「远端不转发」，代码保持不转发随轮绑定；需产品/架构同步修订 ADR/规格 AC5 与 QA 记录（本阶段未改他人文档，仅在此记录）。
- **S6（安全 L2）**：`GET /api/computers` 沿用 ADR 0044 读面开放策略（只返回 `token_mask`/`url`/`workdir`，永不返回令牌明文）；是否进一步收紧读面由产品/架构决定，本轮记录接受现状。

### 复检修复后自测
- 新增 4 个后端测试文件（含新增 7 条）：`23 passed in 41.21s`
- 全量后端：`pytest tests -q --tb=short` → **1082 passed, 3 skipped**（8 分 14 秒）
- 前端：`npm test` → **205 passed**；`npm run build` → 成功
- 桌面端单独跑：`pytest desktop/tests -q` → **62 passed**
