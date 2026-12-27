STATUS: DONE

产品经理阶段：三项功能调整——① PowerShell 黑窗消除 ② 排队信息自动整合（合并轮） ③「agent团队」按可用自定义 agent 显隐（2026-12-27）。本轮未建 `docs/briefs/` 新 brief、未改 `stages/00-brief.md`（非本角色写权限）。

产物：
- `docs/pm/plan-MRouteAgent-queue-prompt-team.md`：目标、场景、用户故事（24 条）、P0/P1/不做、交互流程、数据结构与接口、边界与异常（E1–E20）、安全要点、可测验收标准（AC1-W1..W6 / AC2-Q1..Q12 / AC3-T1..T6 / AC-G1..G2）、待架构师访谈点 7 条。
- `docs/pm/decision-log.md`：文末追加本轮 §七（风险 R1–R9 逐条回应、产品决策 D1–D16、交互体验师回应待回传）。
- `docs/pm/prototype-queue-prompt-team.html`：离线高保真原型 3 屏（无自定义 agent 的新建对话弹窗 / 有自定义 agent 的新建对话弹窗 / 排队与合并块示例）。

关键产品取舍：
- 黑窗：统一 Windows 隐藏标志 helper（`CREATE_NO_WINDOW` 按位或 `CREATE_NEW_PROCESS_GROUP`，禁止与 `DETACHED_PROCESS` 同用）；覆盖 `shell.py`×4、`bgshell.py::_register`、`computer_backends.py`×3、`changes.py::_git`、`skills.py` git clone（`modelimport/homes.py` 已有）；提示词不改。实机弹窗效果列为人工确认项。
- 排队整合：普通发送（人 / 定时任务 / exec_run_then 回送）一律自动排队不打断；当前轮结束的放行点把会话内全部 queued `chat` 行按入队顺序收拢为一条 `<queued-messages>` 合并块、只开一轮（队首为主行复用 receipt，其余删除并推 withdrawn，统计只记一次）；单条原样成轮不套壳；插话仍打断且排合并块首条；压缩轮不参与合并；附件按序并集去重；只限 `team_id` 空会话的 chat 行——团队/成员会话、task 追加消息、值守队列不动；不设开关。
- agent团队显隐：判定＝`/agents?cwd=` 至少一条 `ok===true` 自定义 agent（与 `agents.available` 同口径；通用 agent 不算、坏 YAML 不计）；只作用于新建对话弹窗下拉；设置对话本无该选项维持不提供；加载中/失败 fail-open 保持显示；纯函数落 `team.js` 便于 node 测试。

下一步：请交互体验师评审交互与使用体验（`docs/ux/ux-review-*.md`），回应入 decision-log 后再请架构师访谈出 ADR（建议 0137/0138/0139）。

交互体验师评审回应（2026-12-27，`docs/ux/ux-review-MRouteAgent.md`，结论「建议先优化」）：
- 已逐条回写 `docs/pm/decision-log.md` §7.3（U1–U6）：P0-1 合并历史按 `meta.merged_from`（扩为含 text/index）拆成 N 条子行各自 Markdown 渲染（采纳）；P1-1 文案按 `waiting.length` 分 n=1/n≥2 并对齐插话语义（采纳）；P1-2 `/agents` 请求序号/丢弃过期响应/隐藏即重置/失败不隐藏（采纳，写入 AC3-T7..T9）；P1-3 原型改回原生 `<select>` 并补 7 态（采纳，AC3-T10）；P2-1 合并轮对所有已知 `/skill` 开头条目挂载技能并集（采纳推荐方案，替代原 D13，AC2-Q14）；P2-2 来源徽标：合并子行为 P0 必需、排队区为 P1（部分采纳）。
- 方案 §4/§5/§6/§7/§9/§10 与原型 `docs/pm/prototype-queue-prompt-team.html`（重做为 7 态）已同步；新增 E21–E23、AC2-Q13..Q16、AC3-T7..T10。
- 老板另报 `rcpt_eba2ec80c475a1be` 左右滑动条由另一并行任务（rcpt_8fa50ac1c70975be）处理；本方案补 E23 / AC2-Q15 通用横向滚动条验收。

下一步：交架构师（grill-with-docs）访谈产出 ADR 0137/0138/0139。

老板追加第 4 项（2026-12-27，bug 修复）：群时间线/成员会话回复信息行的模型列表撑出横向滚动条（`rcpt_eba2ec80c475a1be` / `rcpt_db223e0fff88ce10`）——根因 `team.js:258` 拼接多模型 + 信息行 `stat` 的 `nowrap`；已由并行任务 `rcpt_8fa50ac1c70975be` 在 `Chat.vue:3186/:3244`（加 `model` 类与 `title`）与 `style.css:1473`（`.team-meta .stat.model` 换行）修复并实测（npm test 205 pass，Chromium `scrollWidth == clientWidth` 936/936，静态资源已同步）。产品经理登记：`decision-log.md` §7.4、方案 P0-5 / E23 / §9 AC4-B1..B4、用户故事 26→29 条、brief 同步（S9、P0 第 6 条、AC16–AC18）。

to-spec 规格文档（2026-12-27）：`docs/specs/0137-queue-prompt-team.md`（triage ready-for-agent，本地 docs/specs 约定）——综合 brief、方案（§9 验收为唯一拆票口径）、UX 评审采纳项与 ADR 0137/0138/0139，含 29 条用户故事、P0 票 01–05 施工图（file:line）、AC1-W / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC-G 验收表、测试决策（测试接缝与文件清单）与不做项；ADR 0138 相对方案字面的五处偏离已在规格 Further Notes 列明。第 4 项模型显示统一（开始模型 →（轮换 N 次）→ 最终模型，5 处）已并入规格 §8 与 AC4-B1..B4，不单独立 ADR（架构师裁定）。

下一步：交开发工程师按 ADR 与规格文档开发。

模型切换显示口径最终落地（2026-12-27，老板第 4 项）：开发工程师按「开始模型 →（轮换 N 次）→ 最终模型、单模型原样」统一实现 `frontend/src/modelPath.js`（modelPath/modelPathText/modelsLabel，轮换次数优先取 trace failover 次数），覆盖群/成员时间线信息行、接入查看器 TurnBrief、任务列表/详情、活动详情、模型切换折叠条（modelSwitchSummary）、TUI /activity；验证 npm test 209 passed（modelPath.test.js 4 条）、tests/test_activity.py 8 passed/1 skipped、模板编译 0 错误、静态已同步、Chromium 群聊无横向滚动条（936/936）。产品经理已回写 decision-log §7.6、方案 P0-5/AC4-B1..B4、brief §6.1/AC16–AC18、规格 §8/票 04/AC4/测试决策（modelSummary 占位名替换为 modelPath*）。

追加第 5 项（2026-12-27，bug 修复）：群会话在会话列表排不到最前——群容器 `sessions.updated_at` 只在建群时写入；已由开发修复（`db.py::add_team_message`、`tasks.py::_publish` status 分支、`_migrate` 回填）并加 2 条测试（test_team.py 107 passed）。产品经理登记 decision-log §7.8、方案 P0-6/用户故事 30/AC5-G1..G2、brief 第 5 条与 AC19、规格票 05 与 AC5-G1..G2。另有口径补充 §7.7：轮换 1 次省略次数段（switches==1 只显示开始→最终），已同步方案/ brief/规格与 AC4-B1..B4（npm test 216 passed）。
