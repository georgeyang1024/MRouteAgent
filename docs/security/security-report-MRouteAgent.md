STATUS: PASS

# 安全报告：Windows 无黑窗 + 排队合并轮 + agent团队显隐 + 模型显示统一

项目代号：MRouteAgent · 规格 0137 / ADR 0137、0138、0139 · 日期 2026-12-27
复核对象：本轮改动面——`src/mrouteagent/winproc.py`（新）、8 处 Windows 启动点、`tasks.py` 合并轮内核（`merge_texts`/`_mergeable_session`/`_merge_queued`/`_drop_queued`/`withdraw`/`interrupt`/`_settle_next_turn`/`start()`）、`agent.py` + `skills.py` 的 `/skill` 合并挂载、`api.py::_decorate_task_view`、前端 `team.js`/`Chat.vue`/`ChatTurn.vue`/`i18n.js`/`modelPath.js`/`style.css`。
参考：QA 报告 `docs/qa/test-report-MRouteAgent.md`（首行 PASS，1134 passed 后端 / 62 passed 桌面 / 216 pass 前端）。

## 一、检查项与结论

### 1. 注入类

- **前端 XSS**：本轮合并子行新增渲染路径 `ChatTurn.vue:57-60`——子行文本走各自的 `MarkdownView`，来源徽标/时间走 `{{ }}` 插值，无任何 `v-html` 直拼用户数据。`MarkdownView.vue:15` 的 `v-html` 依赖 `md.js`：`md.js:6` 对输入**先全量 HTML 转义**再做 Markdown 结构，`safeUrl`（`md.js:8-11`）白名单仅 `http(s)://|mailto:|/|#`，外链统一 `target="_blank" rel="noopener noreferrer"`（`md.js:62`）。实测合并块原文含 `</queued-message>`、`<div>`、``` 未闭合码块时均按纯文本安全渲染（QA 命令 6 + `tests/test_merge_turn.py` 中和用例）。**结论：无 XSS。**
- **既有 `v-html` 面**：全仓仅 `ChangesDrawer.vue:318/338`、`DiffModal.vue:43` 使用 `v-html`，其数据源 `util.js::diffHtml`（`util.js:262-278`）逐行转义（`esc` 覆盖 `& < >`），本轮未触碰。**结论：无变化、无风险。**
- **`javascript:` 注入 / 开放重定向**：`grep -rn "javascript:" frontend/src` 零命中；本轮未新增任何 URL 拼接或跳转逻辑。**结论：无。**
- **提示词注入（LLM 侧）**：合并块**只中和**大小写不敏感的 `</queued-message>`、`</queued-messages>` 闭合标签（`tasks.py:343-361 merge_texts`，`re.sub(..., flags=re.IGNORECASE)`），其余原文逐字保留（含 `<div>`、`a > b`）——这是 ADR 0138 §3 明确定稿的口径（保住代码块/比较符语义），排队消息本就是用户自己的输入、模型可读原文属功能语义而非提权面。已核实实现与 ADR 一致，且关键点"原文不能闭合块结构"落实。**结论：符合定稿设计；无超范围风险。**
- **SQL / 命令 / 路径注入**：本轮后端改动全部走参数化 SQL（`tasks.py:1167 SELECT * ... session_id = ?`、`db.link_attachments`/`unlink_attachments` 均参数化，`tasks.py:1211` 的 `"SELECT ? AS id"` 为占位传参）；`winproc` 与 8 处启动点只改 `creationflags`，不触碰命令拼接、路径或 shell 语义。**结论：无。**

### 2. 输入与数据校验

- `merged_from` 双端防御：后端 `_merged_from_of`（`tasks.py:368-375`，坏 JSON 返回 None）+ `api.py::_decorate_task_view`（`api.py:2309-2316`，逐条校验五键，缺省 `[]`，坏数据容忍）；前端 `team.js::mergedEntries`（`team.js:43-59`）再校验 index 为正整数、text 非空字符串，坏数据整体返回 `null` 回退渲染 `instruction`。实测坏数据不抛错（QA 命令 6：`mergedEntries bad: null`）。**结论：通过。**
- API 入参鉴权：发送消息端点（`api.py:1835/1840`）属写操作，`auth.py` + `api.py:620-623`（写请求需 token，读请求放开）不变；本轮未新增无鉴权端点。**结论：通过。**

### 3. 链接、重定向与请求安全

- 本轮无新外链、无重定向、无新增对外请求；`loadAgents` 仅调本服务 `/agents` 同源接口并带 seq/cwd 防竞态（`Chat.vue:869-890`），过期响应丢弃，无 SSRF 面。**结论：通过。**

### 4. 敏感信息

- `grep` 全部改动文件：无写死的 key/token/password（`winproc.py` 仅函数与注释）；无日志/输出打印用户文本或密钥（`winproc.py`、`shell.py` 无 print/logging 改动）；合并轮落库内容与会话原有存储同库同权，未新增外发。**结论：通过。**

### 5. 资源与拒绝服务

- 黑窗改动纯旗标，不改变超时/截断/终止逻辑（`_run`、`_register` 原有超时与 kill 链路未动）。
- 合并轮的"瞬时快照 + 不延迟开跑"设计（`tasks.py:1162-1213`）不引入攒窗循环或无限制等待；`withdraw`/`interrupt` 对已合并行的守卫（`tasks.py:864-865` 返回 None；`interrupt` 按队列一轮处理）消除了递归放行/重复开跑路径。**结论：通过。**

### 6. 依赖面

- `git status` 核对 `pyproject.toml`、`frontend/package.json`、`package-lock.json` 无依赖改动（QA §二票 05 亦核对）；`winproc.py` 仅用标准库 `subprocess`。**结论：无新依赖、无可信面变化。**

## 二、发现（低危 / 非阻塞）

| # | 级别 | 位置 | 描述与建议 |
| --- | --- | --- | --- |
| 1 | 低 | `api.py:1835/1840` → `tasks.py:356-357` | 发送消息的 `body.caller` 由请求方提供（写端点，需 token），未校验长度/字符，`merge_texts` 将其原样拼入 `<queued-message caller="...">` 属性：含 `"` 可破坏块属性结构，也可把来源伪装成 `schedule`/`delivery` 误导界面徽标与模型。建议：caller 限制为已知枚举或 `[A-Za-z0-9:_-]{0,64}`。属既有行为（合并前 caller 即入 DB），非本轮引入，不阻塞。 |
| 2 | 低 | `tasks.py:1162-1213` | 合并块无条数/字节上限：极端情况下大量长消息排队合并，单轮提示词可能超出模型上下文（现有超限/时限机制兜底，且 `merged_from[].text` 保留原文不丢数据）。建议在 ADR 0138 补一条边界说明或设软上限（如按字节截断为多批），非本轮缺陷。 |
| 3 | 信息 | `skills.py:324` | git clone 的 Windows 判定用 `sys.platform == "win32"`，其余 7 处用各模块 `IS_WINDOWS`——语义等价（Linux 测试 monkeypatch 的是 `subprocess` 常量路径），仅一致性差异，测试已覆盖（`tests/test_winproc.py`），不阻塞。 |

