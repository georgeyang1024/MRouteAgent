STATUS: DONE

产品经理阶段：已就「已发出的群消息撤回后从消息列表消失」产出方案与决策记录。
- 方案：`docs/pm/plan-MRouteAgent.md`（目标、场景、US、P0/P1 范围、撤回流程、接口与数据、边界与已知限制、明确不做、AC1–AC10 验收标准、交付物）。
- 决策：`docs/pm/decision-log.md`（逐条回应调研 R1–R7，记录对 brief 的三处取舍）。

关键拍板：
1. 重复撤回/不存在/非 user 行统一 404，不造墓碑（改 brief §7 的 409 假设）。
2. 不新增界面撤回入口（采纳 R3 方案 A，AC1 拆 API 级与现有可撤回形态的 UI 级）；无新增界面，不产出 prototype.html。
3. 撤回时一并删除由该消息直接派生的 reply/notice 行（按任务 meta.team_message_id 关联），并加 on_trace 锚点守卫阻止孤儿提示；子任务行与「回复 @ 再接力」链列为已知限制；群摘要不回滚。
4. 后端统一为删行 + 对每个被删行推 `team_message{id, deleted:true}` + 启动迁移清旧 `withdrawn=1` 行及其派生行；前端防御过滤并删「已撤回」占位死代码；文档新增 ADR（预期 0128）并同步 0122/0123/spec/CONTEXT。

本轮仅新增 docs/pm/ 两个文件与本阶段记录，未改代码、未提交工作区既有改动。

@设计师 请接手
