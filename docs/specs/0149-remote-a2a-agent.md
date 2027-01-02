# 规格 0149：远程 A2A 自定义 Agent（0.3.0 / 1.0）

```
spec: 0149-remote-a2a-agent
adr: 0149（并参见 0116 / 0142 / 0130 / 0133 / 0134 / 0135）
triage: ready-for-agent
date: 2026-12-30
```

需求：老板 2026-12-30 口径（撤销「电脑后端 A2A」，改为「自定义 Agent」里的远程 A2A Agent；保留修电脑弹窗 bug）；方案：`docs/adr/0149-远程A2A自定义Agent.md`；票：`.scratch/a2a-shared-files/issues/14–16`。

本文钉死接口与行为契约；命名以 ADR 为准。`/api` 前缀约定同 spec 0142。

## 1. 数据表与迁移

```sql
CREATE TABLE IF NOT EXISTS remote_agents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL DEFAULT '',
  icon TEXT NOT NULL DEFAULT '🤖',
  description TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL,
  protocol TEXT NOT NULL DEFAULT '1.0',   -- '0.3.0' | '1.0'
  token TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
```

- 旧库在 `Database` 构造器建表（`CREATE TABLE IF NOT EXISTS` 幂等）；不新增迁移标记。
- 校验：
  - `name`：`agents.name_problem` 规则；创建后不可改；与系统 YAML agent 名字冲突（不分大小写）→ 400；与已有远程重名（不分大小写）→ 400。系统 YAML 新建/改名时与远程重名 → 400。
  - `display_name`：≤60 字符，空 = 用 `name`。
  - `icon`：默认 `🤖`，最多 8 个字符（同现有 icon 校验）。
  - `description`：≤200 字符（同 `agents.MAX_DESCRIPTION_CHARS`）。
  - `protocol`：只能是 `'0.3.0'` 或 `'1.0'`。
  - `url`：`http://` 或 `https://`；主机名/IP；可选 `:端口`；可选路径前缀；拒凭据（`user:pass@`）、查询串、片段、空白、引号、反斜杠、括号、控制字符；归一化去尾斜杠保存与比较。
  - `token`：≤512 字符，可空；明文存库；任何响应只回 `has_token: bool`。

## 2. 接口

| 接口 | 权限 | 请求 / 响应 |
|---|---|---|
| `GET /api/agents/remote` | 读不验 | 数组：`[{name, display_name, icon, description, url, protocol, has_token, created_at, updated_at}]`，按 name 排；**不含 token** |
| `POST /api/agents/remote` | 有效 `panel` 令牌 | `{name, display_name?, icon?, description?, url, protocol, token?}` → `{...同上, ok: true}`；校验见 §1；冲突 400 |
| `PUT /api/agents/remote/{name}` | 同上 | `{display_name?, icon?, description?, url?, protocol?, token?}`；缺省字段保留；`token: ""` 清除；`name` 不可改（传了不同值 400）；不存在 404 |
| `DELETE /api/agents/remote/{name}` | 同上 | `{ok: true}`；不存在 404；引用它的会话/设置保留名字，按「找不到」处理 |
| `POST /api/agents/remote/probe` | 有效令牌（写方法） | `{url, protocol, token?}` → `{ok: true, card: {name, description, version, protocol, skills: [..]}}` 或 `{ok: false, reason, detail}`；`reason`：`url`（地址无效，400 同义）、`timeout`、`connect`、`dns`、`tls`、`certificate`、`redirect`、`status`、`not_card`、`protocol_mismatch`、`unauthorized`、`other`；`status` 带 HTTP 状态码；`detail` 不含 token |
| `GET /api/agents` | 读不验 | 合并本地与远程：远程项 `source: "remote"`、`kind: "remote"`、`ok: true`、`status: "ok"`、`remote: {url, protocol, has_token}`；`model: null`、`computer: null`、`parent: ""`；项目/系统同名时远程标 `shadowed: true`；`system` 为 false |
| `GET /api/agents/{name}`（详情） | 读不验 | 本地 YAML 照旧；**远程项 200 响应（已钉死，UX R1）**：`{name, kind: "remote", source: "remote", display_name, icon, description, brief: {name, display_name, icon, description, status: "ok", error: "", source: "remote", computer: null}, remote: {url, protocol, has_token}, model: null, computer: null, parent: "", config: null, keys: {}, note: "远程 A2A Agent 没有本地定义；在自定义 Agent 页编辑远程记录"}`；`brief.status` 恒为 `"ok"`（**不得**出现 `status != "ok"` 让前端弹假错误）；响应不含 `token`。前端按 `kind === "remote"`（`isRemoteAgent`）识别，不依赖 `brief`；`/raw`、`/preview` 对远程回 400 `detail`「远程 A2A Agent 没有本地定义/提示词」 |

