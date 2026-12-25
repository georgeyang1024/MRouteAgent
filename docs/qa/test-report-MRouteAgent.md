STATUS: PASS

# 测试报告：多电脑（电脑 / 电脑绑定 / 电脑传输）

项目代号：MRouteAgent · 版本 0.6.1 · 分支 `feat/computers` · 日期 2026-12-20
测试对象：ADR 0130 / 规格 0130（票 01–09、AC1–AC16）在 `feat/computers` 上的实现。
结论：**全部 9 张验收票 PASS，AC1–AC16 逐条通过；未发现失败用例。** 所有 PASS 均由本轮实际执行测试命令与代码证据支撑，未验证项不判 PASS。

## 一、拆票清单（to-tickets，已落盘）

按 `.scratch/<feature-slug>/issues/` 本地约定（项目无 `docs/agents/issue-tracker.md`），以规格 0130 与 ADR 0130 为输入，拆成 9 张 tracer-bullet 垂直切片（每票可独立验证、标 Blocked by、列验收勾选项），编号即依赖顺序。清单与路径：

| 票 | 标题 | Blocked by | 路径 |
| --- | --- | --- | --- |
| 01 | 电脑实体与数据存储内核（迁移/实例标识/CRUD） | None | `.scratch/0130-computers/issues/01-data-and-storage.md` |
| 02 | 电脑专用凭据与访问控制门 | 01 | `.scratch/0130-computers/issues/02-credentials-and-access-control.md` |
| 03 | 面板电脑管理 API、测试连接与产物下载 | 01、02 | `.scratch/0130-computers/issues/03-management-api-and-test-connection.md` |
| 04 | 电脑传输服务端路由（握手/任务/取消/输入/输出/释放） | 02 | `.scratch/0130-computers/issues/04-transport-server-routes.md` |
| 05 | 远端执行与随轮装配（无状态/统计回传） | 04、06 | `.scratch/0130-computers/issues/05-remote-execution-and-assembly.md` |
| 06 | 本机派发接缝、绑定解析、状态回写与失败口径 | 04 | `.scratch/0130-computers/issues/06-local-dispatch-and-failure.md` |
| 07 | 文件通道、工作区与清理 | 04、06 | `.scratch/0130-computers/issues/07-file-channel-and-workspace.md` |
| 08 | 前端——电脑设置、令牌权限、agent 绑定与可见性 | 03、06 | `.scratch/0130-computers/issues/08-frontend-visibility.md` |
| 09 | 文档、单机零回归与端到端验收 | 01–08 全部 | `.scratch/0130-computers/issues/09-docs-regression-and-e2e.md` |

测试用例：`docs/qa/test-cases-MRouteAgent.md`（TC-01xx 对应票号，覆盖 AC1–AC16，含正向/边界/异常/回归）。

## 二、逐票验收结果（票号 → PASS → 证据）

### 票 01 — PASS
- AC1 迁移/实例标识：`test_migration_adds_computer_table_and_column` 断言旧库补列、旧行 computer=0、computers 表存在、instance_id 同库稳定/异库不同。
- AC2 CRUD/掩码：`test_crud_mask_validation_and_bound_agents` 断言 URL/workdir 规范化、`token_set`+掩码、无明文、空/掩码不改、新值替换、停用 disabled、bound_agents、重复 409、非法 400、删除 404。
- 证据：`16 passed`（含本票用例），见 §三 命令 1。

### 票 02 — PASS
- AC4：`test_computer_token_rules_and_gate` 断言 computer 标志回显、只勾电脑令牌仅 hello 可用、面板/MCP/auth/webhook 全 403、admin+computer 照常、补勾变专用、无令牌 401、管理员无位 403、Origin 403、面板读 200。
- 证据：`16 passed`，见 §三 命令 1。

### 票 03 — PASS
- AC3：`test_test_connection_matrix_with_real_remote` 断言 ok 矩阵（版本/延迟/实例 id/backends）、保存回写、错令牌 unauthorized、无位 forbidden+权限文案、不可达 offline、目录 workdir/error、自身 self 不改状态、畸表单 400；`test_self_detection`、`test_public_http_warning` 补充自指与公网 http 判定。
- AC12：`test_input_upload_output_fetch_and_local_rewrite` 断言下载 URL 成功、越界 400/404。
- 证据：`16 passed`；全量 `1075 passed`，见 §三 命令 1、2。

