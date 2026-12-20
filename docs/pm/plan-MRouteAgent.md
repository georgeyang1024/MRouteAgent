# 产品方案：已发出的群消息撤回后从消息列表消失

项目代号：MRouteAgent
日期：2026-12-19
需求来源：`docs/briefs/MRouteAgent-brief.md`（老板在群聊反馈的 bug，2026-12-19）
调研依据：`docs/research/research-MRouteAgent.md`（数据分析师，含风险 R1–R7）
决策记录：`docs/pm/decision-log.md`（同目录）
状态：待团队评审并进入实现（本方案无新增界面，不产出 `prototype.html`）

---

## 1. 目标

1. agent 团队群聊里，用户撤回一条群消息后，这条消息**从群时间线与消息列表彻底消失**：不再保留 `withdrawn=1` 的行、不再显示「已撤回」占位，在线页面立即移除，刷新/重连/切换会话/其它端也不再出现。
2. 无论这条消息是**还没发出**（从未开跑）还是**已经发出**（有成员轮开跑过，含已跑完产生回复的），撤回后的表现一致：**删行**。
3. 撤回仍要真正止住后续工作：取消在跑成员轮、撤回排队轮、删除接力 job（后续点名不再派发）、清除成员历史里对应行的广播段落。
4. 撤回后不留下新的可见残片：被撤回消息直接派生的成员回复/提示行一并消失；撤回触发的轮次终态不得再往群里补写孤儿提示。
5. 旧库里历史遗留的 `withdrawn=1` 行在升级启动时清掉。
6. 不改普通对话、不改撤回权限/时效、不新增界面入口、不引入新依赖。

> 与第 6 点修复（未发出消息撤回即删行）合并成**同一条路径**：从本次起，后端对「未发出」和「已发出」只保留「删行」一种处理。

---

## 2. 用户与使用场景

**用户**：在 agent 团队群聊里发言并撤回消息的人（老板/使用者）。

| 场景 | 触发 | 期望结果 |
| --- | --- | --- |
| S1 没发出的排队消息撤回 | 成员正忙，消息还在排队，用户点排队卡「撤回」 | 该用户消息从时间线与排队卡消失（第 6 点既有行为，回归保护） |
| S2 已发出的消息撤回（还在处理/排队中） | 消息已派给成员跑过，排队卡仍有「撤回」入口 | 用户消息与该消息已产生的成员回复/提示一起消失，页面不留「已撤回」气泡；在跑的轮停止，后续成员不再接力 |
| S3 已跑完的消息撤回 | 通过现有 API 撤回一条已产生回复的消息（界面当前没有这类消息的撤回按钮，本轮不加） | 该用户消息及它直接派生的回复/提示行从时间线消失，刷新/快照不再返回 |
| S4 撤回后的多端/重连一致 | 撤回时页面在线 → 刷新 → 断线重连 → 切走再切回群/成员会话 | 该消息不重现；SSE 收到删除标记，快照本来就不含 |
| S5 旧库升级 | 已有数据库里留着历史上标了 `withdrawn=1` 的群消息 | 启动迁移把旧占位行及其派生的回复/提示清掉；未撤回消息和普通会话不受影响 |
| S6 误伤检查 | 群里同时有其它正常消息/回复 | 其它消息及其回复、广播段落、回合数（turns）都不受影响 |

---

## 3. 用户故事

- **US1**：作为群使用者，我撤回一条消息后，它应该从对话里消失，而不是变成「已撤回」占位留在列表里。
- **US2**：作为群使用者，我撤回一条已经派给成员的消息后，成员不要再继续做完、也不要再接力给后面的成员。
- **US3**：作为群使用者，撤回后我不希望群里冒出「The turn was cancelled.」这类没了前文的孤儿提示。
- **US4**：作为群使用者，撤回一条消息不应删掉我其它消息及成员对其它消息的回复。
- **US5**：作为老用户，升级后历史里遗留的「已撤回」占位应该自动消失，不用手工清库。

---

## 4. 范围

### 4.1 P0（必须完成）

#### P0-1 统一为「删行」
- 后端 `team_withdraw_message` 去掉 `if started` / `else` 分叉：任何可撤回的 user 行，撤回成功即**删除该行**，不再写 `withdrawn=1`。
- `team_messages.withdrawn` 列**保留**（不做删列迁移，避免波及建表与多处 `withdrawn = 0` 条件），只保证新行为不再产生 `withdrawn=1` 的行。
- 群 `turns` 统计、待处理列表、广播、摘要取数现有的 `withdrawn = 0` 条件保持有效，不修改口径。

