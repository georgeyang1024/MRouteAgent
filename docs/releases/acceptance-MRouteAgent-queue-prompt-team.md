# 产品验收记录：Windows 无黑窗 + 排队消息合并为一条发给 LLM + 「agent团队」按可用自定义 agent 显隐 + 模型切换显示统一 + 群会话排序修复

- 项目代号：MRouteAgent
- 分支/工作区：`main` 工作区（HEAD `48655c6`，本轮改动**未提交 git**；含并行任务落盘的前端修复）
- 日期：2026-12-27 · 验收人：产品经理
- 验收对象：ADR 0137 / 0138 / 0139、规格 0137（票 01–05）、方案 `docs/pm/plan-MRouteAgent-queue-prompt-team.md` §9、实现与测试
- 结论：**验收通过（PASS）**。5 票 PASS；验收表 AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC5-G1..G2 / AC-G1..G2 逐条满足（AC1-W6 为人工确认项，如实带入）；安全 PASS（含复检二）、架构复检 PASS（含复检二）、QA PASS；**未部署后端、未提交、未打 tag/Release**，上线由老板另行决定。

---

## 一、验收依据

| 产物 | 路径 | 状态 |
| --- | --- | --- |
| 决策 | `docs/adr/0137-Windows子进程不弹黑窗.md`、`docs/adr/0138-排队消息合并为一条发给LLM.md`、`docs/adr/0139-agent团队按可用自定义agent显隐.md`；`0013`/`0036` 文首修订块 | 已定稿 |
| 需求/方案/决策 | `docs/briefs/MRouteAgent-queue-prompt-team-brief.md`、`docs/pm/plan-MRouteAgent-queue-prompt-team.md`、`docs/pm/decision-log.md` §7.0–§8、原型 `docs/pm/prototype-queue-prompt-team.html` | 已按评审与访谈定稿；§7.7 轮换 1 次省略次数段、§7.8 群会话排序已记入 |
| 规格 | `docs/specs/0137-queue-prompt-team.md`（`triage: ready-for-agent`；票 01–05、施工图 file:line、验收表） | 已同步 ADR 偏离、UX 采纳项与最新模型显示口径 |
| 拆票 | `.scratch/0137-queue-prompt-team/issues/01..05-*.md` | 5 票 |
| QA | `docs/qa/test-report-MRouteAgent.md` + `docs/qa/test-cases-MRouteAgent.md`（`STATUS: PASS`）、`stages/05-qa.md`（`STATUS: PASS`） | 5 票全 PASS |
| 安全 | `docs/security/security-report-MRouteAgent.md`（`STATUS: PASS`，含复检二）、`stages/06-security.md` | 0 严重/主要；低危/信息项不阻塞 |
| 架构复检 | `docs/architecture/architecture-review-MRouteAgent.md`（`STATUS: PASS` 含复检二）、`stages/07-architecture.md` | PASS |
| 实现 | `stages/04-implementation.md`（`STATUS: DONE`） | 后端 + 前端 + 文档 |

## 二、证据链（如实标注来源与命令输出）

| 阶段/来源 | 命令/证据 | 结果 |
| --- | --- | --- |
| QA 复检 | `~/mrouteagent/venv/bin/python -m pytest tests -q` | **1134 passed, 3 skipped** |
| QA 复检 | `pytest desktop/tests -q`（单独跑） | **62 passed** |
| QA 复检 | `cd frontend && npm test`；`npm run build` | **216 passed**；构建成功（`index-DtRlQ1LM.js`） |
| QA 复检 | 4 个改动 Vue 模板 `@vue/compiler-sfc` 编译 | 0 错误 |
| 工程师（票 01–03 首轮） | `tests/test_winproc.py` 16 条、`tests/test_merge_turn.py` 17 条；`test_sessions.py` 6 条旧断言按 ADR 0138 更新；`test_computer_backends.py` 环境隔离修复 | 子集 350 passed/1 skipped；`test_sessions.py` 47 passed；`test_computer_backends.py` 18 passed |
| 工程师（票 04 补完） | 前端 `npm test` / `npm run build`；Chromium 无头实测 | 216 passed；构建成功；群聊 `.messages` 936/936 无横向滚动条；原生 `<select>` 首项「👥 agent团队」 |
| 安全 | 复检 + 复检二（`add_team_message` / `_publish` status / `_migrate` 回填） | PASS；`test_winproc.py`+`test_merge_turn.py` 33 passed、`test_team.py`+`test_sessions.py` 107 passed |
| 架构 | 复检 + 复检二 | PASS；ADR 0137/0138/0139 逐条符合度核对通过 |
| 追加 bug 修复（群会话排序） | `pytest tests/test_team.py tests/test_sessions.py -q`；线上库回填实测 | 107 passed；`/api/sessions?source=team` 第一条为「调整功能」 |
| 模型显示（第 4 项） | `modelPath.test.js` 5 条、`queueCopy.test.js`、`test_activity.py`；Chromium 实测 | `npm test` 216 passed；群聊无横向滚动条 |

