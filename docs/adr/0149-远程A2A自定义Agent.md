# 远程 A2A 自定义 Agent（协议 0.3.0 / 1.0）

日期：2026-12-30 · 状态：已定 · 取代当天早些时候「电脑后端新增 A2A-0.3.0 / A2A-1.0 两种类型」的口头要求（未落 ADR）

## 背景与待决问题

老板 2026-12-30 先后提出两条相反方向的要求：

1. 先在电脑设置里给「电脑后院」加两种类型——`A2A-0.3.0`、`A2A-1.0`，同时修「添加电脑弹窗输入有效 mrouteagent 地址后选不了 mrouteagent」的 bug；
2. 随后明确撤销第 1 条：「撤销电脑设置『A2A』接入这个设定，是有问题的，应该改为『自定义的 agent』，本地的是现在是配置文件，添加一种远程的 agent，就是 A2A 协议的 agent，你继续按我新的要求改，需要更新 adr」。

所以本 ADR 要回答：远程 A2A Agent 是什么、存在哪、与本地 YAML Agent 如何并列、哪些位置能用、两种协议怎么调、上下文/结果/错误/超时/取消怎么映射、安全边界，以及明确「电脑设置不加 A2A 后端」。

事实依据（已读源码与实测包）：

- `a2a-sdk==1.4.1`（@ops-engineer 实测可装，`a2a_sdk-1.4.1-py3-none-any.whl`）内置 0.3 兼容层 `a2a/compat/v0_3/`：`CompatJsonRpcTransport`/`CompatRestTransport` 在名片协议为 `>=0.3,<1.0` 时自动启用，0.3 的 JSON-RPC 方法名是 `message/send`、`tasks/get`、`tasks/cancel`（1.0 是 `SendMessage`/`GetTask`/`CancelTask`）；0.3 传输自动带 `A2A-Version: 0.3` 头；`A2ACardResolver` 兼容 0.3 名片的 `url`/`preferredTransport`/`protocolVersion` 字段（缺 `protocolVersion` 视为 `0.3.0`）。
- `ClientFactory(config)` 按名片选传输；`ClientConfig(streaming=False)` 时 `send_message` 退化为非流式单次请求并包成 `StreamResponse` 迭代器；`Client.send_message/get_task/cancel_task` 统一接口。
- 本服务 agent 现状：`agents.py` 的 Agent 是 `<数据目录>/agents/<名字>.yaml`（系统）与工作目录各层 `.agents/agents/<名字>.yaml`（项目），`list_agents/resolve/assemble/check_selection/display_name/model_fields` 都以文件为真源；会话 `sessions.agent` 存 agent 名（空=通用 Agent）；`TaskManager._run_one` 已有「远程电脑轮次」分支（`computer_transport.run_remote_turn`，`tasks.py:1890` 起）。

## 决定

### 1. 远程 A2A Agent 是第三种自定义 Agent，存在数据库表里

- 本地自定义 Agent 仍是 YAML 文件（系统/项目，ADR 0116 不变）。**远程 Agent** 与它们并列，是「一个远端 A2A 协议 Agent」，没有本地提示词、工具、模型、开关、工作目录；它自己就是干活的 agent。
- 存新表 `remote_agents`（迁移同 `db.py` 补列方式，旧库无此表则建）：
  `id`、`name`（身份，不可改）、`display_name`、`icon`、`description`、`url`、`protocol`（`0.3.0` | `1.0`）、`token`（可选，明文存库同 `computers.token`/供应商密钥）、`created_at`、`updated_at`。
- 不写成 YAML：没有本地装配项要表达；令牌放进数据目录的 YAML 会跟着文件被复制/导入；表单字段是连接配置，和「添加电脑」同类，放库里。
- `name` 规则沿用 `agents.name_problem`（字母数字开头、字母数字/`_`/`-`、≤64、`main` 保留）；与本地 Agent 共用一个命名空间。

### 2. 与本地 Agent 的优先级、可用位置、不参与的东西

- **同名优先级：项目 YAML > 系统 YAML > 远程**。创建/编辑远程记录时名字不得与现有系统 YAML 重名（不分大小写，400）；系统 YAML 新建/改名为已有远程名字同样 400；项目 YAML 文件可以同名并按优先级遮住系统/远程（与项目遮住系统规则一致）。
- **可用位置**：对话、agent 团队（作为成员）、接入（`integration_agent`）、值守（`assistant_agent`）——这四处都只是「会话上选一个 agent 跑一轮」，沿用同一条轮次执行路径。**智能体任务不可用**（ADR 0133 只通用 Agent），远程也不进给模型的委派清单。
- **不参与**：A2A 对外发布（`a2a` 发布键只认系统 YAML，远程不会出现在 `/api/a2a/agents` 与名片里）；`parent`/`internal`/层级树（始终一级、不可隐藏）；`/api/agents/{name}/preview`、`/raw`、YAML 编辑器（返回 400 说明是远程 Agent，UI 不展示这些入口）。
- 「自定义 Agent」列表与各处选择器都包含远程，带 `source: "remote"` 与协议标记；`GET /api/agents` 每行带 `remote: {url, protocol, has_token}`（**不含 token**）。

