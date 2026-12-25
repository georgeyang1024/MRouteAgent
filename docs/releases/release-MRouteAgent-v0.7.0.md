# 发布记录：MRouteAgent v0.7.0（多电脑：电脑设置 / 电脑绑定 / 电脑传输）

- 日期：2026-12-20 · 记录人：产品经理
- 分支：`feat/computers`（基于与 `origin/main` 0.6.1 相同的树）
- 基线提交：`aae9568`（与 V0.6.1 同一树）
- 发布状态：**未发布 / 未提交 / 未打 tag / 未构建发布资产**（按项目约定，本轮不改版本号、不提交、不部署；上线由老板另行决定）
- 建议版本号：**0.7.0**（功能新增、向后兼容；当前仓库版本号仍为 0.6.1，未改 `pyproject.toml` / `__init__.py` / README 标题 / 桌面包等四处）
- 对应验收：`docs/releases/acceptance-MRouteAgent.md`（产品验收 PASS）；QA PASS；安全 PASS；架构复检两轮后 PASS

## 一、变更内容

### 1. 电脑实体与设置
- 新增 `computers` 表（`CREATE TABLE IF NOT EXISTS`）、`tokens.computer` 迁移列、`settings.instance_id`；旧库平滑升级。
- 系统设置新增「电脑设置」页：电脑增删改、启用开关、测试连接（成功/不可达/认证失败/缺权限/不兼容/目录不可用/自指）、状态/延迟/版本/绑定 agent 展示、删除确认、空状态与远端准备说明；`computers.token` 只写不读（`token_set`/掩码），公网 `http://` 给安全警告。

### 2. 身份与访问控制
- 访问令牌新增 `computer` 权限位；只勾「电脑」的令牌为电脑专用令牌（只可访问 `/api/computer/*`，不能登录/写面板、调 `/mcp`、终端、外部接入、webhook）；管理员位不隐含 `computer`。
- 新增最外层 `ComputerGate`：电脑端点全方法校验 `computer` 位、带 `Origin` 一律 403、电脑专用令牌禁止访问其它路径；`downstream.py` 防绕回闸未改；面板读面维持 ADR 0044。
- 防环/防自指：`instance_id` + `visited` + `computer_hop ≤ 3`（`team_hop` 独立）；P0 远端执行路径不转发（多跳列 P1）。

### 3. 电脑传输与文件通道
- 新增独立 `/api/computer/*` HTTP JSON（REST）端点：`hello`、`probe`、`tasks`、状态、`cancel`、`inputs`、`outputs`、`release`；错误体 `{"detail","code"}`；幂等（同键重放/异载荷 409）；约 1 秒轮询；请求体上限（JSON 1 MB / 输入 50 MB）；输入就绪门。
- 文件通道：仅 `[文件 <绝对路径>]` 显式常规文件上传并重写发远端指令（本机原文不变）；远端隔离工作区（AgentTask 一次性、对话/团队/接入按会话持久）；只回传本轮 `outputs/`；50 MB/200 MB/200 文件、路径/符号链接/sha256 校验、原子落盘、失败清理；产物取回报文/失败不清理远端工作区；7 天清扫。
- 任务产物下载 API `GET /api/tasks/{task_id}/computer-outputs/{path}`。

### 4. Agent 绑定与远程执行
- Agent YAML 新增 `computer` key（未知 id 运行期明确失败）；对话/任务/接入/团队成员轮生效；**值守（assistant）位置钳制不跨机并给警告**；`compact` 恒本机。
- `TaskManager._run_one` 单接缝派发：未绑定/钳制/compact 走原路径；绑定电脑的轮次无状态远程执行（文本转写 + 当前指令 + `<agent_team>` 段）；远端用自身模板/模型/技能/MCP；钉死模型缺失明确失败；skills/MCP 缺失回 warning；项目级上下文不随轮下发；远端隐藏会话 `source="computer"`、任务可见可审计、计费归远端；本机记 `meta.computer_stats` 不重复记 `model_usage`。
- 失败口径：不可用/离线/认证失败/缺权限/不兼容/目录不可用/远端失败/取消/超时均明确失败并含电脑名与原因，不自动回退本机、不自动重试；`timeout_s: 0` 在两端保持不限；派发结果回写电脑状态（延迟/版本仅测试连接更新）；运行中的远程任务追加消息明确拒绝（P1）。

### 5. 前端与文档
- 新增 `ComputersSettings.vue`、`computerForm.js`，接入 `computers.css`；令牌设置「电脑」列；Agent 编辑器主题「运行电脑」；Agent 列表/详情、对话头部/轮次、团队时间线/成员胶囊、任务列表/详情/产物卡片与远端统计；中英 i18n 补全。
- README 中英补充单机前提与多电脑、电脑专用令牌、公网部署安全（HTTPS 隧道/VPN/带鉴权反向代理）、文件与上下文边界、不支持项。
- 顺带修正：`agent.py` 钉死模型满载预检清空 pinned 的既有问题（使既有 ADR 0023/0102/0128 测试转绿）。

