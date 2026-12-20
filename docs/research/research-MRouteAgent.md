# 调研：已发出的群消息撤回后从消息列表消失

项目代号：MRouteAgent（= 当前工作目录名）
日期：2026-12-19 · 需求来源：`docs/briefs/MRouteAgent-brief.md`（助手补全，`stages/00-brief.md` STATUS: DONE）
作者：数据分析师 · 本轮只做调研分析，不含方案定稿与实现

---

## 0. 一句话结论

「已发出消息撤回后仍显示占位」在代码里是**明确存在的分支**（`withdrawn=1` 保留行），但在**现网数据里已复现不到残留行**；真正要改的是一条被两条路径共用的处置逻辑，而它牵出三个需求文档没覆盖的坑：**撤回后监听器还会补写一条孤儿提示行**、**完全跑完的消息在界面上根本没有撤回入口**、**重复撤回的 409 假设在删行后不成立**。建议方案按「删行 + 监听器锚点守卫 + 派生行一并清」三条一起做，只删 user 行会留下新的可见残片。

---

## 1. 现状盘点（全部实读/实跑）

### 1.1 仓库与工程

| 项 | 事实 |
| --- | --- |
| 项目类型 | 本机 LLM 路由与 agent 平台（`README.md`、`pyproject.toml`），后端 Python + FastAPI + SQLite，前端 Vue3 + Vite，`frontend/` 用 `node --test` |
| 关键文件规模 | `src/mrouteagent/api.py` 3497 行、`db.py` 2307 行、`tasks.py` 1824 行、`frontend/src/views/Chat.vue`、`frontend/src/team.js` 351 行、`tests/test_team.py` 1472 行（52 个 `def test`） |
| ADR | `docs/adr/` 共 40+ 篇，最新 0127；与撤回直接相关：0121、0122、0123、0125 |
| 工作区状态 | 12 个文件已改未提交（`git status`：`frontend/src/{team.js,views/Chat.vue,style.css,i18n.js,...}`、`src/mrouteagent/{db.py,tasks.py}`、`tests/test_team.py`、`frontend/tests/*`），另有未跟踪的 `docs/briefs/`、`stages/`。**本轮新增本文件与 `stages/01-research.md`，不碰这些改动** |

### 1.2 测试基线（本机实跑，非引用他人报告）

- 后端：`~/mrouteagent/venv/bin/python -m pytest tests/test_team.py -q` → **54 passed in 56.81s**
- 前端：`cd frontend && npm test` → **195 pass / 0 fail**（`# tests 195`）
- 全量后端（历史基线，未本轮重跑）：`~/mrouteagent/venv/bin/python -m pytest tests -q` 约 1003 passed / 3 skipped（记忆 #123、#99，`pyproject.toml` 已带 `pythonpath=["src"]`）

### 1.3 撤回的两条路径（代码事实）

后端入口 `POST /api/sessions/{gid}/team-messages/{mid}/withdraw` → `api.py:1793-1802` → `tasks.py:858-895 team_withdraw_message()`：

| 分支 | 判据 | 数据层动作 | 事件 | 现状测试 |
| --- | --- | --- | --- | --- |
| **未发出**（从未开跑） | `db.team_message_started()` = false（`db.py:1235-1244`：没有任何 `started_at`/非 queued 的成员轮） | `db.delete_team_message()` **删行**（`db.py:1227-1233`） | 推 `team_message{deleted:true}`（`tasks.py:893`） | `tests/test_team.py:925`、`:949` |
| **已发出**（至少一轮开跑过） | `started == true` | `db.withdraw_team_message()` **UPDATE withdrawn=1、保留 text**（`db.py:1219-1225`） | 推该行**新版本**（含 `withdrawn=1`）（`tasks.py:887-890`） | `tests/test_team.py:911-912` 断言 `row["withdrawn"]==1 and row["text"]=="@a1 慢 @b2 接力"` |

