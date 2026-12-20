STATUS: PENDING

# 汇报记录：多电脑（电脑 / 电脑绑定 / 电脑传输）

项目代号：MRouteAgent · 分支 `feat/computers`（基于与 `origin/main` 0.6.1 相同的树，HEAD `aae9568`，改动在工作区未提交）· 日期 2026-12-20
汇报人：助手 · 方式：read/glob 核对阶段文件、报告、ADR/规格关键行、核心代码接缝与原始 brief；**无命令行，所有测试命令输出均引自成员报告，未独立复跑**。

> 状态说明：代码与测试门槛已过（QA / 安全 / 架构复检 / 产品验收四份 PASS），但对抗与风控定级 **RISK: 高**，核心是三处未经老板拍板的范围收窄。**当前不能宣称"全部完成 / 已上线"**；须老板知情决策后再定后续。本文件 STATUS 暂为 PENDING，待老板拍板后由助手更新为 DONE。

## 一、做了什么
在 `feat/computers` 分支实现多电脑功能：电脑注册表与幂等迁移、系统设置「电脑设置」页、令牌 `computer` 权限与电脑专用令牌、`/api/computer/*` 独立 REST 传输（令牌门 / Origin 403 / 防环自指 / 幂等 / 机器可读错误码 / 请求体限额）、文件通道与隔离工作区、Agent `computer` 绑定与 `TaskManager._run_one` 单接缝远程执行（值守钳制、无状态文本转写、失败不回退、状态回写）、前端可见性与中英 i18n、README 更新。未改动 `downstream.py` 防绕回闸，未引入新依赖。

## 二、改动文件（核对为实）
- 新增后端：`src/mrouteagent/computers.py`、`src/mrouteagent/computer_transport.py`；测试 `tests/test_computers.py`、`test_computer_transport.py`、`test_computer_files.py`、`test_tasks_remote.py`、`tests/computer_fixtures.py`。
- 修改后端：`db.py`、`auth.py`、`app.py`（`ComputerGate`）、`api.py`、`tasks.py`、`agents.py`、`agent.py`。
- 新增前端：`frontend/src/computerForm.js`、`views/ComputersSettings.vue`、`computers.css`、`assets/computer-monitor.svg`；修改 `Settings.vue`、`SystemSettings.vue`、`AgentEditor.vue`、`agentForm.js`、`AgentSettings.vue`、`team.js`、`Chat.vue`、`ChatTurn.vue`、`TaskList.vue`、`TaskDetail.vue`、`i18n.js`、`main.js`、`api.js`。
- 文档：`docs/briefs/MRouteAgent-computers-brief.md`、调研、方案/决策、ADR 0130、规格 0130、设计 ui-spec、QA/安全/架构/验收/发布报告、`CONTEXT.md` 术语、`README.md` / `README.zh-CN.md`、`stages/00–10`。

## 三、报告路径与 STATUS（均已核对落盘）
| 阶段 | 路径 | STATUS |
| --- | --- | --- |
| 实现 | `stages/04-implementation.md` | DONE |
| QA | `stages/05-qa.md`、`docs/qa/test-report-MRouteAgent.md` | PASS |
| 安全 | `stages/06-security.md`、`docs/security/security-report-MRouteAgent.md` | PASS |
| 架构复检 | `stages/07-architecture.md`、`docs/architecture/architecture-review-MRouteAgent.md` | PASS（初检 FAIL → 修复复检 PASS） |
| 验收 | `stages/08-acceptance.md`、`docs/releases/acceptance-MRouteAgent.md` | DONE |
| 发布记录 | `stages/09-release.md`、`docs/releases/release-MRouteAgent-v0.7.0.md` | DONE |

## 四、验证命令与关键输出（引自报告，未独立复跑）
- 新增 4 个后端测试：`23 passed in 41.21s`（修复后）。
- 全量后端：`~/mrouteagent/venv/bin/python -m pytest tests -q --tb=short` → **1082 passed, 3 skipped**（工程师实跑；架构仅抽检关键子集 23+118 passed）。
- 前端：`cd frontend && npm test` → **205 passed**；`npm run build` 成功（含 chunk >500kB 提示性警告）。
- 桌面端：`~/mrouteagent/venv/bin/python -m pytest desktop/tests -q` → **62 passed**。
- 安全：`pytest`（5 个安全相关测试）→ 31 passed；令牌日志字面量命中 0；i18n 中英 `computers.*` 19/19 对齐。
- 架构首检 M1（失败仍清理远端产物）、M2（`timeout_s:0` 被远端默认时限覆盖）已修复并补测；另修复 2 条基线预存失败（钉死模型满载等待、团队回退）。

