STATUS: DONE

# 汇报记录：本轮 0137（Windows 无黑窗 / 排队消息合并为一条发给 LLM /「agent团队」按可用自定义 agent 显隐 / 模型切换显示统一 / 群会话排序修复）

- 日期：2026-12-27 · 记录人：产品经理（按助手统筹落盘，含对抗与风控意见原文转述）
- 汇报口径：**代码已实现并通过验收，尚未部署生效——不能宣称全部完成/已上线**
- 风险定级（对抗与风控）：**RISK: 高**（见 §四，如实转述、未弱化）

## 一、结论与口径

- 本轮代码在 QA 逐票 PASS、安全 PASS（含复检二）、架构复检 PASS（含复检二）、产品验收 PASS 的意义上已完成。
- **8731 运行进程仍是 12:58 启动的旧后端**：黑窗修复、排队合并、`/agents` 显隐、后续新群活动自动更新排序均需下次**部署/重启**才生效；当前仅**前端静态资源**（`index-DtRlQ1LM.js` / `index-bWOsgxb-.css`，已同步）与**线上库一次性回填**（群会话 `updated_at`）生效。重启会中断在跑轮次。
- **Windows 实机黑窗（AC1-W6）未人工确认**：WSL 环境只能做 flags monkeypatch 断言，不能验证真实弹窗是否消失；不能宣称第 1 项已「消除」。
- 未提交 git、未打 tag、未构建发布资产（建议版本 0.7.1，见 `docs/releases/release-MRouteAgent-v0.7.1.md`）。

## 二、做了什么（5 项）

1. **Windows 子进程不弹黑窗（ADR 0137）**：新 `src/mrouteagent/winproc.py::hidden_creationflags(group)`（`CREATE_NO_WINDOW`，可选 `CREATE_NEW_PROCESS_GROUP`，禁用 `DETACHED_PROCESS`，不判平台），接入 8 处启动点（`shell.py::_run/_version_of/wsl_available/kill_tree`、`bgshell.py::_register`、`computer_backends.py::_execute/_capture/_opencode_executable`、`changes.py::_git`、`skills.py` git clone）；提示词与工具 schema 不改；POSIX 参数不变。
2. **排队消息自动整合（ADR 0138，修订 ADR 0013/0036）**：人发 `panel` / 定时任务 `schedule` / `exec_run_then` 回送 `delivery` 在会话忙时自动排队不打断；普通对话（四项谓词：`source=='chat'`、`team_id==''`、`ext_source==''`、非值守 `assistant_session_id`）在当前轮结束后的放行点（`_settle_next_turn` + `start()` 启动恢复）把全部 queued `chat` 行按发送顺序收拢为一条 `<queued-messages>` 合并块、只开一轮；队首为主行（复用 receipt），其余并入后删除（发 `withdrawn`；附件并集先 `link_attachments` 主行、再 `unlink_attachments` 并入行，文件不删）；`meta.merged_from` 含主行共 N 条并由 `_decorate_task_view` 暴露 `task.merged_from`；单条原样成轮；压缩轮让路；已合并行不可撤回（`withdraw` 返回 `None`）、`interrupt` 整块取消；只中和大小写不敏感的 `</queued-message>`/`</queued-messages>`；`/skill` 在 `Agent.run` 装配层按条命中并集去重；界面按 `merged_from` 渲染 N 条子行（来源徽标 + 本地时间 + 各自 `MarkdownView`），排队区 n=1/n≥2 两套文案。
3. **「agent团队」按可用自定义 agent 显隐（ADR 0139）**：`/agents` 成功返回至少一条 `ok===true` 才在新建对话原生 `<select>` 显示「👥 agent团队」（`hasUsableAgent` + `teamOptions(showTeam=true)`）；`agentLoad{seq,cwd,status}` 防竞态、fail-open、隐藏即重置；**只改前端显隐，后端建群接口不变（直接调接口仍可建出只有通用成员的群）**；设置对话弹窗、胶囊、`@` 补全不变。
4. **模型切换显示统一（decision-log §7.5/§7.6/§7.7）**：`frontend/src/modelPath.js` 统一为「开始模型 →（轮换 N 次）→ 最终模型」；**轮换 1 次只显示 `开始模型 → 最终模型`，≥2 次才显示次数**；单模型原样；`title` 完整序列；轮换次数优先取 trace failover 次数、缺省取不同模型数减 1；应用于群时间线/成员会话信息行、接入查看器 `TurnBrief`、任务列表、任务详情、对话活动详情、模型切换折叠条 `modelSwitchSummary`、TUI `/activity`；同时消除群时间线横向滚动条。
5. **群会话排到最前（P0-6，decision-log §7.8）**：`db.py::add_team_message` 写群消息后更新群容器 `updated_at`；`tasks.py::_publish` 的 `status` 分支对 `team_id` 会话同步更新群容器；`db.py::_migrate` 幂等回填（最近群消息时间与成员任务时间最大值，`MAX(updated_at,…)` 不回退）；线上库已回填，`/api/sessions?source=team` 首条为群「调整功能」。