两条路径共用的副作用（需求要求保留）：删接力 job（`tasks.py:874`）、撤排队轮/取消在跑轮（`:883-886`）、级联删成员历史里的广播段（`db.drop_team_broadcast`，`db.py:1368-1401`）。

**幂等语义**：`row["withdrawn"]` 为真 → 返回 `already` → `api.py:1800` 抛 **409**；行不存在 → `api.py:1798` 抛 **404**。未发出路径删行后重复撤回就是 404（`tests/test_team.py:946` 已这样断言）。

### 1.4 前端呈现

- `frontend/src/team.js:76-79`：**已具备** `row.deleted` 处理（从 `rows` 与 `queue` 移除）——第 6 点留下的通路可直接复用。
- `frontend/src/team.js:287-289`：`withdrawn` 行把 `text` 置空（注释写明「撤回只留时间线行占位」）。
- `frontend/src/views/Chat.vue:3092`（群时间线）、`:3148`（成员子会话上下文行）：`v-if="row.withdrawn"` → 渲染 `t('chat.teamWithdrawn')`「已撤回」气泡；样式 `frontend/src/style.css:1445` `.team-withdrawn`；文案 `frontend/src/i18n.js:237 / :965`。
- 快照与增量：`teamRowsView = teamRows(teamLive.rows, ...)`（`Chat.vue:466`），数据来自 SSE backlog + `/team-messages`，**后端删行后快照天然不含该行**，无需前端额外拉取逻辑。

### 1.5 `withdrawn` 在全仓的引用面（改动波及清单）

| 位置 | 用途 | 删行后是否仍需要 |
| --- | --- | --- |
| `api.py:619`、`api.py:1297` | 群 `turns` = `kind='user' AND withdrawn=0` 计数（ADR 0123） | 条件仍正确（删行后自然不计），可不动 |
| `db.py:1212` `team_pending_messages` | 待处理/排队卡取数 | 同上 |
| `db.py:1317` 广播、`:1419`/`:1428` 摘要统计 | 只取 `withdrawn=0` | 同上 |
| `db.py:43` 建表注释「撤回后行保留，只把标记置 1（票 06）」 | 注释 | **需改**（语义变了） |
| `db.py:685-697` 启动迁移 | 加列 + 清「从未开跑」的 withdrawn 残留 | **需扩**（AC5：清掉已开跑的 withdrawn 行） |
| `db.py:681` 列定义 | — | 建议**保留列**（避免又一次表结构迁移），只让它不再产生新值 |
| `docs/specs/0122-成员会话广播群上下文.md:29` | 「复用 `team_messages.withdrawn`（撤回标记）」 | 需同步 |
| `docs/adr/0123:13`（turns 口径）、`:23`（「撤回的行显示占位」） | 规范 | **需改** |
| `docs/adr/0122`「摘要、预算与撤回」小节第 2 条 | 「已经开始的那一轮…无法让它没看见——明确限制」 | 限制不变，但「时间线行保留占位」的表述要改 |
| `CONTEXT.md:64` | 「撤回群消息会删掉成员历史里对应的广播…」 | 补「时间线行一并删除、不留占位」 |
| `frontend/src/{team.js,Chat.vue,style.css,i18n.js}` | 占位渲染与文案 | 占位分支变死代码，按 brief P1 清理 |

### 1.6 现网数据核对（`~/.mrouteagent/data.db`，只读打开）

- `team_messages` 共 **36 行**：`user 11 / reply 23 / notice 2`；**`withdrawn=1` 的行 = 0 条**。
- 两个群：`s_dd1ffa2469ee15df`（本群「重新调整agent团队功能」，13 行，max id 49）、`s_941b8665541cac22`（轻量任务看板，23 行，max id 33）。
- id 序列有缺口 **45、46**（在 44「再试试获取」与 47 之间），且没有任何 `tasks.meta.team_message_id=45/46` 的任务残留 → 这两条是**按第 6 点的新逻辑被删掉的未发出消息**（撤回同时删任务行）。
- 结论：**现网当前没有可观察的占位残留**。老板的反馈要么来自 18:27 第 6 点部署之前的行为，要么来自一条已被清掉的行。需求仍然成立（代码分支确实在、测试还在断言它），但「复现步骤」在现网数据上不成立，验收要靠**构造用例**而非翻旧数据 —— 这一点应在方案里写明，避免工程师找不到复现路径。

