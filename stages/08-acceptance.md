STATUS: DONE

产品验收阶段：多电脑（电脑 / 电脑绑定 / 电脑传输），分支 `feat/computers`，日期 2026-12-20。

- 验收记录：`docs/releases/acceptance-MRouteAgent.md`
- 结论：**验收通过（PASS）**。9 张验收票 PASS、AC1–AC16 逐条满足；安全复检 PASS、架构复检两轮后 PASS、QA PASS。
- 验收前已同步口径：规格 0130 AC5（P0 远端不转发，多跳列 P1）与 QA 报告 AC5 文本按 ADR 0130「复检修订」/架构复检 S1 更新；规格同步了 `workdir` 载荷、`computer_deadline` 无时限口径、产物取回失败不释放远端工作区。
- 证据链：QA 首轮 16 passed / 全量 1075 passed/3 skipped / 前端 205 / build / desktop 62；架构修复后工程师复跑新增 23 passed / 全量 1082 passed/3 skipped / 前端 205 / build / desktop 62；架构抽检 23+118 passed + 前端 205；安全 31 passed、令牌日志 0 命中。
- 如实记录遗留项（均不阻塞）：P0 远端不转发（多跳 P1）；排队中未派发绑定任务的追加消息滞留（P1）；远程 `/skill-name` 不展开；跨轮历史路径/会话轮 turns 清理；安全 L2 读面沿用 ADR 0044；性能热点；真实双机/公网链路与浏览器 E2E 未覆盖；全量 1082 为工程师实跑、架构抽检关键子集。
- 文档小瑕疵：未单独落 `stages/04-spec.md`（由 `stages/04-implementation.md` 与本阶段记录覆盖）。
- 本阶段未改实现代码、未提交、未部署、未发布。