**改动文件**：后端 `winproc.py`（新）、`tasks.py`、`agent.py`、`skills.py`、`api.py`、`db.py`、`tui/mrouteagent_tui/view.py`；测试 `tests/test_winproc.py`（16）、`tests/test_merge_turn.py`（17）、`test_sessions.py`（6 条旧断言更新）、`test_computer_backends.py`、`test_team.py`（+2）、`test_activity.py`。前端 `modelPath.js`（新）、`team.js`、`Chat.vue`、`ChatTurn.vue`、`i18n.js`、`style.css`、`util.js`、`TurnBrief.vue`/`turnBriefs.js`、`TaskList.vue`、`TaskDetail.vue`；测试 `modelPath.test.js`（5）、`queueCopy.test.js`（新）、`team.test.js`。文档：`stages/00..09`、brief、research、`docs/pm/`（方案/决策/原型）、ADR 0137/0138/0139 及 0013/0036 修订块、`GLOSSARY.md`、规格 0137、5 张 to-tickets、QA/安全/架构报告、验收与发布记录。

## 三、报告路径与 STATUS

| 环节 | 路径 | STATUS |
| --- | --- | --- |
| 实现 | `stages/04-implementation.md` | DONE |
| QA（逐票 01–05） | `stages/05-qa.md`、`docs/qa/test-report-MRouteAgent.md`、`docs/qa/test-cases-MRouteAgent.md` | PASS |
| 安全（含复检二） | `stages/06-security.md`、`docs/security/security-report-MRouteAgent.md` | PASS |
| 架构复检（含复检二） | `stages/07-architecture.md`、`docs/architecture/architecture-review-MRouteAgent.md` | PASS |
| 产品验收 | `stages/08-acceptance.md`、`docs/releases/acceptance-MRouteAgent-queue-prompt-team.md` | DONE / PASS |
| 发布记录 | `stages/09-release.md`、`docs/releases/release-MRouteAgent-v0.7.1.md` | DONE（建议 0.7.1，**未发布**） |
| 本轮汇报 | 本文件 | DONE |

## 四、验证证据（成员自述，汇报人未独立复跑；风控亦未独立复跑）

- `pytest tests -q` → **1134 passed, 3 skipped in 554.89s**；`pytest desktop/tests -q`（单独跑）→ **62 passed**；关键子集 146 passed/1 skipped；群会话排序两例 + `test_sessions`/`test_team` → **107 passed**；`test_winproc.py` 16 条、`test_merge_turn.py` 17 条。
- `cd frontend && npm test` → **216 passed**；`npm run build` 成功（`index-DtRlQ1LM.js` 747,974 B sha256 `5f1eb955…2db81b`、`index-bWOsgxb-.css` 105,611 B sha256 `bb83b78d…8f746d`）；4 个改动 Vue 模板编译 0 错误。
- Chromium 无头实测：群聊 `.messages` 936/936 无横向滚动条；轮换 1 次显示 `open-go/muse-ember-1.1-free → cpa/gpt-5.6-luna`（2 次为 `a → 轮换 2 次 → c`）；线上回填后 `/api/sessions?source=team` 首条为「调整功能」。

## 五、对抗与风控审查意见（原文要点如实转述，未弱化）