### 1.7 撤回的 UI 入口（关键缺口）

全仓只有**一处**团队撤回按钮：`Chat.vue:3198`，画在输入框上方的**排队卡**里，而排队卡的数据是

- 服务端 `db.team_pending_messages`（`db.py:1208-1217`）：只返回**还有在跑/排队轮或未完成 job** 的 user 行；
- 前端 `teamQueueView`（`team.js:338`）：再过滤掉 `status === 'running'` 的条目。

因此界面上能撤的「已发出」消息只有一种形态：**首段已经开跑、后面还有排队轮**（多点名接力进行中、或点名成员正被别的轮占着）。完全跑完的消息既不在 pending 里、也没有别的撤回入口（`docs/adr/0121` 修订行原文：「运行中的那条不上卡（其撤回入口随之消失…）」）。

→ 需求 AC1 的前半句「发一条消息并等它跑完产生回复 → 撤回」**在界面上无法触发**，只能 API 级验证。这是需求与现状之间必须由产品拍板的缺口（见 §4-R3）。

---

## 2. 需求要点核对（brief ↔ 代码）

| brief 条目 | 现状核对 | 结论 |
| --- | --- | --- |
| P0-1 任何被撤回的群消息都删行 | 未发出已删；已发出走 `db.py:1219` UPDATE | 待改，改动点单一（`tasks.py:875-880` 的 `if started` 分支） |
| P0-2 推 `deleted:true`、不推 `withdrawn` 版本 | `tasks.py:887-893` 已分叉，删行分支已有 `deleted` 推送 | 待改：合并成一条路径即可 |
| P0-3 保留既有副作用 | job 删除、轮取消、`drop_team_broadcast` 均在两条分支之前/共用 | 不动即可，但**见 R1 孤儿 notice** |
| P0-4 前端彻底消失 + 防御过滤 | `team.js:76-79` 通路已存在；占位渲染 `Chat.vue:3092/3148` 仍在 | 待改：删占位分支或过滤 `withdrawn` 行 |
| P0-5 启动迁移清旧 `withdrawn=1` 行 | `db.py:691-697` 只清「从未开跑」的 | 待扩（AC5） |
| P0-6 更新测试 | `test_team.py:911-912`、`:837`、`team.test.js:338-353` 都在断言旧行为 | 必改，清单见 §5 |
| P1-7 ADR/CONTEXT 同步 + 清死文案 | `ADR 0123:13/:23`、`ADR 0122` 撤回条、`CONTEXT.md:64`、`specs/0122:29`、`i18n.js:237/965`、`style.css:1445` | 待改，见 §5 |
| AC1 时间线不再有该行 / 页面无「已撤回」 | API 侧可验；页面侧受 §1.7 限制 | AC1 需拆成 API 级 + UI 级两段 |
| AC3 SSE `deleted` 事件 | 未发出路径已有现成用例 `test_team.py:949` 可仿写 | 低成本 |
| AC4 重连/切会话不重现 | 快照来自服务端删行后的 `list_team_messages`（`db.py:1108`），天然满足 | 加一条断言即可 |
| AC5 迁移清旧行 | 见 P0-5 | 需新增用例（现有 `test_team.py:1029` 只验加列） |
| AC6 派生回复去留由方案明确 | **brief 未定**，代码里 reply/notice 行与 user 行只靠 `tasks.meta.team_message_id` 关联 | 必须在方案里定死，见 R1/R4 |
| AC7 测试全绿 | 基线 54 + 195 已实测（§1.2） | 通过判据明确 |
| 假设 §7「重复撤回 409、不存在 404」 | 删行后 `team_message()` 返回 None → `api.py:1798` 必然 404 | **与需求假设冲突**，见 R2 |

