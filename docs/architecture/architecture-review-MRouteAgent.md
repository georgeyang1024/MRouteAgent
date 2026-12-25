STATUS: PASS

# 架构复检报告：多电脑（电脑 / 电脑绑定 / 电脑传输）

项目代号：MRouteAgent · 分支 `feat/computers`（基于与 `origin/main` 0.6.1 相同的树）· 日期 2026-12-20
复检对象：ADR 0130、规格 0130（票 01–09 / AC1–AC16）、实现（`src/mrouteagent/computers.py`、`computer_transport.py` 及改动文件）、前端、QA 报告 `docs/qa/test-report-MRouteAgent.md`、安全报告 `docs/security/security-report-MRouteAgent.md`、`docs/design/ui-spec.md`。
复检方式：逐文件读实现 + `git diff` 核对 + 实跑定向测试与前端单测（下方命令）。

**结论：PASS**（第二轮复检，2026-12-20）—— 初检为 FAIL：无严重问题、2 项主要问题（失败路径丢远端产物、`timeout_s=0`（不限）在远端被换成远端默认时限）+ 6 项次要 + 5 项建议。工程师已修复 M1、M2 并补测，顺带修完 S2–S5；S1/S6 按架构裁定记录并由架构更新 ADR 0130（见 §七）。复检未见新回归，判定 **PASS**。主体架构、凭据边界、防环、文件校验与单机零回归落实良好。

> 下文 §一–§六 保留初检原文（按初检时点）；结论以本节与 §七 为准。

---

## 一、实跑命令与结果

| 命令 | 结果 |
| --- | --- |
| `~/mrouteagent/venv/bin/python -m pytest tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py tests/test_agents.py tests/test_tokens.py -q --tb=short` | **80 passed**（40.34s） |
| `~/mrouteagent/venv/bin/python -m pytest tests/test_agent.py::test_a_full_pinned_model_is_waited_for_in_place tests/test_team_fallback.py -q --tb=short` | **24 passed**（4.67s，含工程师修的基线项） |
| `cd frontend && npm test` | **205 passed**（0 fail） |
| 全量 `pytest tests -q` / `desktop/tests -q` / `npm run build` | 本轮未重跑；引用 QA 报告实跑结果（1075 passed/3 skipped；62 passed；构建成功），本轮抽检的关键子集与前端单测均绿，未见相反证据 |
| `git status --short` | 改动均在 `feat/computers` 工作区未提交；`pyproject.toml`/`frontend/package.json` 未改（无新依赖）；`downstream.py` 未改 |

---

## 二、符合性核对（通过项）

