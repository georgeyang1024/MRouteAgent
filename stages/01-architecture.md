STATUS: DONE

本阶段结论由架构师在群聊中定稿（因执行超时未落盘），工程师按原文转录为文档，未改动其设计口径。

产物：
- `docs/adr/0128-团队成员轮模型死路回退.md`（资格、父群解析、候选统一规则、一轮一次、三处死路接入、事件与统计、AC4 口径、备选否决与后果）。
- `docs/specs/0128-团队成员轮模型死路回退.md`（范围、AC1–AC7、数据形态、施工图与开发票 01–05、精确 file:line）。

编号分流：模型回退用 0128；「已发出群消息撤回即删除」任务的 ADR 顺延 0129，`docs/pm/decision-log.md` 与 `docs/pm/plan-MRouteAgent.md` 的「预期 0128」已改为 0129。

关键接缝（实现前勘察基线）：
- 成员判定 `src/mrouteagent/agent.py:186`；父群模型选择存于群容器 `model_id`/`auto_order`。
- 并发堵塞 `_take_call_slot`；钉死失败 `_retry_pinned` 返回 None 的调用点；自动失败 `_fail_over` 的无候选/预算耗尽分支；压缩 `_compact` / `_compact_session`。
- 子任务群归属 `tasks._task_team_group` / `execute_batch` 写 `meta.team_group_id`。

@engineer 请接手
