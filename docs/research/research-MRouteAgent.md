# 调研：多"电脑"支持（远程执行节点 + 电脑设置 + agent 指定运行电脑）

项目代号：MRouteAgent（= 当前工作目录名）
日期：2026-12-20 · 需求来源：`docs/briefs/MRouteAgent-computers-brief.md`（助手补全，`stages/00-brief.md` STATUS: DONE，门控已解除）
作者：数据分析师 · 本轮只做调研分析，不含方案定稿、ADR 与实现

---

## 0. 一句话结论

需求的核心不是"多加几个地址"，而是给一个**本来把"调用方 / 服务 / 文件 / 命令执行"绑死在同一台机器**的系统（`README.zh-CN.md:11` 原文「两边看到的文件和路径一致」）补上三层新边界：**控制通道（派活/状态/取消）、文件通道（输入/产物）、身份与信任边界（每机独立凭据）**。调研发现三处必须在 ADR 里先裁决的硬冲突：① 现有 `downstream.py:223-227` 明确拒绝自报 mrouteagent 的下游，**本需求却要 mrouteagent↔mrouteagent 互派**，必须走独立通道 + 协议层防环；② 现有 API **读接口不要令牌、默认只监听 127.0.0.1**（`api.py:563`、`cli.py:14`），一旦远程电脑可达，等于把全部会话/任务/文件读面暴露到网络上；③ "支持 codex/claude/dsh/pi 多后端"在现仓里**只有配置读取器**（`modelimport/agents/__init__.py:9-12`），没有任何"向这些后端派活执行"的代码，语义须由架构师定死，否则会做出名不副实的"五后端支持"。竞品通行做法（Promptise、AgentScope）是"每机一个 runtime + 受令牌保护的管理 API + 健康检查 + 显式放置"，且都强调**放置/故障转移由调用方自己写、不要擅自把失败节点的工作挪走**——这正支持 brief §8 的"不可用即明确失败、不自动回退本机"。

---

## 1. 现状盘点（全部实读/实跑，行号可能随后续改动漂移）

### 1.1 工程规模与仓库状态

| 项 | 事实（命令输出） |
| --- | --- |
| 技术栈 | Python 3.10+ / FastAPI / SQLite / `src/mrouteagent/`，前端 Vue3 + Vite（`frontend/`，`node --test`）；`pyproject.toml` |
| 代码量 | `src/mrouteagent/*.py` 合计 **26469 行**；`frontend/src/*.vue|js` 合计 **17082 行**；`tests/*.py` 合计 **21427 行**；测试文件 56 个后端 + 22 个前端 |
| 关键大文件 | `api.py`（3497 行、`db.py`（2307 行）、`tasks.py`（1824 行） |
| ADR/规格 | `docs/adr/` 最高 **0129**，故本需求建议 ADR **0130**（brief §7 AC9 的 0130 建议与实况一致）；`docs/specs/`、`docs/design/`、`docs/pm/` 均已有流程产物 |
| 门控核对 | `src/mrouteagent/model_prices.json:5-6` 为 `"usd_cny": 6.7`、`"checked": "2026-12-20"`，与助手宣布"门控解除"时点一致（本轮实读确认） |
| 工作区 | `git status`：`M stages/00-brief.md`、`?? docs/briefs/MRouteAgent-computers-brief.md`；当前分支 `feat/agent-display-name`，**尚未从 main 开新分支**（brief §11 要求，由工程师执行，本轮不碰） |
| 阶段文件 | `stages/02-pm-plan.md`、`03-design.md`、`04-implementation.md`、`10-report.md` 内容仍是**上一需求（撤回/团队模型回退）**的，`01-research.md` 同样；本轮只覆写 `01-research.md`，其余由后续成员按本需求改写 |

### 1.2 测试基线（本轮实跑 1 项，其余为已记录基线，明确区分）

- 本轮实跑：`~/mrouteagent/venv/bin/python -m pytest tests/test_agents.py -q` → **49 passed in 4.32s**（agent 配置内核，与本需求直接相关，选它做烟测）。
- 未本轮重跑、来自记忆/前轮报告的基线：全量 `pytest tests -q` 约 1003 passed/3 skipped（记忆 #123）；前端 `npm test` 195 pass（记忆 #124）；`desktop/tests` 须**单独跑**（记忆 #99，两组混跑会因 `sys.modules` 顺序耦合必然失败）。
- 环境：`~/mrouteagent/venv/bin/python` = 3.14.4 / pytest 9.2.0 可用；`python3` 无 pytest（brief §6 口径正确）。