## 二、验证证据（实跑来源如实标注）

- QA（首轮）：新增 4 个后端测试 16 passed；全量 `pytest tests -q` 1075 passed/3 skipped；前端 `npm test` 205 passed、`npm run build` 成功；桌面 `desktop/tests` 62 passed。
- 架构复检（两轮，最终 PASS）：初检 M1（产物取回失败先 release）、M2（`timeout_s: 0` 被远端默认时限覆盖）与 S2–S5 修复后，工程师复跑新增 4 文件 23 passed、全量 **1082 passed/3 skipped**、前端 205、build 成功、桌面 62；架构师抽检 23+118 passed、前端 205。
- 安全复检 PASS：0 高危/0 中危/4 低危（L1/L3/L4 已修；L2 按 ADR 0044 读面现状接受并在 ADR 记录）。
- 未引入新依赖（`pyproject.toml` / `frontend/package.json` 未改）；`downstream.py` 未改。

## 三、产物路径（本轮工作区源码，尚未构建发布物）

- 后端：`src/mrouteagent/computers.py`（新）、`src/mrouteagent/computer_transport.py`（新）、`src/mrouteagent/{db,auth,app,api,tasks,agents,agent}.py`（改）
- 前端：`frontend/src/views/ComputersSettings.vue`（新）、`frontend/src/computerForm.js`（新）、`frontend/src/computers.css`（设计师）、`frontend/src/assets/computer-monitor.svg`（设计师）、`frontend/src/{main.js,i18n.js,api.js,agentForm.js,team.js}` 与相关视图/组件（改）
- 测试：`tests/computer_fixtures.py`、`tests/test_computers.py`、`tests/test_computer_transport.py`、`tests/test_computer_files.py`、`tests/test_tasks_remote.py`（新）；`tests/test_agents_api.py`、`tests/test_tokens.py`（改）；`frontend/tests/computerForm.test.js`（新）等
- 文档：`docs/adr/0130-多电脑-电脑绑定与电脑传输.md`、`docs/specs/0130-多电脑-电脑绑定与电脑传输.md`、`docs/design/ui-spec.md`、`docs/qa/`、`docs/security/`、`docs/architecture/`、`docs/releases/acceptance-MRouteAgent.md`、本记录、README 中英、`CONTEXT.md`、`stages/00–09`
- 产物校验值（sha256）：已按 GitHub Releases 流程发布（2026-12-25，tag `V0.7.0` 指向 `5311994`，含桌面测试「无 pystray」固定修复）：
  - `mrouteagent-desktop-0.7.0-windows-x64.zip`：74,128,961 B — `b7ccf44349b0a6a9916c68dc0df737cabb12bbf4e3fa0307ba49884f4622dbfa`
  - `mrouteagent-desktop-0.7.0-linux-x64.tar.gz`：54,214,454 B — `a20d003902a34b1c41b1f44b6fba0b9afc8a532a84f6d70fc35da565e5a72437`
  - `MRouteAgent-0.7.0-source.zip`：3,051,776 B — `0ef151e2931307404b2e9c9a34dda722a891ccfc8d6fe5f5bb61de06080b4290`
  - `MRouteAgent-0.7.0-source.tar.gz`：2,706,394 B — `0a78446025c1ed15a3fd94bddf531635de97ad6f397485ac0036470c0b441d57`
- 部署：已执行（2026-12-25，WSL 服务与 Windows 桌面两包，两侧 0.7.0）。

## 四、已知限制 / 后续

- P1：`codex`/`claude`/`dsh`/`pi` 多后端适配器、远程进度流、断点续传/目录同步/映射、图片附件跨机、运行中追加消息与远程任务重开、远端绑定多跳转发、聊天内联产物、CLI/TUI 管理、分组/自动择机、可选回退本机。
- 已知边界：远程对话 `/skill-name` 不展开；跨轮历史保留本机路径、会话轮 `turns/` 回报后清理（需要跨轮复用请写会话工作区根）；排队中未派发的绑定任务追加消息仍可能滞留（P1）；`GET /api/computers` 读面沿用 ADR 0044 现状（安全 L2）。
- 未验证：真实双机/公网链路（端到端为真实第二实例 + FakeLLM 回环 HTTP）、浏览器 E2E。
- 文档小瑕疵：未单独落 `stages/04-spec.md`（由实现/验收阶段记录覆盖）。