### 3. 一轮怎么跑：远端 A2A 调用的轮次

- 轮次开始时按所选 agent 名解析：命中项目/系统 YAML → 照旧本地装配；命中远程 → **走远端**，不调用本地模型、不装配本地提示词/工具/记忆/MCP/开关。实现在 `TaskManager._run_one` 进入本地 `Agent.run` 之前分流，具体调用收在一个新模块 `remote_agent.py`（对 `TaskManager` 只暴露 `is_remote(name)` 与 `run_turn(...)`）。
- **只能发文字**：把用户消息原文作为一条 user 消息发给远端；不带本地系统提示词、不带本地历史（历史由远端按 contextId 维护）、不带工作目录、不带图片或共享文件。远程 Agent 会话里上传图片/共享文件、发消息带 `attachments`/`shared_files` 一律 400/409；`/compact` 不支持（400/409，上下文在远端）。
- **`contextId` = 本地会话 id**（`sessions.id`）；同一会话跨轮固定复用，`messageId` 每轮新随机（uuid）。切换 agent 不改会话 id；远端按自己的 context 命名空间处理。
- **协议按配置显式选择**，不自动升降级：
  - `1.0`：名片须声明 1.0（`supportedInterfaces` 或 `protocolVersion`），JSON-RPC 或 HTTP+JSON 由 SDK 按名片选（配置优先 JSON-RPC）；
  - `0.3.0`：名片按 0.3 兼容解析（缺 `protocolVersion` 视为 `0.3.0`），走 `message/send`、`tasks/get`、`tasks/cancel`；
  - 配置与名片声明不一致 → 测试连接报「协议版本不符」，轮次失败并写明两边版本；名片完全未声明版本时，旧式 0.3 名片按 SDK 规则视为 `0.3.0`，新式名片按配置版本通过。
- **调用形状**：`ClientConfig(streaming=False, polling=True, use_client_preference=True, supported_protocol_bindings=["JSONRPC", "HTTP+JSON"])`——`polling=True` 令 SDK 在发送时置 `return_immediately`（两边协议都立即拿回任务 id 或即时回复），轮询循环由本模块自己写：每 2 秒 `get_task` 到终态；若发送直接返回 Message（同步答复）则直接用其文本。每轮取一次名片（不缓存，保证远端改地址/改名立即生效）；单次 HTTP 超时 10 秒（名片）/15 秒（RPC），**不跟随重定向**；共享 httpx 客户端的 `A2A-Version` 头设为配置的版本（factory 只在缺失时补 `1.0`，不能依赖默认）；`Authorization: Bearer <token>` 仅在配置了 token 时带。HTTP 客户端尊重进程代理环境变量（与 LLM 调用一致；区别于对外地址验证的 `trust_env=False`）。@ops-engineer 建议远程调用也 `trust_env=False`：**不采纳**——本机 8730 的 systemd 单元带 `HTTP(S)_PROXY=127.0.0.1:7890` 与 `NO_PROXY=localhost,127.0.0.1,192.168.188.2`，远程 A2A Agent 与 LLM 供应商一样是外部服务（公网要走代理、本机/内网已有 `NO_PROXY`）；代理环境变量是运维可控的信任输入，不是调用方输入。
- **结果**：远端终态任务的文本 part 按顺序拼接（先去 artifact 文本，无则 `status.message` 文本）作为本轮结论；写回本地会话历史为 `user` + `assistant` 两条。`tasks.meta.remote_agent = {name, url, protocol, remote_task_id, context_id}` 留排查。
- **状态映射**：`COMPLETED`→`succeeded`；`FAILED`/`REJECTED`→`failed`（错误取 `status.message` 文本，截断首行≤300 字）；`CANCELED`→`cancelled`；`INPUT_REQUIRED`/`AUTH_REQUIRED`→`failed`（说明「远端要求补充输入/认证，第一期不支持」）；本地轮次超时→`over_limit`（沿用现有超限语义，尽力取消远端任务）。
- **取消**：本地取消该轮 → 发一次 `cancel_task`（最多等 5 秒，失败忽略）→ 本地任务 `cancelled`。
- **不重试、不追加**：发送失败不自动重试（避免重复执行远端任务）；远程轮次不支持追加消息/重新打开（ADR 0126 的 `send_message` 对远程轮次回 409，想接着说就发新消息排队）。
- **用量与模型**：不记本地模型用量（`models=[]`、token 计数 0），不更新「上次使用的模型」与沟通次数；会话的模型字段对远程轮次不使用、切换/新建为远程 Agent 时不动模型。
- 本地定时任务仍可挂在这个会话上（到点向会话发消息，跑一轮远端调用）；本地后台 shell、改动抽屉等与远程轮无关。