| 方面 | 结论 | 证据 |
| --- | --- | --- |
| 结构/职责 | ✅ 通过：新增 `computers.py`（校验/视图/测试连接/远端装配/输出目录）与 `computer_transport.py`（客户端/控制器派发/远端路由/工作区），面板 API 留在 `api.py`；`TaskManager._run_one` 单一接缝 | `computers.py:1-6`、`computer_transport.py:1-7`、`tasks.py:1684-1727` |
| 数据层与迁移 | ✅ 通过：`computers` 表 `CREATE IF NOT EXISTS`、`tokens.computer` 按 `PRAGMA` 检查后 `ADD COLUMN`、`settings.instance_id` 持久化；未删列/未破坏旧库；不配电脑不进新分支 | `db.py:253-277,766-771`、`computers.py:39-47`、`tasks.py:1663-1684` |
| 凭据与访问控制 | ✅ 通过：`ComputerGate` 最外层强制 `/api/computer/*` 全方法 `computer` 位、带 `Origin` 403、电脑专用令牌禁其它 API/`/mcp`/`/auth/check`；管理员位不隐含；`computers.token` 只写不读（`token_set`+掩码） | `app.py:161-203`、`auth.py:41-50`、`computers.py:309-328`、`api.py:3219-3301` |
| 独立于 downstream MCP | ✅ 通过：`downstream.py` 未改；电脑传输是独立 `/api/computer/*` REST JSON；错误体 `{"detail","code"}` | `git status` 无 `downstream.py`；`computer_transport.py:159-160,883-885` |
| 防环/防自指（协议层） | ✅ 通过：`origin_instance_id==自身`→`self`；`visited` 命中或 `computer_hop>3`→`loop`；本机握手 `instance_id==本机`→`self`；`team_hop` 未动 | `computer_transport.py:939-951,616-617`、`computers.py:557-559` |
| 执行与上下文 | ✅ 通过（主路径）：无状态远端，文本转写截断 + 当前指令 + `extra_system`（`<agent_team>`）；远端用自身模板/模型/技能/MCP；钉死模型缺失失败；缺失技能/MCP 回 warning；项目级上下文不随轮；远端任务 `source=computer` 隐藏会话、任务列表可见；本机写回 user/最终回复；统计只记 `meta.computer_stats` | `computer_transport.py:268-295,405-456`、`computers.py:585-754`、`agent.py:432-441,845-846,1237-1248,1348-1360`、`api.py:633,2159-2187` |
| 值守钳制 / `compact` 恒本机 | ✅ 通过：`SCENARIO_CLAMPS` 加 `computer→assistant` 并 warning；`_remote_target` 对 assistant/compact 返回空 | `agents.py:38-50,596-610`、`tasks.py:1625,1641-1642` |
| 文件通道安全 | ✅ 通过（成功路径）：仅 `[文件 …]` 显式常规文件、重写仅发远端指令、去重/改名、50MB/200MB/200 文件、路径/符号链接/sha256/大小校验、本机原子落盘与逐组件 symlink 检查 | `computer_transport.py:309-368,517-550,722-757` |
| 状态回写与失败口径 | ✅ 通过：派发连接/认证/权限/不兼容回写状态，恢复 online；延迟/版本仅测试连接更新；本机侧失败与远端执行失败不改在线状态；不回退本机、不重试、取消/重启尽力通知远端 | `computers.py:368-404`、`computer_transport.py:572-712`、`tasks.py:444-453` |
| 前端与文档 | ✅ 通过：`ComputersSettings.vue`/`computerForm.js`/i18n/Agent 编辑器/团队与任务可见性/README 中英更新；无新增依赖 | `frontend/src/views/ComputersSettings.vue`、`computerForm.js`、`git diff README*.md` |
| 既有行为修正说明 | ℹ️ 工程师去掉了 `agent.py` 里「钉死模型满载即清空 pinned」的预检（`scheduler.full`），使 `test_agent::test_a_full_pinned_model_is_waited_for_in_place` 与 `test_team_fallback::test_member_pinned_busy_falls_back_to_team_model` 通过。这是基线既有 ADR 0023/0102/0128 的行为修正，不属于多电脑范围但在本次一并修复；已实跑通过（24 passed），应写入验收说明，不算违规 | `agent.py` diff、实跑命令 2 |

---

## 三、问题清单

### 严重
无。

### 主要（必须修复后复检）

**M1 · 产物取回失败时仍先 release 远端工作区，删掉唯一远端副本**
- 位置：`src/mrouteagent/computer_transport.py:672-684`
- 证据：`status in ("succeeded","over_limit")` 分支在检查 `fetch_err` 之前执行 `await client.release(remote_task_id)`（:676）并把 `computer_released=True` 写进 meta（:682），随后才 `if fetch_err is not None:`（:683）。当产物下载失败、sha256/大小不符或本机写盘失败时，远端本轮 `outputs/` 已被删除，无法再从远端取回。
- 违反：ADR 0130 §3（:47「取回成功后通知远端清理」）、§5（:65「失败/未取回的按 7 天」）、规格 §4.5（:148「成功取回后 `POST release`」）、§3（:161「AgentTask 成功后才删，失败/异常按 7 天清扫」）。
- 修复：仅当 `fetch_err is None` 时调用 `release` 并记 `computer_released=True`；失败时保留远端工作区交 7 天清扫（已校验通过的本地产物按规格可保留），`computer_error_code` 记 `fetch_err.code`。补测试：让下载/校验/本地写入失败，断言未释放远端或远端 `outputs/` 仍可取，任务失败文案含文件名与原因。