## 三、执行命令与关键输出

1. `grep -rn "innerHTML\|v-html" frontend/src --include=*.vue --include=*.js` → 仅 `ChangesDrawer.vue:318/338`、`DiffModal.vue:43`（`diffHtml` 转义后）、`MarkdownView.vue:15`（`renderMarkdown` 先全量转义）。
2. `grep -rn "javascript:" frontend/src` → 零命中；`target="_blank"` 处均带 `rel="noopener noreferrer"`。
3. `grep -rn "DETACHED_PROCESS" src/ desktop/` → 源码零命中（仅注释与无关二进制/缓存），`hidden_creationflags` 全 `getattr`、不含 `DETACHED_PROCESS`（`winproc.py:13-23`）。
4. `grep -rn "hidden_creationflags|CREATE_NO_WINDOW" src/mrouteagent --include=*.py` → 8 处启动点全部接入（`shell.py:62/83/164/521`、`bgshell.py:276`、`computer_backends.py:139/592/695`、`changes.py:476`、`skills.py:324`），POSIX 分支 `start_new_session=True` 与参数不变。
5. `grep -rnE "(api_key|token|password|secret)\s*=\s*['\"][A-Za-z0-9_-]{8,}"` → 零命中。
6. `grep -rnE "\beval\(|\bexec\(|pickle|yaml\.load\(|shell=True" src/mrouteagent` → 仅既有 `computer_backends.py:727` 的容错 YAML 读取（本轮未触碰）。
7. 实跑 `~/mrouteagent/venv/bin/python -m pytest tests/test_winproc.py tests/test_merge_turn.py -q` → **33 passed in 11.68s**。
8. `grep -rn "caller=" src/mrouteagent` → 外部可控 caller 仅 `api.py:1835/1840`（写端点需 token）。

## 四、结论

本轮（规格 0137 / ADR 0137、0138、0139）改动面**未发现高危或中危安全漏洞**：前端渲染全链路转义、无注入/越权/敏感信息面、无新依赖、Windows 旗标不改变资源与终止语义。三条低危/信息项均为既有行为或边界建议，不阻塞本轮交付；建议随 ADR 0138 的后续修订一并处理（caller 枚举校验、合并块上限）。

遗留人工确认项（沿用 QA 报告 §五）：AC1-W6 Windows 实机黑窗效果须实机验证，WSL 环境无法代验。

## 五、复检二（2026-12-27 追加项：群会话排不到最前的修复）

针对后续追加的 bug 修复（群容器 `source='team'` 的 `updated_at` 不随群消息/成员轮更新，导致会话列表排不到最前）重新复检，结论：**通过，无新增安全发现**。

- `db.py::add_team_message`（`db.py:1183-1196`）：新增 `UPDATE sessions SET updated_at = ? WHERE id = ?`——SQL 全参数化，时间戳服务端 `time.time()` 生成，`group_id` 为内部调用链（`TaskManager`）传入的非外部自由文本；无注入面。
- `tasks.py::_publish` 的 `status` 分支（`tasks.py:2091-2096`）：对成员会话（`team_id` 非空）追加一次参数化 `SELECT team_id` + `db.update_session(owner["team_id"])`。`update_session`（`db.py:1175-1178`）的列名来自 `**fields`，此处调用不传任何外部字段、仅默认 bump `updated_at`，与既有调用模式一致；无字段注入面。资源影响为每个 status 事件多一条 UPDATE，仅轻微性能开销，非安全问题。
- `db.py::_migrate` 启动回填（`db.py:741-749`）：两条 UPDATE 全部为固定常量 SQL（子查询取 `MAX(tm.created_at)` / 成员任务时间），无外部输入参与；`MAX(updated_at, …)` 幂等，重复启动不会回退或放大时间戳。
- 实跑：`~/mrouteagent/venv/bin/python -m pytest tests/test_team.py tests/test_sessions.py -q` → **107 passed in 91.13s**（含新增 `test_team_activity_puts_the_group_first_in_the_session_list`、`test_migration_bumps_stale_team_session_updated_at`）。
- 结论：三处改动均参数化、无外部可控输入进入 SQL/命令/路径，无敏感信息面变化；维持整体 PASS。