- `probe` 取名片：`<url>/.well-known/agent-card.json`，10 秒超时、不跟随重定向、响应 ≤256KiB、只收 JSON；有 token 时带 `Authorization: Bearer <token>`；401/403 → `unauthorized`；协议校验见 §3。
- 客户端用 `a2a-sdk` 的 `A2ACardResolver` / `parse_agent_card`；不把 SDK 异常文本原样透出（映射为 reason + 简短 detail）。

## 3. 协议调用（`remote_agent.py`）

- 取名片：`A2ACardResolver(httpx, url).get_agent_card()`（0.3 与 1.0 名片路径都是 `/.well-known/agent-card.json`；0.3 的 `url`/`preferredTransport`/`protocolVersion` 由 SDK 兼容转换；缺 `protocolVersion` 按 `0.3.0`）。
- **协议校验**：从名片取声明的版本集合：`supported_interfaces[*].protocol_version`，没有则顶层 `protocol_version`（0.3 卡片字段）。
  - 集合非空：配置 `1.0` 要求有 major.minor == 1.0，配置 `0.3.0` 要求有 major.minor == 0.3；不满足 → `protocol_mismatch`（错误写明配置与对方声明）。
  - 集合为空：旧式 0.3 名片（有顶层 `url`、无 `supportedInterfaces`）按 SDK 兼容规则视为 `0.3.0`；新式名片（有 `supportedInterfaces` 但各接口未写版本）按配置版本通过。
- 事实（`a2a-sdk==1.4.1` 实读）：`supported_protocol_bindings` 顺序 + `use_client_preference=True` 时按客户端顺序选绑定（先 JSON-RPC，再 HTTP+JSON），否则按名片接口顺序；`factory.create()` 只在 `httpx_client` 缺失 `A2A-Version` 时补 `1.0`；0.3 compat 传输不支持 `ListTasks`（本功能不使用 `ListTasks`）。
- 发送：`ClientFactory(ClientConfig(streaming=False, polling=True, use_client_preference=True, supported_protocol_bindings=["JSONRPC", "HTTP+JSON"], httpx_client=<aclient with Bearer & timeout>)).create(card)`，`SendMessageRequest`：
  - `message.role = ROLE_USER`，`message.message_id = uuid4().hex`，`message.context_id = <本地会话 id>`，parts = 一条文本 part（用户消息原文）；
  - `ClientConfig(polling=True)` 让 SDK 在请求上置 `return_immediately=true`（`base_client._apply_client_config`）；**轮询循环由本模块自己写**（SDK 不做）。
  - 共享 httpx 客户端自己设 `A2A-Version` 头为配置的版本（`0.3` 或 `1.0`；factory 只在缺失时 `setdefault` 1.0；0.3 兼容 transport 每次调用会再覆盖为 `0.3`）；不要依赖 factory 默认值。
  - 若返回 `Message`（同步答复）→ 文本即结果，`succeeded`。
  - 若返回 `Task`：终态直接取结果；非终态 → 每 2 秒 `get_task`（`GetTaskRequest`）直到终态、本地取消或超时。单次 RPC 超时 15 秒，失败按 `connect/timeout` 等映射。
- 文本提取：终态任务的 `artifacts[*].parts` 中文本 part 按顺序以 `\n` 连接；没有则 `status.message` 的文本 part；都没有 → 空串。
- 状态映射：

| 远端 | 本地 |
|---|---|
| COMPLETED | `succeeded`，result=文本 |
| FAILED / REJECTED | `failed`，error=远端文本首行≤300 字（无文本时写「远端 A2A 任务失败」） |
| CANCELED | `cancelled` |
| INPUT_REQUIRED / AUTH_REQUIRED | `failed`，error=「远端 A2A Agent 要求补充输入/认证，第一期不支持」 |
| 本地轮次超时 | `over_limit`（先尽力 `cancel_task` 5s） |
| 本地取消 | `cancelled`（尽力 `cancel_task` 5s） |
| 取名片/协议/连接错误 | `failed`，error 简短原因（含 `protocol_mismatch` 时写明两边版本） |

