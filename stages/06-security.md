STATUS: PASS

# 阶段 06 · 安全复检

- 结论：**PASS**——本轮 0137 改动面（winproc 黑窗旗标、合并轮内核、/skill 合并挂载、merged_from 暴露、前端四件套与 modelPath）未发现高危/中危安全问题。
- 报告：`docs/security/security-report-MRouteAgent.md`（首行 STATUS: PASS，含检查项逐条结论、grep 证据与实跑输出）。
- 关键证据：
  - XSS 面：`ChatTurn.vue` 合并子行走 `MarkdownView`（`md.js` 先全量转义 + `safeUrl` 白名单 + `rel="noopener noreferrer"`），插值渲染徽标/时间；无新增 `v-html`。
  - 提示词面：`tasks.py::merge_texts` 与 ADR 0138 §3 一致——只中和 `</queued-message(s)>` 闭合标签，原文逐字保留，`merged_from[].text` 存未转义原文仅作界面数据。
  - 注入/鉴权/密钥/依赖：SQL 全参数化、写端点保留 token 鉴权（`api.py:620-623`）、无写死密钥、无新依赖（`pyproject.toml`/`package-lock` 未动）。
  - 实跑 `pytest tests/test_winproc.py tests/test_merge_turn.py -q` → 33 passed。
- 低危/信息项（非阻塞，已列入报告 §二）：①`body.caller` 未做枚举/长度校验，可拼入合并块属性并伪装来源（既有行为，建议枚举校验）；②合并块无条数/字节上限（建议 ADR 0138 补边界说明）；③`skills.py:324` 用 `sys.platform` 而非 `IS_WINDOWS`（一致性差异）。
- 遗留：AC1-W6 Windows 实机黑窗需人工确认（WSL 无法代验）。
- **复检二（2026-12-27）**：追加修复「群会话 `updated_at` 不随群消息/成员轮更新导致排不到最前」（`db.py::add_team_message`、`tasks.py::_publish` status 分支、`_migrate` 启动回填）重新复检——三处 SQL 全参数化、无外部可控输入进入命令/路径、回填 `MAX(updated_at,…)` 幂等；实跑 `pytest tests/test_team.py tests/test_sessions.py -q` → 107 passed（含两条新用例）。无新增安全发现，维持 **PASS**（详见报告 §五）。
