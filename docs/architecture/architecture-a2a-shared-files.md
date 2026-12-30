# 架构方案：A2A 服务端、共享文件、API 接入收拢、令牌界面权限与归档 ADR 落地

日期：2026-12-30 · 作者：架构师
范围：`docs/briefs/MRouteAgent-a2a-shared-files-brief.md` §4 的 8 块，依据仓库合入后的 ADR 0142–0148 与修订块（0053/0057/0058/0061/0073/0091/0110/0116）
配套：`docs/specs/0142-a2a-shared-files.md`（接口契约）、`.scratch/a2a-shared-files/issues/`（拆票）

## 一句话结论

本轮是在**已有的三个入口与两类会话**上加两条新入口/新读取面（A2A、`/shared/`），同时把令牌权限从"三列 + 系统总开关"收成"两列（`api`、`panel`）+ 现算"，并在不改 `TaskManager` 任务真源的前提下，用三个 deep module（`access.py`、`a2a.py`、`shared.py`）把鉴权顺序、A2A 协议接线、共享文件沙箱与链接识别分别收在一处；可并行的五条轨道（基础迁移、A2A、共享文件、改动抽屉、dx+层级）在接口契约冻结后可同时开工，前端按「Agents 页骨架 → 各页签」顺序接。

## 现状（读过的代码）

| 位置 | 现状 | 与本轮的差距 |
|---|---|---|
| `src/mrouteagent/db.py:241-254` | `tokens` 有 `external/admin/terminal/webhook/computer` | 缺 `api`、`panel`；旧列保留不读写 |
| `src/mrouteagent/db.py:20-44` / 迁移 `_migrate` `db.py:559` 起、构造器里逐列 `ALTER` | 迁移方式是"查 `PRAGMA table_info` 逐列补"，没有一次性事务标记 | 需要一次 IMMEDIATE 事务完成 `api` 合并 + 去勾 + `a2a_cwd` 警告 + `api_switch_retired` 标记 |
| `src/mrouteagent/auth.py:1-70` | `extract_token`、`has_computer`、`computer_only`（看 `external/webhook`） | `computer_only` 必须改看 `api`；新增 `has_api`/`has_panel`/`api_enabled` |
| `src/mrouteagent/api.py:617-630` | 中间件：写方法只要有有效令牌就放行；读不验 | 无 `panel` 令牌写方法 403（API 入口路径例外）；`auth/check` 403；`share_id`/改动全文不给 |
| `src/mrouteagent/api.py:631-650` | `/meta` 返回 `integrations_enabled`（看设置） | 改为现算 `api_enabled`（保留字段名供面板判顶栏） |
| `src/mrouteagent/defaults.py:21-120` | `DEFAULT_SETTINGS` 含 `integration_enabled`、`assistant_enabled`、`mcp_enabled` | 新增 `public_url`、`a2a_main`、`shared_upload_max_mb`；旧键留库；旧键写入 400 |
| `src/mrouteagent/api.py:2984-3185` | `GET/PUT /api/settings` 按白名单校验后写 | 加 `public_url`（管理员 + 严格格式）、`a2a_main`（管理员）；拒绝 6 个旧键 400 |
| `src/mrouteagent/api.py:3215-3260` | 令牌增删改：`external/admin/terminal/webhook/computer` | 改为 `api/panel/admin/terminal/computer`；旧名按「或」并入；管理员/终端与 `panel` 的约束 |
| `src/mrouteagent/api.py:1822-1850` | `POST /api/sessions/{id}/messages` 只收图片 `attachments` | 加 `shared_files`；非对话会话（任务/接入/A2A）带文件 409 |
| `src/mrouteagent/api.py:1927-1970` | `/api/attachments` 图片、`/api/files` 文件上传（另一用途） | 新增 `POST /api/sessions/{id}/shared-files`（multipart，边收边限） |
| `src/mrouteagent/app.py:create_app`（末尾） | 路由只有 `/api`、`/`、`/assets`、MCP `/mcp`；外层 `ComputerGate`/`McpSwitch` | 要在 `/api` 之外挂 `/shared` 与 `/a2a`、`/.well-known`；这些路径不走面板中间件 |
| `src/mrouteagent/agent.py:488-780` | `system_prompt()` 把 `{session_id}`、`{scratch}`、`{cwd}` 等占位符按轮渲染 | 加 `{shared}`；`grep` 句替换；A2A 装配走 `agents.assemble` |
| `src/mrouteagent/agents.py:63-70,120-230` | YAML key 白名单 `ALL_KEYS`、解析校验、列表 | 加 `a2a`、`internal`、`parent`；列表按树排序；`resolve/assemble` 支持 A2A 会话固定关 7 项 |
| `src/mrouteagent/tasks.py:675-930` | `submit`/`send`/`hold`/`create_session`/`_enqueue`；`source`/`caller` 已存在 | A2A 直接用这两个 seam，不改任务真源；追加消息走 `send_message`（`tasks.py:1448`） |
| `src/mrouteagent/changes.py:297-576` | `session_changes`、`git_changes`、`_git(timeout=10)` | 拆 `git_changes` 为清单 + 单文件 diff；缓存；worktree 自救与 30s |
| `src/mrouteagent/api.py:1551-1630` | `GET /sessions/{id}/changes`（整包）、`/git-changes` | 删合并接口，新增三个只读接口；前端 `ChangesDrawer.vue:105,196` 同步改 |
| `src/mrouteagent/cli.py:114-139` | 子命令 `serve/token/tui/asr/import` | `serve` 拒绝 `--a2a-port/--a2a-host`；新增 `session-says` |
| `src/mrouteagent/api.py:3464-3700` | 接入、值守接口；`integration_enabled`/`assistant_enabled` 控制 | 改为 `api_enabled` 现算 + `assistant_enabled`；事件流每次发送前重查令牌 |
| `frontend/src/views/*` + `frontend/src/App.vue` | 分散页面：`AgentSettings.vue`、`TaskSettings.vue`、`TaskList.vue`、`Mcp.vue`、`Settings.vue` 等 | 合并为「Agents」六页签 + 旧地址跳转；术语「主 agent」→「通用 Agent」 |

