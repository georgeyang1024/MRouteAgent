# 规格 0142–0148：A2A 服务端 + 共享文件 + API 接入收拢 + 令牌界面权限 + 改动抽屉拆分 + dx 六处与层级

```
spec: 0142-a2a-shared-files
adr: 0142 / 0143 / 0144 / 0145 / 0146 / 0147 / 0148（并修订 0053/0057/0058/0061/0073/0091/0110/0116）
triage: ready-for-agent
date: 2026-12-30
```

需求：`docs/briefs/MRouteAgent-a2a-shared-files-brief.md`；方案：`docs/architecture/architecture-a2a-shared-files.md`；票：`.scratch/a2a-shared-files/issues/`。

本文是各票共同遵守的**接口契约**。ADR 正文的「实现细节」是需求侧权威；本文把名字、路径、状态码、迁移顺序钉死，有冲突时以 ADR 为准并在 PR 里指出本文需改。

> **修订（2026-12-31，见 ADR 0144/0146 修订与 UI 规范 §5.1/§5.4/§8.4）**：① 电脑传输（`/api/computer/*`）的令牌权限并入「API 接入」：取消 `computer` 勾选项与「电脑专用令牌」，`/api/computer/*` 改看令牌的 `api` 位；升级时 `computer=1` 且 `api=0` 的令牌置 `api=1`（原 `panel=0` 保持）；令牌接口仍收旧名 `computer` 并进 `api`，响应不再输出 `computer`，`/api/auth/check` 不再输出 `computer`。② 系统配置页「访问令牌」卡片去掉「电脑」列、新建行去掉「电脑」勾选与「电脑专用」提示，卡片内加默认收起的「令牌功能说明」使用说明卡片（标准见 UI 规范 §5.4）。③ 新建对话弹窗的开关恢复**两列多行**（不再一行三个）。④ 顶栏「智能体」在「模型设置」前面（ADR 0144 第 6 节旧文字作废）。下文相应处已按修订改写。

> 约定：本服务所有面板接口都在 `/api` 前缀下（`app.py` 把 `build_api` 挂在 `/api`）；ADR 里简写的 `/sessions/...` 即 `/api/sessions/...`。`/shared/`、`/a2a/`、`/.well-known/` 不在 `/api` 下。

## 1. 数据库与设置

### 1.1 新列

| 表 | 列 | 类型/默认 | 说明 |
|---|---|---|---|
| `tokens` | `api` | `INTEGER NOT NULL DEFAULT 0` | 三入口合一后的「API 接入」权限，默认不勾 |
| `tokens` | `panel` | `INTEGER NOT NULL DEFAULT 1` | 「界面操作」权限，默认勾 |
| `sessions` | `share_id` | `TEXT NOT NULL DEFAULT ''` | 32 位小写 hex，随机会话级；旧会话首用时补 |
| `tasks` | `shared_files` | `TEXT NOT NULL DEFAULT '[]'` | JSON 字符串数组，相对共享目录的路径，按定稿识别顺序去重 |

旧列 `external`/`webhook`/`a2a` 留在表里，代码不再读写（`a2a` 列若旧库存在也不写；如不存在无需新增）。`computer` 列保留在表里但代码不再读写（2026-12-31 修订：并入 `api`，迁移 `UPDATE tokens SET api=1 WHERE computer=1 AND api=0` 并记警告，一次性标记 `computer_api_merged`）。

### 1.2 新设置键（`DEFAULT_SETTINGS`）

| 键 | 默认 | 校验 | 读写权限 |
|---|---|---|---|
| `public_url` | `""` | 空串合法；否则严格校验见 §1.3 | 仅管理员（`panel` + `admin`） |
| `a2a_main` | `True` | 布尔 | 仅管理员 |
| `shared_upload_max_mb` | `50` | 整数 1–10240 | 任意有效令牌（同其它设置） |

`GET /api/settings` 不再返回 `api_enabled`、`a2a_cwd`；`integration_enabled` 也不再返回。`PUT /api/settings` 收到 `api_enabled`、`a2a_cwd`、`integration_enabled`、`a2a_enabled`、`shared_public_url`、`a2a_public_url` 一律 400，`detail` 写明现在改去哪里（例：`api_enabled` → 给令牌勾「API 接入」；`a2a_cwd` → 已取消，按令牌分目录；`integration_enabled`/`a2a_enabled` → `api`；`*_public_url` → `public_url`）。

`GET /api/meta`：新增/保留 `api_enabled` = `access.api_enabled(db)`（现查，不缓存）；`integrations_enabled` 保留为同一值（旧面板兼容，可删于下一轮）；`assistant_enabled` 照旧。前端用 `api_enabled` 决定顶栏「接入」页等。

### 1.3 `public_url` 格式

- 必须 `http://` 或 `https://`（小写协议名），后跟主机名（允许域名、IPv4、`[IPv6]`、`localhost`），可选 `:端口`，可选路径前缀（`/...`，不允许 `..` 段）。
- 拒绝：凭据（`user:pass@`）、查询串 `?`、片段 `#`、引号、反斜杠、括号、空白、控制字符/不可见字符、末尾不在路径规则内的字符。
- 归一化：去掉末尾 `/` 后保存；比较与拼接都用归一后的值。错误 400 带原因。

### 1.4 启动迁移（`db.py` 构造器内，一个 `BEGIN IMMEDIATE`）

顺序固定：

1. **加列**：`tokens.api` 不存在则 `ALTER TABLE ... ADD COLUMN api INTEGER NOT NULL DEFAULT 0`，并在同一事务里 `UPDATE tokens SET api = CASE WHEN external OR webhook OR a2a THEN 1 ELSE 0 END`（`a2a` 列不存在按 0；旧库列以 `PRAGMA table_info` 实际存在为准）。`tokens.panel` 不存在则加列，默认 1（已有令牌自动为 1）。**电脑专用令牌例外（安全复核风险 1）**：加列**前**先按旧规则算出 `computer=1` 且 `admin/external/webhook/terminal` 全为 0 的行（ADR 0130 的 computer-only 令牌），这些行 `panel` 置 **0** 并逐条记日志（保持升级前后它们仍只能调 `/api/computer/*`，与 ADR 0146「升级不改变任何令牌能做的事」一致）；其余旧令牌 `panel=1`。`sessions.share_id`、`tasks.shared_files` 不存在则加。
2. **旧 `api_enabled` 清勾（只做一次，以设置键 `api_switch_retired` 不存在为条件）**：若旧设置 `api_enabled` 显式为假（或不存在）且有令牌 `api=1`，把这些令牌 `api` 置 0，并 `log` 警告列出令牌名；若旧 `api_enabled` 为真，不改。随后模拟旧安装仍保留旧键：若旧 `api_enabled` 不存在，写 `api_enabled`（旧值语义）供退回旧版本，不参与运行逻辑。
3. **`a2a_cwd` 警告**：若设置 `a2a_cwd` 非空，日志记一条警告（原目录 + 新规则 `<数据目录>/a2a/<令牌名>-<令牌编号>/`），不改文件、不删键。
4. **写标记**：`set_setting("api_switch_retired", "1")` 并提交。