#### P0-2 一并删除该消息直接派生的行
- 删除范围 = 该 user 行 + 由该消息直接派生的 `reply`/`notice` 行。
- 派生判定：生成该行的任务 `tasks.meta.team_message_id` 等于该 user 消息 id（沿用现有派发写入的关联键，覆盖单点名、多点名 job 接力、失败/取消提示）。实现上可先收集「`meta.team_message_id = mid` 的全部任务 id」，再删 `team_messages` 中 `kind IN ('reply','notice') AND task_id IN (这些任务 id)` 的行。
- 同时对这些被删行（用户行 + 派生行）逐行执行既有广播级联 `drop_team_broadcast`，使成员历史里对应的广播段落一并消失；同一广播里的其它行保留。
- 不删除：`subtask_spawned` 的进度提示与子任务结论（它们的 meta 只有 `team_group_id`、没有 `team_message_id`）——列入已知限制（见 §7）。
- 由成员回复中 @ 点名触发的二次接力链（其任务 `meta.team_message_id` 锚在该回复行上）不做事后级联删除，仅由 P0-4 的锚点守卫阻止已删锚后的新写入——列入已知限制（见 §7）。

#### P0-3 事件流推删除标记
- 撤回成功后，对**每一个被删的行 id**（用户行 + 派生行）推 `team_message` 事件：`data = {"id": <行 id>, "deleted": true}`。
- 该次撤回**不再**推带 `withdrawn=1` 的行版本。
- 前端已有 `deleted` 处理通路（`frontend/src/team.js` 的 `teamStreamApply` 会从 `rows` 和 `queue` 中按 id 移除），沿用即可。

#### P0-4 撤回后不再补写孤儿提示（锚点守卫）
- `team_timeline_listener.on_trace` 在写群时间线行（`reply`/`notice`，含 `subtask_spawned` 进度提示）之前，若该任务 `meta.team_message_id` 非空，先校验该锚点行是否仍存在于该群 `team_messages`：
  - 锚点不存在 → **不写群行、不广播、不推送事件**，直接返回；
  - 锚点存在或任务没有 `team_message_id` → 按原逻辑处理。
- 锚点可能是 `reply` 行（ADR 0124 成员回复 @ 接力派发的任务 `team_message_id` 写的是上一条 reply 行的 id），校验按「该群该 id 的行是否存在」统一判断，不限定 `kind`。
- 退回影响：`team-stop` 等正常取消路径的锚点（user 行）仍在，因此「群顶停止」照旧给每个被取消的轮写 notice，行为不变。

#### P0-5 撤回副作用保留
- 保持既有顺序语义与结果：先删该消息的接力 job（后续不再派发），再撤回排队轮、取消在跑轮；两类轮的终态由 P0-4 守卫拦住，不落群行。
- 撤回触发的广播级联对每个被删行执行（见 P0-2）。

#### P0-6 接口与状态码
- `POST /api/sessions/{gid}/team-messages/{mid}/withdraw`：
  - 成功（消息存在且 `kind='user'`）：HTTP 200，响应至少包含 `ok: true`、`deleted: true`、`cancelled`（取消的在跑轮数）、`withdrawn`（撤回的排队轮数）、`jobs_removed`（删掉的 job 数）；可另带 `deleted_ids`（本次删掉的时间线行 id 列表）供诊断，前端不依赖它做删除。`already` 保持 false（或省略）。
  - 消息不存在、已被撤回删掉、不是 `user` 行、不属于该群：统一 **HTTP 404**。
  - 不再返回 409（删行后没有墓碑可以区分「已撤回过」与「从未存在」；与原未发出路径的既有行为一致）。
- 撤回的权限/时效等既有规则不变。
- `GET /api/sessions/{gid}/team-messages`、`team-stream` 的 backlog 与 `team_state.queue`：删行后天然不再包含被删行，无额外接口改动。