### 1.3 与需求直接相关的代码接缝（file:line 已核）

| 接缝 | 现状 | 对需求的意义 |
| --- | --- | --- |
| agent 配置内核 `src/mrouteagent/agents.py` | `SLOTS = ("chat","task","integration","assistant")`（:34）；`BOOL_KEYS`/`LIST_KEYS`/`ALL_KEYS`（:59-65，`ALL_KEYS` 含 name/description/icon/prompt/model + 开关/列表 + compaction_threshold/max_steps/timeout_s）；`parse()` 对不在 `ALL_KEYS` 的 key 只记"忽略不认识的 key"（:129）并逐类校验（:133-190） | "电脑绑定"要作为新 key 加进 `ALL_KEYS` 并给出类型/来源标注；**ADR 0116 语义不能破**：定义了就锁定、没定义走系统配置、空列表也算定义。注意 `agents.py` 不持有 db，绑定值若要校验"目标电脑存在"需注入注册表或留到运行时明确失败 |
| 设置页 `frontend/src/views/Settings.vue` | `sections` 数组（约 :26-39）决定子标签，顺序 agents/prompts/chat/task/integration/assistant/generation/agentsmd/mcp/skills/(terminal)/system；导航文案 `frontend/src/i18n.js:6`（en）与 `:733`（zh）的 `settingsNav` | 新增"电脑"子标签 = sections 加一项 + 中英 i18n + 新 Vue 视图；参照 `SystemSettings.vue` 的表单/令牌/保存写法 |
| 防绕回闸 `src/mrouteagent/downstream.py` | 模块头 :1-6 明说"自报本服务名字的下游被拒，任务不能委派回 mrouteagent 形成循环"；:220-227 握手时 `info.name == SERVER_NAME` → `state="rejected"` | **与本需求正面冲突**：不能把远程 mrouteagent 挂成 downstream MCP 来派活；必须另建"电脑传输"通道，并在协议层带跳数/访问范围/自指检测 |
| 任务派发 `src/mrouteagent/tasks.py` | `team_dispatch`（:133）、`TaskManager.submit(..., agent=...)`（:528）、`_enqueue`（:777）、`wait_all`（:1175）/`wait`（:1196）、`team_timeline_listener.on_trace`（:188 起）、`team_member_names`（:63）；工具定义在 `tasktools.py:1-93`，`submit_tasks` 每项已有可选 `agent`（ADR 0116） | "指定电脑"最自然的落点是 `submit`/`_enqueue` 增加 computer 上下文，并让 `team_dispatch` 与 `on_trace`（群时间线 :314 附近的 speaker 显示）带出执行电脑 |
| API 与鉴权 `src/mrouteagent/api.py` / `auth.py` | 中间件 :561-572：跨源校验（:74-107 `allowed_origin`，ADR 0044/0057）+ 写操作要令牌、**读操作不要令牌**；`tokens` 表（`db.py:241-250`）权限位 admin/external/terminal/webhook；`auth.py` `WRITE_METHODS`/`extract_token`/`new_token`/`hash_token`；密钥回显用 `MASK`/`unchanged`（`api.py:49-53,110-125`）；`downstream` API :3387-3452 已对 headers/env 做 mask（:3396） | 电脑必须有**独立凭据/权限位**，不能复用管理员令牌；公网必须令牌 + 来源校验；密钥不明文回显可照抄 mask 机制 |
| 监听面 `src/mrouteagent/cli.py:14-21,214-216` / `app.py:161` | 默认 `HOST="127.0.0.1"`，`--host`/`MROUTEAGENT_HOST` 可选；监听非本机时打印"谁连得上谁就能读所有会话"警告（ADR 0044） | 远程电脑节点若要接受派活，需要监听非本机 + 独立凭据；这条警告就是需求的安全起点，不能默认裸奔公网 |
| 文件与附件 `src/mrouteagent/files.py:29` / `attachments.py:129-134` / `scratch.py` | 文件落在 `<data dir>/files`、图片落 `<data dir>/attachments`、临时文件落 `%TEMP%/mrouteagent` 或 `<data dir>/tmp`；任务工作目录是 `tasks.cwd`（`db.py:193-224` 的 tasks 表） | 文件通道要明确"上传哪些文件、按哪个 cwd 解析、落到远程哪里、产物怎么回传"；不能绕过任务工作目录口径，也要防把 `<data dir>/token`、模型密钥、整个主目录传出去 |
| 数据库迁移 `src/mrouteagent/db.py:535` 起 `_migrate` | 现成模式：`PRAGMA table_info` 检查 + `ALTER TABLE ... ADD COLUMN ... DEFAULT`；`CREATE TABLE IF NOT EXISTS` 建表（:29-420） | 新增 `computers` 表走 `CREATE IF NOT EXISTS` 即可；历史教训（记忆 #125）：迁移引用不存在的列会让旧库启动崩溃，切勿照抄坏例子 |
| 外部后端注册表 `src/mrouteagent/modelimport/agents/__init__.py:9-12` | 注册 pi/codex/claude_code/qwen_code/opencode/dsh/magpie，**只是配置读取器**（读配置用于导模型，README.zh-CN.md:67-76），无执行能力 | 可复用枚举/命名，但"远程执行/多后端适配"要新做；别把"导模型"当"派活执行" |
| 单机前提 `README.zh-CN.md:11` / `CONTEXT.md:1-6` | 明示服务与调用方同环境、同文件同路径；术语表里"委派/调用方/通用 agent/系统 agent/项目 agent/智能体任务"定义完整 | 新术语"电脑/电脑绑定/电脑传输"由架构师按 brief §3 补进 `GLOSSARY.md`/`CONTEXT.md`，沿用既有词不重定义 |

