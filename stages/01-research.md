STATUS: DONE

调研阶段：多"电脑"支持（远程执行节点 + 电脑设置 + agent 指定运行电脑）。门控已解除（模型配置 json 侧 `checked: 2026-12-20`、`usd_cny: 6.7` 已核在位），需求见 `docs/briefs/MRouteAgent-computers-brief.md`。

结论与依据见 `docs/research/research-MRouteAgent.md`：现状盘点（agent 配置内核/设置页/downstream 防绕回闸/任务派发/鉴权/文件/迁移的 file:line）、需求核对、外部参考（Promptise、AgentScope、NIST SP 800-207、OWASP、tus 等，含 URL）、风险 R1–R9、测试与文档改动清单、给产品与架构师的具体建议。

关键结论：①现有 downstream 拒绝自报 mrouteagent 的下游，与本需求互派冲突，须独立传输通道 + 防环；②读接口无令牌、默认只监听回环，远程节点暴露面需每机独立凭据 + 公网令牌/来源校验；③"多 AI 后端"现仅配置读取器，须由 ADR 定死语义；④竞品通行做法（每机 runtime + 受保护管理 API + 健康检查 + 显式放置、不自动故障转移）支持 brief"不可用即失败、不回退本机"的默认。本阶段只做调研，未改代码、未建分支、未提交。下一棒交产品经理出方案与决策。