#### P0-7 前端防御与占位清理
- 保留 `teamStreamApply` 的 `row.deleted` 处理：从 `rows` 与 `queue` 移除该 id。
- 防御过滤：`teamRows` 对带 `withdrawn` 真值的行直接过滤掉（不渲染成任何气泡），保证旧缓存/异常快照也不会画出「已撤回」占位。
- 删除 `Chat.vue` 两处 `v-if="row.withdrawn"` 的「已撤回」占位分支（群时间线与成员子会话上下文）。
- 经确认无其它用途后，清理死文案与死样式：`i18n.js` 的 `chat.teamWithdrawn`（中英文两处）、`style.css` 的 `.team-withdrawn`。
- `teamQueueView`、撤回按钮位置与其它交互不动。

#### P0-8 启动迁移
- 参照现有迁移（`db.py` 启动时清「从未开跑」的 withdrawn 残留）扩展为：
  1. 找出所有 `kind='user' AND withdrawn=1` 的群消息行；
  2. 连同它们直接派生的 `reply`/`notice` 行（按该群任务 `meta.team_message_id` 关联）一起删除；对每个被删 id 执行广播段落清理（可直接在会话消息里移除对应 `_team_broadcast_parts`，或复用同一清理函数）；
  3. 若关联任务已不存在（无法定位派生行），至少删除该 user 行。
- 未撤回的消息行、普通会话数据、其它表不受影响；迁移幂等（重复启动无二次影响）。

#### P0-9 测试
后端（`tests/test_team.py`，命令 `~/mrouteagent/venv/bin/python -m pytest tests/test_team.py -q`）：
- 更新 `test_withdraw_team_message_stops_its_turns_and_never_relays`：断言撤回后该行不存在、时间线不含该 id、不再推送/保留 withdrawn；取消的轮不再产生 notice 行；重复撤回改断言 404；不存在 id 404。
- 更新 `test_team_stream_pushes_pending_queue_and_withdrawal`：撤回后事件流收到的是 `deleted` 事件而不是 `withdrawn` 行版本。
- 更新 `test_withdraw_removes_the_broadcast_from_member_histories`：被撤回消息的回复（`hi there`）随派生删除一起消失；改为断言「其它消息（如 `@a1 留下的一条` 及它的回复）仍在成员广播/时间线里」。
- 新增：已跑完产生回复的消息撤回 → 200 `deleted:true`，用户行与派生回复行均不在时间线/快照，广播段落清除，其它消息回复保留。
- 新增：已发出消息撤回的 SSE 用例（仿 `test_team_stream_pushes_deleted_for_unsent_withdraw`，事件为 `team_message{data:{id, deleted:true}}`，无 withdrawn 版本）。
- 新增：锚点守卫用例——撤回后取消的成员轮终态不落 notice；正常跑完/`team-stop` 仍写回复与 notice；锚点是 reply 行的接力轮在锚点被删后不写群行。
- 新增：迁移用例——预置 `withdrawn=1` user 行及其派生 reply → 启动后被清；未撤回消息和普通会话保留。
- 保留并跑通既有其余用例。

前端（`cd frontend && npm test`；`npm run build`）：
- 更新 `frontend/tests/team.test.js` 的「withdrawn 渲染成占位」用例为：快照里带 `withdrawn` 的行被过滤/不渲染占位；`teamStreamApply` 收到 `deleted` 事件后从 rows 与 queue 移除该 id（含用户行与派生行）。
- 覆盖 `teamRows` 不输出「已撤回」占位条目。

### 4.2 P1（尽量完成）

1. **新 ADR**：按团队编号习惯取下一个可用号（当前最高 0127，预期 **0129**），记录「撤回的群消息从时间线删除、不留占位；重复撤回统一 404；派生行一并删除；锚点守卫」以及两条代价：撤回后不可追溯（无墓碑/占位）、群摘要不回滚。
2. **规范同步**：
   - `docs/adr/0122-成员会话广播群上下文.md`「摘要、预算与撤回」段：撤回的行从时间线删除、不留占位；「已开始的那一轮读过的文本无法收回」限制保留；摘要不回滚写明为已知限制。
   - `docs/adr/0123-agent团队交互补齐与成员子会话上下文.md` 第 13 行（turns 口径仍成立）与第 23 行（「撤回的行显示占位」改为删除/不显示）。
   - `docs/specs/0122-成员会话广播群上下文.md` 第 29 行 `withdrawn` 复用描述改为「列保留但不再写入」。
   - `CONTEXT.md` 第 64 行「撤回群消息会删掉成员历史里对应的广播」补充「时间线行一并删除、不留占位」。
   - `src/mrouteagent/db.py` 建表注释（第 43 行附近）同步新语义。