### 1.4 需求规模初判（供 PM 估工期）

brief 的 P0 八项分别落在不同层：**数据层**（电脑注册表 + 迁移）、**API 层**（CRUD + 测试连接 + mask + 独立权限位）、**传输层**（控制通道 + 文件通道，全新模块）、**执行层**（`submit`/`_enqueue`/`team_dispatch` 挂电脑上下文）、**前端**（新设置页 + agent 绑定字段 + 群时间线展示）、**安全**（防环 + 公网鉴权 + 文件边界）、**回归**。其中"传输层"是纯新增、无现成代码可复用（downstream 通道被防绕回闸挡住），是最大工作量与最大风险集中点。

---

## 2. 需求要点核对（brief ↔ 代码）

| brief 条目 | 现状核对 | 结论 |
| --- | --- | --- |
| P0-1 电脑实体与持久化 | 无 computers 表；`db.py` 有成熟 CREATE/ALTER 迁移模式 | 新建表 + 可升级迁移，不破坏旧库 |
| P0-2 电脑设置页 | `Settings.vue` sections + `i18n.js:6/733` 已定位；mask 机制现成 | 新页 + i18n + 凭据不明文，可测 |
| P0-3 控制通道 | **无现成远程派活代码**；downstream 通道被 `downstream.py:223` 拒自报 | 需新协议；架构师须裁决是否复用 MCP 传输格式（建议复用 JSON-RPC 消息形状但独立端点与凭据） |
| P0-4 文件通道 | 有 files/attachments/scratch 的本地落盘口径，无跨机传输 | 需新增上传/回传端点 + 大小/校验/清理；参考 tus 的 HEAD-offset/校验思路（P1 做断点续传） |
| P0-5 agent 指定电脑 | `agents.py:64 ALL_KEYS` 可扩；`submit(agent=)` 已存在（:528） | 加 key + 在 submit/_enqueue/team_dispatch 挂电脑；未绑定=本机要回归验证 |
| P0-6 团队联动 | `team_dispatch`（:133）与 `on_trace` 成员轮（:188 起）有明确挂点；显示名走 `team_member_names`（:63） | 群时间线加"执行电脑"字段需同时改后端事件与前端渲染 |
| P0-7 安全边界 | 默认监听回环（cli.py:14）、读接口无令牌（api.py:563）、downstream 防绕回（downstream.py:223） | 三条都要在新通道上重新建立；**现有防御不能直接继承**（远程节点自带令牌 ≠ 本机面板令牌） |
| P0-8 单机回归 | 无电脑时新代码应完全不介入 | 必须有"零电脑"全量回归（AC8），这是防止破坏现有用户的最硬门槛 |
| P1 多后端适配 | 只有配置读取器（modelimport agents） | ADR 必须写清"远程 mrouteagent 内部切后端"还是"直连各后端 CLI/API"，否则 AC 无法验 |
| AC1–AC7 | 均可测，但"测试连接显示在线"依赖一个真实的第二 mrouteagent 实例 | 测试工程师需要起双实例（或 mock 远端）才能验 AC1–AC6，方案里要给出起法 |
| 假设 §8 各条 | brief 已给出合理默认（独立通道/不自动回退/每机独立凭据） |均与竞品实践一致，建议 ADR 采纳并写进 Consequences |