**M2 · `timeout_s: 0`（不限）在远端被替换成远端默认 `task_timeout_s`（1800s），且无时限时控制器另有 24h 硬上限**
- 位置：`src/mrouteagent/computer_transport.py:1008-1011,1080-1081`、`src/mrouteagent/tasks.py:1766-1788`、`src/mrouteagent/defaults.py:23`、`src/mrouteagent/computer_transport.py:42-43,644`
- 证据：agent YAML 允许 `timeout_s: 0` 表示不限（`agents.py:197-203`），ADR Q9 要求随轮下发的 `timeout_s` 在本轮生效；但远端提交把 `deadline_s=0` 落成 `timeout_s=None`（`computer_transport.py:1081`），远端 `TaskManager._time_limit` 的 `if task.get("timeout_s")` 对 None/0 不命中（`tasks.py:1774`），于是回落到远端系统 `task_timeout_s`（默认 1800s，`defaults.py:23`）或 `chat_timeout_s`。控制器侧 `time_limit=0` 时 `total_limit=POLL_MAX_S=24*3600`（`computer_transport.py:43,644`），也不是不限。
- 影响：绑定电脑的 AgentTask 若 agent 设 `timeout_s: 0`（或远端节点改过 `task_timeout_s`/`chat_timeout_s`），会在远端被静默套用另一条时限，到点以 `over_limit` 终止；与「0=不限」「未定义 key 用随轮装配值、不重读远端系统默认」两个已定稿口径冲突。
- 修复：让「无时限」在远端可表达——例如在远端任务 meta 写显式 `computer_deadline`（`null`=不限、数值=秒）并让 `_time_limit` 优先读取；或把 `deadline_s` 用独立字段区分 0 与缺省；取消或明确文档化 24h 兜底对无时限任务的截断。同步修正规格 :131 的 `timeout_s=deadline_s or None` 描述。补测试：`timeout_s: 0` 绑定电脑且远端 `task_timeout_s`/`chat_timeout_s` 调小到 1s 时，任务不被系统默认时限截断；有时限时两端按同一时限收尾。

### 次要（可随本次修复顺带处理或记录后修）

