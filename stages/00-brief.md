STATUS: DONE

需求说明：为 MRouteAgent 增加多"电脑"支持——把单机平台扩展成"一台主控 + 多台可指派执行电脑"，系统设置新增"电脑设置"页，agent 可指定运行在哪台电脑；电脑为局域网/互联网上的 mrouteagent 节点，支持多 AI 后端，主传输用 mrouteagent 并新增文件传输。
完整需求见 `docs/briefs/MRouteAgent-computers-brief.md`。

门控：老板原要求等「更新模型配置 json」会话完成后再建分支开工。2026-12-20 老板发「继续」视为门控解除；已核对 `src/mrouteagent/model_prices.json` 的 `checked: 2026-12-20`、`usd_cny: 6.7` 与该轮一致，确认json侧产物在位。现按 brief 第 10 节启动全团队工作流（第一棒数据分析师）。

分支：老板要求从 main 开新分支做。助手无命令行，建分支由具备命令执行能力的成员（开发工程师）在实现阶段第一步完成；勿回退/提交他人未提交的改动。

注：本 brief 独立于 `docs/briefs/MRouteAgent-brief.md`（群消息撤回）与 `docs/briefs/MRouteAgent-team-model-fallback-brief.md`（团队模型回退），三条需求各自独立。