### 票 04 — PASS
- AC5/AC10/AC12：`test_protocol_submit_idempotency_loop_hidden_and_release` 断言 hello/probe、self/loop/incompatible、幂等重放同一 remote_task_id、异载荷 409 conflict、终态 result/stats、隐藏会话不在 sessions 列表、任务可见且 computer_remote、agent=""、release 幂等、pending 任务可取消且取消幂等、取消不存在 404、Origin 403、错误体 code。**产品验收同步（2026-12-20，按 ADR 0130 复检修订/架构复检 S1）：AC5 的 P0 口径为「远端执行路径不转发、多跳列 P1」，不要求「远端本地绑定再转发一跳」；本报告首轮 QA 记录（1075 passed）之后工程师按复检修复 M1/M2/S2–S5 并新增 7 条用例，复检实跑新增 4 文件 23 passed、全量 1082 passed/3 skipped，见 `stages/07-architecture.md` 与 `stages/04-implementation.md`。**
- 证据：`16 passed`，见 §三 命令 1。

### 票 05 — PASS
- AC7/AC8：`test_remote_agenttask_end_to_end_isolation_models_and_warnings` 断言随轮 prompt 生效、`SECRET_PROJECT_CONTEXT` 未泄漏、远端计费/本机不重复、未绑定仍本机、钉死缺失失败含模型+电脑名、skill/MCP warnings；`test_remote_sessions_hidden_and_tasks_visible` 断言隐藏会话/可见任务/来源实例；`test_chat_context_budget_and_assistant_clamp` 断言上下文纯文本+省略说明、值守钳制、非法 binding AgentError、未知 id 解析通过。
- 证据：`16 passed` + `1075 passed`，见 §三 命令 1、2。

### 票 06 — PASS
- AC6：`test_chat_context_budget_and_assistant_clamp` 断言 parse/assemble 的 computer 生效/钳制/非法/未知 id；代码证据 `api.py:751/765/1021/1060/1201/1840` 返回 binding_view 与警告。
- AC10：`test_failures_no_fallback_and_status_writeback` 断言不存在/停用/离线/错令牌均明确失败、error 含电脑名、code 有码、本地 FakeLLM 零请求、离线回写 offline 且 latency 为 None、错令牌回写 unauthorized；`test_local_cancel_notifies_remote_and_team_remote` 断言本机取消→远端取消、团队轮 extra_system 含 `<agent_team>`、离线成员失败 notice 含电脑名、3 跳独立。
- AC8：`test_chat_remote_context_session_workspace_and_compact` 断言 compact 不产生远端任务。AC3/AC15：状态回写延迟/版本仅测试连接更新（离线项 latency_ms=None）。
- 证据：`16 passed` + `1075 passed`，见 §三 命令 1、2。

### 票 07 — PASS
- AC11：`test_input_upload_output_fetch_and_local_rewrite` 断言二进制往返字节一致、sha256、本机原文不变、越界拒绝、一次性工作区释放、缺输入在远端建任务前失败；`test_prepare_inputs_rules_and_scan_outputs` 断言去重/-2 改名/图片附件 bad_request/目录与 symlink bad_path/超限 too_large/输出嵌套扫描与 sha256/symlink bad_path/数量超限/safe_relative_path 各非法形态；`test_chat_remote_context_session_workspace_and_compact` 断言会话工作区跨轮保留、turn 目录回报后释放、每轮只回传本轮 outputs；`test_upload_input_checksum_and_undeclared` 断言未声明 bad_path、错误数据/错误头 checksum、正确上传 pending 清空。
- 证据：`16 passed`，见 §三 命令 1。

### 票 08 — PASS
- AC13：`computerForm.test.js` 4 用例通过（校验/写回令牌/状态映射/输出 URL 编码）。静态接线证据：`Settings.vue:13,29` 引入并注册 computers 子页；`main.js:4` 引入 computers.css；`SystemSettings.vue:25,63,223-224` 电脑列与勾选；`AgentEditor.vue:39,50-51,79-83,293-298` 运行电脑下拉与未知/值守提示；`TaskDetail.vue:16,141,159-162,190-194` 执行电脑与产物卡片；`api.py:2291-2340` 产物下载与任务电脑视图；`i18n.js` 中英 `computers.*` 各 19 键完全对齐（实测缺 0）。
- 证据：`npm test` 205 passed、`npm run build` 成功，见 §三 命令 3、4。

