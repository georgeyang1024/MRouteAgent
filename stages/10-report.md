# 验收报告：团队模型回退 + 已发出消息撤回

日期：2026-12-19 · 验收人：助手 · 方式：read/glob 直接核对源码、文档、产物（未执行命令，测试输出均来自成员执行报告，特此说明）

## 一、本轮主线「团队成员轮模型死路回退」——验收通过

| 交付项 | 证据 | 结论 |
| --- | --- | --- |
| ADR 登记 | `docs/adr/0128-团队成员轮模型死路回退.md`（状态已定，8 节完整） | ✅ |
| 规格 + 开发票 | `docs/specs/0128-团队成员轮模型死路回退.md`（AC1–AC7、施工图、票 01–05） | ✅ |
| 架构阶段 | `stages/01-architecture.md` 首行 `STATUS: DONE` | ✅ |
| 实现代码 | `agent.py:201 TeamModelFallback`；`scheduler.py:247 pick_free` 新增 `exclude_ids/context_needed` | ✅ |
| 测试 | `tests/test_team_fallback.py` 23 条（成员报告 23 passed/1.86s） | ✅ |
| 编号分流 | 模型回退=0128、撤回顺延=0129（`stages/01-architecture.md:9` 已记） | ✅ |
| 部署 | 静态产物 `index.html:16-17` 已从 `index-DrjQ7JaP.js`/`index-CkIDvJJR.css` 变为 `index-DjAxlag_.js`/`index-hRdAsefl.css`，说明新构建上线 | ✅（hash 变化佐证，未独立 curl 接口） |

## 二、连带修复项——验收通过

- 全量测试阻塞：`db.py:691-704` 已用 `PRAGMA table_info(tasks)` 判断 `started_at` 是否存在，旧库无该列时用 `(t.status != 'queued')` 兜底 → 此前 `no such column: t.started_at` 的 2 个失败（test_stats/test_task_messages）在代码层已消除。需以成员重跑的全量 pytest 结果为准确认转绿。

## 三、发现的遗留问题（需返工，本次不予判通过）

1. **老板最初报的「已发出消息撤回后仍留在列表」后端逻辑未真正修复**：
   - 产品方案 `docs/pm/plan-MRouteAgent.md:14-15` 明确要求"已发出的撤回也删行、不留占位、刷新/重连/其它端也不再出现"。
   - 但后端 `tasks.py:858-895` 对已发出消息仍走 `db.withdraw_team_message`（`db.py:1227` 标 `withdrawn=1` 保留行），`test_team.py:912` 仍断言 `row["withdrawn"]==1 and row["text"]==...`，`:921` 仍断言重复撤回 409（产品方案 D1 要求改 404）。
   - `docs/specs/0128:13` 也把"已发出撤回删行"列为另一任务 ADR 0129，尚未实现。
   - 现状只靠前端隐藏：`Chat.vue` 占位分支已删、`team.js:266` 过滤 `withdrawn` 行。这只让**当前前端界面**不显示；数据库行仍在，`GET /team-messages`、刷新、其它端仍可能出现残留。与老板"消息列表里还是存在"的反馈未彻底闭环。
2. **`stages/04-implementation.md` 仍缺**（glob 零命中）——AC7/交付物要求的实现记录未落盘。

## 四、结论与建议

- 老板本轮明确要的是"团队模型回退 + 重启部署看效果"——这条**已完成并部署**，可以交付。
- 但验收中发现的撤回 bug（老板上一条专门派单的需求）后端未闭环，建议单独派回工程按 ADR 0129 完成"已发出撤回即删行 + 派生行清理 + 锚点守卫 + 404 统一 + 测试更新"，并补 `stages/04-implementation.md`。
- 全量 pytest、前端 npm test/build 的最终结果以成员重跑输出为准；我未能独立执行命令。
- 所有改动仍在工作区未 git 提交，是否提交待老板决定。

本次为验收汇报，不含接力 @。
