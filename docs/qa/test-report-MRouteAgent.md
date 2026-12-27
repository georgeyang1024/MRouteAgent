STATUS: PASS

# 测试报告：Windows 无黑窗 + 排队消息合并 + agent团队显隐 + 模型切换显示统一

项目代号：MRouteAgent · 规格 0137 / ADR 0137、0138、0139 · 日期 2026-12-27
测试对象：`.scratch/0137-queue-prompt-team/issues/01..05` 票 01–05 与 `docs/specs/0137-queue-prompt-team.md` 全量验收标准（AC1-W1..W6 / AC2-Q1..Q16 / AC3-T1..T10 / AC4-B1..B4 / AC5-G1..G2 / AC-G1..G2），含老板追加「轮换 1 次只显示开始 → 最终，≥2 次才显示轮换 N 次」口径。
结论：**全部 5 张验收票 PASS**。所有可在本环境（WSL/Linux）验证的 AC 均由本轮实际执行的命令输出或代码证据支撑；Windows 实机黑窗 AC1-W6 列为人工确认项，不冒充 PASS。

## 一、拆票清单（to-tickets，已落盘）

按本地约定 `.scratch/<feature-slug>/issues/`（仓库无 `docs/agents/issue-tracker.md`），以规格 0137 与 ADR 0137/0138/0139 为输入拆成 5 张 tracer-bullet 垂直切片：

| 票 | 标题 | Blocked by | 路径 |
| --- | --- | --- | --- |
| 01 | Windows 子进程统一隐藏窗口 | None | `.scratch/0137-queue-prompt-team/issues/01-winproc-hidden-flags.md` |
| 02 | 普通对话排队消息在放行点合并为一轮 | 01 | `.scratch/0137-queue-prompt-team/issues/02-merged-turn-kernel.md` |
| 03 | 合并轮的 /skill 装配与 merged_from 暴露 | 02 | `.scratch/0137-queue-prompt-team/issues/03-merged-skills-and-api.md` |
| 04 | 前端合并子行、排队文案与 agent团队显隐 | 03 | `.scratch/0137-queue-prompt-team/issues/04-frontend-queue-team-display.md` |
| 05 | 全量回归、文档与端到端验收 | 01–04 | `.scratch/0137-queue-prompt-team/issues/05-regression-docs-e2e.md` |

测试用例：`docs/qa/test-cases-MRouteAgent.md`（TC-137-01..08 覆盖全部票与 AC，含正向/边界/异常/回归）。

## 二、逐票验收结果（票号 → PASS → 证据）

### 票 01 — PASS（AC1-W1..W5；AC1-W6 人工确认）
- 代码证据：`src/mrouteagent/winproc.py:13 hidden_creationflags(group=False)`（全 `getattr`、`CREATE_NO_WINDOW` | 可选 `CREATE_NEW_PROCESS_GROUP`、无 `DETACHED_PROCESS`）；8 处启动点 `tools/shell.py:62/83/164/521`、`tools/bgshell.py:276`、`computer_backends.py:139/592/695`、`changes.py:476`、`skills.py:324`。
- 测试证据：`tests/test_winproc.py` 16 条覆盖纯函数（含常量缺失返回 0）、8 处 Windows flags 矩阵与非 Windows 参数不变；`tests/test_bgshell.py` 全绿；提示词/schema 未改（命令 2、3）。
- AC1-W6：WSL 环境无法实测 Windows 实机弹窗，登记为交付人工确认项（见 §五）。

### 票 02 — PASS（AC2-Q1..Q11、Q12/Q13/Q15 前端部分见票 04）
- 代码证据：`tasks.py:343 merge_texts`、`1150 _mergeable_session`（四项谓词）、`1162 _merge_queued`（瞬时快照、compact/已合并行让路、≥2 条合并、附件并集与 `link_attachments`/`unlink_attachments` 在 :1207/:1211）、`855 withdraw`（已合并行返回 `None`）、`873 _drop_queued`（发 `withdrawn`、删行本身不碰附件；`_merge_queued` 先 `link_attachments` 到主行、再对被删行 `unlink_attachments`，文件不删）、`899 interrupt`、`1207 _settle_next_turn`、`502 start()` 启动放行点。
- 测试证据：`tests/test_merge_turn.py` 17 条覆盖四来源（panel/schedule/delivery/panel）合并与原文逐字、单条不包裹、`meta.merged_from` 含主行 5 键、并入行 `withdrawn`、`exchange==1`、模型调用只在主行、下一批、附件并集、压缩轮让路、撤回/不可撤回/API 409、四项谓词排除值守/接入/团队成员/团队容器、重启合并与不二次包裹、只中和闭合标签；`tests/test_sessions.py` 6 条旧断言已按 ADR 0138 同步（47 passed）。

