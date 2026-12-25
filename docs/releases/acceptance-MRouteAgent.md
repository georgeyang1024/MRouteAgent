# 产品验收记录：多电脑（电脑 / 电脑绑定 / 电脑传输）

- 项目代号：MRouteAgent
- 分支：`feat/computers`（基于与 `origin/main` 0.6.1 相同的树；当前 HEAD `aae9568`，改动在工作区未提交）
- 日期：2026-12-20 · 验收人：产品经理
- 验收对象：ADR 0130、规格 0130（票 01–09、AC1–AC16）、设计规范、实现与测试
- 结论：**验收通过（PASS）**。9 张票 PASS、AC1–AC16 逐条满足；仅剩不阻塞的已知边界/遗留项；**未部署、未提交、未打 tag/Release**，上线由老板另行决定。

---

## 一、验收依据

| 产物 | 路径 | 状态 |
| --- | --- | --- |
| 架构决策 | `docs/adr/0130-多电脑-电脑绑定与电脑传输.md`（含「复检修订」） | 已定稿 |
| 规格 | `docs/specs/0130-多电脑-电脑绑定与电脑传输.md` | 已同步复检口径（AC5/AC7/AC10/AC11、`workdir` 载荷、`computer_deadline`、取回失败不释放） |
| 设计与样式 | `docs/design/ui-spec.md`、`frontend/src/computers.css`、`frontend/src/assets/computer-monitor.svg` | 已落盘 |
| 拆票 | `.scratch/0130-computers/issues/01..09-*.md` | 9 张 |
| QA | `docs/qa/test-report-MRouteAgent.md`（`STATUS: PASS`）、`docs/qa/test-cases-MRouteAgent.md`、`stages/05-qa.md`（`STATUS: PASS`） | 逐票 PASS；首轮记录 + 产品验收同步说明 |
| 安全 | `docs/security/security-report-MRouteAgent.md`（`STATUS: PASS`）、`stages/06-security.md` | 0 高危/0 中危/4 低危（不阻塞） |
| 架构复检 | `docs/architecture/architecture-review-MRouteAgent.md`（`STATUS: PASS`，两轮）、`stages/07-architecture.md` | 初检 FAIL → 修复后复检 PASS |
| 实现 | `stages/04-implementation.md`（`STATUS: DONE`） | 后端 + 前端 + 文档 |

## 二、证据链与实跑结果（如实标注来源）

| 阶段 | 实跑命令/证据 | 结果 |
| --- | --- | --- |
| QA（首轮） | 新增 4 个后端测试文件 | 16 passed（31.78s） |
| QA（首轮） | `~/mrouteagent/venv/bin/python -m pytest tests -q --tb=short` | 1075 passed, 3 skipped（8 分钟） |
| QA（首轮） | `cd frontend && npm test` / `npm run build` | 205 passed / 构建成功 |
| QA（首轮） | `pytest desktop/tests -q`（单独跑） | 62 passed |
| 安全复检 | 5 个安全相关测试文件 | 31 passed；令牌日志扫描 0 命中 |
| 工程师（架构修复后） | 新增 4 个后端测试文件（含 M1/M2/S2–S5 新增 7 条） | **23 passed** |
| 工程师（架构修复后） | 全量 `pytest tests -q --tb=short` | **1082 passed, 3 skipped** |
| 工程师（架构修复后） | 前端 `npm test` / `npm run build` / `desktop/tests` | 205 passed / 构建成功 / 62 passed |
| 架构复检（第二轮） | 新增 4 文件 + `test_tasks/test_task_agent/test_task_messages/test_team` 抽检 + 前端单测 | 23 passed、118 passed、205 passed；未重跑全量，未见相反证据 |

说明：QA 报告的逐票 PASS 为首轮（1075 passed）实跑证据；架构复检提出的 M1/M2/S2–S5 由工程师修复并补测后，架构师以 23+118 passed 抽检确认并给出第二轮 PASS，工程师复跑全量 1082 passed/3 skipped。产品验收采信该证据链，并已同步 AC5 口径（见下）。

## 三、逐票验收（对照规格票 01–09）