失败回滚整个事务，下次启动重做；并发启动由 SQLite 写锁保证只有一个执行（用 `BEGIN IMMEDIATE`）。第二次启动见 `api_switch_retired` 即跳过 2–4，只保证列存在。

`ensure_admin()` 逻辑不变；确保管理员令牌 `panel=1`（若历史数据出现 `admin=1,panel=0`，启动时补 `panel=1`，记日志）。

## 2. `access.py` 接口

```python
has_api(row) -> bool            # bool(row.get("api"))
has_panel(row) -> bool          # bool(row.get("panel"))
api_enabled(db) -> bool         # db.one("SELECT 1 AS x FROM tokens WHERE api LIMIT 1") is not None
panel_token(db, headers) -> Row | None   # find_token(extract_token(headers)) 且 has_panel
is_api_entry_path(path) -> bool # 见下表
```

**面板写方法的权限（`/api` 中间件，`api.py:617`）**：

| 请求 | 有效令牌 | 结果 |
|---|---|---|
| 写方法 `/api/...`（普通面板接口） | 无/无效 | 401（不变） |
| 同上 | 有效、`panel=0` | **403**，`detail` 说明该令牌无「界面操作」 |
| 写方法、路径属于 API 入口白名单 | 无/无效 | 401 |
| 同上 | 有效、无论 `panel` | 放行到具体 handler（各自查 `api`/`assistant_enabled`） |
| `POST /api/auth/check` | 无/无效 | 401（中间件） |
| `POST /api/auth/check` | 有效、`panel=0` | **403** |

API 入口白名单（免 `panel` 检查，但仍先要有效令牌；**只按精确路径与方法列白名单，不用前缀通配**）：
- `POST /api/integrations/messages`、`POST /api/integrations/new`、`POST /api/integrations/stop`、`POST /api/integrations/compact`、`GET /api/integrations/status`、`GET /api/integrations/events`
- `POST /api/assistants/webhook`、`POST /api/assistants/events`、`GET /api/assistants/webhook/tasks/{id}`
- 其余 `/api/integrations/sessions/...`、`/api/integrations/prompt-preview` 是面板接口，要 `panel`。

**测试要求（防漏）**：票 01 对白名单内每条路径做「无 `panel` 令牌 → 非 403」断言，并对 `/api` 下所有写方法路由表逐一枚举断言「无 `panel` 令牌 → 403，白名单除外」——新增写接口若未分类会直接红，避免漏收或漏放。

`/api/auth/check` 响应：`{"ok": true, "admin": bool, "terminal": bool, "panel": bool, "api": bool}`（2026-12-31 修订：不再输出 `computer`；`/api/computer/*` 是否放行看 `api`）；无 `panel` 时 403（body 带 `detail` 文案键，前端登录框显示「这个令牌只用于 API 接入」）。

**终端**：WebSocket `/api/terminal` 握手校验有效令牌且 `panel=1`、`terminal=1`；否则拒绝连接（关闭码沿用现有拒绝方式）。取消 `panel` 时执行 `state.terminal.revoke(tid)`（与取消 `terminal` 相同）。

**令牌增删改**（`/api/tokens*`，全部仅管理员）：

- 请求体接受 `api`、`panel`、`admin`、`terminal` 及旧名 `external`、`webhook`、`a2a`、`computer`（2026-12-31 修订：`computer` 作为并入 `api` 的旧名，不再有独立的电脑权限列）：
  - 若给了 `api`：以 `api` 为准（忽略旧名）。
  - 只给旧名：`api = external OR webhook OR a2a OR computer`（只给其中一部分时，其余按未给处理——即只对给出的旧名取或；全部给出且全 false → `api=false`）。
  - 响应只有 `api`（不再输出 `external`/`webhook`/`a2a`/`computer`）。
- `panel` 默认 true（新建不传时 true）；2026-12-31 起「只勾 `computer` 自动 `panel=false`」的电脑专用例外取消（`computer` 只是 `api` 的旧名）。显式 `panel=true/false` 照常。
- 规则（400）：
  - `panel=false` 且 `admin=true` → 400（先取消管理员）。
  - `panel=false` 时自动 `terminal=false`（并 revoke 终端），不报 400；若请求同时显式 `terminal=true` → 400。
  - `panel=false` 时显式 `admin=true` 或 `terminal=true` → 400（需先勾 `panel`）。
  - `admin=true` 而 `panel` 未给 → 自动 `panel=true`。
  - 最后一个管理员不能取消（现有 `LastAdminError`，不变）。
  - ~~`computer=true` 的 `computer_only` 判定~~（2026-12-31 取消：`computer` 并入 `api`，不再有电脑专用令牌与 `computer_only` 拦截；`/api/computer/*` 仍拒绝带 `Origin` 的请求，仍要有效令牌 + `api` 位）。

**入口开关（404 行为）**：
- `api_enabled(db)` 为假（精确列表，与今天 `integration_enabled=false` / `assistant_enabled=false` 时一致）：
  - `/a2a/*`、`/.well-known/agent-card.json` 全部 404（名片、目录、任务接口）；
  - `/api/integrations/*` **全部** 404（外部入口 `messages`/`new`/`stop`/`compact`/`status`/`events`，以及面板里的会话管理 `sessions`、`sessions/...`、`prompt-preview`——现在它们都调 `_integrations_on()`，保持「和原来关着时一样」；顶栏不显示接入页）；
  - 值守：`POST /api/assistants/webhook`、`POST /api/assistants/events`、`GET /api/assistants/webhook/tasks/{id}` 404（`api` 关或 `assistant_enabled` 关都如此）；值守设置页仍可读（`GET /api/assistant` 等照旧），值守不主动外发。
- 值守 webhook 还要 `assistant_enabled` 为真（否则仍按现状 404/拒绝，按现有逻辑）。
- 已连着的接入事件流：每次发送事件前重查该令牌（`find_token` 且 `api=1`），不满足即结束流。
- 顶栏「接入」页：`meta.api_enabled` 为假时不显示。

## 3. A2A 契约（票 02、03）

### 3.1 路由（挂在 `create_app`，`/api` 之外）

| 方法 | 路径 | 令牌 | 说明 |
|---|---|---|---|
| GET | `/.well-known/agent-card.json` | 免 | 通用 Agent 名片；`a2a_main=false` 或 `api_enabled=false` → 404 |
| GET | `/a2a/agents` | 免 | 目录（自加）：`api_enabled=false` → 404；否则 200，数组 `[{name, display_name, description, card_url}]`，≤100；`a2a_main=false` 时不含 `main` |
| GET | `/a2a/agents/{name}/.well-known/agent-card.json` | 免 | 该 agent 名片；不存在/未发布 → 404 |
| POST/GET… | `/a2a/agents/{name}` 下 SDK 定义的 JSON-RPC 与 HTTP+JSON 绑定路径（消息发送/任务查询/取消） | 要 | 见 §3.2 |