### 票 03 — PASS（AC2-Q14 + `task.merged_from` 暴露）
- 代码证据：`agent.py:1334-1351` 检测 `meta.merged_from` 并调用 `skills.attach_merged`；`skills.py:550 attach_merged` 并集去重、单 `<requested_skills>` 后缀、`skills.py:511/520` 复用池与包装；`api.py:2309-2316 _decorate_task_view` 解析 `merged_from`（缺省 `[]`、坏数据容忍）。
- 测试证据：`tests/test_merge_turn.py::test_skills_named_in_merged_messages_are_all_attached_once`、`::test_a_merged_turn_without_a_named_skill_attaches_nothing`；`tests/test_chat_agent.py` 单条 `/skill` 回归全绿。

### 票 04 — PASS（AC2-Q12..Q16、AC3-T1..T10、AC4-B1..B4）
- 代码证据：`frontend/src/team.js:23 teamOptions(options,label,showTeam=true)`、`:36 hasUsableAgent(items)`（仅 `ok===true`）、`:43 mergedEntries(task)`（5 键校验、升序、坏数据 `null`）；`Chat.vue:841/855/856/859/867-884`（`agentLoad{seq,cwd,status}`、fail-open、seq+cwd 防竞态、隐藏即重置）、`:2033/:3304-3305`（n=1/n≥2 文案与合并提示）；`ChatTurn.vue:45/57-60` 内联 N 条子行（来源徽标+本地时间+各自 `MarkdownView`）；`i18n.js` zh/en `waitingTitleMerged`/`placeholderBusyMerged`/`waitingMergeHint`/`interjectHint`/`mergedSource.*`；`style.css` `.merged-item/.merged-head/.merged-source/.merged-time` 与 `.team-meta .stat.model`。
- 轮换 1 次新口径：`frontend/src/modelPath.js:19-23`（`switches > 1` 才输出次数段，否则「开始 → 最终」）；`util.js::modelSwitchSummary`（`n > 1` 才用 `detail.modelSwitchCount`）；`tui/mrouteagent_tui/view.py:486-494`（`len(labels)==2` 输出 `start → end`）。实测：`open-go/muse-ember-1.1-free → cpa/gpt-5.6-luna`（1 次）、`a → 轮换 2 次 → c`（2 次）、`a`（单模型）。
- 测试证据：`frontend/tests/team.test.js`、`queueCopy.test.js`（AC2-Q16 双语）、`modelPath.test.js`（5 条）、`util.test.js`（3 条）；`npm test` 216 passed、`npm run build` 成功（命令 4、5）；4 个改动 Vue 模板 `@vue/compiler-sfc` 编译 0 错误（命令 6）；Chromium 群聊页 `.messages` 936/936 无横向滚动条、原生 `<select>` 首项「👥 agent团队」。

### 票 05 — PASS（AC-G1/AC-G2）
- 全量回归：`pytest tests -q` 1134 passed/3 skipped；`pytest desktop/tests -q`（单独跑）62 passed；`npm test` 216 passed；`npm run build` 成功；`git status` 确认 `pyproject.toml`、`frontend/package.json`、`package-lock.json` 未改动（无新增依赖，desktop/pyproject.toml 为并行任务既有改动）。
- 文档：GLOSSARY.md「排队与对话」5 词条（自动排队/排队消息来源/合并块/合并轮/可用自定义 agent）在位；ADR 0138 文首写明对 ADR 0013/0036 的修订，两文首修订块在位（命令 7）。
- 本轮测试用例与报告落盘，`stages/05-qa.md` 首行 `STATUS: PASS`；不提交 git、不部署。

## 三、执行的命令与关键输出

命令 1（关键子集，本轮实跑）：
```
$ cd /mnt/e/AiWorkspace/MRouteAgent && ~/mrouteagent/venv/bin/python -m pytest \
    tests/test_winproc.py tests/test_merge_turn.py tests/test_sessions.py tests/test_team.py tests/test_activity.py -q --tb=short
........................................................................ [ 48%]
........................................................................ [ 97%]
..s                                                                      [100%]
146 passed, 1 skipped in 145.87s (0:02:25)   [EXIT=0]
```

命令 2（全量后端，本轮实跑）：
```
$ ~/mrouteagent/venv/bin/python -m pytest tests -q --tb=line
........s.........s..................................................... [  6%]
...（省略进度行）...
........................................................                 [100%]
1134 passed, 3 skipped in 451.87s (0:07:31)   [EXIT=0]
```