- **S1 · AC5「远端本地 agent 绑定可再转发一跳」未实现且 QA 仍判 PASS**：`tasks.py:1631-1632` 对所有 `meta.computer_remote` 任务直接返回空（永不转发，安全上更保守），但 ADR 0130 :33/:97 与规格 AC5 :295 写的是「远端本地配置 agent 绑定下一台电脑时可转发（`visited+自身`、`hop+1`）、第 4 跳被拒」。`tests/` 无转发用例；QA 报告 :43-45 的 AC5 证据只覆盖 `self`/`loop` 拒绝。建议：接受实现的更保守口径（P0 远端不转发，列为 P1），修订 ADR/规格 AC5/QA 记录；若要保留转发则补实现与测试。
- **S2 · 追加消息/重开与绑定电脑任务的交互未处理**：`send_message`（`tasks.py:1233-1263`）对运行中的远程任务仍把消息写入队列，但远端派发只发 `task["instruction"]`、`_finish(..., reopen_unread=False)`（`tasks.py:1717-1725`），消息永不读取也不报错；对已结束的远程任务会 `_reopen` 并用同一 `idempotency_key` 重发、context 变化 → 远端 409 `conflict`（`computer_transport.py:1029-1033`），错误显示「同一幂等键的载荷不同」。规格 :332 已把「运行中追加消息」列 P1，但未覆盖「重开」。建议：对已绑定/派发过的远程任务在 `send_message` 直接抛清晰的 `TaskMessageError`（「绑定电脑的任务暂不支持追加消息/重开（P1）」），或重开时改用新幂等键；补测试。
- **S3 · 握手/测试连接对「是 HTTP 服务但不是 MRouteAgent」返回 `not_found` 而非 `incompatible`**：`ComputerClient._request` 把 404 映射为 `not_found`（`computer_transport.py:220`）；`hello` 失败时 `run_remote_turn` 传 `not_found` 给 `error_text`（:615），文案变成「电脑「x」不存在（可能已被删除）」（`computers.py:411-412`），测试连接也返回 code `not_found`（`computers.py:541-555`），与 PRD「不是 MRouteAgent 节点 → 不兼容」的分类不符。建议 `hello` 层把 404/405/HTML/JSON 错误统一归 `incompatible`（或至少在 `test_connection`/`run_remote_turn` 的 hello 分支里映射）。
- **S4（安全 L1）· 上传/JSON 请求体无预读上限**：`computer_upload_input` 在 `await request.body()`（`computer_transport.py:1130-1135`）之后才判 50MB，chunked 无 `Content-Length` 时可先耗尽内存；`body_json`（:898-905）同样无上限。端点已有 `computer` 令牌门槛（令牌本身可派活执行），风险受限，但应加流式读取上限（如按 `MAX_INPUT_BYTES+1` 分块累计即拒）与 JSON 体积上限。
- **S5（安全 L3/L4 + 边界）· 路径与工作目录小缺口**：`task_output_dir` 的 `re.match(r"[A-Za-z0-9_.-]+", task_id)` 未锚定结尾且允许 `.`/`..`（`computers.py:456-459`；当前 API 先 `db.get_task` 再解析，不可达，但应加 `\Z` 与拒绝 `.`/`..`）；`prepare_inputs` 只查引用路径末段是否符号链接（`computer_transport.py:330-332`），未逐级检查父目录；`normalize_workdir` 允许根目录 `/`（`computers.py:113-117`），会把 `tasks/`/`sessions/` 建在根下。建议分别补强。
- **S6（安全 L2）· `GET /api/computers` 按 ADR 0044 读面开放，未鉴权可读 `token_mask`（首尾各 4 字符）、`url`、`workdir` 与绑定 agent**：`computers.py:309-328`，与 ADR 0044 读面策略一致、属已接受边界，但新增了暴露面。建议评估对未带令牌读请求去掉 `token_mask`/`workdir`/`url`（或至少 `token_mask`），或明确写入安全接受说明。

### 建议

- **A1 · 远程对话 `/skill-name` 不展开**：远端任务跳过 `skills.attach`（`agent.py:1289-1293`），远端路径也因 `computer_remote` 跳过，用户输入 `/skill-name` 在绑定电脑的对话里不会附带远程技能正文。可列为已知限制（写进规格/README）或由远端按自身系统技能展开。
- **A2 · 跨轮历史里的 `[文件 <本机路径>]` 未重写、会话轮 `turns/` 取回后即删**：`build_context` 原样转写历史（`computer_transport.py:268-295`），下一轮远端看到的是本机绝对路径；`_release_workspace` 对会话轮删 `turns/<task_id>/`（:808-826，规格 §3 已写明）。跨轮可用文件应写在会话根（环境说明已告知）或由用户重新附加；建议在已知限制/README 写明，避免误以为上一轮输入仍在远端。
- **A3 · 性能热点**：`computers.bound_agents` 每次 `GET /api/computers` 对每台电脑扫描 `sessions` 与 agent 文件（`computers.py:257-306`、`list_items:331-332`）；`db._team_item` 每条群消息查电脑/构造视图（`db.py:1167-1190`）；远端幂等查询对 `tasks` 全表 `json_extract`（`computer_transport.py:1024-1028`）。当前规模可接受，建议后续加缓存/索引（如幂等键列）。
- **A4 · 重启遗留远程任务的取消**：`start()` 用 `cancel_leftover` 尽力取消（`tasks.py:444-453`、`computer_transport.py:482-514`），逻辑正确；注意该路径在事件循环未就绪时静默跳过，属可接受降级。
- **A5 · 基线调度修正的归属**：`agent.py` 对钉死模型满载的修正是让既有 ADR 0023/0102/0128 测试转绿所必需，不应回退；建议在 QA/验收记录中单独注明，避免复检误判为范围外改动。