- 名片响应头：`Cache-Control: public, max-age=60`、`ETag`（内容哈希，`If-None-Match` 命中回 304 可做可省，ETag 必带）。
- 名片内容（SDK 类型）：`name` = 显示名（`agents.display_name`，缺省 agent 名）；`description` = YAML `description` 或空；`url` = `public_url` 优先，否则请求 Host 拼出的该 agent 接口前缀；`skills` = YAML `skills` 名单（每项名字/说明按现有数据），无则一项（agent 自己）；`capabilities` 按第一期声明不支持流式/推送；`defaultInputModes`/`defaultOutputModes` 按文本；`preferredTransport`/额外传输按 SDK 默认。不含文件/数据段声明。
- 协议版本：取 `A2A-Version` 请求头，缺省取同名查询参数；必须是 `1.0`（按 SDK 常量），否则返回版本不支持错误（SDK 规范错误）。
- `GET /a2a/agents` 与名片在 `api_enabled=false` 时一律 404（不返回空目录）。
- 第一期不支持的方法（流式、推送、扩展等）由 SDK 按规范回"不支持"；实现不得新增路由。

### 3.2 鉴权顺序与错误（挡在 SDK 之前）

对任务接口（含任务查询/取消）：

1. `api_enabled=false` → **404**（整个 `/a2a` 不存在）。
2. 无有效令牌 → **401**，原因码 `UNAUTHENTICATED`。
3. 有效令牌但未勾 `api` → **403**，原因码 `A2A_NOT_ALLOWED`。
4. agent 不存在、项目 Agent、自定义未 `a2a:true`、定义有误、`main` 且 `a2a_main=false`、或已删除 → **404**，原因码 `AGENT_NOT_FOUND`。

错误体：
- HTTP+JSON：`{"error": {"code": <原因码或 SDK 码>, "message": "..."}}`（与 SDK 错误结构一致；具体字段按 SDK 模型）。
- JSON-RPC：`{"jsonrpc": "2.0", "id": null, "error": {"code": -32000, "message": "...", "data": {"code": "..."}}}`。
- HTTP 状态码保持 401/403/404。

### 3.2a 接线（票 02 可用的 SDK 事实，已读 `a2a-sdk==1.4.1`）

- **路由参数化**：只注册一套带 `{name}` 路径参数的路由，不用 import 期固定 agent 名单——名片/目录**自己写 handler**（每次请求现算，`a2a_main` 与 YAML `a2a` 开关立即生效）；JSON-RPC 用 `create_jsonrpc_routes(handler, rpc_url="/a2a/agents/{name}")`，HTTP+JSON 用 `create_rest_routes(handler, path_prefix="/a2a/agents/{name}")`（Starlette `Route` 支持 `{name}` 路径参数，端点里 `request.path_params["name"]` 可取）。不要用 `Mount`（`Mount` 不会填 `path_params`）。
- **鉴权挡在 SDK 前**：用一层小包装函数包住每个 SDK 端点（`dispatcher.handle_requests` 等）：先 `_gate(request, name)`（404 全关 / 401 / 403 / 404 agent），失败直接返回下面的错误体；成功把 `{"a2a_token_id", "a2a_token_name", "agent"}` 写进 `request.scope["a2a_ctx"]` 再调 SDK 端点。不要把鉴权放进 executor（SDK 会先解析请求体，可能先回 parse error）。
- **context 透传**：实现 `a2a.server.routes.common.ServerCallContextBuilder`（`build(request) -> ServerCallContext`），`state` 里放 `request.scope["a2a_ctx"]` 与本请求信息（`headers` 也保留；`requested_extensions` 照默认 builder 做法）。executor 里读 `context.call_context.state["a2a_token_id"]` / `["agent"]`（`RequestContext.call_context` 是公开属性；**没有** `context.state`）。
- **任务与令牌编号**：`TaskManager.submit/send` 时把 `meta["a2a"] = {"token_id": <int>, "token_name": <str>, "agent": <name>, "context_id": <str>, "message_id": <str>}` 写进去；A2A 任务 id 就是本地 receipt，不拼复合 id；隔离判定读 `tasks.meta.a2a.token_id == 当前 token_id`（旧行无 meta 时回退 `caller.rsplit(":", 1)`）。
- **错误体**（与 SDK 一致）：HTTP+JSON `{"error": {"code": <HTTP 状态码>, "status": "<grpc 状态名，如 UNAUTHENTICATED>", "message": "...", "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "<原因码>", "domain": "a2a-protocol.org", "metadata": {}}]}}`；JSON-RPC `{"jsonrpc": "2.0", "id": null, "error": {"code": -32000, "message": "...", "data": {"code": "<原因码>"}}}`（HTTP 状态码保持 401/403/404）。
- **等待与停机**：`State.a2a_wait_max_s = 120`；每轮等待用 `asyncio.wait` 对任务结束事件设 120s 超时；`State.stop()` 时置一个 `a2a_stop_event` 唤醒所有等待者立即返回当前状态。

### 3.3 执行与映射

- 通用 Agent（`main`）：每条新消息 → `TaskManager.submit(instruction=text, cwd=workdir, caller=f"a2a:{token_id}", source="a2a", meta={"a2a": {"token_id": <id>, "token_name": <name>, "context_id": ..., "message_id": ...}})`，不传 agent；`contextId` 仅记入 `meta` 归组。**`caller` 只带令牌编号，不带令牌名**（令牌名允许含 `:`，拼进 caller 会切分歧义，安全复核风险 3）；显示用的令牌名放 `meta.a2a.token_name`。
- 自定义 Agent：绑定会话键 = `(token_id, agent_name, contextId)`。首次创建 `source='chat'`、`caller` 以 `a2a:` 开头、`agent=name`、`cwd=workdir` 的会话，之后同键复用；`contextId` 空时每次新会话（或按 SDK 语义生成，02 落地时钉住并在测试里写明）。消息走 `TaskManager.send(session_id, text, caller=..., ...)`；权限与固定关 7 项在 `agents.assemble`/`system_config` 的 A2A slot 组合里做（见 §3.5）。
- `taskId` 处理：
  - 带 `taskId` 且任务终态（completed/failed/over_limit/canceled）→ 拒绝（不支持的操作）。
  - 带 `taskId` 且任务未结束：通用 Agent → `TaskManager.send_message(task_id, text, sender=...)`（追加，ADR 0126）；自定义 Agent → 拒绝。
  - 任务不存在或不属于本令牌 → 按「任务不存在」错误（404/对应 SDK 码；不得泄露存在性）。