## 结构性判断（用 module / interface / seam 说）

1. **`TaskManager` 是任务与轮次的唯一 deep module，A2A 只能做 adapter。** `submit()`/`send()`/`send_message()` 已有清晰 interface，A2A 的状态映射、令牌隔离、增量追加都是在这层之上的翻译；A2A 不新建任务表、不缓存终态。
2. **A2A 的 seam 在 HTTP 路由层而不是 `/api` 中间件内。** `/a2a` 与 `/.well-known` 必须绕开面板的"写方法要令牌"中间件（它按 401/403/404 的特定顺序与机器可读原因码回答，且名片/目录免令牌）。因此 `a2a.py` 拥有自己的 `build_a2a_routes(state)`，在 `create_app` 与 `/api` 并列挂载；协议 SDK 是藏在 `a2a.py` 内部的 adapter，调用方只见本服务的任务/会话概念。
3. **`/shared` 是一个自带全部行为的 ASGI app。** 它自己的响应头（CSP 沙箱、nosniff、no-referrer、noindex、不缓存、任意来源）、路径逐段打开、Range、文本包装页、`-/ping` 都在一个 module 里；`api.py` 只通过 `shared` 的函数做上传、识别、链接替换。这样"不验令牌的读取面"只有一处实现、一处审查（security-audit 的清单即这个 module 的 interface 契约）。
4. **令牌能力收拢到 `access.py`。** 本轮之前"谁能做什么"散在 `auth.py`、`api.py` 中间件、`_admin()`、`integrations.py`、`assistant.py`、`computer_only`。`access.py` 给出 `has_api`、`has_panel`、`api_enabled(db)`、`panel_token`、`API_ENTRY_PATHS` 五个小接口，所有入口只调它，避免 `api` 的语义在多处漂移。
5. **提示词装配是热点。** `agent.py`/`agents.py` 同时被共享文件（`{shared}`、`<uploaded_files>`）、dx 六处（`grep` 句、环境变量）、A2A（固定关 7 项、模型核对）、层级（`parent` 只影响显示，不动装配）触碰。处置：`{shared}` 与 `grep` 句都做在 `system_prompt()` 的渲染期（不进快照），A2A 固定开关做在 `agents.assemble()` 的 resolved 配置上，`parent` 完全不进装配；四条改动在文件中是不同函数，允许并行，但合入顺序为 00 → 07 → 03 → 05/08。
6. **前端路由是浅 module，真正的复杂度在页签内。** 现在 `App.vue` 用 hash 手写路由；合并「Agents」页时不引入路由库，保留 hash 映射表 + 旧地址重定向；各页签复用现有 `AgentSettings.vue`/`TaskSettings.vue`/`TaskList.vue`/`Mcp.vue` 的正文，减少回归面。