---

## 四、对安全报告 4 条低危的判断

- L1 请求体预读上限 → 维持**低危/次要**（见 S4），随 M1/M2 一并修更好。
- L2 `GET /api/computers` 读面暴露 → **次要/已接受边界**（见 S6，ADR 0044 既定；建议减少未鉴权字段）。
- L3 `task_output_dir` task_id 正则未锚定 → **低危**（当前不可达，S5 顺带修）。
- L4 `prepare_inputs` 仅查末段符号链接 → **低危**（引用文件由用户显式给出，S5 顺带修）。
四项均不单独构成阻塞；M1/M2 才是本轮复检 FAIL 的原因。

---

## 五、QA 遗留风险核对

- QA 已如实写明「真实双机/公网链路未覆盖」「前端无浏览器 E2E」「未提交未部署」；本轮复检同意这些风险不夸大、不判失败。
- 但 QA 报告「AC1–AC16 逐条通过」在 **AC5** 上证据不足（转发条款未实现也未测，见 S1）；**AC11** 未覆盖产物取回失败路径（M1 所在）；**AC7/AC10** 未覆盖 `timeout_s: 0`（M2 所在）。修复后 QA 需重跑并修正 AC 记录。
- 前端 `npm test` 本轮实跑 205 passed 与 QA 一致。

---

## 六、复检门槛

1. 修复 M1、M2（代码 + 补测），按 S1 同步 ADR/规格/QA 口径（由产品/架构确认；本报告意见：P0 接受「远端不转发」，AC5 条款改为 P1/删除转发要求，并如实在 QA 报告撤回该子句的 PASS）。
2. 顺带处理 S2–S5；S6/A1/A2 至少写入已知限制或接受说明。
3. 复跑：`tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py`、全量 `pytest tests -q`、`cd frontend && npm test && npm run build`、`pytest desktop/tests -q`（单独跑），在文档中贴命令与输出；不改单机路径、不引入新依赖、不提交 git。
4. 完成后重新提交架构复检（更新本报告与 `stages/07-architecture.md` 的状态）。

---

## 七、第二轮复检（2026-12-20，结论 PASS）

**实跑命令与结果（本轮）**
- `~/mrouteagent/venv/bin/python -m pytest tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py -q --tb=short` → **23 passed**（42.21s，含新增 7 条用例）。
- `~/mrouteagent/venv/bin/python -m pytest tests/test_tasks.py tests/test_task_agent.py tests/test_task_messages.py tests/test_team.py -q --tb=short` → **118 passed**（103.53s；覆盖本轮改动的 `_time_limit`/`send_message` 既有行为）。
- 工程师报告的全量 1082 passed/3 skipped、前端 205 passed + build 成功、desktop 62 passed 本轮未重跑，未见相反证据；`git diff --name-only` 未包含 `downstream.py`、`pyproject.toml`、`frontend/package*.json`。

