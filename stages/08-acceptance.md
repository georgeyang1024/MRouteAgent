STATUS: DONE

产品验收阶段：Windows 无黑窗（ADR 0137）+ 排队消息合并为一条发给 LLM（ADR 0138）+「agent团队」按可用自定义 agent 显隐（ADR 0139）+ 模型切换显示统一（含轮换 1 次省略次数段）+ 群会话排序修复（P0-6），日期 2026-12-27。

- 验收记录：`docs/releases/acceptance-MRouteAgent-queue-prompt-team.md`
- 结论：**验收通过（PASS）**。规格 0137 票 01–05 全 PASS；验收表 AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC5-G1..G2 / AC-G1..G2 逐条满足（AC1-W6 为 Windows 实机人工确认项）；QA PASS（`docs/qa/test-report-MRouteAgent.md`、`stages/05-qa.md`）、安全 PASS（含复检二）、架构复检 PASS（含复检二）。
- 验收前口径核准：规格 AC4-B1/B4 由旧「4 条 / 209 passed」更正为 `modelPath.test.js` 5 条 / `npm test` 216 passed，并写入「轮换 1 次只显示 `开始模型 → 最终模型`、≥2 次才显示轮换 N 次」（decision-log §7.7）；方案/brief/decision-log §7.6/§7.7 同步，架构复检「次要 1 条」关闭。
- 证据链：QA/工程师实跑 `pytest tests -q` 1134 passed/3 skipped、`pytest desktop/tests -q` 62 passed、`npm test` 216 passed、`npm run build` 成功（`index-DtRlQ1LM.js`）、模板编译 0 错、Chromium 群聊 `.messages` 936/936 无横向滚动条；`test_winproc.py` 16 条、`test_merge_turn.py` 17 条、`test_team.py`+`test_sessions.py` 107 passed；线上库群会话 `updated_at` 回填实测排首。
- 如实记录遗留（均不阻塞）：AC1-W6 Windows 实机黑窗待人工确认；后端未部署（8731 仍为 12:58 旧后端，仅前端静态与线上库回填生效）；改动未提交 git/未打 tag/未发 Release；安全 3 条低危/信息项与架构 4 条建议；干净环境 `npm run build` 依赖 Linux rollup/esbuild 包。
- 本阶段未改实现代码、未提交、未部署、未发布。