## 目标模块与 interface（冻结给各轨道的契约）

### `access.py`（新）

```
has_api(row) -> bool                 # tokens.api
has_panel(row) -> bool               # tokens.panel
api_enabled(db) -> bool              # 现查 SELECT 1 FROM tokens WHERE api LIMIT 1，不缓存
panel_token(db, headers) -> row|None # 有效令牌且 panel；面板读接口用它决定给不给 share_id / 改动全文
API_ENTRY_PATHS                      # 面板写方法 403 的例外路径（接入消息接口、值守 webhook/events 及其任务取回）
```

### `a2a.py`（新）

- `build_a2a_routes(state) -> list[Route]`：`GET /.well-known/agent-card.json`、`GET /a2a/agents`、`/a2a/agents/{name}` 前缀下的名片、两种绑定与任务查询/取消。具体路径由所装 `a2a-sdk` 版本决定，ticket 02 落地时用测试钉住。
- 内部：`card_for(name)`、`catalog()`、`resolve_agent(name)`、`auth_gate(request, *, need_token=True)`、`map_task_state(task)`、`result_payload(task)`、`workdir_for(token, agent, context_id)`、`A2A_WAIT_MAX_S = 120`。
- 依赖：`access.api_enabled/is_...`、`TaskManager.submit/send/send_message/get/cancel`、`agents.list_agents/load/assemble`、`db`。

### `shared.py`（新）

- `build_shared_app(state) -> ASGI app`：挂 `/shared`，含 `-/ping`、`GET/HEAD`、全部响应头、安全路径打开、Range、文本/ Markdown 包装页、404/405。
- `ensure_share_id(db, session_id) -> str`、`ensure_dir(db, session_id) -> Path`、`shared_dir_for(db, session_id) -> Path`
- `save_upload(db, session_id, filename, fileobj, max_bytes) -> {"path", "size"}`（重名 `-N`、超限抛 `TooLarge`）
- `detect_refs(shared_dir, text) -> list[str]`（线程内执行；规则见 spec）
- `rewrite_links(text, refs, share_id, base_url) -> str`（原地替换 Markdown 链接目标/包裹，跳过代码块等）
- `attach_uploaded(session_id, text, uploads) -> str`（追加 `<uploaded_files>` 段）
- `link_base(public_url, request) -> str`（`public_url` 优先，其次请求地址，空串保留原文）

### `changes.py`（改）

- `git_changes_summary(db, session_id, refresh=False)`：复用 2 秒、按仓库根缓存；`git_file_diff(db, session_id, path)`；`repository_root` 自救（`--git-dir`/`--work-tree`）与 30s 时限。写操作函数签名不动。

### 设置与数据库（改 `db.py` / `defaults.py`）