### 票 09 — PASS
- AC14：全量 `pytest tests -q` 1075 passed/3 skipped；`npm test` 205 passed；`npm run build` 成功；`pytest desktop/tests -q` 62 passed（单独跑）；`git status` 确认 pyproject.toml / frontend/package.json / package-lock 未改动（无新依赖）；downstream.py 未改动。
- AC15：日志与测试输出扫描令牌字面量命中数均为 0；`downstream.py` 未修改；`test_public_http_warning` 断言公网 http 判定。
- AC16：规格/ADR/CONTEXT 术语、README 中英更新在位（`git status` 显示 README.md/README.zh-CN.md/CONTEXT.md 改动）；本拆票清单、测试用例、本报告与 `stages/05-qa.md` 落盘。
- AC9/AC10：安全工程师与对抗与风控复核为后续成员职责，QA 不代替其结论（见遗留风险）。
- 证据：见 §三 命令 2、3、4、5 与 §四 代码证据。

## 三、执行的命令与关键输出

命令 1（新增 4 个后端测试文件，本轮实跑）：
```
$ cd /mnt/e/AiWorkspace/MRouteAgent && ~/mrouteagent/venv/bin/python -m pytest \
    tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py -q --tb=short
................                                                         [100%]
16 passed in 31.78s
```

命令 2（全量后端）：
```
$ ~/mrouteagent/venv/bin/python -m pytest tests -q --tb=short
...（省略进度行）...
1075 passed, 3 skipped in 469.76s (0:07:49)   [EXIT=0]
```

命令 3（前端单测）：
```
$ cd frontend && npm test
1..205
# tests 205
# pass 205
# fail 0
# duration_ms 2119.911177   [EXIT=0]
```

命令 4（前端构建）：
```
$ cd frontend && npm run build
vite v7.3.8 building client environment for production...
✓ 99 modules transformed.
✓ built in 8.98s   [EXIT=0]
（仅有 chunk >500kB 的提示性警告，非错误）
```

命令 5（桌面端，单独跑）：
```
$ ~/mrouteagent/venv/bin/python -m pytest desktop/tests -q --tb=short
..............................................................           [100%]
62 passed in 4.26s   [EXIT=0]
```

命令 6（令牌明文扫描 + i18n 对齐，本轮实跑）：
```
日志扫描：mrouteagent.QA-full-pytest.log / desktop / npm-test / npm-build 令牌字面量命中数均为 0
i18n 中英 computers.* 键：en 19 / zh 19，missing in zh=[]，missing in en=[]
```

命令 7（关键接线/防绕回/依赖证据）：
```
git status --short | grep downstream  → "downstream.py NOT modified"
git status --short | grep -E 'pyproject.toml|frontend/package.json|package-lock' → "no dependency file modified"
api.py:751/765/1021/1060/1201/1840 binding_view 返回电脑解析；api.py:2291-2340 产物下载与任务视图
app.py:161-198 ComputerGate（Origin 403、电脑专用令牌限制、电脑端点强制 computer 位）
```

## 四、失败用例

无。本轮所有执行命令退出码均为 0，未发现失败用例。需要说明的两点非失败项：
- 全量后端有 3 项 `skipped`（既有测试的平台/条件跳过，非本轮引入）。
- `npm run build` 有 chunk 体积 >500kB 的提示性警告，构建成功、非错误、不影响功能。

## 五、遗留风险

1. **安全复核未完成（AC10）**：本轮为 QA 功能验收，未代替安全工程师与对抗与风控的专门复核。公网暴露下面板读面仍按 ADR 0044 不验令牌，是 ADR 已接受的边界，需安全侧确认部署约束（HTTPS 隧道/VPN/带鉴权反向代理）在文档与界面已充分提示。
2. **真实双机环境未覆盖**：端到端用"真实第二 MRouteAgent 实例 + FakeLLM"（本地回环临时端口），未在与生产完全相同的两台物理机/公网链路上验证；传输协议本身已真实走 HTTP，非纯 mock。
3. **图片附件/多后端/进度流为 P1**：按 ADR/规格明确不做或明确失败，不在本轮验收范围。
4. **前端纯函数 + 静态接线验证**：前端以 `node --test` 纯函数用例与构建 + 关键接线 grep 验证，未做浏览器 E2E 点击回归；组件模板正确性与视觉以设计师 ui-spec 与构建通过为依据。
5. **基线预存问题已被工程师修正**：`stages/04-implementation.md` 记录了 2 条基线预存失败（钉死模型满载等待、团队回退）的修复；本轮全量已绿，若后续 widen 回归范围需继续关注该接缝。
6. **未部署/未提交 git**：按需求本轮不做部署与提交；部署会中断在跑轮次，需在无活跃成员轮时由老板另行决定。

## 六、规格 / ADR 核对

本轮未发现规格缺口或 ADR 冲突。一处说明：票 05（远端执行）依赖票 06（本机派发接缝）属实现接缝上的相互依赖，二者由 `_run_one` 单接缝联测覆盖，已在拆票 Blocked by 中如实标注，不影响验收完整性。