- 不自动重试。返回给 `TaskManager` 的 `meta.remote_agent = {name, url, protocol, remote_task_id, context_id}`。
- 用量：不写 `model_usage`、不更新 `last_chat_model_id`/`sessions.last_model_id`、不计沟通次数；`tasks.models=[]`、`rounds=0`、`tool_calls=0`、`prompt_tokens=0`、`completion_tokens=0`。

## 4. 会话与执行链路

- 解析顺序：项目 YAML → 系统 YAML → `remote_agents`。命中远程后：
  - `TaskManager._run_one` 在远程电脑分支之前分流到 `remote_agent.run_turn`；不走 `Agent.run`/`agents.resolve`/`assemble`；
  - 会话历史写回：`user`（本轮消息原文）+ `assistant`（成功时的文本结果）；失败/取消只写 `user`（与 computer_remote 路径一致）；
  - 会话的 `model_id`/`auto_order` 在选中远程 Agent 时**不修改**（新建或切换为远程都不套 `model` 字段；远程没有）。
- 远程 Agent 会话的限制（判定 = 该会话所选 agent 解析为远程，含团队成员会话）：
  - `POST /api/sessions/{id}/messages` 带 `attachments` 或 `shared_files` → 400；
  - **团队消息分支（`source='team'`，`api.py` 的 `TEAM_SOURCE` 分支先 `_check_images` 再 `send`）同样拦**：团队带 `attachments`/`shared_files` 时，校验本次被投递的成员（首个有效点名成员，否则通用成员）所选 agent——解析为远程 → 400；投给本地成员而团队里另有远程成员 → 允许（图片/共享文件只给被投递成员，远程成员只收群文字）。测试单独覆盖。
  - `POST /api/sessions/{id}/shared-files`、`POST /api/attachments`（远程会话）、**`POST /api/files`（旧文件引用兜底上传，带 `session_id`）** → 409；`shared_files` 不允许；
  - **旧草稿 `[文件 path]` 文件引用**：远程会话的文本里含文件引用记号（`[文件 …]`）→ 400「远程 A2A Agent 会话不支持文件引用（会泄露本机路径且远端读不到），请移除后再发」；前端远程会话对草稿里的引用 chip 标红提示；不按原文发；
  - `POST /api/sessions/{id}/compact` → 400；轮内 `mode='compact'` 遇到远程 → `failed`（接口已拦）；
  - `send_message`（ADR 0126 追加消息/重新打开）对远程轮次的任务 → 409；
  - 定时任务可建（到点发消息跑远程轮）；改动抽屉/后台 shell 无关联。
- 位置：`chat`（含 agent 团队成员会话）、`integration`、`assistant` 均可用远程；智能体任务（`source in panel/mcp/a2a`）不使用远程（提交任务的 `agent` 字段本就不存在）。
- `agents.py` 改动契约：
  - `check_selection(name, cwd, db=None)`（或等价签名，调用方传 db）：文件找不到时查 `remote_agents`；仍是 400「找不到 agent」否则；
  - `display_name(cwd, name, db=None)`：远程取 `display_name or name`；
  - `available(cwd, db=None)`：含 ok 的远程（项目/系统同名者按优先级只留生效的一个）；供 `@`/选择器/团队/接入/值守用；
  - `list_agents` 的合并可在 `api.py` 层做（保持 `agents.py` 文件解析纯函数），或 `agents.py` 接收 remote 列表参数；二选一但 `GET /api/agents` 的输出按 §2。

## 5. 前端（票 15）

- 「Agents → 自定义 Agent」页：
  - 列表混排本地与远程；远程行显示 A2A 协议徽标（`A2A 0.3.0` / `A2A 1.0`）与远端地址（截断），操作「编辑」「删除」；无 YAML 详情/跑 prompt 预览按钮。
  - 页头/工具栏加「添加远程 Agent」。
  - 添加/编辑弹窗字段与校验同 §1；令牌框 `type=password`，编辑时留空表示不改，显示「已设置」；「测试连接」按钮调 `POST /api/agents/remote/probe` 展示名片摘要/错误。
  - 删除确认写明：引用它的会话和接入/值守设置会变为「找不到」。
- 选择器：新建对话/输入框 Agent 下拉/`@` 补全/接入设置/值守设置/团队成员创建都包含远程（带 A2A 徽标或 `remote` 标识）；层级下拉里远程作为一级项（按名字排；项目 > 系统 YAML > 远程）。
- 选了远程 Agent 的会话：
  - 模型选择禁用并提示「由远程 A2A Agent 决定」；隐藏/禁用上下文用量、`/compact`、附件/共享文件上传与拖入（提示远程只收文字）；输入框旁 Agent 胶囊显示 A2A 徽标。