3. **死代码/死文案清理复核**：确认 `chat.teamWithdrawn`、`.team-withdrawn`、`Chat.vue` 占位分支无其它引用后删除（调研已 grep 仅上述位置）。
4. 保留 `docs/pm/plan-MRouteAgent.md`、`docs/pm/decision-log.md` 作为本轮决策记录。

---

## 5. 交互与流程

### 5.1 撤回处理流程（后端，建议顺序）

1. 校验群会话存在（沿用 `_team_session`）；取该群该消息行：
   - 不存在 / 非 `user` 行 → 返回 404；
   - 已不是「可撤回」状态 → 返回 404。
2. 收集要删的行：user 行本身，加上该群所有 `meta.team_message_id = mid` 的任务所生成的 `reply`/`notice` 行 id（一般在事务/锁内读取并删除，避免与并发写入交错）。
3. 先删该消息的接力 job（后续不再派发）。
4. 在数据库里删除第 2 步收集到的所有时间线行（user + 派生），返回实际删掉的 id 列表。
5. 对每个被删行 id 调 `drop_team_broadcast`，清掉成员历史对应广播段落。
6. 撤回排队轮、取消在跑轮（沿用现有 `withdraw` / `cancel`）；这些轮的终态回调命中锚点守卫（user 行已不存在）→ 不再写群行/广播。
7. 对每个被删行 id 推 `team_message` 事件 `{id, deleted: true}`。
8. 返回 `{ok: true, deleted: true, cancelled, withdrawn, jobs_removed, deleted_ids}`。

> 顺序要点：删行排在取消/撤回轮**之前或同时**，保证守卫一定看到锚点已消失；即便终态回调先到，只要派生行删除覆盖了该任务生成的提示行，也不会留下残片。两种顺序都应在测试里被覆盖到（至少覆盖「撤回后群里不再新增任何行」）。

### 5.2 界面表现

- 群时间线：被撤回的用户消息与其派生回复/提示行直接消失，不出现「已撤回」气泡或空占位。
- 排队卡：该消息对应条目消失（与既有未发出撤回一致）。
- 成员子会话（打开成员的上下文视图）：不再出现「已撤回」占位；被删行从快照/实时流中消失。
- 没有新增按钮、弹窗或布局改动：**本轮不产出原型 HTML**。
- 说明（产品已接受）：跑完的消息目前在界面上没有撤回按钮（唯一入口在排队卡），本轮不新增；这类消息的撤回能力通过 API 保留并验证。

---

## 6. 数据与接口

### 6.1 数据形态（不变更表结构）

- `team_messages`：列不变（含 `withdrawn`，保留但新行为不再写 1）；被撤回的行直接删除。
- `tasks.meta.team_message_id`：沿用现有语义——成员轮派发时写入触发它的群消息/回复行 id，是「派生行」与「撤回取消」的关联键。
- `sessions.messages` 中的群广播消息 `_team_broadcast` / `_team_broadcast_parts`：按被删行 id 移除对应段落，其它段落保留并重建 `content`（沿用 `drop_team_broadcast`）。
- `team_jobs`：撤回时按消息删除，不新增结构。
- `team_summaries`：不重算、不回滚（已知限制）。
- 启动迁移只做数据清理，不新增/删除列；`withdrawn` 列保留。

### 6.2 HTTP 接口

| 接口 | 行为变化 |
| --- | --- |
| `POST /api/sessions/{gid}/team-messages/{mid}/withdraw` | 成功统一返回 200 `{ok:true, deleted:true, cancelled, withdrawn, jobs_removed[, deleted_ids]}`；消息不存在/已删/非 user/不属于该群一律 404；不再有 409 |
| `GET /api/sessions/{gid}/team-messages` | 不返回已删行（自然结果） |
| `GET /api/sessions/{gid}/team-queue` | 不返回已删消息（自然结果） |
| `GET /api/sessions/{gid}/team-stream` | backlog 与 `team_state.queue` 不含已删行；实时推 `team_message` 事件，`data = {id, deleted: true}`；不再推带 `withdrawn: 1` 的行 |