---

## 3. 外部参考（本轮实际检索/抓取的网页，含 URL）

### 3.1 分布式 agent 执行与节点管理（对标"不能比市面上差"）

1. **Promptise《Distributed AI Agents: Run Agents Across Many Machines》** — https://www.promptise.com/guides/view/distributed-ai-agents（本轮 web_fetch 全文）
   - 每机一个 runtime + 一个 coordinator；成员发现两种：静态配置 URL vs 注册心跳；健康检查在 `node_timeout` 静默后才置 unhealthy（避免一次网络抖动就 flapping）；远程控制是 `POST /processes/{name}/start|stop|event` + `Authorization: Bearer <token>`；`GET /health` 是唯一免令牌路由。
   - 明确"**Placement 和 failover 不包含**，由调用方自己写"；并警告"失联但仍在跑的节点会造成**双副本、重复副作用**"，需等协调器判定再切。
   - 配置校验直接拒绝"公网绑定 + 无令牌"（`transport_host '0.0.0.0' is not a loopback address: set auth_token`）。
   → 与本需求高度同构：brief §8"不可用即明确失败、不自动回退本机"与它的"放置由调用方定、不擅自迁移"一致；它的健康检查/令牌/公网拒绝三条可直接作为设计参照。
2. **AgentScope 2.0 教程（分布式执行）** — https://harness-engineering.ai/blog/agentscope-20-a-comprehensive-tutorial-on-building-ai-agents（本轮 web_fetch 全文）
   - agent 作为独立服务进程跑在别的机器/容器/Pod；通过 `to_dist={"host":..., "port":...}` 连接，**对编排方来说远端 agent 与本地无差别**（同一 `Msg` 接口）——这正是"agent 指定电脑"应追求透明度。
   - 强调消息带 `metadata`（`task_id`/`correlation ID`/trace）全链路透传、"configuration as code"、内置 monitor + OpenTelemetry 导出；结论里明确"**不要过早分布式化**"。
3. **AIOS Server（arXiv:2504.14411）** — https://arxiv.org/pdf/2504.14411
   - 每个节点独立执行环境，用 MCP + JSON-RPC 做标准化通信、支持 P2P 协作与动态部署。
   → 支持"复用 JSON-RPC 消息形状、但走独立控制端点"这条路（需 ADR 裁决）。
4. **Codex/Claude 多机编排实例** — https://github.com/christianreiss/codex-orchestrator/blob/main/README.md（Codex 在笔记本、Claude Code 在构建机、Grok 在工作站）、https://mattrickard.com/claude-code-anywhere（每任务一个短生命周期隔离沙箱）。
   → 印证"一台主控 + 多台异构执行机 + 每任务隔离"的产品形态已存在，需求方向不激进。

### 3.2 身份、鉴权与信任边界

5. **NIST SP 800-207 零信任** — https://grc.plus/regulation/nist-sp-800-207-zero-trust-architecture 、https://netwrix.com/en/resources/blog/zero-trust-security
   - "不因网络位置或资产归属授予隐式信任"；每次会话前分别做认证与授权；最小权限、持续校验。
   → brief §6"公网必须令牌 + 来源校验、默认最小权限"与之同向；局域网地址不等于可信。
