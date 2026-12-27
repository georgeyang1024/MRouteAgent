STATUS: DONE

版本发布记录阶段：MRouteAgent 建议版本 **v0.7.1**（Windows 无黑窗 / 排队消息合并为一条发给 LLM /「agent团队」按可用自定义 agent 显隐 / 模型切换显示统一 / 群会话排序修复），日期 2026-12-27。

- 发布记录：`docs/releases/release-MRouteAgent-v0.7.1.md`
- 对应验收：`docs/releases/acceptance-MRouteAgent-queue-prompt-team.md`（产品验收 PASS）；QA PASS、安全 PASS（含复检二）、架构 PASS（含复检二）
- 发布状态：**已部署 0.7.1（2026-12-27，`deploy.sh` 安装并重启 8731）**；已提交并推送新分支 `feat/queue-prompt-team`；未打 tag、未发 GitHub Release、未构建发布资产
- 产物与校验值：前端构建 `src/mrouteagent/static/assets/index-DtRlQ1LM.js`（747,974 B，sha256 `5f1eb955b7d1499bf1143dac53a26ee1e3f44e829077f35314f8c1c9652db81b`）、`index-bWOsgxb-.css`（105,611 B，sha256 `bb83b78df88fb34f1a373f7af916effc651f5a38e69ed10bb612431ce18f746d`）；前端静态资源已同步运行中 8731 服务（仅前端）；后端源码改动在工作区未提交、未部署。
- 基线：新分支 `feat/queue-prompt-team`（基于 `48655c6`，V0.7.0 后）；版本号已同步为 0.7.1（`pyproject.toml`、`desktop/pyproject.toml`、`src/mrouteagent/__init__.py`、两份 README 标题；`frontend/package.json` 按既有约定不跟随）；未打 tag、未构建四资产。
- 遗留/人工确认：AC1-W6 Windows 实机黑窗待人工确认；后端新逻辑（合并轮、`/agents` 显隐、黑窗、群会话后续自动排序）需部署/重启后对进程生效；安全/架构非阻塞建议项见报告。