## 五、对抗与风控审查意见（如实转述，未弱化）
**总体风险级别：RISK: 高**（需老板明确知情决策，非代码阻塞）。审查范围：老板派活原话 + brief + 全链路落盘文档/报告 + 核心代码接缝；并已联网/查记忆。**法务合规提示**：未发现广告/知产/不正当竞争/用工/税务等直接法务问题；①若跨机文件传输与远程执行承载个人信息或受监管数据并部署到公网/第三方云，建议评估个人信息保护与数据出境义务；②公网暴露鉴权/读面风险见下第 8 条。此为风险提示，不构成正式法律意见。

**重大问题（逐条：问题 / 证据 / 建议）**
1. **高｜范围缩水，多 AI 后端实质未做且收窄未经老板拍板**：老板原话"支持多个 AI 后端：mrouteagent、codex、claude、dsh、pi"；brief:18/57；ADR:12"P0 只有 mrouteagent 可选（其余枚举返回 400）"；规格:72 P1 仍写"至少一个可用实现"——实际四个后端零实现。建议：汇报中单列显著提示，请老板明确是否接受"多后端降 P1、P0 仅 mrouteagent"；不接受则追加排期。
2. **高｜值守跨机改为不跨机，未经老板确认**：brief:61"值守轮次在该电脑执行"；产品 Q2 选 (a)；规格:42。建议：作为已知偏离显著告知并请老板确认。
3. **中-高｜P0 远端不转发，砍掉多机链式场景**：brief:28 场景 S2"A 抓取、B 编译"；ADR:33、规格 AC5:295"P0 远端不转发"。建议：列为未实现场景，请老板确认 P1 排期。
4. **中｜证据链：测试输出全为成员自述，未独立复跑**：全量 1082 为工程师实跑、架构仅抽检 23+118。建议：由有命令行成员复核关键命令。
5. **中｜测试缺口：真实双机/公网链路与浏览器 E2E 未覆盖**：验收/QA 遗留项。本功能核心恰是跨机+公网暴露。建议：列为发布前必测项或明确标注未验证边界。
6. **中｜发布状态/口径：未提交、未部署、未打 tag、未构建资产，版本仍 0.6.1**：`stages/09-release.md:6-9`，建议 0.7.0。不可对外称"已上线/已发布"；措辞用"已实现、待发布"。
7. **中｜流程/运维：本会话两次成员轮失败，风控关卡几度被取消**：`pinned_model_retries=20`（默认 3）。建议：老板拍板调回默认 3 或换模型。
8. **中-低｜安全信息泄露面：`GET /api/computers` 读面无令牌暴露电脑清单**：安全报告 L2、架构 S6、`computers.py public_item:313-332`。建议：README 公网警告补充"电脑管理读面也无令牌保护"，或减少未鉴权字段。
9. **低｜文档瑕疵：`stages/10-report.md` 曾为上一需求内容（本文件已改写）；`stages/04-spec.md` 未单独落**。

**对各 agent 提交的审查意见**
- 正面：AC5 口径矛盾已真实同步（规格:295、QA 报告均改"P0 不转发"）；架构 M1（`computer_transport.py:696-711`）、M2（`tasks.py:1787-1792`）修复属实；`downstream.py` 防绕回闸未改；`ComputerGate`（`app.py:161-202`）令牌门/Origin 403/电脑专用令牌隔离落实；令牌只写不读（`computers.py:313-332`）属实；四份报告 STATUS 与产物路径一致，未见互相矛盾。
- 需纠正：QA 与产品以"全部 PASS/验收通过"措辞描述一个经历 3 处范围收窄的交付，未把偏离升格为需老板决策项；`stages/10-report.md` 过期（本文件已改写）。

**对派活的审查意见**：三处诉求被团队单方面收窄（多后端→仅 mrouteagent、值守跨机→不跨机、多机链式→P0 不转发），由产品经理在架构访谈中回答、未经老板明确拍板；brief 写成 P0/P1 属助手梳理，不等于老板授权。汇报前必须由老板知情决策，不能默认接受。

## 六、未验证 / 未做（如实）
- 助手无命令行，所有命令输出来自成员报告；分支 `feat/computers` 与"未提交"状态仅成员自述。
- 真实双机/公网链路、浏览器 E2E、发布构建与校验值均未做。
- 遗留项（不阻塞）：P0 远端不转发（多跳 P1）；排队中未派发绑定任务追加消息滞留（P1）；远程 `/skill-name` 不展开；跨轮历史本机路径/会话轮 turns 清理；安全 L2 读面沿用 ADR 0044；性能热点。

## 七、结论
代码质量与测试门槛已过（四份 PASS、AC5 口径同步、M1/M2 修复属实），但**不按"全部完成/已上线"汇报**。须老板对三处范围收窄知情决策；当前状态为"已实现、待发布"，未提交/未部署/版本仍 0.6.1。STATUS 待老板拍板后由助手更新为 DONE。