- `tokens` 加 `api`（0）、`panel`（默认 1）；`sessions` 加 `share_id TEXT DEFAULT ''`；`tasks` 加 `shared_files TEXT DEFAULT '[]'`。
- 设置新键：`public_url`（默认 `""`）、`a2a_main`（默认 true）、`shared_upload_max_mb`（默认 50，1–10240）。
- 一次 `BEGIN IMMEDIATE` 迁移：加列 → `api = external OR webhook OR a2a` → 若旧 `api_enabled` 为假则清 `api` 并记日志 → `a2a_cwd` 警告 → 写 `api_switch_retired`；中途失败整个重做。

## 轨道与依赖

```mermaid
flowchart LR
    T0[00 地基: DB/设置/迁移/access.py] --> T1[01 令牌与面板权限/接口]
    T0 --> T4[04 共享文件 core]
    T0 --> T2[02 A2A 协议 core]
    T1 --> T2
    T1 --> T3[03 A2A 自定义 Agent 会话/只读]
    T2 --> T3
    T4 --> T5[05 共享文件接入: 识别/链接/输出/上传]
    T1 --> T6[06 改动抽屉拆分 可并行]
    T7[07 dx 六处 + session-says 可并行] --> T8[08 Agent 层级 parent]
    T1 --> T9[09 前端 Agents 页骨架/术语]
    T2 --> T10[10 前端 A2A 设置/对话/预览]
    T3 --> T10
    T5 --> T11[11 前端共享文件预览/上传/链接]
    T8 --> T12[12 前端层级下拉/新建对话框/令牌与对外地址]
    T1 --> T12
    T9 --> T10
    T9 --> T11
    T9 --> T12
    T3 --> T13[13 18730 e2e + 8730 部署]
    T11 --> T13
    T12 --> T13
```

**可并行人手**：00 → 01 之后，02/03、04/05、06、07/08 四条线互不共享文件；07→08 顺序；前端 09 可在 01 契约冻结后开工，10/11/12 分别等对应后端。

## 文件所有权（避免并发冲突）

| 文件 | 主责票 | 说明 |
|---|---|---|
| `db.py`, `defaults.py`, `access.py` | 00 | 其它票不直接改迁移 |
| `api.py` | 01（权限/设置/令牌）、02/03（a2a 路由注册点）、04/05（shared 注册点与输出参数）、06（changes 路由） | 分块改；合入顺序 01 → 02/04 → 03/05 → 06 |
| `a2a.py` | 02（协议）→ 03（会话/只读） | 新文件 |
| `shared.py` | 04（服务）→ 05（识别/链接） | 新文件 |
| `agents.py` | 03（`a2a` key）、07（`mcp` 名单/`internal`）、08（`parent`/排序） | 不同 key/函数 |
| `agent.py` | 05（`{shared}`）、07（`grep` 句） | 不同渲染步骤 |
| `tasks.py` | 07（环境变量、`session-says` 所需 `meta.via`）、05（`shared_files` 落库/清空）、03（A2A 追加/隔离） | 合入顺序 07 → 03/05 |
| `changes.py`, `ChangesDrawer.vue`, `chat.js` | 06 | 独立 |
| `cli.py` | 02（移除 a2a 端口参数）、07（`session-says`） | 两处独立 |
| `app.py` | 02/04 | 挂载路由两行 |
| `frontend/src/views/Agents.vue` + 路由 | 09 | 新文件 |

## 安全与失败面（交给 security-audit 复核）

