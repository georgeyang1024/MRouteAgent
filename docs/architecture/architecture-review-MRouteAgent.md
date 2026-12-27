STATUS: PASS

# 架构复检：Windows 无黑窗 + 排队合并轮 + agent团队显隐 + 模型显示统一（2026-12-27）

项目代号：MRouteAgent · 规格 0137 / ADR 0137、0138、0139 · 复检轮次：第 1 轮
前置结论：QA `docs/qa/test-report-MRouteAgent.md`（PASS：后端 1134 passed/3 skipped、桌面 62 passed、前端 216 passed、`npm run build` 成功）、安全 `docs/security/security-report-MRouteAgent.md`（PASS，3 条低危/信息项均不阻塞）。
本报告为三路检查的最后一路；结论 **PASS**，严重/主要问题 0 条，次要 1 条、建议 4 条、信息 2 条，均不阻塞（见 §三）。

## 一、对 ADR 与规格的符合性核对（逐条，带证据）

### ADR 0137（Windows 子进程不弹黑窗）

- 纯函数 `hidden_creationflags(group=False)`：`src/mrouteagent/winproc.py:16-23`——全 `getattr`、不含 `DETACHED_PROCESS`、不判平台，与 ADR §1 逐字一致。
- 8 处启动点全部接入且各点保留自己的平台判定（安全报告 grep：`shell.py:62/83/164/521`、`bgshell.py:276`、`computer_backends.py:139/592/695`、`changes.py:476`、`skills.py:324`）；POSIX 分支 `start_new_session=True` 与同步站点「无 creationflags」不变（`tests/test_winproc.py` 断言矩阵，33 collected 中 16 条属本文件）。
- 提示词与工具 schema 未改；`DETACHED_PROCESS` 源码零命中（安全报告命令 3）。
- `modelimport/homes.py` 与桌面启动器未动，符合 ADR「不动」清单。

### ADR 0138（合并轮）

- **放行点**：合并只在 `_settle_next_turn`（`tasks.py:1213-1219`，先 `_merge_queued` 再放最老一条）与 `start()` 启动恢复（`tasks.py:499-503`：对有 queued 行的会话先合并再逐条 `_settle`）发生——与 ADR §2 一致，`release()`（值守保持轮用，:805-812）不经合并，正确。
- **四项会话谓词**：`_mergeable_session`（`tasks.py:1150-1158`）＝`source=='chat'` 且 `team_id==''` 且 `ext_source==''` 且非 `assistant_session_id`；`tests/test_merge_turn.py` 值守/接入/成员/群容器四条排除用例通过。
- **瞬时快照与边界**：`_merge_queued`（:1162-1211）只取 `status='queued'` 行；队首为 `compact` 或已带 `merged_from` 时整批让路（:1174-1175）；后续遇已合并行即断开（不可变，:1177-1179）；`len<2` 不包裹（:1180）。与 ADR §2/§3 的「压缩让路、已合并行不可变、单条原样」一致。
- **合并块与转义**：`merge_texts`（:343-361）只中和大小写不敏感的 `</queued-message(s)>`，其余逐字保留（QA 实测 `<div>`、`a > b`、未闭合码块原样）——与 ADR §3 定稿一致；`meta.merged_from` 固定 5 键、含主行共 N 条（:1193-1202）。
- **撤回/插话/停止**：`withdraw` 对已合并行返回 `None`（:864-865）；删行统一走 `_drop_queued`（:873-896，发 `withdrawn`、不递归放行）；`interrupt`（:899-936）语义未动，已合并行按队列一轮处理——与 ADR §5 一致。
- **附件**：并集去重写主行（:1182-1189）+ `link_attachments(attachments, main)` 与并入行 `unlink_attachments`（:1205-1211）——文件不删、主行引用正确、避免被删回执号永久占用附件（工程师本轮补的引用修正，AC2-Q5 通过）。
- **统计只记一次**：`exchange`、`llm_call` 只在主行（QA AC2-Q3 实测）。
- **`/skill` 装配层挂载**：`skills.attach_merged`（`skills.py:550-572`，同一池与开关、并集去重、单块后缀；`attach` 行为不变）+ `agent.py:1360-1372`（`merged_from` 存在走合并挂载，落库 `instruction`/`merged_from[].text` 不含技能全文）——与 ADR §6 一致。
- **API 暴露**：`_decorate_task_view`（`api.py:2309-2316`）解析并暴露 `task.merged_from`（坏数据 `[]`），前端不再 parse `meta` 原串——与 ADR §4 一致。

### ADR 0139（agent团队显隐）

- 纯函数：`team.js:23-40`——`teamOptions(options, label, showTeam=true)`（`false` 不插项）、`hasUsableAgent(items)`（`ok===true`，与 `agents.available` 同口径）。
- `Chat.vue:841-890`：`agentLoad{seq,cwd,status}` 三态、seq+cwd 丢弃过期响应、切目录清旧候选置 loading、`showTeam = status!=='ready' || hasUsableAgent(...)`（fail-open）、`watch(showTeam)` 隐藏即重置 `__team__`；`createSession` 的建群提交带 `showTeam` 守卫（`Chat.vue:418`）——与 ADR §2/§3 逐条一致。
- 设置对话/胶囊/`@` 补全与原生 `<select>` 未动（QA AC3-T5/T10）。

### 第 4 项（模型显示统一 + 群会话排序修复）