## 三、逐票验收（对照规格票 01–05）

| 票 | 结论 | 验收要点 |
| --- | --- | --- |
| 01 Windows 无黑窗（ADR 0137） | **PASS** | `src/mrouteagent/winproc.py::hidden_creationflags(group)`（`getattr`、不含 `DETACHED_PROCESS`、不判平台）；8 处启动点全部接入（`shell.py::_run/_version_of/wsl_available/kill_tree`、`bgshell.py::_register`、`computer_backends.py::_execute/_capture/_opencode_executable`、`changes.py::_git`、`skills.py` git clone）；POSIX 参数零变化；提示词与 `powershell` schema 未动；`tests/test_winproc.py` 16 条。AC1-W6（Windows 实机弹窗）为**人工确认项**未在本环境验证。 |
| 02 合并轮内核（ADR 0138） | **PASS** | 四项会话谓词（`source=='chat'`、`team_id==''`、`ext_source==''`、非值守 `assistant_session_id`）；放行点 `_settle_next_turn` + `start()` 启动恢复；瞬时快照、压缩轮让路、已合并行不可变；`merge_texts` 只中和大小写不敏感闭合标签；`meta.merged_from` 5 键含主行 index=1，`_decorate_task_view` 暴露 `task.merged_from`；`_drop_queued` 内部删行函数（发 `withdrawn`、删行本身不碰附件；合并处先 `link_attachments` 到主行、再对被删行 `unlink_attachments`，文件不删，`attachments.task_ids==[主行]`）；已合并行 `withdraw` 返回 `None`（API 409）、`interrupt` 按队列一轮处理；`start()` 重启蒙合并。`tests/test_merge_turn.py` 17 条 + `test_sessions.py` 旧断言更新。 |
| 03 `/skill` 装配与 API（ADR 0138 §6/§4） | **PASS** | `skills.py::attach_merged` + `agent.py:1360-1372`：合并轮按条命中并集去重，`<requested_skills>` 附块末尾，`skills_attached` 列全部；落库 `instruction`/`merged_from[].text` 不含技能全文；单条与远程会话不变。 |
| 04 前端（ADR 0138 §7 / 0139 / 第 4 项） | **PASS** | `team.js`：`hasUsableAgent(items)`、`teamOptions(options,label,showTeam=true)`、`mergedEntries(task)`、`teamTaskMeta` 走 `modelPath`；`Chat.vue`：`agentLoad{seq,cwd,status}`、防竞态 `loadAgents`、`showTeam` fail-open、隐藏即重置、`createSession` 守卫、排队区 n=1/n≥2 两套文案与合并提示、信息行/活动详情模型；`ChatTurn.vue` 合并子行（来源徽标 + 本地时间 + 各自 `MarkdownView`，`mergedEntries` 返回 null 回退 `instruction`）；`i18n.js` zh/en 新词条与 `interjectHint` 对齐 R6；`modelPath.js` 统一各处（含折叠条、TUI）；`style.css` 合并子行样式与换行兜底。`npm test` 216 passed、`npm run build` 成功、模板 0 错、Chromium 实测无横向滚动条。 |
| 05 回归与文档（含追加 bug 修复） | **PASS** | 后端全量 1134 passed/3 skipped、desktop 62 passed、前端 216 passed/build 成功；GLOSSARY 5 词条与 ADR 0138/0139 引用一致；P0-6 群会话排序（`db.py::add_team_message`、`tasks.py::_publish` status 分支、`db.py::_migrate` 幂等回填）已落盘并有 2 条测试、线上库回填已生效。 |

## 四、验收标准逐条核准（摘要；逐条明细见规格 §9 与 QA 报告）