- `/shared/` 是主端口上唯一免令牌的读取面：只有 `shared.py` 打开文件，逐段 `O_NOFOLLOW` 式打开、拒符号链接与含冒号段与点开头段、解析后必须在 `shared_dir` 内；响应全带 CSP `sandbox`（无 `allow-same-origin`）+ nosniff + no-referrer + noindex + 不缓存；`-/ping` 在查 share_id 前回答、只给启动随机串。
- `public-url/verify` 是服务端出站请求：仅管理员、两 URL 固定路径、不跟随重定向、不走代理、每项 5 秒/64KiB、不收压缩；原因代码不泄露内部信息。
- A2A：名片/目录免令牌但只在 `api_enabled` 时存在（默认新装 404）；任务接口严格 401→403→404 顺序；令牌隔离在 A2A 接口内按令牌编号；终态任务不重开；120s 阻塞上限。
- 令牌迁移：`api` 按「或」扩大权限（已在 ADR 0142 接受）、`api_enabled` 关着时升级清勾防悄悄打开（ADR 0145）、`panel` 默认 true 不缩小既有能力（ADR 0146）；`computer_only` 必须同步看 `api`。
- 共享文件链接无期限无访问记录、泄露即泄露（ADR 0143 已接受）。

## 补充（2026-12-30）：远程 A2A 自定义 Agent（ADR 0149，取代「电脑后端 A2A」）

- 老板撤销「电脑后端加 A2A-0.3.0/1.0 两种类型」，改为在「自定义 Agent」里新增远程 A2A Agent：`remote_agents` 表（DB），与本地 YAML 并列；协议 `0.3.0`/`1.0`，`a2a-sdk` 兼容层已核实支持 0.3（`compat/v0_3`、`message/send`/`tasks/get`/`tasks/cancel`、`A2A-Version: 0.3`）。
- 新模块 `remote_agent.py`（`probe_card`、`run_turn`），seam 在 `TaskManager._run_one` 进入本地 `Agent.run` 之前；不调用本地模型/装配，不记用量；`contextId` = 本地会话 id；不可用于智能体任务、不参与 A2A 对外发布与层级。
- 电脑设置 `ALL_BACKENDS`/`/api/computer-backends`/`/api/computer/hello` 不变；「添加电脑弹窗选不了 mrouteagent」单独票 16 复现修复。
- 文档：`docs/adr/0149-远程A2A自定义Agent.md`、`docs/specs/0149-remote-a2a-agent.md`；票 14（后端）、15（前端）、16（电脑弹窗 bug）。

## 未决事项（不阻塞 00/04/06/07，但影响验收口径）

1. **PDF 预览**：默认按 ADR 0143 全部 `/shared/` 带沙箱、预览层只给新标签页/下载与说明；是否对 PDF 免沙箱待老板定（PM brief §7.1）。
2. **8730 部署窗口**：会触发迁移并中断在跑轮次，需老板给窗口 + 先备份 `~/.mrouteagent`。
3. **反向代理放行**：取消第二监听后，外部访问 A2A/共享文件需要代理放行 `/a2a/`、`/.well-known/agent-card.json`、`/shared/`；本轮是否一并配置待定。
4. ~~**`a2a-sdk` 可用性**~~（已解除）：@ops-engineer 实测 `a2a-sdk==1.4.1` 在开发 venv（`uv pip`）与 `~/apps/enter`（`pip --dry-run`）均可装，dry-run 12 包无冲突；票 02 按 `a2a-sdk>=1.0,<2` 落依赖，实装由 ops-engineer 执行。
5. **仓库既有重号**：`docs/adr` 现有两个 `0116-*`（`用YAML定义…` 与 `记忆中文检索…`），是本次之前就存在的重号，本轮未改名（不在授权范围）；建议另开一票处理。

## 验证方式

- 每票自带单测/前端测试；最后 `pytest tests`、`pytest desktop/tests`、`frontend: npm test && npm run build` 全绿。
- 18730 容器端到端按 tester 矩阵（A1–H1）；8730 部署前备份、部署后自检（含 `/shared/-/ping`、`/a2a/agents`、升级日志里的迁移标记）。
- 文档合入自检已做：`docs/adr/0142–0148` 新增/合并 15 篇，无 `nlagent`/`NLAGENT` 残留（0126 旧文里的历史引用未动），所有 Markdown 链接指向存在文件，`0140/0141` 巡检两篇未动。