---

## 3. 外部参考（本轮实际检索到的网页）

1. **Slack `chat.delete`（官方）** — https://api.slack.com/methods/chat.delete
   「This method deletes a message from a conversation.」删除即从会话消失，不生成占位文本。
2. **Slack 帮助中心：Edit or delete messages** — https://api.slack.com/help/articles/202395258-Edit-or-delete-messages
   「Deleting a message is permanent, so please proceed with care.」删除是永久动作、不可恢复；线程父消息删除后仅线程处留一个空壳。
   → 与本需求要的「彻底消失、不留占位」是同一类产品语义；代价是**不可追溯**（谁撤回过什么无从查证）。
3. **对照组：微信/企业微信的撤回会留提示** —
   - 企业微信撤回后「对方会在会话框中看到一条提示信息，告知有一条消息被撤回了」：https://zhuanlan.zhihu.com/p/660687407
   - 企业微信官方消息撤回接口：撤回成功后「会在相关群中推送控制消息『xx撤回了一条消息』」：https://www.wescrm.com/siyuzhishiku/qiweiyunying/5627.html
   → 主流 IM 走的是**占位提示**（本项目当前行为），老板要的是 **Slack 式彻底删除**。这是明确的产品选择，不是行业惯例的修复；写 ADR 时应把「不可追溯」这条代价写进 Consequences。

（未检索到针对「聊天产品撤回必须保留审计痕迹」的强制性规范，本项目也无合规场景要求，故不作为约束。）

---

## 4. 风险与建议

**R1（高）· 只删 user 行会制造新的可见残片 —— 监听器会在撤回之后补写一行**
`team_timeline_listener.on_trace`（`tasks.py:219-247`）在成员轮到终态时**无条件**向群里写 `reply`/`notice`。撤回一条「已发出」消息必然触发取消（`tasks.py:885-886`），取消的轮随后走到终态 → **撤回完成后**群里会新增一条 `notice`「The turn was cancelled.」（说话人是被点名成员），而它的锚点 user 行已经没了 = 孤儿提示行。第 6 点之所以没暴露，是因为未发出消息的轮从没开始、不会产生终态回流。
建议：①撤回时按派生规则一并删行；②在 `on_trace` 写群行前加**锚点守卫**——取该任务 `meta.team_message_id`，若对应时间线行已不存在则不写群、不广播。守卫必须兼容**锚是 reply 行**的情况：ADR 0124 的成员间 @ 接力把 `team_message_id` 写成上一条 reply 行的 id（本会话当前轮 `rcpt_90e9ccfd5ca36c04` 的 `meta.team_message_id = 49`，而 49 是 `kind='reply'`，实测）。

**R2（中）· 重复撤回的 409 假设在删行后不成立**
brief §7 假设「重复撤回 409、不存在 404」；但行被删后 `team_message()` 返回 `None`，`api.py:1798` 只能 404 —— 与**未发出路径的既有行为一致**（`test_team.py:946` 就断言 404）。要保住 409 必须另存墓碑（新表或 `team_messages` 加 `deleted` 墓碑行），成本与收益不成比例，且墓碑行本身又是一种「残留」。
建议：统一 **404**，在方案里显式写出与 brief §7 的偏差并同步改 `test_team.py:921`。若产品坚持 409，需在方案阶段提出，不要留给工程师临场决定。

**R3（中）· AC1 的界面验收没有入口**
见 §1.7：完全跑完的消息在 UI 上撤不回（唯一入口是排队卡，且卡还过滤 running）。AC1「页面消息列表里该条消失」当前无法由界面操作触发。
建议二选一，由产品拍板：
- **A（推荐，改动最小）**：AC1 拆成 API 级（`GET /team-messages` 不含该行 + SSE `deleted`）与 UI 级（UI 能撤的那类消息撤完后从列表消失）；「跑完的消息」的撤回仅作为 API 能力保留，不加新入口 —— 符合 brief「不做前端新组件」。
- **B**：给群时间线的用户气泡加一个撤回入口（一个按钮 + 确认，不是新组件），让 AC1 全量可验；需产品确认是否在本需求范围内（会突破 brief 的范围表述）。