- 幂等：同一令牌 + 同一 agent + 同一 `messageId` 再次发送 → 返回首次 `taskId` 对应结果；追加消息同样按 `messageId` 去重；若首次任务已在回收站 → 当作新消息处理。
- 状态映射：`queued/running` → `SUBMITTED`/`WORKING`；`completed` → `COMPLETED`；`over_limit` 且有结论 → `COMPLETED` 且 `metadata.partial=true`、`metadata.reason=...`；`failed` 或 `over_limit` 无结论 → `FAILED`；`canceled` → `CANCELED`。
- 结果：结论文本放一个产出物（`text` part）；同一文本放 `status.message`。失败原因只在 `status.message`，取首行、≤300 字、去 URL。不产生 `INPUT_REQUIRED`；不返回 `history`。
- 等待：`SendMessage` 默认等至终态或 `120s`（常量 `A2A_WAIT_MAX_S=120`），超时返回当时任务；`returnImmediately=true` 立即返回；服务 `stop()` 时在等的请求立即拿到当时状态（用可取消的 await/事件唤醒）。
- 令牌隔离：所有任务查询/取消/追加要求任务所属令牌编号 == 当前令牌编号；判定读 `tasks.meta.a2a.token_id`（旧行无 meta 时回退 `caller` 按 `rsplit(":", 1)` 取末段编号，仅作兼容）；回收站中（`deleted_at` 非空）任务视为不存在。票 02 测试必须包含「令牌名含冒号（如 `we:hook`）」的隔离用例。
- 工作目录：不接受调用方传入；`main` = `<数据目录>/a2a/<令牌名>-<令牌编号>/`；自定义 = 其下 `<agent 名>/<contextId>-<摘要>/`；名字做 `[^\w.-]`→`_`、按字节截短、避开 Windows 保留名；`mkdir(parents=True, exist_ok=True)`；不写「最近用过的目录」。旧 `a2a_cwd` 时期建的 A2A 会话保留其 `cwd`，目录不存在时该轮报错（按 ADR 0142 第 9 节）。
- 用量统计照常；这些轮次不写 `sessions.last_model_id`（若现有代码有此副作用，需在 A2A 路径排除）也不计沟通次数（按 ADR 0063 现有计数点排除）。

### 3.4 面板对 A2A 会话的只读限制（票 03）

对象：`sessions.source='chat'` 且 `caller` 以 `a2a:` 开头。

- 409（`detail` 说明 A2A 会话只读）：`POST /api/sessions/{id}/messages`、`POST /api/sessions/{id}/compact`、`PUT /api/sessions/{id}`（任何修改）、`POST /api/sessions/{id}/refresh`、`POST /api/sessions/{id}/schedules`（新建）、`PUT /api/schedules/{id}`（改 `enabled` 以外字段）、`POST /api/sessions/{id}/changes/apply`、`/changes/revert-record`、`/changes/revert-file`、`/git-changes/discard`、`/git-changes/discard-hunk`、`/git-changes/apply`；`POST /api/sessions/{id}/changes/close` 按 ADR「保存、撤销和丢弃」不在其列，可放行但前端不暴露。
- **测试要求（防漏）**：票 03 对上述每条路径逐一断言 409，并对「允许」清单逐条断言成功；同时在测试里枚举会话写路由表，任何未分类的写路由必须显式归入 409 或允许，防止漏挡。
- 允许（逐路径钉死）：
  - 取消任务 `POST /api/tasks/{task_id}/cancel`（排队中或运行中；排队中的改为 canceled、不删行，因为调用方手里有 id）；
  - 终止后台 shell `POST /api/sessions/{id}/shells/{bg_id}/kill`；
  - 停用/删除定时任务：`PUT /api/schedules/{schedule_id}` 仅允许把 `enabled` 置 false（改其它字段 409）、`DELETE /api/schedules/{schedule_id}`；新建 `POST /api/sessions/{id}/schedules` 与把定时任务改回启用回 409；
  - 删除会话 `DELETE /api/sessions/{id}`、从回收站恢复 `POST /api/sessions/{id}/restore`、彻底删除 `DELETE /api/trash/{session_id}`。
- 不允许：`DELETE /api/tasks/{task_id}`（现有「撤回排队消息」会删行；A2A 会话的任务删行会让调用方查不到，回 409，改用 `POST /api/tasks/{task_id}/cancel` 实现「改为已取消、不删行」）。
- 列表：`GET /api/sessions` 不返回这些会话（A2A 对话走 `/api/a2a/sessions`）；通用 Agent 的 A2A 任务是 `source='a2a'` 普通任务，仍进任务列表。

### 3.5 自定义 Agent 会话的固定关 7 项

在 `agents.assemble`/`resolve` 增加 slot `a2a`（或 a2a-会话标记）：没写的 key 跟对话设置；在此之上固定关：项目 MCP、项目 Skills、项目说明文件（`project_instructions`/`system_instructions` 对项目部分）、`vision`（图片）、`schedules`（含 `exec_run_then`）、`memory` 默认关（YAML `memory: true` 可开）、`subagents` 默认关（YAML `subagents: true` 可开）。YAML 明写的其它开关以 YAML 为准。`main` 不套这一条，按普通智能体任务/子智能体设置（含 `task_memory` 默认开）。

- `subagents: true` 时会话拿到的 `submit_tasks` 没有 `agent` 参数；`send_message` 只允许本会话派出的任务（校验任务的父轮属于本会话）。
- 外来消息以 `/技能名` 开头不触发 `load_skill` 点名（A2A 入口关闭 `/skill` 解析）。
- 模型每轮开始前按 YAML `model` 核对：`pin` 找不到/停用 → 该轮走对话选择的模型并在处理过程记一条说明；`auto: random` 建会话时抽一次并钉死，YAML 改或模型被删/停用才重抽，冷却不重抽；服务端无可用模型时才失败。

### 3.6 第二监听与 CLI（票 02）

- `mrouteagent serve` 收到 `--a2a-port` 或 `--a2a-host` → 立即报错退出（退出码非 0，提示 A2A 与主服务同端口、用 `--port`/`--host`）。
- 环境变量 `MROUTEAGENT_A2A_PORT`、`MROUTEAGENT_A2A_HOST` 存在 → 启动时记一条 warning 日志，照常启动（日志提一句改到主端口/反向代理）。
- 不新增任何第二监听。

## 4. 共享文件契约（票 04、05）

### 4.1 存放

- 根：`data_dir / "shared" / <session_id> /`；首次用到（上传、识别、或本轮有能写文件的工具）时创建。
- `share_id`：`secrets.token_hex(16)`（32 位小写 hex），存 `sessions.share_id`；旧会话首次用到（需要拼链接/读共享目录）时补并保存。一个会话只有一个。
- 共享 id 不是会话 id；仅在带有效 `panel` 令牌的读接口里返回。

### 4.2 `GET/HEAD /shared/{share_id}/{path:path}`

- 除 GET/HEAD 外的任何方法 → 405（整个 `/shared/` 前缀，含 `/shared/-/ping`）。
- `/shared/-/ping`（GET/HEAD）：在查 `share_id` 之前回答，`200`，JSON `{"mrouteagent": "<本进程启动随机标识>"}`（`state` 启动时生成的随机 hex，整个进程生命周期不变）；同样带 §4.3 响应头。
- 其余：
  1. 解析 `share_id` → 不存在、会话在回收站/已删 → 404。
  2. 相对路径：拒绝空段、`.`/`..`、以 `.` 开头的段、含 `:` 的段（Windows 盘符/ADS）、反斜杠、NUL → 404。
  3. 逐段打开（POSIX 用 `os.open(..., O_NOFOLLOW)` 逐段，目录 fd 上 `openat`；Windows 先打开再核对最终文件在同一目录、非符号链接）；任何一段是符号链接 → 404。
  4. 解析结果必须在 `shared_dir` 之内（`realpath`/逐段保证）→ 否则 404。
  5. 是目录 → 404（不列目录）；不存在 → 404。
  6. 打开一次拿类型/大小/内容，避免 TOCTOU。