### 4. 管理接口与界面

- 新接口（`/api/agents/remote*`，写方法要有有效 `panel` 令牌，同现有 Agent 管理权限；读接口不验）：
  - `GET /api/agents/remote`：列表（同 `GET /api/agents` 的合并见下；可单独调试用）；
  - `POST /api/agents/remote`：`{name, display_name?, icon?, description?, url, protocol, token?}`；
  - `PUT /api/agents/remote/{name}`：改 `display_name/icon/description/url/protocol/token`（`name` 不可改；不给 `token` 保留原值，给空串清除）；
  - `DELETE /api/agents/remote/{name}`：删除记录；引用它的会话/设置保留名字并显示「找不到」；
  - `POST /api/agents/remote/probe`：`{url, protocol, token?}` 取名片并校验协议，返回 `{ok, card: {name, description, version?, skills?}, error?}`，用于「测试连接」。
  - `token` 只在写入时收，**任何响应都不回显**（只给 `has_token`），也不写日志。
- `GET /api/agents` 合并远程：`source: "remote"`、`ok`/`status`、图标说明与 `remote` 摘要；项目/系统 YAML 同名时按优先级处理（被遮住的标 shadowed）。
- `check_selection`、`display_name`、`list_agents`、`available`、`model_fields` 都认识远程；远程没有 `model` 键，切换会话为远程时不套用 `model`。
- 界面（「Agents → 自定义 Agent」）：列表混排本地与远程，远程行有 A2A 协议徽标；新增「添加远程 Agent」与编辑/删除弹窗（名字、显示名、图标、说明、A2A 地址、协议单选 0.3.0/1.0、令牌、测试连接结果）；现有本地 Agent 的 YAML 编辑器/详情/提示词预览不用于远程。各选择器（新建对话、输入框下拉、`@`、接入/值守设置）显示远程并可选中；选了远程时模型选择禁用/显示「由远程决定」，层级树里远程作为一级项。
- `url` 校验：`http://` 或 `https://` + 主机 + 可选端口 + 可选路径前缀（可指向 `/a2a/agents/<名字>`），不许凭据、查询串、片段、空白/控制字符；归一化去尾斜杠。名片地址 = `<url>/.well-known/agent-card.json`。

### 5. 电脑设置不加 A2A 后端（明确否决上午的口头设定）

- `computers` 的 `backend` 取值、`/api/computer/hello` 声明的后端清单（ADR 0134）、`/api/computer-backends`（本机可用后端）与 `ALL_BACKENDS` 前端常量**保持不变**：只有 `mrouteagent` 与各 CLI 后端，不出现 `a2a-0.3.0`/`a2a-1.0`。ADR 0130/0134/0135 的电脑派发链路不变。
- 远程 A2A Agent 与「电脑」是两件事：电脑是执行本地 Agent 配置的远端节点（要带 workdir/模型/产物）；远程 A2A Agent 自己就是 Agent，只在会话里被选中，不经 `computer_transport`。
- 「添加电脑弹窗输入有效 mrouteagent 地址后可选项不能选 mrouteagent」是独立 bug，单独一票复现修复，不进本 ADR 的协议设计（修复须给出 18730 实测证据）。

## Considered Options

