STATUS: DONE

调研阶段：三项功能调整（① PowerShell 黑窗消除 ② 排队信息自动整合 ③「agent团队」按可用自定义 agent 显隐）。需求来自老板群聊转述，**本轮未创建 `docs/briefs/` 新 brief、未改写 `stages/00-brief.md`**（仍为多电脑需求的 DONE 状态），留给下一棒补全。

结论与依据见 `docs/research/research-MRouteAgent-queue-prompt-team.md`（新建文件，未覆盖 2026-12-20 的多电脑调研）：现状盘点（`shell.py:155-167`/`bgshell.py:273-281` 缺 `CREATE_NO_WINDOW`；`tasks.py` 排队机器与 ADR 0013/0036 冲突；`team.js:20-27` `teamOptions` 无条件前置且只被 `Chat.vue:844` 使用）、需求核对、外部参考（Artemis #172、Hermes #54220、Substructure/Cloudflare 队列合并，含 URL）、风险 R1–R9、给产品经理与架构师的具体建议（建议 ADR 0137/0138/0139 拆分）。

关键结论：①黑窗根因是 Windows 子进程缺 `CREATE_NO_WINDOW`，仓内 `desktop/mrouteagent_desktop/main.py:99-136`（ADR 0065）已有先例，方向确定、只差覆盖范围；②排队整合与 ADR 0013「不打断，不合并，各自成一轮」正面冲突，且涉及人发/定时任务/exec_run_then 回送/智能体任务追加消息/值守未处理队列五条路径，须先 ADR 定死合并格式与边界；③显隐判定口径现成（`/agents` 返回的 `ok` 候选），但设置对话下拉目前根本没有该选项、坏 YAML 是否计入与失败态需 PM 定。

本轮实跑：`tests/test_bgshell.py` 28 passed；前端 `npm test` 202 pass；全量后端未重跑。本阶段只做调研，未改代码、未建 brief、未写 ADR、未提交。下一棒交产品经理补 brief 并出方案。
