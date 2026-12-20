STATUS: DONE

工程师实现阶段：「已发出的群消息撤回后从消息列表消失」（ADR 0129，产品方案 `docs/pm/plan-MRouteAgent.md`、决策 `docs/pm/decision-log.md`）。

## 代码改动

- `src/mrouteagent/db.py`
  - `delete_team_message_thread(group_id, message_id)`：同一锁内删除该群用户行及 `meta.team_message_id = message_id` 的任务所生成的 `reply`/`notice` 行，返回被删 id 列表（用户行在前）；不存在/非 user 返回 None。
  - `team_message_exists(group_id, message_id)`：锚点守卫按「该群该 id 任意 kind 是否存在」判断。
  - 移除旧 `withdraw_team_message`（写 withdrawn=1）、`delete_team_message`（仅 user 行）、`team_message_started`。
  - 启动迁移：清掉旧库所有 `kind='user' AND withdrawn=1` 行及其直接派生的 reply/notice 行，并移除对应广播段落；幂等。
  - 建表注释更新为「列保留作历史兼容；撤回即删行，不再写 1」。
- `src/mrouteagent/tasks.py`
  - `team_withdraw_message`：统一删行路径（删 job → 删线程 → 逐个 `drop_team_broadcast` → 撤回排队轮/取消在跑轮 → 对每个被删 id 推 `team_message{id, deleted:true}`）；返回 `ok/deleted/cancelled/withdrawn/jobs_removed/deleted_ids`。
  - `_task_team_message_id(task)` + `team_timeline_listener.on_trace` 锚点守卫：`subtask_spawned`、成员轮终态、子任务结论写群行前校验锚点存在（任意 kind）；不存在直接返回，不写群行/广播/事件。
- `src/mrouteagent/api.py`
  - `POST /api/sessions/{sid}/team-messages/{mid}/withdraw`：结果为 None 统一 404，不再返回 409。
- `frontend/src/team.js`、`Chat.vue`、`i18n.js`、`style.css`：此前已落盘（`teamStreamApply` 处理 `deleted`/`withdrawn` 移除、`teamRows` 过滤 withdrawn、删除「已撤回」占位分支与死文案/死样式），本轮核对无遗漏，未再改动。

## 测试与文档

- `tests/test_team.py`：更新到位/已发出撤回、SSE、广播用例；新增已跑完撤回删派生行、回复锚点接力守卫、旧库迁移（含派生行与广播清理、幂等）；实际结果 **57 passed**（`~/mrouteagent/venv/bin/python -m pytest tests/test_team.py -q`）。
- 前端：`cd frontend && npm test` **195 pass**，`npm run build` 通过。
- 文档：新增 `docs/adr/0129-已发出的群消息撤回即删行.md`；同步 ADR 0122/0123、`docs/specs/0122`、`CONTEXT.md`、`db.py` 注释。

## 部署验证

- 第一次部署（21:44）后发现线上仍能看到撤回的 `team-row team-user`：根因是 `followTrace` 按传输层 `ev.id` 推进 `after` 并丢弃 `ev.id <= after` 的重复事件，而删除事件的传输层 `id` 就是被删行 id（写行时游标已经越过），所以删除事件被静默丢弃。
- 第二轮修复：`publish_team_message` 对删除标记事件设传输层 `id = None`（行 id 只在 `data.id`）；`Chat.vue` 的 `withdrawTeam` 按响应 `deleted_ids` 立即本地移除（不等 SSE），成员上下文流收到删除标记改为按 id 移除，`teamRows` 额外过滤 `deleted` 标记行。新增后端删除事件传输 `id is None` 断言与前端 `traceStream` 回归用例；后端 `tests/test_team.py` 57 passed，前端 `npm test` 196 pass，`npm run build` 通过。
- 因当前会话本身跑在待重启的 MRouteAgent 服务上，再次安排回复后 30 秒后台执行 `~/mrouteagent/deploy.sh`，日志 `~/mrouteagent/deploy-latest.log`；重启后旧库 `withdrawn=1` 行由启动迁移清掉。