- **把 A2A 作为电脑后端（上午的口头设定）**：复用电脑派发链路，但语义错位——电脑后端是「替本地 Agent 执行一轮的环境」，而远端 A2A Agent 是「另一个 Agent 本身」，没有本地提示词/工具可下发；会被当成电脑节点，也要处理 workdir/模型等不适用的字段。老板否决，改为远程自定义 Agent。
- **远程 Agent 也写成 YAML（加 `remote:` 块）**：复用文件名/优先级，但把连接凭据（token）写进可复制/导入的 YAML 文件，且本地装配键（prompt/model/tools）对远程都无意义，校验两套逻辑纠缠。否决。
- **每种协议加一个独立 Agent 类型/名字后缀**：更啰嗦；一个远程记录一个 `protocol` 字段即可。
- **协议自动探测（0.3/1.0 都由名片决定，不要 `protocol` 字段）**：少一个字段，但同一个 URL 背后升级协议时行为悄悄变、无法强制走旧协议；显式选择 + 校验更可预期。
- **把本地会话历史每次都带给远端（不用 contextId）**：不依赖远端会话能力，但 token 成本随轮次线性涨、且远端会有自己的上下文；否决，用 `contextId` 归组并复用会话 id。
- **支持流式/文件段/推送/本地图片上传给远端**：第一期不做，保持「纯文字进、纯文字出」；要文件交换再另立决定。
- **远程 Agent 可用于智能体任务**：违反 ADR 0133「任务只用通用 Agent」，且任务回执/追加消息/电脑派发等假设都是本地装配。否决。
- **远程 Agent 经本服务 A2A 再发布出去**：会让「发布」键对远程记录没有落点且构成转发环。第一期只做出站调用，不发布。
- **限制只有管理员能加远程 Agent**：SSRF 面与现有供应商 base URL/电脑 URL 同一权限面（任何 panel 令牌都能改），单独收紧会制造不一致；先按现有 Agent 管理权限，URL 校验 + 不回显 token + 不跟随重定向 + 响应大小上限兜底。

## Consequences

- 选远程 Agent 的会话里：没有本地工具/记忆/定时任务工具/共享文件上传/图片；模型选择、上下文用量、`/compact` 都不适用，界面要按此收口，否则用户会以为这些还有效。
- 远端不可达/协议不符/令牌错时，这一轮直接失败（不退回通用 Agent，和本地 Agent 有误时的既有规则一致）。
- A2A 0.3 与 1.0 的差异全在 `a2a-sdk` 兼容层里；升级 SDK 大版本需要回归映射（`ClientFactory`/`CompatJsonRpcTransport` 接口）。
- 删除远程 Agent 后，已选它的会话每轮解析不到 → 报「找不到 agent」直到改选（与删除本地 YAML 一致）。
- 本服务自己对外只讲 A2A 1.0（ADR 0142），所以拿 `0.3.0` 配置指向本服务会被协议校验拒绝；要互调请用 1.0。
- 远程 Agent 对话的用量/成本不进入本服务统计（只有轮次记录与文本结果）。
- 远程 Agent 可指向任意 http(s) 地址（包括内网/本机），与供应商 base URL、电脑 URL 同权限面；配置它的人是面板写令牌持有者。token 明文存库、只在创建/更新时入参、永不回显。
- 添加/编辑弹窗支持「测试连接」（取名片并校验版本），不进轮次也能发现地址或协议问题。

- 已知并接受：`POST /api/agents/remote/probe` 是任何 `panel` 令牌可用的服务端出站探测原语（可探内网地址与端口状态，返回原因码）；与既有 `POST /api/computers/probe`、供应商 base URL 配置同一权限面，由运维信任的 panel 令牌持有者使用，接受；若将来收紧应统一收紧这些配置类接口。

## 谁拍的板与依据

- **拍板人：老板**。2026-12-30 原话：「撤销电脑设置『A2A』接入这个设定，是有问题的，应该改为『自定义的 agent』，本地的是现在是配置文件，添加一种远程的 agent，就是 A2A 协议的 agent，你继续按我新的要求改，需要更新 adr」；更早同一天：「把A2A也接入电脑进来……电脑后端的类型选择多两种，A2A-0.3.0、1.0两种协议也要支持进行，另外现在添加电脑弹窗选择后端有bug……也把这个问题修复了」——后者中的「电脑后端 A2A」部分由老板本条撤销，只剩「修电脑弹窗 bug」继续有效。
- 技术依据：`a2a-sdk==1.4.1` 包内 `a2a/compat/v0_3/` 与 `a2a/client/client_factory.py`、`a2a/client/card_resolver.py` 实读；代码现状 `src/mrouteagent/agents.py`、`api.py`（agent 列表与选择）、`tasks.py:1846-1990`（轮次与远程电脑分支）、`db.py`（`tokens`/`computers` 表与迁移方式）。

## 实现细节