**逐项核对**
- **M1 已修**：`computer_transport.py:696-711` —— 仅 `fetch_err is None` 时 `client.release` 并记 `computer_released=True`；失败时保留远端工作区、`computer_error_code=fetch_err.code`、不写 release 标记。测试 `tests/test_computer_files.py:299 test_output_fetch_failure_keeps_remote_workspace` 模拟产物损坏，断言本机任务 failed + `computer_error_code=checksum`、远端 `outputs/out.txt` 仍在、远端任务 `computer_released=False`、本机不落损坏文件。
- **M2 已修**：`computer_transport.py:666-684,1097` + `tasks.py:1774-1792` —— 远端任务 meta 记 `computer_deadline`（`null`=不限，数值=秒），远端 `_time_limit` 优先读取此项，不再回落到远端 `task_timeout_s`/`chat_timeout_s`；控制器 `time_limit<=0` 时 `total_limit=None`（取消 24h 硬上限，`POLL_MAX_S` 已移除）。测试 `tests/test_tasks_remote.py:283 test_remote_timeout_zero_is_unlimited_not_remote_default`（远端 `task_timeout_s=1`、模型睡 1.2s，任务仍 succeeded，`meta.computer_deadline is None`）。
- **S2 已修**：`tasks.py:1249-1256` —— `send_message` 对 `meta.computer_id` 或 `computer_remote` 任务抛 `TaskMessageError`（运行中与已结束都不静默滞留、不再同幂等键重开）；测试 `tests/test_tasks_remote.py:317 test_appending_messages_to_remote_task_is_refused`。残余小口：绑定了电脑但**尚在排队未派发**的远程任务 meta 里还没有 `computer_id`，此时追加的消息仍会滞留到远端运行且不被读取（P1 范围内；建议后续在入队/派发时也拒绝，不阻塞本次）。
- **S3 已修**：`computer_transport.py:254-261` —— `hello()` 把 HTTP 404/缺端点映射为 `incompatible`（文案「不是兼容的 MRouteAgent 电脑节点」），测试连接/派发不再误报「电脑不存在」；测试 `tests/test_computers.py:184 test_non_mrouteagent_server_is_incompatible`。
- **S4 已修（安全 L1）**：`computer_transport.py:928-943,1170` —— 新增 `read_limited`，`Content-Length` 预检 + 流式分块累计，JSON 体上限 1 MB、输入上传上限 50 MB，超限 413 `too_large`；测试 `tests/test_computer_transport.py:168 test_request_body_and_input_upload_limits`。
- **S5 已修**：`computers.py:456-460` task_id 用 `re.fullmatch` 且拒 `.`/`..`；`computer_transport.py:126-139,353` `_has_symlink_component` 逐段检查输入路径；`computers.py:113-127` 拒绝 `/` 与 `C:\` 根目录；测试 `tests/test_computers.py:199 test_root_workdir_is_rejected` 等。
- **S1 已裁定并同步 ADR**：P0 接受「远端不转发」（`tasks.py:1631-1632` 对所有 `computer_remote` 任务返回空，更保守、无环风险）；已修订 `docs/adr/0130-多电脑-电脑绑定与电脑传输.md`（§2/:33、Consequences/:97 与文末「复检修订」），把「远端本地绑定再转发一跳」降为 P1。**待产品同步**：`docs/specs/0130-…` AC5（:295）与 QA 报告 AC5 的「可转发一跳」子句须改为 P0 不转发（文档同步，不阻塞验收）。
- **S6 已裁定**：`GET /api/computers` 读面沿用 ADR 0044（`computers.py:309-328` 仅 `token_mask`/`url`/`workdir`，永不回令牌明文），接受现状并写入 ADR 复检修订；进一步收紧列后续事项。
- **A1–A5 维持**：`/skill-name` 远端不展开、跨轮历史本机路径、性能热点、重启取消兜底仍为已知限制/建议；基线调度修正仍在（`test_agent`/`test_team_fallback` 已随上轮 24 passed 验证）。

**结论**：初检 M1/M2 与 S2–S5 已修复并由代码+实跑测试确认，ADR 已同步，无新引入的主要/严重问题；**本报告与 `stages/07-architecture.md` 状态更新为 PASS**。发布前请产品经理在验收记录里同步 S1 的规格 AC5/QA 文本并对齐 ADR 0130。