| 票 | 验收结论 | 关键证据/备注 |
| --- | --- | --- |
| 01 数据与存储 | ✅ PASS | 迁移补表/补列/旧行默认 0、`instance_id` 稳定、CRUD/掩码/409/400、`bound_agents`；`test_migration_adds_computer_table_and_column`、`test_crud_mask_validation_and_bound_agents` |
| 02 凭据与访问控制 | ✅ PASS | `ComputerGate` + 路由二次校验；电脑专用令牌只可用 `/api/computer/*`；管理员不隐含；Origin 403；请求体上限 1MB/50MB 已修并测 |
| 03 管理 API / 测试连接 / 产物下载 | ✅ PASS | 测试连接矩阵（ok/unauthorized/forbidden/offline/workdir/self/incompatible/畸形 400）、状态/延迟/版本回写、下载越界 400/404；`test_test_connection_matrix_with_real_remote` 等 |
| 04 传输服务端路由 | ✅ PASS | hello/probe/tasks/status/cancel/inputs/outputs/release；幂等重放与异载荷 409；self/loop/incompatible；隐藏会话/任务可见；错误体 code |
| 05 远端执行与装配 | ✅ PASS | 随轮定义/开关/提示词生效、项目上下文隔离、远端计费/本机不重复、钉死模型缺失失败、skills/MCP warnings；远端无状态文本转写 |
| 06 本机派发接缝与失败口径 | ✅ PASS | `_run_one` 单接缝；未绑定/值守钳制/compact 走原路径；不存在/停用/离线/错令牌明确失败且不回退；取消通知远端；状态回写；重启遗留取消；`send_message` 对远程任务明确报错 |
| 07 文件通道与工作区 | ✅ PASS | 仅 `[文件 …]` 显式常规文件、重写发远端指令（本机原文不变）、去重/改名；输出回传 sha256 字节一致；路径/符号链接/50MB/200MB/200 文件校验；原子写与失败清理；会话工作区跨轮保留；7 天清扫 |
| 08 前端与可见性 | ✅ PASS | `ComputersSettings.vue`/`computerForm.js`/令牌「电脑」列/Agent 运行电脑/团队与任务徽标/产物卡片与远端统计；中英 i18n 19/19 对齐；`npm test` 205 + build 成功；未做浏览器 E2E（已知限制） |
| 09 文档与回归 | ✅ PASS | README 中英更新；无新依赖；`downstream.py` 未改；全量/桌面/前端实跑绿；9 票拆票与报告落盘 |

## 四、AC1–AC16 逐条验收（对照规格 §验收标准）

| AC | 结论 | 说明/同步记录 |
| --- | --- | --- |
| AC1 数据与迁移 | ✅ | 新表/列/`instance_id`/旧库补列/幂等 |
| AC2 电脑 CRUD 与掩码 | ✅ | 只写不读、掩码、409/400、停用 `disabled`、`bound_agents` |
| AC3 测试连接 | ✅ | 各结果码与状态回写、未保存不落库、非 MRouteAgent 归 `incompatible`（S3 已修） |
| AC4 凭据与访问控制 | ✅ | 电脑专用令牌规则、管理员不隐含、Origin 403、既有面板读维持 ADR 0044 |
| AC5 防环与防自指 | ✅（口径已同步） | **按 ADR 0130「复检修订」/架构复检 S1：P0 远端执行路径不转发，多跳列 P1**；`self`/`loop`/A→B→A 拒绝、随轮绑定不二次套用均验证。规格 :295 与 QA 报告 AC5 文本已同步修订，不再要求「远端本地绑定再转发一跳」。 |
| AC6 Agent 绑定与钳制 | ✅ | parse/assemble、未知 id 运行期 `not_found`、值守 slot 钳制 + warning、详情/列表解析结果 |
| AC7 远程 AgentTask 端到端 | ✅ | 双实例端到端、隐藏会话/任务可见、本机 meta、远端计费、钉死模型缺失失败、skills/MCP warnings、项目上下文隔离；`timeout_s: 0` 不限与远端默认时限解耦已修并测（M2） |
| AC8 远程对话轮与上下文 | ✅ | 纯文本转写 + 预算截断 + 当前指令；本机历史写回 user/最终回复；会话工作区跨轮文件仍在；每轮只回传本轮 outputs；compact 本机；值守钳制；图片附件明确失败 |
| AC9 团队联动 | ✅ | 远程成员轮、`<agent_team>` 随轮、群时间线/成员列表带回执行电脑、离线失败 notice、接力 3 跳与 `computer_hop` 独立 |
| AC10 失败口径 | ✅ | 不可用/取消/超时/重启/幂等/不回退；`timeout_s:0` 不被远端默认时限覆盖（M2）；追加消息明确拒绝（S2） |
| AC11 文件通道与工作区 | ✅ | 输入重写、输出校验/原子写/限额/安全、失败清理、释放与清扫；**产物取回失败不释放远端工作区/`outputs/`（M1 已修并测）** |
| AC12 可见性 API | ✅ | 任务/会话/团队接口返回电脑视图、远程任务 id、产物清单与下载链接、远端统计 |
| AC13 前端与原型对齐 | ✅ | 页面/弹窗/令牌列/运行电脑/徽标/任务产物；`npm test` 205、build 成功；视觉以 `docs/design/ui-spec.md` + 原型为准 |
| AC14 单机零回归 | ✅ | 全量 1082 passed/3 skipped、前端 205、build、desktop 62；`downstream.py` 未改；无新依赖 |
| AC15 安全与隐私 | ✅ | 电脑端点全方法认证/Origin 403/电脑专用令牌、令牌只写不读、日志回显无明文、最小路由、公网 http 警告；安全复检 PASS（4 低危不阻塞，L1/L3/L4 已修，L2 按 ADR 0044 接受现状） |
| AC16 文档与阶段产物 | ✅ | ADR/规格/CONTEXT/README/UI 规格/拆票/QA/安全/架构/实现/验收/发布记录在位；规格 AC5、QA AC5 已同步；`stages/04-spec.md` 未单独建（规格与阶段记录由 `stages/04-implementation.md`、`stages/08-acceptance.md`、本记录覆盖；此项作为文档小瑕疵如实记录，不影响功能验收） |