**R4（中）· 派生 reply/notice 的去留直接决定「消失得干不干净」**
现网 36 行里 23 条是 `reply`。只删 user 行：撤回一条已跑完的消息后，成员回复气泡会**孤立**留在时间线上（`ADR 0123:23` 仍把它们当上下文行画出来），老板很可能再次报「还有东西在」。
建议：**一并删除**该消息直接派生的 `reply`/`notice` 行，规则用现成关联键：
`task_id IN (SELECT id FROM tasks WHERE json_valid(meta) AND CAST(json_extract(meta,'$.team_message_id') AS INTEGER) = :mid)`
（该规则同时覆盖单点名、接力链、以及取消 notice，因为它们的 task 都带同一个 `team_message_id`。）
注意两点：
- 排队轮的 task 在撤回时会被删（`tasks.py:883-884` → GET `/tasks/{id}` 404），所以**删派生行要排在撤轮之前**，或改用「撤轮前先收集 task_id」；
- `subtask_spawned` 的 notice（`tasks.py:213`）与子任务结论（`:301`）的 `task_id` 是子任务回执、meta 里**只有 `team_group_id` 没有 `team_message_id`**（`tasks.py:1085`），按上述规则删不掉 → 子任务提示行仍是孤儿残片。要么接受（P2 再处理），要么撤回时按时间窗/父任务 `_parent_of` 补删，需在方案里明确写死并进测试。
- 连带影响：`tests/test_team.py:1267` 断言「同一条广播里的其它行不跟着消失，`hi there` 仍在」——`hi there` 正是被撤回消息的 reply，删派生行后这条断言必须改写（改成断言「其它消息的 reply 仍在」）。

**R5（低）· 摘要里的原文不会跟着消失**
`team_summaries` 的 `through_id` 只前进（`db.py:1439-1456`），撤回不重算；`team_broadcast`（`db.py:1316-1317`）在 `id <= through` 区间用摘要文本顶替。若被撤回的行已被摘要覆盖，成员后续仍会从摘要里读到那段原文。
brief §8 明确「不改 ADR 0122 已读文本无法收回」，但**摘要是另一条可见路径**，老板有可能再次反馈。建议在 ADR 里显式写「撤回不回滚已生成的群摘要」，或把「摘要区间内的消息撤回」列为已知限制；不建议本轮做摘要重算（代价高、收益不确定）。

**R6（低）· 旧数据迁移的连带清理**
AC5 只要求清 `withdrawn=1` 的 user 行；但老库里这些行可能已有派生 reply/notice（历史孤儿）。建议同一条 SQL 规则顺带清掉（现网全表仅 36 行，`json_extract` 全表扫描无压力），否则迁移后仍能看到「回复一个不存在的消息」。

**R7（低）· 工程约束**
- 12 个前序改动文件仍未提交，本轮只加文档，**不得代为提交或回退**（brief §6）。
- Windows 侧编辑易把文件写成 CRLF，提交前按 `git show HEAD:file` 的行尾风格规范化（团队既有约定）。
- 部署 `deploy.sh` 会重启服务、把在跑成员轮标成 failed 并在群里留一条失败 notice —— 本需求若要线上验收，需避开在跑轮次。

---

## 5. 测试与文档改动清单（供方案直接引用）

**必须改的既有断言**
- `tests/test_team.py:911-912`：`row["withdrawn"]==1 and row["text"]==...` → 改为 `db.team_message(gid, mid) is None`、`[r["id"] for r in timeline(...)]` 不含该 id。
- `tests/test_team.py:921`：重复撤回 409 → 404（依 R2 决定）。
- `tests/test_team.py:837`：断言收到 `withdrawn` 事件 → 改断言 `deleted` 事件（`test_team_stream_pushes_pending_queue_and_withdrawal`，用例 `:811`）。
- `tests/test_team.py:1267`：广播里保留 `hi there` → 依 R4 决定改写。
- `frontend/tests/team.test.js:338-353`：`renders as a kept placeholder` → 改为「带 `withdrawn` 的行不渲染成占位/被过滤」。