**总体风险级别：RISK: 高**。审查范围：拟汇报摘要、验收/发布文档、`stages/04..09`、QA/安全/架构报告、规格、ADR 0137/0138/0139、brief、核心源码与新增测试、记忆 #88/#95/#126/#136/#137；风控无命令执行权限，所有测试输出/git 状态/8731 进程版本均未独立复跑，Windows 实机黑窗与真实点击式浏览器 E2E 未验证。

| # | 级别 | 问题 | 风控建议 |
| --- | --- | --- | --- |
| 1 | **高** | 交付口径风险（未部署/未生效）：`release-MRouteAgent-v0.7.1.md:5,61`、`acceptance…md:7,66`、`stages/09-release.md:7-8`、记忆 #88/#95 均写明未发布/未提交/未打 tag/后端未部署，8731 仍是 12:58 旧后端；「合并后发给 LLM」纯属后端行为，旧进程不具备。拟汇报把五项写成「完成」易让老板误以为已生效 | 口径限定「代码已实现并通过验收，待部署生效」，单列已生效范围（前端静态 + 一次性回填）与未生效范围，并说明部署需重启会中断在跑轮次；汇报人：assistant |
| 2 | **高** | 核心验收项未验证（Windows 实机黑窗 AC1-W6）：Linux monkeypatch 仅锁 flags，真实弹窗效果 WSL 不可验证，而它是老板第 1 条诉求 | 在 Windows 实机/桌面版跑 `powershell` 工具、后台 `.ps1`、`exec_run_then` 后再称已修复；否则显著标注「仅代码层完成，实机待确认」；汇报人：qa |
| 3 | 中 | 证据链与汇报门槛未闭环：`stages/10-report.md` 原首行 `PENDING`、正文仍是上一轮「多电脑」；助手自述未独立复跑所有命令（记忆 #126 要求核对最新报告并写 10-report） | 补写本轮 `stages/10-report.md`（本文件，已落盘）或把「未独立复跑」列为结论限制并声明 |
| 4 | 中 | 合并轮提示词面与数据合规边界：`api.py:1835,1840` `body.caller.strip()` 未校验枚举/长度，`tasks.py::merge_texts` 原样拼入 `caller="..."`；`tasks.py:1247-1259` 无条数/字节上限；`agent.py:1365-1372` 合并原文连同技能全文发往 LLM；只中和闭合标签、未中和伪造开标签。`caller` 含 `"` 可破坏属性并伪装 `schedule`/`delivery` 来源；极端排队量可把大量原文送入外部 LLM，若含个人信息/凭据/受监管数据存在数据外发与合规评估缺口（**风险提示，不构成正式法律意见**） | `body.caller` 加 `[A-Za-z0-9:_-]{0,64}` 白名单；合并块加条数/字节软上限并分批；原文进入第三方 LLM 的数据范围由老板确认；汇报人：security-engineer |
| 5 | 中 | ADR/规格与实现在附件 unlink 语义上字面矛盾：ADR 0138:77 / 规格:296 写「不 unlink 附件」，实现 `tasks.py:1284-1288` 先 `link_attachments(主行)` 再对被删行 `unlink_attachments`；实现效果更优但文档相反 | 把 ADR 0138 §4 与规格 AC2-Q5 措辞改为「不删文件、先 link 主行再解除并入行引用」，并补 DB 断言（**本轮已回写**，见 §六） |
| 6 | 中 | 兼容口径/文档残留矛盾：`brief:46` 仍写「相邻去重后轮换 N 次 = 序列长度-1」；`docs/qa/test-report-MRouteAgent.md:133` 仍写旧数字「4 条/209 passed」「总是显示轮换 N 次」 | 同步 brief:46 与 QA 报告 §六（**本轮已回写**，见 §六） |
| 7 | 中 | 第 3 项仅前端显隐，后端仍可建空壳群（`api.py:923-949` `body.team` 不检查可用自定义 agent） | 向老板明确「仅隐藏入口，后端建群接口不变」，必要时追加后端校验 |
| 8 | 低 | 性能与回填覆盖局限：`tasks.py:2165-2173` 每 status 事件多 `SELECT team_id` + `UPDATE`；`db.py:741-751` 回填只按群消息与成员任务时间取 MAX | 与架构建议 #4、安全复检二一致，不阻塞 |