### 6.3 内部接口（建议命名，实现可调整）

- 数据层：新增/扩展一个原子操作，按 `(group_id, message_id)` 删除「user 行 + 派生 reply/notice 行」并返回被删 id 列表（例如 `delete_team_message_thread`）；提供或复用「按任务 meta 反查任务 id」的查询。
- 锚点存在性判断：`team_message_exists(group_id, id)` 或在 listener 内直接查 `team_messages`（不限定 kind）。
- `team_timeline_listener.on_trace`：写群行前调用锚点守卫（对 `subtask_spawned` 与成员轮终态两个分支都生效，仅当任务带 `team_message_id`）。
- `db.py` 启动迁移：扩展现有清理语句，改为无条件清 `withdrawn=1` 的 user 行并连带派生行与广播段落。
- 前端：`team.js` 的 `teamRows` 过滤 `withdrawn` 行；`teamStreamApply` 沿用 `deleted` 通路（可扩展为同时处理队列与 rows 中的派生行）；`Chat.vue` 删除占位分支；`i18n.js`/`style.css` 清理死文案样式。

---

## 7. 边界与异常

| 情况 | 期望行为 |
| --- | --- |
| 并发两次撤回同一消息 | 先到者删行并返回 200；后到者查不到行返回 404；不得出现半删或重复推送异常 |
| 重复撤回 | 404（与未发出路径一致，不保留 409） |
| 消息 id 不存在 / 非 user 行 / 别的群 | 404 |
| 撤回后刷新、断线重连、切会话再回来 | 快照来自删行后的时间线，不含该行；不重现 |
| 撤回时在跑轮刚结束、终态回调与撤回并发 | 守卫保证不会再写群行；派生行删除保证已有回复/提示被清掉；测试覆盖 |
| 撤回消息派生了子任务（`meta` 只有 `team_group_id`） | **已知限制**：子任务进度提示行与子任务结论行不随撤回删除，仍留在时间线；不取消子任务本身 |
| 成员回复中 @ 点名触发二次接力（锚在上一条 reply 行） | **已知限制**：已存在的二次接力回复不级联删除；锚点被删后守卫阻止后续写入 |
| 被撤回消息已被群摘要覆盖 | **已知限制**：摘要不回滚，成员从摘要里仍可能读到旧内容（ADR 写明；后续另行评估） |
| 群顶「停止」（team-stop） | 行为不变：消息行不删，被取消的轮照常写 notice（锚点存在，守卫放行） |
| 普通（非群）会话撤回 | 完全不变 |
| 群回数（turns） | 删行后自然不计；未撤回消息的口径不变 |
| 旧库迁移 | 幂等；不误删未撤回消息、普通会话、其它表；无关联任务时至少删 withdrawn user 行 |
| 前端拿到异常快照里仍有 `withdrawn` 行 | 被过滤，不渲染成占位 |
| 工作区状态 | 前序 12 个改动文件与本轮新增文档仍在工作区；不改写、不提交、不回退他人未提交内容 |

---

## 8. 明确不做

1. **不新增界面撤回入口**：已跑完的消息在界面上仍没有撤回按钮，本轮只保证「撤回后消失」与 API 能力。
2. **不造墓碑、不保留 409**：不为「已撤回」单独存记录，不新增表或标记列来区分「已撤回」与「不存在」。
3. **不改撤回的权限/时效/幂等规则**（除状态码按上文统一为 404）。
4. **不改普通对话的撤回**，不改消息编辑、定时任务/接入会话。
5. **不回滚已生成的群摘要**，不重算摘要。
6. **不级联删除子任务行**，不取消子任务；不级联删除「回复 @ 点名」二次接力链的既有回复行。
7. **不删除 `team_messages.withdrawn` 列**，不改群回数统计口径。
8. **不新增依赖、不改前端交互/布局**（除删除占位分支与死文案样式）。
9. **不撤销 ADR 0122 的既有机制**（广播写史、摘要、按段删除）；不改变「已开始的那一轮读过的文本无法收回」这一限制。
10. **不提交工作区里未提交的改动**（前序 12 个文件与本轮文档另议）。

---

## 9. 可测试的验收标准

以项目既有命令执行（工程师按实际环境核实解释器路径）：
- 后端：`~/mrouteagent/venv/bin/python -m pytest tests/test_team.py -q`
- 前端：`cd frontend && npm test`、`cd frontend && npm run build`