- **AC1-W1..W6**：W1–W5 通过（`test_winproc.py` 16 条 + `test_bgshell.py` 28 条 + 提示词/schema 未变）；**W6 人工确认项**（Windows 实机/无控制台服务跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不弹黑窗）未在本环境（WSL）验证，带入发布记录。
- **AC2-Q1..Q16**：全部通过（`test_merge_turn.py` 17 条 + `test_sessions.py` 47 条 + 前端 `queueCopy.test.js`/`team.test.js` 等）。Q1 四来源合并、Q2 单条不包裹、Q3 落库含主行 5 键、Q4 下一批、Q5 附件并集（先 link 主行、解除并入行引用、文件不删，DB 断言 `task_ids==[主行]`）、Q6 压缩轮让路、Q7 插话成第 1 条、Q8 已合并行不可撤回、Q9 四谓词排除、Q10 `start()` 重启合并、Q11 闭合标签中和、Q12 排队区、Q13 历史子行、Q14 `/skill` 并集、Q15 无横向滚动条、Q16 文案两套。
- **AC3-T1..T10**：全部通过（`hasUsableAgent`/`teamOptions`/`agentLoad`/防竞态/隐藏即重置/fail-open/原生 `<select>` 不变，`team.test.js` 补用例）。
- **AC4-B1..B4**：**验收前已核准并更正**——规格 AC4-B1/B4 原为旧数字（4 条/209 passed、未写「轮换 1 次省略次数段」），已更正为 `modelPath.test.js` **5 条**、`npm test` **216 passed**、`switches==1` 只显示 `开始模型 → 最终模型`（decision-log §7.7）；`docs/pm/plan-…`、brief、decision-log §7.6/§7.7 同步；架构复检「次要 1 条」由此关闭。
- **AC5-G1..G2**：通过（`test_team_activity_puts_the_group_first_in_the_session_list`、`test_migration_bumps_stale_team_session_updated_at`；`test_team.py`+`test_sessions.py` 107 passed）。
- **AC-G1..G2**：通过（两组 pytest 分跑、`npm test`/build、术语与 ADR 修订块在位；无新增依赖）。

## 五、规格与 ADR 的口径对齐（验收时核对）

- ADR 0138 相对方案字面的 5 处偏离（四项会话谓词、`start()` 启动放行、只中和闭合标签、`merged_from` 含主行共 N 条、已合并行不可撤回）以 ADR 为准，规格 Further Notes 已列明，QA 按其测、架构按其复核 PASS。
- 交互体验师评审采纳项（U1–U6）与追加口径（§7.7 轮换 1 次省略次数段、§7.8 群会话排序 P0-6）均已落盘并纳入验收。

## 六、遗留项与如实声明（均不阻塞验收）

1. **AC1-W6（人工确认）**：Windows 实机/无控制台服务下跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 不弹黑窗，需在 Windows 实机确认（本环境 WSL 不可替代）。
2. **运行态**：8731 运行后端是 12:58 启动的旧代码——本轮后端改动**未部署**；前端静态（`index-DtRlQ1LM.js`/`index-bWOsgxb-.css`）已同步，线上库已完成群会话 `updated_at` 回填；「后续新的群活动自动更新群排序」「合并轮/黑窗/agent团队显隐等后端新逻辑」需下次部署/重启后生效。
3. **未提交 git**：全部改动仍在工作区（含他人/并行任务未提交改动，均未回退）；未打 tag、未发 Release、未改版本号。
4. **安全低危/信息项（不阻塞）**：`body.caller` 未校验长度/字符（既有行为，建议白名单）、合并块无条数/字节上限（超限机制兜底）、`skills.py:324` 用 `sys.platform` 与模块 `IS_WINDOWS` 的一致性问题。
5. **架构建议 4 条（不阻塞）**：`merge_texts` caller 白名单、合并块条数/字节软上限、`_publish` 每事件 `team_id` 查询可缓存、`skills.py:324` 平台判定一致性。
6. 后端全量 1134 passed/3 skipped 为 QA 复检与工程师实跑结果；架构/安全为抽检 + 实跑关键子集，未见相反证据。

## 七、结论

本轮 5 项改动（Windows 无黑窗、排队消息合并为一条发给 LLM、agent团队显隐、模型切换显示统一含轮换 1 次省略次数段、群会话排序修复）产品验收 **PASS**。满足进入发布记录的条件；发布状态见 `docs/releases/release-MRouteAgent-v0.7.1.md`（未提交/未部署/未打 tag，建议版本 0.7.1，上线由老板定）。