**风控对派活/各成员提交的审查**：本轮未见广告/知产/不正当竞争/用工/税务/出口管制等直接法务红线；第 4、5 项并入 ADR 0138 后果未单独立 ADR（架构师裁定）已如实说明。主要风险不是派活本身，而是把「已验收」与「已上线生效」混同。核实一致：黑窗 flags 矩阵、合并轮四项谓词/瞬时快照/主行 `merged_from`/`withdraw` 返回 `None`/`_drop_queued`/`start()` 放行、`/skill` 并集、`task.merged_from`、显隐三态与竞态、轮换 1 次省略次数、群排序三层修复均与 ADR/老板口径一致；未发现「宣称已部署/已提交」的虚假陈述。需纠正项见上表 #1/#5/#6/#3。

## 六、风控意见逐条核对与处置（产品经理收口）

- **#1 采纳**：本汇报标题/结论已限定为「代码已实现并通过验收，尚未部署生效」；已单列生效/未生效范围与重启影响（§一）。
- **#2 采纳**：AC1-W6 保持**人工确认项**，不宣称黑窗已消除（§一、验收/发布记录均如实登记）。
- **#3 已处置**：`stages/10-report.md` 由本文件重写（STATUS: DONE，涵盖本轮 5 项与风控意见）；「汇报人未独立复跑」写入 §四。
- **#4 记录并交老板决策**：`body.caller` 白名单、合并块条数/字节软上限列为后续安全加固建议（不阻塞本轮）；**合并原文进入外部 LLM 的数据范围需老板知悉/确认**（风险提示，非法律意见）。
- **#5 已回写**：`docs/adr/0138-排队消息合并为一条发给LLM.md` §4/§8/Consequences 与 `docs/specs/0137-queue-prompt-team.md` §3/§4/AC2-Q5 改为「不删文件；先 `link_attachments` 主行、再对被删行 `unlink_attachments` 解除引用；`_drop_queued` 自身不碰附件」；并核实 `tests/test_merge_turn.py` 已断言 `db.get_attachment(img)["task_ids"] == [主行]`（文件保留、旧行引用已清），风控「未核实」项确认已覆盖。
- **#6 已回写**：`docs/briefs/MRouteAgent-queue-prompt-team-brief.md` §6.1 目标与 `docs/qa/test-report-MRouteAgent.md` §六改为「轮换次数优先取 trace failover 次数、缺省取不同模型数-1；单模型原样；轮换 1 次省略次数段、≥2 次才显示次数；`modelPath.test.js` 5 条、`npm test` 216 passed」，标注产品经理已回写、残留关闭。
- **#7 记录**：第 3 项按 ADR 0139 定稿为**仅前端隐藏入口，后端建群接口不变**；向老板如实说明，如需后端拒绝 `team:true`（无可用自定义 agent 时）可另行追加。
- **#8 记录**：与安全/架构非阻塞项一并留档（`_publish` 每事件查询可缓存等），不阻塞。
- **无异议**：风控对实现与 ADR 一致性的核实、以及「未发现虚假部署陈述」的判断。

## 七、建议向老板如实汇报的要点

1. 本轮 5 项功能/修复**代码已实现、三路检查 PASS、产品验收 PASS**；**尚未部署生效**（8731 仍是旧后端），部署/重启后生效，重启会中断在跑轮次；当前仅有前端静态与群会话排序一次性回填生效。
2. Windows 实机黑窗（AC1-W6）需在真机确认后才能称「已消除」。
3. 未提交 git、未打 tag、未发布；建议版本 0.7.1，是否提交/部署/发版由老板决定。
4. 对抗与风控定级 **RISK: 高**，意见如上（未部署生效口径、实机未验证、caller 未校验与合并块无软上限、合并原文进外部 LLM 的数据范围需知悉、附件 unlink 文档已回写、显隐仅前端、性能低危）。
5. 已回写的文档修正：ADR 0138/规格 AC2-Q5 附件引用语义、brief §6.1、QA 报告 §六、验收/发布记录口径。