- `frontend/src/modelPath.js`：单模型原样、轮换 1 次只显示 `开始 → 最终`、≥2 次才写「轮换 N 次」（`modelPathText` `switches>1` 判定）、`title` 全序列——与老板 2026-12-27 最新口径（decision-log §7.6）一致；轮换次数优先 trace failover、缺省不同模型数-1。
- 适用面：群/成员时间线信息行、`TurnBrief`、`TaskList`、`TaskDetail`、活动详情、`modelSwitchSummary` 折叠条、TUI `/activity`（QA AC4-B1..B4 逐项实测）。
- **追加修复（群会话排不到最前，`rcpt_898925ea95539beb`）**：`db.py:1188-1194`（群消息落库即更新群容器 `updated_at`）、`tasks.py:2089-2096`（成员轮 status 事件同时顶群容器）、`db.py:738-750` 启动回填（`MAX(updated_at, …)` 只向后推、幂等）——职责清晰（时间线写点 + 状态广播点 + 迁移兜底三层），有 2 条新测试（`tests/test_team.py`），线上库已回填并实测列表排首。

## 二、分维度审查

- **结构**：合并逻辑集中在 `tasks.py` 放行点单处（`_merge_queued`），`merge_texts` 为模块级纯函数、`withdraw` 删行抽 `_drop_queued` 复用，职责单一；前端判定/子行/模型显示都是 `team.js`/`modelPath.js` 纯函数 + 组件薄渲染，符合「纯逻辑与 I/O 分离」的项目既有约定（node 单测锁定）。
- **数据层**：无新表/列/迁移结构（合并复用 `tasks.meta`）；附件引用先 link 后 unlink 的顺序保证不丢图；群排序回填幂等（`MAX` 只向后推），重启可重复执行。
- **状态与流程**：单一数据流——合并是放行点上的状态转换，不引入后台循环或定时器；`_publish` 新增的群容器顶序是状态事件驱动的同步写，无泄漏面；插话/撤回/停止与合并的交互矩阵有测试覆盖（AC2-Q4/Q7/Q8）。
- **健壮性**：`merged_from` 后端逐条校验（`api.py:2312-2316`）+ 前端 `mergedEntries` 再校验（`team.js:43-59`，坏数据整体回退渲染 `instruction`）；坏 YAML、`/agents` 失败、快速切 cwd、重启恢复、闭合标签注入均有用例。
- **可维护性**：`merge_texts`/`attach_merged`/`mergedEntries`/`hasUsableAgent`/`modelPath*` 五个纯函数是全部新接缝，可测性好；魔法值少；`tests/test_winproc.py`+`test_merge_turn.py` 共 33 条新增测试与 6 条旧断言按 ADR 同步改写（QA 复核通过）。
- **性能**：放行点合并是每轮次一次的 `SELECT *`（会话内行数量级小）；`emit` status 分支每事件多一次 `SELECT team_id` + 一次 `UPDATE`（频率低、可接受，见 §三-4）；群排序回填一次性。无放大路径，无过度设计。
- **安全底线**：合并不绕过附件校验/鉴权（安全报告：SQL 全参数化、写端点 token 不变、无新依赖、无 XSS 面）；黑窗只加旗标不改命令与终止语义。

## 三、发现（分级）

| # | 级别 | 位置 | 描述与建议 | 若修/可接受 |
| --- | --- | --- | --- | --- |
| 1 | 次要 | `docs/specs/0137-queue-prompt-team.md:328/331` | AC4-B1/B4 仍是旧口径数字（`modelPath.test.js` 4 条、`npm test` 209 passed），未写「轮换 1 次省略次数段」（decision-log §7.6 已定，实测 5 条、216 passed）。文档漂移不影响实现正确性。 | 可接受；请产品经理随验收回写规格（QA 报告 §六已列）。 |
| 2 | 建议 | `tasks.py:356-357`（`merge_texts` caller 属性） | `caller` 原样拼入 `caller="…"` 属性：含 `"` 可破坏属性结构、也可伪装来源徽标（安全报告低危 #1，属既有行为）。 | 可接受；建议后续小改加 `[A-Za-z0-9:_-]{0,64}` 白名单或属性转义。 |
| 3 | 建议 | `tasks.py:1162-1211` | 合并块无条数/字节上限，极端排队量下单轮提示词可能超模型上下文（现有超限/时限兜底，原文不丢）。 | 可接受；建议在 ADR 0138 后续修订补边界说明或软上限。 |
| 4 | 建议 | `tasks.py:2089-2096` | 每个 status 事件额外 `SELECT team_id` + 一次 `UPDATE`；可从内存映射/缓存取 team_id 省一次查询。 | 可接受；事件频率低，暂不动。 |
| 5 | 信息 | `skills.py:324` | git clone 的 Windows 判定用 `sys.platform` 而非模块 `IS_WINDOWS`，语义等价、测试已覆盖，仅一致性差异。 | 可接受。 |
| 6 | 信息 | 全局 | AC1-W6（Windows 实机黑窗）无法在 WSL 验证，仍是人工确认项；后端改动未部署/未 git 提交。 | 交付说明中保留待确认项。 |

## 四、结论

实现与 ADR 0137/0138/0139、规格 0137 逐条相符，含规格注明「以 ADR 为准」的 5 处偏离（会话谓词、启动放行点、闭合标签转义、`merged_from` 含主行、已合并行不可撤回）全部落地并被测试锁定；追加的群会话排序修复结构合理、有测试与线上实测。无严重/主要问题，测试、安全两路均 PASS——架构复检 **PASS**。

> **复检二（2026-12-27）**：针对追加项「群会话排不到最前」的修复（`db.py:1183-1196`、`tasks.py:2091-2096`、`db.py:741-749` 迁移），本报告第一轮已纳入核对；安全复检二（安全报告 §五）同样维持 PASS、无新增发现。架构结论不变，维持 PASS。