6. **OWASP 微服务安全速查（经 SSOJet 综述转述）** — https://ssojet.com/blog/microservices-security-best-practices
   - 服务间用 mTLS 或签名令牌；**网关层检查不等于下游操作已授权**（原文引 OWASP：gateway checks "do not establish that a downstream operation is authorized"）；签名令牌要短寿命以缓解撤销延迟。
7. **Machine Identity 最佳实践** — https://www.token.security/glossary/machine-identity 、https://inferensys.com/differences/model-context-protocol-mcp-implementations/mcp-authentication-and-authorization-providers/mtls-vs-jwt-based-auth-for-mcp
   - 用短期凭据/实例绑定证书/SPIFFE 工作负载身份替代静态密钥；mTLS 适合纯机机通信，但"认证 ≠ 授权"，仍要每机显式 scope。
   → 本需求 P0 可用"每机独立 token + 权限位 + 来源校验"落地；mTLS/SPIFFE 作为 P1/公网强化项列出，**不引入新依赖**（brief §6 硬约束）。

### 3.3 文件传输

8. **tus 可恢复上传协议** — https://github.com/tus/tus-resumable-upload-protocol/issues/7 、https://www.buildo.com/it/blog-posts/resumable-large-file-uploads-with-tus 、https://medium.com/@adelmostafamohamed12/resumable-file-uploads-with-tus-how-to-stop-restarting-at-95-3188fef43d3c
   - 用 `HEAD` 查 offset 后从断点 `PATCH` 续传；`checksum` 扩展发 `Upload-Checksum: sha1 <base64>`，不匹配回 `460 Checksum Mismatch`；`OPTIONS` 宣告支持的能力；单块 5MB 量级、不要整文件读进内存。
9. **大文件传输控制面** — https://news.lavx.hu/article/multipart-and-resumable-uploads-a-control-plane-strategy-for-large-files
   - 大量小文件应先打成 tar/zip 再传，别用 multipart 堆几千个小文件。
   → 本需求 P0 建议"单请求上传 + 全文件 SHA-256 + 大小上限 + 临时区落盘后原子改名"，断点续传/增量同步列 P1（brief §5.2 已列），避免一上来引入 tus 生态依赖。

### 3.4 完整性风险对照

10. **OWASP A08:2021/2025 软件与数据完整性失效** — https://dev.to/davinceleecode/owasp-top-10-2021-edition-explained-4a6g 、https://devseccode.com/deva/resources/articles/owasp-a08-software-and-data-integrity-failures
    - "不可信代码/数据在进入信任边界时未校验"是明确风险类别；远程节点回传的 JSON、文件路径、产物二进制都要当不可信输入处理（大小/类型/路径/校验和）。

未检索到"agent 平台必须如何实现多机"的强制标准或法规，也未检索到针对本项目的合规要求；上述均为工程实践参考，不是硬规范。

---

## 4. 风险与建议（按严重程度排序，供架构师 ADR 与 PM 拍板）

**R1（高）· 防绕回闸与需求正面冲突，且多机互派会引入新环**
`downstream.py:1-6,223-227` 拒绝自报 mrouteagent 的下游，正是为了防"任务委派回本服务形成循环"。本需求要 mrouteagent↔mrouteagent 互派，若图省事复用 downstream MCP 通道，握手就会被拒；若绕过它自己直连，又丢了它提供的防环保证。更危险的是**跨机环**：A 派给 B，B 上的 agent 又通过它自己的电脑绑定派回 A，A 再派回 B……现有 `_task_hop`（`tasks.py:114`）只数本机委派深度，管不到跨机。
建议：①电脑传输走**独立端点 + 独立凭据**，不改 downstream；②协议里带 `origin_computer_id`、`hop_count`、`visited[]`，拒绝自指与超跳数，跨机 hop 计入现有 `_task_hop` 口径；③"电脑"要禁止指向自身（地址/ID 去重 + 回环地址校验）；④A→B 的任务在 B 上派回 A 时，A 侧必须能识别这是回程并终止。AC7 应直接测这条。