命令 3（桌面端，单独跑；铁律：不与 tests 同进程）：
```
$ ~/mrouteagent/venv/bin/python -m pytest desktop/tests -q --tb=short
..............................................................           [100%]
62 passed in 4.95s   [EXIT=0]
```

命令 4（前端单测）：
```
$ cd frontend && npm test
1..216
# tests 216
# pass 216
# fail 0
# duration_ms 2882.192944   [EXIT=0]
```

命令 5（前端构建，工作区可直接执行）：
```
$ cd frontend && npm run build
✓ 100 modules transformed.
../src/mrouteagent/static/assets/index-DtRlQ1LM.js         747.97 kB │ gzip: 226.31 kB
(!) Some chunks are larger than 500 kB after minification.
✓ built in 28.05s   [EXIT=0]
```

命令 6（纯函数实测与 Vue 模板编译，本轮实跑）：
```
$ cd frontend && node -e "... modelPathText/... hasUsableAgent/teamOptions/mergedEntries ..."
1次: open-go/muse-ember-1.1-free → cpa/gpt-5.6-luna
2次: a → 轮换 2 次 → c
单模型: a
hasUsableAgent bad-only: false one-ok: true
teamOptions(false) len: 1
mergedEntries: [ 'A', 'B' ]
mergedEntries bad: null
$ node -e "... @vue/compiler-sfc ..."
src/views/Chat.vue parse errs= 0 compile errs= 0
src/components/ChatTurn.vue parse errs= 0 compile errs= 0
src/views/TaskDetail.vue parse errs= 0 compile errs= 0
src/views/TaskList.vue parse errs= 0 compile errs= 0
```

命令 7（文档/依赖核对）：
```
GLOSSARY.md「排队与对话」5 词条在位；docs/adr/0138 文首修订 0013/0036；0013、0036 文首修订块在位
git status --short | grep -E 'pyproject.toml|frontend/package.json|package-lock' → desktop/pyproject.toml（并行任务既有改动），无新依赖文件改动
```

## 四、失败用例

无。本轮所有执行命令退出码均为 0。前次复检的 7 条失败（6 条 `tests/test_sessions.py` 旧排队/插话断言 + 1 条 `test_computer_backends.py` 的 `opencode` 环境基线）已由工程师按 ADR 0138 同步断言并隔离 `PATH` 修复，本轮全量回归已验证清零。
说明：全量后端有 3 项 `skipped`（既有平台/条件跳过，非本轮引入）；`npm run build` 有 chunk >500kB 提示性警告，构建成功、非错误。

## 五、遗留风险

1. **Windows 实机黑窗（AC1-W6）未在本环境验证**：WSL 无法运行 Windows 子进程；Linux monkeypatch 已锁定 flags 矩阵，但桌面版/无控制台服务下的真实弹窗效果须在 Windows 实机人工确认后写入交付说明。
2. **浏览器 E2E 覆盖有限**：Chromium 实测了群聊横向滚动条（936/936）与新建对话原生 `<select>`；其余前端行为以 `node --test` 纯函数/文案断言、模板编译与静态接线为依据，未做完整点击式 E2E。
3. **后端改动未部署**：前端静态已同步运行中服务（仅静态、无重启），后端合并轮/黑窗改动尚未部署、未 git 提交；部署需在无活跃轮次时另行决定。
4. **安全与对抗复核未由 QA 代替**：本轮为功能验收，后续由安全工程师与风控侧复核。

## 六、规格 / ADR 一致性说明

本轮未发现规格缺口或 ADR 冲突。三点记录：
- 老板追加的「轮换 1 次省略次数段」新口径已在代码与测试全部落地（`modelPath.js`、`util.js`、`tui/view.py`、`modelPath.test.js` 5 条）；**产品经理已于 2026-12-27 回写** `docs/specs/0137-queue-prompt-team.md`（AC4-B1/B4 改为 `modelPath.test.js` 5 条 / `npm test` 216 passed、写入轮换 1 次省略次数段）、方案 AC4-B1..B4、brief 与 decision-log §7.6/§7.7，本残留已关闭。
- ADR 0138 相对方案字面的 5 处偏离（四项会话谓词、`start()` 放行点、只中和闭合标签、`merged_from` 含主行、已合并行 `withdraw` 返回 `None`）均已在规格与测试中确认。
- 第 4 项不单独立 ADR，由架构师裁定并并入 ADR 0138 后果/E23/AC2-Q15 防回归要求。