- 迁移：`db.py` 的 SCHEMA 加 `CREATE TABLE IF NOT EXISTS remote_agents`（旧库构造器里建表，幂等）；字段类型见 §1。
- 新模块 `src/mrouteagent/remote_agent.py`：
  - `is_remote(db, cwd, name) -> dict | None`（按优先级判断：项目/系统 YAML 存在则不是远程；否则查 `remote_agents`）；
  - `list_remote(db) -> list[dict]`、`get_remote(db, name)`、`create_remote/update_remote/delete_remote`、`validate_remote_url(url) -> str`（归一化）；
  - `probe_card(url, protocol, token="", *, http=None) -> dict`：`a2a.client.card_resolver.A2ACardResolver` 取名片并解析（不跟随重定向、10s、≤256KiB、只接受 JSON、带 token 时 `Authorization`），校验声明的协议版本（`supported_interfaces[*].protocol_version` 或 `protocol_version`；缺省按 `0.3.0`）与配置一致；
  - `async def run_turn(db, session, task, *, limit_s, cancel_event, emit) -> dict`：建 SDK `ClientFactory(ClientConfig(streaming=False, polling=True, use_client_preference=True, supported_protocol_bindings=["JSONRPC", "HTTP+JSON"], httpx_client=<带 bearer 与 timeout 的客户端>))`，`create(card)`，`send_message(SendMessageRequest(message=Message(role=ROLE_USER, message_id=uuid, context_id=session["id"], parts=[text])))`；若得 Task 且非终态 → 每 2 秒 `get_task`；终态 → 提取文本；取消 → `cancel_task`；返回 `{status, result, error, meta}`（状态值对齐 `TaskManager._finish` 的 `succeeded/failed/cancelled/over_limit`）。
- `TaskManager._run_one`：在远程电脑分支之前解析本轮所选 agent（slot/name 规则同 `Agent.agent_config` 使用的 `_selected_agent`）；若 `remote_agent.is_remote` → 走 `remote_agent.run_turn`：成功/失败/取消/超时分别 `_finish`；本地会话历史写回 user/assistant（失败只写 user），不写 `last_model_id`；`meta.remote_agent` 记远端 taskId/contextId。`compact` 模式遇到远程 agent → `_finish(failed, error="远程 A2A Agent 会话不支持压缩")` 或接口前置 400（两个入口都要挡）。
- 发送端限制（`api.py`）：远程 Agent 会话的 `POST /sessions/{id}/messages` 带 `attachments` 或 `shared_files` → 400；`POST /sessions/{id}/shared-files` 与 `POST /attachments`（带该会话）→ 409；`POST /sessions/{id}/compact` → 400；`DELETE /tasks/{id}` 等对远程轮次的追加/重开路径 → 409（`send_message` 走 409）。
- `agents.py`：`list_agents` 增补远程项（`source="remote"`、`kind`/`remote` 摘要、`ok=True`、`description`/`icon`/`display_name`、`shadowed` 按同名规则）；`find` 保持只找文件；新增 `resolve_remote` 供 `check_selection`/`display_name`/`available`/`resolve` 在文件找不到时回退查远程（远程不走 `assemble`）；`model_fields` 远程返回 `None`。`GET /api/agents` 的「找不到的残留名字」逻辑对远程记录同样生效（记录存在则正常列出，已删才显 missing）。
- 安全：URL 拒绝凭据/查询串/片段/空白/控制字符；token 不写日志、不回显；不跟随重定向；名片响应体上限 256KiB；探测/调用都带超时；错误信息不含 token。
- 权限：`/api/agents/remote*` 写方法同现有 Agent 管理（有效 `panel` 令牌）；读不验（与其它列表一致）。`token` 字段只在 `POST`/`PUT` 请求体出现。

## 验证方式

- 单测 `tests/test_remote_agents.py`（新）：表与 CRUD、命名冲突（系统 YAML/远程互斥）、`GET /api/agents` 合并与 `source=remote`、token 不回显、URL 校验、`probe`（本地起 mock A2A 服务或用 `a2a-sdk` 的 `A2AStarletteApplication` 起 1.0 与 0.3 兼容服务各一个，验证协议校验与版本不符报错）、`run_turn` 对 1.0 与 0.3 mock 服务的发送/轮询/取消/超时/失败映射、`contextId` 复用、并发与不重试、用量不记。
- 会话行为：远程 Agent 会话发图片/共享文件/`/compact` 被拒；切换远程→本地后模型仍正常；删除远程后该会话轮次失败文案。
- 前端（票 15）：列表混排与徽标、添加/编辑/删除弹窗、测试连接状态、选择器可选远程、选了远程时模型禁用、远程会话隐藏压缩/附件入口。
- 18730 端到端：在容器 A（1.0）发布 `a2a: true` 的自定义 Agent，在容器 B 把它添加为远程 Agent（1.0）并在对话里选它完成一轮；再用 0.3 mock（或第二实例按 0.3 协议脚本）验证 `0.3.0` 配置。电脑设置的后端下拉仍只有既有后端类型。