- 查询参数：`download=1` → `Content-Disposition: attachment`（文件名按 RFC 5987 编码）；`raw=1` → 不包装（只对 Markdown 有意义）。
- Range：支持单段 `Range: bytes=a-b`；多段、非法 Range 按规范回整个文件或 416（ADRC：一次要多段的给整个文件）；HEAD 无正文但头一致。
- 内容类型与包装：
  - 文本/代码/JSON/样式表/脚本（非 HTML、非 Markdown）被当页面打开时（`Sec-Fetch-Dest: document`，或局域网 http 下 `Accept` 含 `text/html`）且 ≤2MB 且无 `raw=1`/`download=1` → 返回 HTML 页面，内含自带深浅配色的 `<pre>`（`prefers-color-scheme` 两套）；否则按原 MIME 返回。
  - Markdown 被当页面打开且 ≤5MB 且文本且无 `raw=1`/`download=1` → 返回 HTML 页面，内联渲染脚本（面板自己的 markdown 渲染代码单独打包成一份静态资源内容内联进页面）+ 原文，不额外请求；否则按原文返回（`text/markdown`/`text/plain` 或下载）。
  - HTML/图片/SVG/PDF/音频/视频：原样按类型返回（HTML 靠 CSP 沙箱隔离）。
  - 其它类型：按原 MIME（浏览器会下载）。
- 响应头（**每个** `/shared/` 响应，含 404/405/ping）：
  - `Content-Security-Policy: sandbox allow-scripts allow-forms allow-popups allow-downloads`（**不含** `allow-same-origin`）
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: no-referrer`
  - `X-Robots-Tag: noindex`
  - `Cache-Control: no-store`
  - `Access-Control-Allow-Origin: *`
  - 400/404/405 的 body 简短。

### 4.3 上传与消息携带

- `POST /api/sessions/{id}/shared-files`（multipart，字段 `file`）：需要有效令牌且 `panel=1`（面板写方法）。**允许上传的会话（已钉死）**：`source='team'` 的团队群会话；`source='chat'` 且 `ext_source=''`、`team_id=''`、`caller` 不以 `a2a:` 开头的对话（普通面板对话、值守会话——后者的消息也来自面板输入框）。**409**：`source` 为 `panel`/`mcp`/`a2a` 的智能体任务（含通用 Agent 的 A2A 任务）、`ext_source` 非空的接入会话、`caller` 以 `a2a:` 开头的 A2A 对话、团队成员会话（`source='chat'` 且 `team_id` 非空）、选中了远程 A2A Agent 的会话（ADR 0149，远程只收文字）。`POST /api/sessions/{id}/messages` 带 `shared_files` 对同样的会话集合校验（不允许的 409）；带 `shared_files` 的消息必须同时有文字（同图片规则）；`/compact` 带 `shared_files` 回 400。
- 重名：`名字.ext` 已存在 → `名字-1.ext`、`名字-2.ext`…（保留扩展名，无扩展名追加 `-N`）；大小边收边计数，超过 `shared_upload_max_mb * 1024 * 1024` 立即 413（不写完）。返回 `{"path": "相对路径", "size": 字节}`；`path` 用 `/` 分隔。
- 文件名清理：取 basename；禁止空、`.`、`..`、以 `.` 开头、含 `:`、`/`、`\`、NUL、控制字符；保留中文/空格/括号等；超长按字节截断但保留扩展名。
- `POST /api/sessions/{id}/messages` 请求体多 `shared_files: [相对路径]`：这些路径必须已存在于该会话共享目录（否则 400/404）；带了 `shared_files` 但消息文本为空 → 400（同图片规则）；`/compact` 带文件 → 400。
- 消息落库：该轮 `tasks` 行（或消息元数据）记 `uploads: [{path, size}]`；拼给模型的消息文本后追加 `<uploaded_files>` 段落（每个：相对路径、大小、磁盘完整路径），不把文件内容放进上下文。
- 图片分流保持 ADR 0053/0103 旧口径（票 11 第 2 点裁决）：会话图片开关**开着**时，图片走 `/api/attachments` 作附件（规则不变）；图片开关**关着**时，图片（非 SVG/HEIC）与其它文件一样上传到共享目录作共享文件，并给一条纯提示「图片开关关着，按共享文件发送（模型可用路径读取）」——取代旧的文件引用 `/api/files` 路径，不因 vision 关而拒绝发送；SVG/HEIC 一律按 ADR 0053 提示不支持，不转共享文件。
- 上传后前端点 × 只是不随消息发（文件留在共享目录）。

### 4.4 提示词与环境变量

- `{shared}` 占位符：在 `system_prompt()` 渲染期替换为共享目录引导（写明共享目录路径是 `<数据目录>/shared/<会话 id>/`、让模型把交付物放进去并在回复中只写共享目录内相对文件名、不要写共享 id/完整地址）。按轮渲染、不进系统提示词快照（ADR 0110）。
- 默认模板/已存模板/自定义 Agent 提示词中没有 `{shared}` 时，自动补在 `{scratch}` 之后（渲染期补，不改存库模板；照 `{vision}` 现有做法 `agent.py:557-561`）。
- 环境变量 `MROUTEAGENT_SHARED_DIR`：仅没有上级任务的轮次提供（值 = 本会话共享目录绝对路径；共享目录在此轮开始前已建好）。有上级任务的智能体任务不提供。
- 命令环境变量的其余 5 个见 §6。

### 4.5 定稿识别与落库

- 时机：只对模型最终回复文本；在轮次结束（或结论写入）时在线程里做一次。`tasks.shared_files` 写入结果；**重新打开**一轮时清空，结束时重认；`generate_conclusion` 产出结论时重认。
- 规则（与 `tests/shared_refs.json` 共用用例，前后端同口径）：见 ADR 0143 第 4 节与实现细节：
  - 必须是共享目录中某文件的**完整相对路径**（含扩展名）——在回复中前后是空白/标点/引号/行首行尾；行内代码 `` `report.html` `` 认；围栏代码块不认；URL 里不认；Markdown 引用式链接定义不认；HTML 属性不认；整段可解析为 JSON 的不认；已有 Markdown 链接的文字不认（`[report.html](...)` 的 `report.html` 不算一次新提及）；换链接时只改**目标**：链接目标本身就是该共享文件的相对路径（含 `#片段`）时，只把目标换成完整 `/shared/...` 地址，标签与 `#片段` 原样保留。
  - 更长路径的一部分不认（`report.html.bak` 不算 `report.html`）；中文字紧贴文件名不认。
  - 同名文件出现在多个子目录时，只写文件名不带目录的不认（必须写完整相对路径）。
  - 不认无扩展名、点开头的文件。
  - 最多看 20000 项（文件+目录，浅的在前）；超限记一条日志，仅对未看到的项放宽为"无空格无括号的名字"；回复里没有像 `名字.扩展名` 的文本就根本不扫目录。
  - 识别顺序稳定（按在文本中首次出现顺序去重）。