- 新建对话对话框选远程 Agent（UX R1）：按 `kind === 'remote'` 跳过本地 `brief.status !== 'ok'` 的报错渲染，不显示 `agentModelSwapHint`；模型位置显示只读「由远程 A2A Agent 决定」（不隐藏整格，保持布局占位）。
- **修订（2026-12-31）**：添加/编辑弹窗首行改为**图标在前、名字在后**（参考 Agent 编辑弹窗首行）；「A2A 协议」单选圆圈与文字对齐、选项文字只写 `1.0` / `0.3.0`，表单校验原因码（empty/chars/fragment/query/scheme/credentials/host 等）都有中英文案、不显示原始 i18n key。
- 远程 Agent 编辑器交互（UX R2–R5，@main 按 ux-review 实现）：R2 选 (a)「测试连接」只要求 URL+协议（token 可选），不要求名字，允许先测再起名；R3 成功结果只渲染一次「已连上。名片：」+ 下一行 `{名片名} · {描述} · v{版本}`，整个结果块 `aria-live="polite"`，失败一行「连接失败：{原因}（detail）」；R4 URL/协议/令牌任一改动即清空旧探测结果（与 H3 验证结果同规则），勾「清除令牌」时令牌输入框禁用，协议 radio 文案只写 `1.0`/`0.3.0` 并在下方写「不会自动升降级；连接本服务要用 1.0」；R5 远程会话 Agent 胶囊的 `A2A` 徽标 `title` 显示远端地址。
- 远程轮次在对话/任务里的显示：普通用户消息 + 回复文本；不显示工具调用/步数/模型切换；任务详情显示 `meta.remote_agent` 的远端名称/协议/任务 id 可缺省。

## 6. 不做什么

- 不做流式、文件段、推送通知、A2A 0.3/1.0 以外的协议。
- 不把远程 Agent 用于智能体任务/委派/发布（`/api/a2a/agents` 不含远程）。
- 不做远程 Agent 的 `parent`/`internal`/层级、提示词/工具/记忆/开关。
- 不给电脑设置加任何 A2A 后端类型（`ALL_BACKENDS`、`/api/computer-backends`、`/api/computer/hello` 不变）。

## 7. 验收

- R1：添加远程 Agent（name/url/protocol=1.0）后 `GET /api/agents` 出现 `source=remote` 项，任何响应都不含 token；与系统 YAML 同名创建 400；同名项目 YAML 存在时列表中出现项目项且远程 `shadowed`。
- R2：`probe` 对 1.0 mock 名片（声明 1.0）通过；配 0.3.0 配 1.0 名片报 `protocol_mismatch`；连不上/超时/非 JSON/重定向分别报对应 reason。
- R3：在对话里选远程 Agent（1.0）发一条消息 → 远端收到 `contextId = 会话 id` 的文本消息 → 回复写回会话与任务；第二轮同会话 `contextId` 相同、`messageId` 不同。
- R4：0.3.0 远程 Agent 用 JSON-RPC `message/send`/`tasks/get` 完成一轮（`A2A-Version: 0.3`）；1.0 用 `SendMessage`/`GetTask`。
- R5：远端 FAILED / 取消 / 超时映射为本地 failed/cancelled/over_limit；本地取消会向远端发 `cancel_task`（mock 收到）；不自动重试。
- R6：远程 Agent 会话带图片/共享文件/`/compact` 被拒；`send_message` 追加远程轮 409；切换回本地 Agent 后本地模型恢复可用、会话模型字段未被改动。
- R7：远程 Agent 不出现在 `/api/a2a/agents`、名片或委派清单；智能体任务仍只用通用 Agent。
- R8：`/api/computer-backends` 与 `/api/computer/hello` 的 `backends` 不含任何 A2A 值；添加电脑弹窗 bug 修复另见票 16。

## 8. 测试落点

- 后端：`tests/test_remote_agents.py`（新）：表/CRUD/冲突/不回显/URL 校验/probe/协议校验/run_turn（1.0 与 0.3 mock A2A 服务：用 `a2a-sdk` 的兼容 server 或小型 FastAPI 回 JSON-RPC 0.3 响应）/状态映射/取消/超时/不重试/会话限制/无用量。
- 前端：`frontend/tests/remoteAgents.test.js`（表单校验、payload、徽标、选择器与模型禁用逻辑）。
- 端到端：票 13/17 的 18730 链路里加一段「容器 A 发布自定义 Agent → 容器 B 添加为远程 1.0 → 对话一轮成功」；0.3 用 mock。
