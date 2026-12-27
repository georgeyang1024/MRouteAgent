STATUS: DONE

需求说明：三项功能调整——① Windows 下 PowerShell 等子进程弹出黑窗；② 排队信息（人发的、exec_run_then、定时器）自动排队不掐断正在运行的命令，当前轮完成后整合后再发给 LLM；③ 系统和项目都没有自定义 agent 时，创建和设置对话时不要出现「agent团队」（有通用 agent 和其它可用 agent 时才显示）。
完整需求见 `docs/briefs/MRouteAgent-queue-prompt-team-brief.md`。

定稿方案：`docs/pm/plan-MRouteAgent-queue-prompt-team.md`（P0/P1、边界 E1–E20、验收 AC1-W1..W6 / AC2-Q1..Q12 / AC3-T1..T6 / AC-G1..G2），决策记录 `docs/pm/decision-log.md` §七；调研见 `docs/research/research-MRouteAgent-queue-prompt-team.md`，交互体验评审见 `docs/ux/ux-review-MRouteAgent.md`。关键取舍：黑窗统一 `CREATE_NO_WINDOW`（禁与 `DETACHED_PROCESS` 同用）；排队整合只限 `team_id` 为空的普通对话的 `chat` 行、≥2 条才合并、显式推翻 ADR 0013「不合并」；「agent团队」显隐按 `/agents` 的 `ok` 候选判定、fail-open。

本 brief 补齐原方案 D15 标注的缺口（此前未建 brief、未改本文件）。下一步：产品经理回填 decision-log §7.3 并定稿后，请架构师访谈产出 ADR 0137（黑窗）/ 0138（排队合并）/ 0139（显隐）。