| 编号 | 验收标准（可验证） |
| --- | --- |
| **AC1** | **已发出且已跑完的消息撤回（API 级）**：建群 → 发一条消息并等它跑完产生回复 → `POST .../team-messages/{mid}/withdraw` 返回 200 且 `deleted: true`；`GET /api/sessions/{gid}/team-messages` 与 `db.team_message(gid, mid)` 均不再有该用户行；重新拉 `team-stream` backlog 也不含该行。 |
| **AC2** | **已发出仍在处理中的消息撤回（含取消副作用）**：消息已派给成员在跑/有排队轮 → 撤回 → 在跑轮被取消、排队轮被撤回、job 清空、后续成员不再接力（沿用既有断言）；该用户行不再存在；`test_withdraw_team_message_stops_its_turns_and_never_relays` 更新后通过。 |
| **AC3** | **派生行一并删除**：已跑完或已产生回复的消息撤回后，`meta.team_message_id = mid` 的任务所生成的 `reply`/`notice` 行也从时间线与快照消失；这些行的广播段落在成员历史中被移除；其它消息的回复与广播段落仍保留。 |
| **AC4** | **撤回后不补写孤儿提示**：撤回一条在跑成员轮所属消息后，等待轮次结束，群时间线上不新增任何由该轮产生的 `notice`（如取消提示）；正常跑完、群顶 `team-stop` 仍照常写回复/notice；锚点（含锚为 reply 行的情况）不存在时 `on_trace` 不写群行、不广播。 |
| **AC5** | **SSE 删除事件**：在一条 `team-stream` 连接上撤回已发出消息，能收到 `type=team_message`、`data.deleted=true`、`data.id` 为被删行 id（用户行，派生行各自一条）的事件；同一撤回不推送带 `withdrawn: 1` 的行版本；在线前端无需刷新即从时间线与排队列表移除。 |
| **AC6** | **状态码**：重复撤回同一消息返回 404；不存在的 id 返回 404；非 `user` 行返回 404；不再出现 409；`tests/test_team.py` 对应断言已更新。 |
| **AC7** | **启动迁移**：对预置 `withdrawn=1` user 行（及其派生 reply/notice）的旧库启动后，这些行被清除且其广播段落被清；未撤回消息、普通会话数据保留；重复启动幂等。 |
| **AC8** | **前端**：`teamStreamApply` 收到 `deleted` 事件后 `rows`/`queue` 均移除对应 id；含 `withdrawn` 行的快照经 `teamRows` 后不渲染任何占位；源码中不再有「已撤回」占位分支与 `chat.teamWithdrawn` / `.team-withdrawn` 死代码；`frontend/tests/team.test.js` 更新后通过。 |
| **AC9** | **回归与构建**：`pytest tests/test_team.py` 全部通过（基线 54 + 新增/更新），前端 `npm test` 全部通过（基线 195 + 更新），`npm run build` 通过；未引入新依赖；普通会话撤回用例不受影响。 |
| **AC10** | **文档**：新增 ADR（预期 0129）记录新行为与代价（不可追溯、摘要不回滚、子任务/回复接力链限制）；ADR 0122、ADR 0123、spec 0122、`CONTEXT.md`、`db.py` 注释已同步为「撤回即删除、不留占位」；全仓不再出现把撤回描述成「保留占位」的现行规范表述。 |

---

## 10. 交付物

1. 后端改动：撤回统一删行（用户行 + 派生行）、事件流 `deleted` 推送、锚点守卫、启动迁移、对应注释。
2. 前端改动：`teamRows` 防御过滤、删除占位分支、清理 `chat.teamWithdrawn` / `.team-withdrawn` 死代码，测试更新。
3. 测试：`tests/test_team.py` 更新与新增；`frontend/tests/team.test.js` 更新与新增；前后端全绿、构建通过。
4. 文档：ADR 0129 及 ADR 0122/0123、spec 0122、`CONTEXT.md` 同步；`docs/pm/plan-MRouteAgent.md`、`docs/pm/decision-log.md` 与本阶段记录。
5. 不产出 `prototype.html`（无新增界面）。
6. 完成后交助手做最终检查与汇报；工作区既有未提交改动是否 git 提交另行确认，本需求不代为提交。