### 4.6 输出与链接替换

- 读接口新增查询参数 `shared_links=1`：`GET /api/sessions/{id}`、`GET /api/sessions/{id}/turns`、`GET /api/tasks/{id}`、`GET /api/sessions/{id}/stream`（结束的 `status` 事件多带 `result`）、`GET /api/assistants/webhook/tasks/{id}`。
  - 不带 `shared_links`：回复原文；附带 `share_id`（在会话/任务对象上；**请求没有有效且 `panel=1` 令牌时为空串**）与每轮的 `shared_files`、`uploads`。面板前端自己拼 `/shared/<share_id>/<path>`。
  - 带 `shared_links=1` 且请求有有效且 `panel=1` 令牌：把认出的相对路径原地换成 Markdown 链接 `[文件名](<base>/shared/<share_id>/<路径>)`；已有 Markdown 链接只换目标保留标签与 `#片段`；文件名当标签时转义 Markdown 记号字符。
  - 主机部分：`public_url` 优先；没填用当前请求地址；都无（服务主动外发、无请求）→ 保持原文。无有效令牌时 `shared_links=1` 不生效（同原文、`share_id=""`）。
- MCP 工具结果与 A2A 结果**总是**替换好（不靠参数）；模型在本服务内调 `wait`/`status` 看到的是原文（不泄露 share_id）；MCP 工具定义不变。
- 不替换的位置：HTML 标签/链接元素内部、引用式链接定义与引用、已有链接的文字、缩进代码块、整段 JSON。这些仍记入 `shared_files`。
- 共享目录在识别完成后才删文件不影响已存 `shared_files`（链接仍显示，点开 404）；回复之后新生成同名文件不会回溯旧回复。

### 4.7 生命周期

- 回收站：`GET /shared/...` 对 `deleted_at` 非空会话返回 404；恢复后可访问。
- 硬删除会话：删 `<数据目录>/shared/<session_id>/`；归档不放文件。
- 定时清理：清理孤儿共享目录（先列 `shared/` 下目录，再查会话存在与否；不会删刚建但尚未落库的——共享目录在会话存在后才建）。
- 无总开关、无配额、无期限、无逐文件收回。

## 5. 设置 / A2A 面板接口（票 01、03）

| 接口 | 权限 | 请求/响应 |
|---|---|---|
| `GET /api/settings` | 任意（读不验） | 不返回 `api_enabled`/`a2a_cwd`/`integration_enabled`；含 `public_url`、`a2a_main`、`shared_upload_max_mb` |
| `PUT /api/settings` | 写要令牌；`public_url`/`a2a_main` 仅 `panel+admin` | 旧键 400；`public_url` 严格校验；`a2a_main` 布尔；`shared_upload_max_mb` 1–10240 |
| `POST /api/settings/public-url/verify` | 仅管理员 | 请求 `{"public_url": "..."}`（空/格式错 400）；响应 `{"ping": {"ok": true}|{"ok": false, "reason": "..."}, "card": 同上或 null}`；可选 `status`、`detail` |
| `GET /api/a2a/agents` | 读不验（无令牌也可） | 200 数组，≤100：`{name, display_name, main, a2a, description, icon, status, problems, card_url}`；`display_name` = 显示名（`agents.display_name`，缺省同 `name`；ADR 0149 前端按它显示并在 `name != display_name` 时加徽标）；`a2a` = 当前是否对外；`problems` 校验提示；`card_url` 不对外时为空；项目 Agent 与远程 A2A Agent（ADR 0149）都不列 |
| `PUT /api/agents/system/{name}` | 写要令牌（沿用 Agent 编辑权限） | 请求体仅 `{"a2a": true|false}`（其它键 400）；原位改 YAML，保留注释/顺序/换行符；写前核对除 `a2a` 外解析结果不变；`a2a` 不存在时在文件末尾加一行（若会改变别的内容则加在第一个键前）；无扩展名文件也按原样写回；定义有误 400；项目 Agent 404/只读 |
| `GET /api/a2a/sessions` | 读不验 | 每行：`id`、`agent`、`title`、`context_id`、`token_name`（或令牌标识）、`turns`、`updated_at`、`status`；只列自定义 Agent 的 A2A 对话；不含通用 Agent 任务 |
| `GET /api/a2a/prompt-preview` | 读不验 | `?session=<id>`：该会话下一轮实际用的（真实 `cwd`/`session_id`）；`?agent=<name>`：新开 A2A 对话会用的（`{cwd}`/`{session_id}` 为变量）；`?agent=main`：走 `preview_task`、来源 `a2a`、不看 `a2a_main`。返回 `{system_prompt, tools, tool_groups, variables, tokens}`；预览不含共享 id；agent 已删/有误 400 |

验证（`public-url/verify`）细节：
- 服务端取两项：`<public_url>/shared/-/ping`；若 `api_enabled(db)` 为真，再取名片——`a2a_main` 为真取 `<public_url>/.well-known/agent-card.json`，否则取第一个已发布自定义 Agent 的 `<public_url>/a2a/agents/<name>/.well-known/agent-card.json`，全关则 `card: null`。
- 请求约束：不跟随重定向；不用环境变量代理（`trust_env=False`）；`SSL_CERT_FILE` 照常生效；每项总时长 ≤5s；最多读 64KiB；不发 `Accept-Encoding: gzip`（只要 identity）。
- 原因码：`timeout`、`certificate`、`tls`、`dns`、`connect`、`not_http`、`redirect`、`status`、`not_mrouteagent`、`other_instance`；名片另 `not_card`、`card_address`、`card_unsaved`（`public_url` 输入值 ≠ 已保存值，名片按已保存地址写，对不上时不判地址有错）。
- ping 通过判据：返回 JSON 含 `mrouteagent` 键且值 == 本进程启动随机标识；值不符 → `other_instance`；不是预期 JSON → `not_mrouteagent`。
- 名片通过判据：可解析为名片 JSON 且其 `url` 以提交的 `public_url` 开头；否则 `not_card`/`card_address`。名片一项失败不影响 ping 结论。
- 结果不存。

## 6. dx 六处 + 两补充（票 07、08）

