STATUS: PASS

架构复检（规格 0137 / ADR 0137、0138、0139，2026-12-27）—— 第 1 轮，**PASS**。

## 复检范围与结论

- 对象：本轮全部改动面——`winproc.py` 黑窗旗标与 8 处启动点、`tasks.py` 合并轮内核（`merge_texts`/`_mergeable_session`/`_merge_queued`/`_drop_queued`/`withdraw`/`interrupt`/`_settle_next_turn`/`start()`）、`agent.py`+`skills.py` 的 `/skill` 合并挂载、`api.py::_decorate_task_view`、前端 `team.js`/`Chat.vue`/`ChatTurn.vue`/`i18n.js`/`modelPath.js`，以及追加的群会话 `updated_at` 排序修复（`db.py:1188-1194`、`tasks.py:2089-2096`、`db.py:738-750` 迁移）。
- 对照：ADR 0137/0138/0139、规格 `docs/specs/0137-queue-prompt-team.md`、QA 逐票 PASS 报告、安全 PASS 报告。
- 结论：实现与 ADR/规格逐条相符（含规格注明「以 ADR 为准」的 5 处偏离全部落地并被测试锁定）；无严重/主要问题；次要 1 条（规格 AC4-B1/B4 数字与轮换 1 次口径未回写）、建议 4 条（caller 属性白名单、合并块上限、emit 每事件 team_id 查询、`skills.py` 平台判定一致性）、信息 2 条（AC1-W6 实机人工确认、后端未部署/未提交），均不阻塞。
- 详报：`docs/architecture/architecture-review-MRouteAgent.md`（本报告首行 STATUS: PASS）。

## 实测

- `pytest tests/test_team.py tests/test_sessions.py tests/test_merge_turn.py tests/test_winproc.py -q` → 140 passed（本人复检实跑）。
- 引用 QA：`pytest tests -q` 1134 passed/3 skipped；`pytest desktop/tests -q` 62 passed；`npm test` 216 passed；`npm run build` 成功。

三路检查（测试、安全、架构）全部 PASS，进入验收与发布。

---

## 复检二记录（2026-12-27，追加项「群会话排不到最前」）

安全工程师针对该修复做了复检二并维持 PASS（`docs/security/security-report-MRouteAgent.md` §五）：`db.py:1183-1196`、`tasks.py:2091-2096`、`db.py:741-749` 全参数化、无外部输入、回填幂等，无新增安全发现。本报告第一轮已将该修复纳入 §一「第 4 项（模型显示统一 + 群会话排序修复）」逐条核对（含线上回填实测与 2 条新测试），本轮无新发现、无需改动结论：**架构复检维持 PASS**。

本轮实跑复核：`pytest tests/test_team.py tests/test_sessions.py -q` → 107 passed（两条新用例在内）。