**R2（高）· 公网/局域网暴露面：远程执行 = 远程代码执行面**
`api.py:563` 明示读接口不要令牌，`cli.py:14,214-216` 默认只监听回环并打印"谁能连上就能读所有会话"。一台"电脑"要接受派活就必须监听非本机地址，于是它的会话/任务/文件/附件全套读接口对网段可见；写接口虽要令牌，但用的是**本机管理员令牌**（tokens 表 `admin`/`external`/`terminal`/`webhook` 位，`db.py:241-250`），一旦复用在公网上就是凭据裸奔。
建议：①电脑节点用**专门的 computer 凭据**（新权限位或独立 token 表），与面板管理员令牌隔离，禁止把管理员令牌写进电脑配置；②公网场景强制令牌 + 来源校验（`api.py:74-107` 的 allowed_origin 与 `MROUTEAGENT_ALLOWED_ORIGINS` 已有机制可复用），默认仍只监听回环；③电脑传输端点只暴露"派活/状态/取消/文件"最小路由，不继承面板全套读接口；④凭据不明文回显，照 `api.py:49-53,110-125` 的 MASK/unchanged 与 `auth.py` "token 只返回一次"口径。NIST SP 800-207 与 OWASP 综述（§3.2）可作 ADR 引用。

**R3（高）· 文件通道既是数据外泄面也是完整性面**
本地文件分布：`files.py:29` `<data dir>/files`、`attachments.py:129` `<data dir>/attachments`、`scratch.py` 临时区，而任务的工作目录是 `tasks.cwd`（`db.py:193-224`），两者不是一回事。若"上传输入文件"按整个 `<data dir>` 或整个 cwd 打包，极易把 `~/.mrouteagent/token`、模型密钥、无关项目源码传到远端；远程回传的二进制/路径若不加校验，可能覆盖本机文件或塞进超大文件撑爆磁盘。
建议：①定义清晰的"可传输集合"——只传任务显式引用的文件（附件/文件引用）或 cwd 内的白名单相对路径，做路径规范化 + 目录逃逸拒绝 + symlink 拒绝；②每文件带 `size` + `sha256`，落临时区校验通过后再原子改名进任务工作目录，失败清理半截文件（AC5）；③设大小/数量上限并计入 brief §6"不无限增长"；④远端回传的内容按 OWASP A08 当不可信输入处理（§3.4）；⑤断点续传/增量同步列 P1，P0 用单请求 + 校验即可（参考 tus §3.3，但别引新依赖）。

**R4（高）· "多 AI 后端"语义未定，最容易做成名不副实**
`modelimport/agents/__init__.py:9-12` 的 pi/codex/claude/dsh/magpie/opencode/qwen_code **只读配置导模型**（README.zh-CN.md:67-76），没有任何执行代码。brief §8 已把这列为待裁决：是"远程 mrouteagent 内部切后端"，还是"本机直连各后端 CLI/API"。若 ADR 不写死，工程很可能交出"设置页能填 5 种后端，但只有 mrouteagent 真能跑"的半成品。
建议：ADR 明确"一台电脑 = 一个网络可达的 mrouteagent 节点；codex/claude/dsh/pi 是该节点内部可切的后端，控制与文件传输统一走 mrouteagent"（brief §8 的默认理解），并给出**可插拔适配器接口 + 至少 mrouteagent 一个完整实现**（brief P1 口径）；设置页把"后端类型"做成枚举但清楚标注哪些已可用，别让 UI 暗示未实现能力。

**R5（中高）· 工作目录映射、跨机标识与产物回执**
任务以 `cwd` 为工作目录，远程机上这个路径可能不存在或指向别的东西；任务/文件 ID 若两机各自生成，回传后可能撞号或无法溯源。
建议：①每台电脑可配"工作目录根/映射规则"，任务 cwd 按映射解析，未映射则明确失败而非悄悄用默认目录；②回执/文件 ID 以 computer_id 做命名空间，任务 meta（`tasks.meta`，`db.py:220`）记录 `computer_id`、`remote_task_id`、`hop`；③沿用 AgentScope 的 correlation-id 透传思路（§3.2），让一次跨机任务从本机到远端全程可追。

**R6（中高）· 状态机、双副本与失败口径**
Promptise（§3.1）警告：节点"失联但仍在跑"时重试/转移会造成双副本与重复副作用。brief §8 默认"不可用即明确失败、不自动回退本机"是对的，但要防"本机以为失败取消、远端其实还在跑并继续产生副作用"。
建议：①派活带幂等键，取消要能传到远端且远端确认；②本机是任务状态的唯一真相源，远端结果带 correlation id 回填；③超时/离线/令牌错误按 AC6 给可读原因、不死等、不误报成功、不污染本机状态；④"允许回退本机"若要做，必须是显式配置且默认关（brief §8），并在 ADR 写清双副本风险。