1. `mcp` 名单过滤不滤 `mcp__mrouteagent__*`（任务工具），装不装只看子智能体开关与"只有顶层有"；`tools_allow`/`tools_deny` 照常管；Agent 详情接口同规则。
2. 任务模式两段格式可被角色提示词或任务书覆盖（存在则按它），否则 `Conclusion`/`Evidence`；`submit_tasks` 工具说明同步；面板已存 `mode_prompt_task` 不自动更新。
3. 命令环境变量：`MROUTEAGENT_SESSION_ID`、`MROUTEAGENT_TASK_ID`、`MROUTEAGENT_AGENT`（通用 Agent 为空串）、`MROUTEAGENT_MODEL`（`供应商/模型`）、`MROUTEAGENT_SLOT`（`chat`/`task`/`integration`/`assistant`）、`MROUTEAGENT_DATA_DIR`；取不到为空串；PATH 找不到 `mrouteagent` 时把它所在目录补在末尾；无上级任务的轮次另给 `MROUTEAGENT_SHARED_DIR`（票 05）。注入点在 `tools/shell.py`/`bgshell.py` 共用的环境构造处，把 `MROUTEAGENT_*` 这几个变量放进子进程环境；**同名变量以这一轮的值覆盖**（父进程环境里已有的同名值不保留）。
4. `internal: true`（YAML 布尔）：不进 `@` 列表、各处选择框与给模型的可派清单；Agent 设置页照常管理并标「辅助」；按名字仍能选能派；`GET /api/agents` 等列表接口带上 `internal`；列表上限 100。
5. `grep`：仅当本轮选中 Agent 的 `tools_allow` **字面**写了 `grep`（不是通配符）→ 提供 `grep` 工具；不属于修改执行组；`tools_deny` 写了 `grep` 照样去掉；默认提示词中「没有内容搜索工具，用 shell 里的 grep」在渲染时替换为「用 grep 工具」，不含该原文的提示词在末尾补一句；不进存下的提示词版本。通用 Agent 仍按 ADR 0018 不给。
6. `mrouteagent session-says`：子命令 `--data-dir`（默认依次 `MROUTEAGENT_DATA_DIR`、默认目录）；只读打开数据库（`mode=ro` URI 或只读连接，不写）；打印对话轮里人说的话（文本 + `source`）；`source`：`panel`（消息接口 `caller='panel'` 且有 `Origin` 头 → 该轮 `tasks.meta.via='panel'`）/ `tui` / `api`（消息接口其它调用方，含无 `Origin` 与升级前旧消息）/ `sentinel_page` / `integration:<来源>`；排除：定时任务、回送回送、值守 webhook 与巡检、压缩、智能体任务的任务书与追加消息。
   - 输出格式：每行 `source<TAB>时间<TAB>文本` 或按现有 CLI 可读格式，ticket 07 落地时定并在 `--help` 写明；测试钉住。
7. 补充一（换 Agent 后第一轮用新提示词）：`PUT /api/sessions/{id}` 名字变了标过期（主→主不标）；`assistant_agent`/`integration_agent` 名字变了同步并标过期；以旧 Agent 身份压缩完再核对当前所选，已是通用 Agent 则重新标过期；换回通用 Agent 不改会话模型。
8. 补充二（层级）：YAML `parent: <agent 名>`（字符串；类型/格式不对 → 定义有误；指向不存在/自指/成环 → 仅提示，按一级显示，环上每个回一级、挂在环上的留原处；同名遮盖按时效者算）；`GET /api/agents` 带**已核过**的 `parent`（用不了为 `""`），按树先序：项目一级在前、系统在后、同级按名字；详情接口 `rows` 显示原值；`internal` 有有效上级时在其上级下可见可选（带「辅助」标记），无有效上级仍隐藏；给模型的清单仍不含 `internal`。

## 7. 改动抽屉读接口拆分（票 06）

| 接口 | 返回 |
|---|---|
| `GET /api/sessions/{id}/changes/session` | 会话改动：文件、改动记录、状态、不可重建的 shell 候选（同现 `session_changes`） |
| `GET /api/sessions/{id}/changes/repository?refresh=1` | `{is_git, git_error?, files:[{path, status, staged, unstaged, untracked, actions, conflicts, blocks}]}`，不带 diff；同仓库根同刻 2 秒内复用；`refresh=1` 重算 |
| `GET /api/sessions/{id}/changes/repository/diff?path=` | 单文件 diff（选中时取） |
| `GET /api/sessions/{id}/changes` | **删除** → 404 |
| 写接口 | 路径不变：`/changes/apply`、`/changes/revert-record`、`/changes/revert-file`、`/changes/close`、`/git-changes/discard`、`/git-changes/discard-hunk`、`/git-changes/apply` |

- 移除 `/git-changes` 整包读接口（由 `/changes/repository` 取代；前端同步）。
- 缓存键：仓库根（`realpath`）；缓存值 + 时间戳；锁保证同刻只算一次。
- 删除会话时「同仓库是否还有别的会话」按工作目录去重后放线程算。
- 异常 worktree：`.git` 是文件且 gitdir 不存在 → 沿工作目录往上找 `.git/worktrees/<名字>`，核对 gitdir 里记录的 worktree 路径一致后用 `--git-dir`/`--work-tree` 读写（查看/编辑/丢弃同路径）；`git status` 等子进程时限 30 秒；Git 读不出时页签仍显示并附报错原文。
- 前端：抽屉只在展开时请求，折叠只标过期；展开取两张清单，diff 选中才取；历史回放期间不请求、回放完取一次；运行中收到写文件工具结果（`write`/`edit`/shell 类）后等 2 秒合并刷新；每种请求同时最多 1 在途 + 1 待发；切会话中止在途；刷新按钮与写操作后强刷两张；双栏布局、宽度 620–980px 约 55%、左 200–300px、悬浮覆盖（不挤会话）、窄屏铺满（列表上/详情下）、行号（改动块前后行号 + 全文编辑器行号栏）；仓库页签支持编辑全文（共用单栏编辑器）。

## 8. 前端路由与界面契约（票 09–12）

### 8.1 「Agents」页

- 顶栏中文「智能体」、英文 `Agents`，紧挨在「模型设置」之前（2027-01-02 校正：位于「统计」之后、「模型设置」之前）；地址 `#/agents/<tab>`。
- 页签顺序与地址：

| 页签 | 地址 | 旧地址（自动跳转） |
|---|---|---|
| 自定义 Agent | `#/agents/custom` | `#/settings/agents` |
| 子智能体设置 | `#/agents/subagents` | `#/settings/task` |
| 子智能体任务 | `#/agents/tasks`、`#/agents/tasks/<回执>` | `#/tasks`、`#/tasks/<回执>` |
| MCP 服务 | `#/agents/mcp` | `#/mcp` |
| A2A 设置 | `#/agents/a2a` | `#/settings/a2a` |
| A2A 对话 | `#/agents/a2a-sessions` | — |

- 「MCP 设置」（本服务接哪些服务器）仍在系统设置 `#/settings/mcp`，排在「SKILL 设置」前；`#/agents/servers` 重定向到 `#/settings/mcp`。
- 旧地址 `#/settings/agents` 等打开后改写到新地址（`location.replace` 或路由归一，避免历史堆栈污染）。
- 术语：中文界面/终端/报错/说明里「主 agent」→「通用 Agent」（已有 `CONTEXT.md` 用「通用 agent」，界面大小写按 i18n 现有风格），英文 general agent；保留 `main` 与代码名；给模型看的文字仍 main agent。

