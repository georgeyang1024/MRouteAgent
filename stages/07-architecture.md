STATUS: PASS

架构复检（多电脑 / ADR 0130 / 规格 0130，分支 `feat/computers`）—— 两轮，最终 **PASS**。
- 报告：`docs/architecture/architecture-review-MRouteAgent.md`（首行 `STATUS: PASS`，§七为第二轮复检记录）。
- ADR：`docs/adr/0130-多电脑-电脑绑定与电脑传输.md` 已同步「复检修订」（P0 远端不转发、无时限 `computer_deadline`、产物取回失败不清理远端、请求体上限、追加消息拒绝、握手分类、路径/workdir 收紧、读面接受 ADR 0044）。

## 第一轮（FAIL）→ 主要问题均已修复
1. **M1 产物取回失败仍 release 远端**：`computer_transport.py:696-711` 仅在 `fetch_err is None` 时 release 并记 `computer_released=True`；失败保留远端 `outputs/` 交 7 天清扫。测试 `test_output_fetch_failure_keeps_remote_workspace` 通过。
2. **M2 `timeout_s: 0` 远端被默认时限覆盖**：远端任务 meta 记 `computer_deadline`（`null`=不限），`tasks.py:1774-1792` `_time_limit` 优先读取；控制器 `time_limit<=0` 取消 24h 轮询上限。测试 `test_remote_timeout_zero_is_unlimited_not_remote_default` 通过。

## 第二轮核对（次要项）
- S2 `send_message` 对已绑定/远端任务抛 `TaskMessageError`（`tasks.py:1249-1256`，测试通过）；残余：尚在排队、未派发的绑定任务 meta 尚无 `computer_id`，追加消息仍会滞留（P1 范围，不阻塞）。
- S3 握手 404/缺端点归 `incompatible`（`computer_transport.py:254-261`，测试通过）。
- S4 请求体流式上限：JSON 1 MB、输入 50 MB（`computer_transport.py:928-943,1170`，测试通过）。
- S5 `task_output_dir` 全匹配+拒 `.`/`..`、输入逐段 symlink 检查、拒根目录 workdir（`computers.py:113-127,456-460`、`computer_transport.py:126-139,353`，测试通过）。
- S1 已裁定并写入 ADR：P0 远端不转发，多跳列 P1；**待产品同步规格 AC5（:295）与 QA 临时报告文本**（文档同步，不阻塞）。
- S6 `GET /api/computers` 读面沿用 ADR 0044 接受现状并写入 ADR；A1–A5 维持已知限制/建议。

## 实跑（本轮）
- `tests/test_computers.py test_computer_transport.py test_computer_files.py test_tasks_remote.py` → **23 passed**（42.21s）
- `tests/test_tasks.py test_task_agent.py test_task_messages.py test_team.py` → **118 passed**（103.53s）
- 工程师报告全量 1082 passed/3 skipped、前端 205 + build、desktop 62 未重跑（未见相反证据）；`downstream.py`/依赖文件未改。

下一步：交产品经理登记验收与发布（发布前请同步规格 AC5 与 QA 文本到 ADR 0130 复检修订口径）。