**R7（中）· agent 绑定粒度的语义与展示**
新 key 要进 `agents.py:64 ALL_KEYS`，但 `parse()`（:129）对未知 key 只记 note；绑定值若引用不存在的电脑，`agents.py` 拿不到 db，无法在解析期校验。ADR 0116 的"定义了就锁定、没定义走系统配置"语义必须保留，尤其"空值算不算定义"。
建议：①绑定字段建议命名 `computer`（字符串，空串=不绑定=本机），纳入来源标注；②目标不存在/未启用/离线时按 brief §8 明确失败（可观测），或在 API 保存层做校验；③四个 slot（chat/task/integration/assistant，`agents.py:34`）都要能解析出电脑；④团队点名（`tasks.py:63,133`）与群时间线（:188 起，speaker 显示约 :314）要显示执行电脑，前端 `team.js`/`Chat.vue` 同步。

**R8（中）· 迁移与单机零回归**
`db.py:535` 起的迁移模式可用，但历史上有"迁移引用不存在列导致旧库启动崩溃"的教训（记忆 #125）。
建议：`computers` 表 `CREATE TABLE IF NOT EXISTS`，**不做破坏性 ALTER**；零电脑时传输管理器不启动、所有既有路径零改动；AC8 必须跑关键后端测试集 + 前端测试与 build 全绿。

**R9（低中）· 工程与流程约束**
- 当前在 `feat/agent-display-name` 且有未提交改动；brief §11 要求**从 main 开新分支**——由工程师执行，本轮不建分支、不改实现代码、不代为提交/回退他人改动。
- Windows 侧编辑易把文件写成 CRLF；提交前按 `git show HEAD:file` 的行尾风格规范化（团队约定，记忆 #89）。
- 测试命令：`~/mrouteagent/venv/bin/python -m pytest tests -q`、`cd frontend && npm test`、`npm run build`；`desktop/tests` 单独跑（记忆 #99）。
- `stages/02~10` 仍是上一需求内容，后续成员须按本需求改写，别误以为已完成。

---

## 5. 测试与文档改动清单（供 PM/QA 直接引用，file:line 已核）

**建议新增测试**
- `tests/test_computers.py`：电脑 CRUD/迁移、测试连接在线/离线/令牌错、重复名拒绝、凭据 mask 不回显、电脑表升级不破坏旧库。
- `tests/test_computer_transport.py`（或合入上文件）：控制通道派活/状态/等待/取消、结果两段回传、跨机 hop 防环、自指拒绝、未带令牌拒绝、公网来源校验。
- `tests/test_computer_files.py`：文本 + 二进制往返内容一致、路径逃逸/symlink 拒绝、超大小拒绝、校验和不匹配拒绝、失败不留半截文件。
- 扩展 `tests/test_agents.py`（本轮基线 49 passed）：新 `computer` key 的解析/来源标注/锁定语义与四 slot 装配。
- 扩展 `tests/test_tasks.py` / `tests/test_task_agent.py` / `tests/test_team.py`：绑定电脑的对话/任务/团队点名落到指定电脑，未绑定仍本机，群时间线显示执行电脑。
- 前端：`frontend/tests/` 新增电脑设置页测试（表单、测试连接状态、mask），扩展 agent 表单测试（`agentForm.test.js`）与群渲染测试。
- 回归：AC8 零电脑跑既有关键集 + `npm test` + `npm run build`；QA 报告写实际命令与输出（brief AC9，记忆 #126 的测试硬门槛）。