**建议新增**
- 已发出撤回推 `deleted` SSE（仿 `test_team.py:949`，把触发条件换成「已开跑」）。
- 撤回后取消 notice **不再落库**（R1 守卫）——这是最容易漏、最能体现返工价值的一条。
- 派生 reply/notice 一并删除、其它消息的 reply 不受影响（R4）。
- 迁移：预置 `withdrawn=1` 已开跑行 → 启动后被清、未撤回行保留（现有 `test_team.py:1029` 只验加列）。
- 断线重连/切会话后该行不重现（AC4）。
- 前端：`teamStreamApply` 对快照里带 `withdrawn` 的行的防御过滤。

**文档**
- `docs/adr/0123:13`（turns 口径）、`:23`（「撤回的行显示占位」→ 删除）；`docs/adr/0122`「摘要、预算与撤回」小节；`CONTEXT.md:64`；`docs/specs/0122:29`；`src/mrouteagent/db.py:43` 注释。
- 新 ADR：团队既有编号到 0127，取 **0128**；Consequences 里写两条代价（不可追溯、摘要不回滚，对应 Slack 参考与 R5）。
- 死文案清理：`i18n.js:237/965` `chat.teamWithdrawn`、`style.css:1445` `.team-withdrawn`、`Chat.vue:3092/3148` 占位分支 —— 删前确认 `memberTimeline`/成员子会话路径无其它引用（本轮已 grep：仅上述 4 处）。

**验收命令（已实测可用）**
```
~/mrouteagent/venv/bin/python -m pytest tests/test_team.py -q     # 基线 54 passed
cd frontend && npm test                                           # 基线 195 pass
cd frontend && npm run build                                      # 必须通过
```

---

## 6. 对下一步方案的具体建议（给产品的决策点 + 给方案的落点）

**需要产品先拍板的 3 件事**
1. **R2**：重复撤回统一 404（推荐，与未发出路径一致），还是为 409 保留墓碑？
2. **R3**：AC1 的界面撤回入口要不要加？（推荐 A：不加，AC1 拆 API/UI 两段）
3. **R4**：派生 reply/notice 是否一并删除？（推荐删；同时明确「子任务 notice」是删还是留，见 R4 末条）

**方案落点（按依赖顺序，file:line 已核）**
1. `db.py`：把 `delete_team_message` 扩成「user 行 + 派生 reply/notice 行」的原子删除（或新增 `delete_team_message_thread`），并加锚点查询口 `team_message_exists(group_id, id)`。
2. `tasks.py:858-895`：去掉 `if started` 的分叉，两条路径统一为「删线程 → 删 job → 撤轮/取消 → `drop_team_broadcast` → 推 `deleted`」；返回值保留 `cancelled/withdrawn/jobs_removed`，`deleted` 恒为 true（`api.py:1799` 的 `already` 分支随之消失或改为 404）。
3. `tasks.py:219-247` `on_trace`：写群行前加锚点守卫（兼容锚是 reply 行，见 R1），子任务分支（`:292-303`）按 R4 的决定处理。
4. `db.py:687-697` 迁移：改为无条件清 `kind='user' AND withdrawn=1`，并按同一派生规则清孤儿 reply/notice（R6）。
5. 前端：`team.js:287-289` 与 `Chat.vue:3092/3148` 删占位分支（保留 `team.js:76-79` 的 `deleted` 通路），按 R3 的决定是否加 UI 入口。
6. 测试与文档按 §5 清单执行；AC1 按 R2/R3/R4 的拍板结果改写后再进实现。

**明确不建议**：为 409 造墓碑行；为「跑完的消息」新造一套撤回时效/权限逻辑（brief §7 已限定不改）；本轮重算群摘要（R5 只做文档化）。