## 五、遗留项与已知边界（如实记录，不夸大）

1. **P0 远端不转发**：`computer_remote` 任务不读远端本地绑定，多跳转发列 P1（ADR 0130 复检修订；规格 AC5 已同步）。
2. **运行中追加消息**：运行中的远程任务 `send_message` 明确拒绝（`TaskMessageError`）；**尚在排队、未派发的绑定任务 meta 尚无 `computer_id`，其追加消息仍可能滞留**（P1，不阻塞）。
3. **`/skill-name` 远端不展开**：绑定电脑的对话输入 `/skill-name` 不会附带远端技能正文（已知限制）。
4. **跨轮历史路径/会话轮 `turns/`**：历史转写保留本机路径记号，会话轮 `turns/<task_id>/` 回报后即清理；需要跨轮复用的文件应写在会话工作区根（环境说明已告知）。
5. **读面暴露（安全 L2/S6）**：`GET /api/computers` 按 ADR 0044 读面开放，未鉴权可读已登记电脑清单与掩码；已有 `token_mask`/`url`/`workdir` 最小化，进一步收紧列后续事项。
6. **性能热点**：`bound_agents` 扫描、群时间线逐条查电脑、远端幂等全表 `json_extract`；当前规模可接受，建议后续加索引/缓存。
7. **测试覆盖边界**：真实双机/公网链路未覆盖（端到端为真实第二实例 + FakeLLM 回环 HTTP）；前端无浏览器 E2E；全量 1082 为工程师实跑、架构复检抽检关键子集。
8. **架构师裁定/建议**：A4 重启遗留取消在事件循环未就绪时静默跳过可接受降级；A5 `agent.py` 钉死模型满载修正为既有 ADR 0023/0102/0128 测试转绿所需，已实跑通过并应保留。
9. **未部署、未提交、未打 tag/Release**：本轮代码与文档全部在工作区未提交；部署会中断在跑轮次，需老板决定后按既有流程执行。

## 六、验收结论

- 9 张验收票全部 PASS，AC1–AC16 逐条满足（AC5 按 ADR 0130 复检修订口径同步）。
- 安全复检 PASS、架构复检两轮后 PASS、测试门槛满足（全量/前端/构建/桌面）。
- 规格中有 1 处小瑕疵：未落 `stages/04-spec.md`（由 `stages/04-implementation.md` 等记录覆盖），不影响功能结论，记账后续补齐。
- **产品验收通过，可进入老板决策的提交/部署/发布环节；当前状态不是“已上线”。**