**必须同步的文档**
- 新 ADR **0130**（当前最高 0129）：重点写第 8 节假设裁决、R1 防环、R2 凭据边界、R4 多后端语义、R6 失败口径、Consequences（公网暴露面、无自动回退的代价）。
- `GLOSSARY.md` / `CONTEXT.md`：按 brief §3 增补"电脑/电脑绑定/电脑传输"，不重定义既有"委派/调用方/通用 agent/智能体任务"等词。
- `docs/specs/`（PM to-spec）、`docs/design/ui-spec.md`（设计师，电脑设置页/agent 绑定字段/团队显示）、`docs/pm/plan-*` 与 `decision-log.md`、`stages/` 各阶段改写 `STATUS: DONE`。
- `README.md` / `README.zh-CN.md`：单机前提（:11）要补"可配远程电脑"的说明与公网安全警告。

**验收命令（已核可用）**
```
~/mrouteagent/venv/bin/python -m pytest tests -q          # 全量（本轮只实跑 test_agents.py：49 passed）
cd frontend && npm test                                    # 前端
cd frontend && npm run build                               # 必须过
~/mrouteagent/venv/bin/python -m pytest desktop/tests -q   # 单独跑，勿与 tests 混跑
```

---

## 6. 对下一步方案的具体建议

**需要 PM 先拍板 / 架构师在 ADR 定稿的 5 件事**（brief §8 的假设已有合理默认，建议采纳）：
1. **R4**：多后端 = "远程 mrouteagent 内部切后端"还是"直连各后端 CLI/API"？（推荐前者 + 可插拔适配器，P0 只完整实现 mrouteagent）
2. **R1**：电脑传输是否另定轻量协议（推荐独立端点 + JSON-RPC 消息形状 + hop/visited 防环，不复用 downstream 通道）？
3. **R2**：电脑凭据是否新增独立权限位（推荐是，禁复用管理员令牌，公网强制令牌 + 来源校验）？
4. **R6**：电脑不可用时是否允许回退本机（推荐否，失败可观测；若要可配则默认关）？
5. **R5**：远程工作目录如何映射、文件可传输集合如何界定（推荐按任务引用/白名单相对路径 + 目录逃逸拒绝）？

**方案落点（按依赖顺序，file:line 已核）**
1. `db.py`：新增 `computers` 表（`CREATE IF NOT EXISTS`，字段见 brief P0-1）+ `_migrate` 兼容；`tasks.meta` 增记 computer_id/remote_task_id/hop。
2. `api.py`：新增 `/api/computers` CRUD + `/test-connection` + 权限校验（独立 token 位/来源校验）+ mask 回显；中间件的写令牌规则保持。
3. 新模块（建议 `src/mrouteagent/computers.py` + `computer_transport.py`）：控制通道与文件通道，独立端点；防环/自指/大小校验/原子落盘。
4. `agents.py:64` 加 `computer` key、`parse` 校验与来源标注（:129-190 逐类校验处）；`tasks.py:528,777,133` 把电脑上下文贯穿 submit/_enqueue/team_dispatch，`on_trace`（:188 起）带出执行电脑。
5. 前端：`Settings.vue:26-39` sections + `i18n.js:6,733` 新标签；新 `ComputerSettings.vue`（参照 `SystemSettings.vue`）；`AgentEditor.vue`/`agentForm.js` 加绑定字段；`team.js`/`Chat.vue` 时间线显示执行电脑。
6. 测试与文档按 §5 清单执行；AC1–AC8 逐条可测，QA 出含实际命令与输出的 PASS 报告后再汇报（brief AC9/AC10、记忆 #126）。

**明确不建议**：把远程 mrouteagent 挂成 downstream MCP（R1）；复用管理员令牌或让读接口裸露在公网（R2）；把整个 `<data dir>`/cwd 无差别打包传输（R3）；在未裁决 R4 前宣称"支持五种后端"；自动把失败节点的工作迁到本机或别机（R6，竞品也明确不代做）；本轮引入 mTLS/SPIFFE/tus 等新依赖（列 P1/公网强化，brief §6 硬约束）。

---

## 7. 交付与交接

本轮只写 `docs/research/research-MRouteAgent.md` 与 `stages/01-research.md`（首行 STATUS: DONE），未建分支、未改实现代码、未提交 git。下一步按 brief §10 依次为：产品经理出方案与决策 → 架构师访谈定 ADR 0130 并更新术语 → PM to-spec → 设计师 UI 规格 → 工程师从 main 开新分支实现 → QA 拆票逐票验收 → 安全与对抗风控复核 → 架构复核 → PM 验收 → 助手汇报。