### 8.2 A2A 设置页

- 顶部「接口地址与用法」：目录地址、每个对外 agent 的名片/接口地址（可点开、可复制）、四步用法、两段可复制调用示例（JSON-RPC 与 HTTP+JSON 各一段）。
- 逐 agent 列表：通用 Agent 行（开关读 `a2a_main`，改走 `PUT /api/settings`）、每个系统级自定义 Agent 行（开关读 `a2a`，改走 `PUT /api/agents/system/{name}`；定义有误的行禁用并写明原因）；显示 `description`/`icon`/`status`/`problems`；开着才显示 `card_url`；每行有提示词预览入口（定义有误除外）。
- 顶部在 `api_enabled=false` 时提示「没有任何令牌勾选 API 接入，外部还进不来」，开关仍可拨。
- 「A2A 对话」页签：列表（agent、标题+contextId、令牌名、轮数、最近活动、状态），点开只读查看会话轮次；顶部可按 agent 查看提示词预览（通用 Agent 排第一，未对外标「未对外」）；页面写明通用 Agent 的 A2A 消息不在本列表并给「子智能体任务」链接。

### 8.3 共享文件前端

- 输入框上传入口：图片仍走图片附件；其它文件先 `POST /api/sessions/{id}/shared-files`，发消息时 `shared_files` 带上，显示已选文件（可点 × 不发；× 只不随消息发出，文件留在共享目录）；超过 `shared_upload_max_mb`（默认 50MB）触发 413 时提示。
- **上传中/失败与发送（ux-review H2）**：任一文件仍在 `uploading` 时拦截发送并提示「文件还在上传，稍后再发」；`error` 态的文件不随消息发出，且存在 error 胶囊时拦截发送并提示「{n} 个文件上传失败，点 × 移除后发送」（先拦前端，服务端对不存在路径仍回 400/404）；发送成功后清空胶囊，发送失败文字与胶囊都保留（同图片现有做法）。
- **旧「文件引用」与桌面版拖入（ux-review M4）**：面板对话框的非图片拖入/粘贴/按钮（浏览器与桌面版一致）一律上传为共享文件，不再新插入 `[文件 path]` 引用；桌面版拖入大文件按上限 413 明示，不静默复制。旧草稿里已有的 `[文件 path]` 保留解析、显示与发送兼容（走原 file refs 路径，不新增入口）；`/api/files` 接口保留但输入框不再用它。
- 回复中识别出的 `shared_files`：渲染为可点链接，点击打开**预览层**（带「新标签页打开」「下载」「复制链接」），手机宽度铺满；复制链接用 `public_url`（未填用当前地址）。
- 预览层：可预览类型按预览地址直接显示；PDF 不放框内，给按钮与说明；纯文本/代码 `?raw=1`（或让页面包装页显示配色 `<pre>`，按 ADR：预览层里当页面打开走包装页）；Markdown 走包装页渲染；HTML 用带 `sandbox` 属性的 iframe（不放 `allow-same-origin`）。
- 令牌界面：勾选项顺序 `panel` 在 `admin` 前，`api` 文案「API 接入」；新建默认 `panel` 勾着；`panel=false` 时 `admin`/`terminal` 置灰或提交时提示 400。
- 系统配置页：「对外地址」卡片，输入框旁「保存」（只提交 `public_url`）与「验证」按钮，结果按原因显示；页面写明「从服务所在机器验」；页底保存只在改动时带上该项。
- 层级下拉：自绘可搜索下拉、默认收起、展开状态页面内共用、当前选中上级自动展开、命中下级连同上级显示、`@` 命中平铺显示「父 ›」；终端里不收起只缩进；新建对话框与输入区按钮行按 ADR 0148「同时改的布局」。

## 9. 验收映射（brief §4 → 票）

| brief | 票 |
|---|---|
| A1–A8 | 02（A1–A3、A5、A6、A8）、03（A4、A7） |
| B1–B7 | 04（B2 头/路径/ping、B3、B7）、05（B1、B4、B5、B6 包装页）、11（B6 预览层交互） |
| C1–C6 | 01（C1、C2、C3 后端 verify）、03（C4 后端）、10（C4 前端/C5 页签）、09（C5 跳转/C6）、12（C3 前端验证、C6） |
| D1–D3 | 00/01 + 12 |
| E1–E4 | 06 |
| F1–F5 | 07（F1/F2/F4/F5 后端）+08（F3 后端）+12（F5 前端布局） |
| G1 | 03（`agents.py` a2a key）+02 |
| H1 | 文档已合入；由各票测试与最终审查覆盖 |

## 10. 测试落点（建议）

- 后端新测试文件：`tests/test_access.py`（迁移、令牌接口、panel 403、computer_only）、`tests/test_a2a.py`（协议/鉴权/映射/等待/幂等/工作目录/只读 409）、`tests/test_shared_files.py`（`/shared/` 路径/头/Range/包装页/ping/上传/识别用 `tests/shared_refs.json`/替换/生命周期）、`tests/test_changes_split.py`（拆接口/缓存/worktree）、扩 `tests/test_agents.py`/`tests/test_agents_api.py`（a2a/internal/parent/grep）、`tests/test_sources.py`（环境变量、session-says）。
- 前端：`frontend` 现有 vitest 结构（`npm test`），补路由跳转、术语、共享链接/预览层、层级下拉、新建对话框布局。
- 端到端：18730 容器跑「新装（默认 404）→ 发令牌 → A2A main 任务 → 自定义 Agent 对话 → 共享文件上传/预览/链接复制 → 验证对外地址」链路。

## 11. 风险与未决（同步 PM）

- PDF 免沙箱、8730 部署窗口、反向代理放行 — 见架构方案「未决事项」。`a2a-sdk` 安装已实测可行（1.4.1，开发 venv 与 `~/apps/enter` 均可装）。
- 安全复核清单 `docs/security/security-a2a-shared-files-design.md`（@security-audit）：风险 1/2（电脑令牌与 `panel`）已写入 §1.4、§2；风险 3（caller 解析）已写入 §3.3；风险 5（共享目录无配额）在票 13 加磁盘水位检查；风险 6（verify 可被管理员当探测原语）与 7（ping 指纹）接受，页面写明；风险 8（`a2a-sdk` 依赖面）交付前 `pip-audit`；风险 9（`<数据目录>/a2a/` 工作目录不随保留期清理）作为已记录残留风险，不在本轮加清理或上限；风险 10（令牌明文存库/列表回明文）为既有行为，另开票。
- **待老板/产品拍板（安全复核风险 4）**：`GET /api/a2a/sessions`、`GET /api/a2a/prompt-preview` 与现有提示词预览一样读不验令牌（ADR 0145 明说），能连主端口者可看完整提示词与真实路径。默认按 ADR 0145 执行；若收紧，需决定是只收紧这两条还是统一收紧所有提示词预览读接口。
- 仓库既有 `0116` 重号（`记忆中文检索…` 与 `用YAML定义…`）不在本轮范围。
