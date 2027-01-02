# 需求说明：A2A 服务端、共享文件、API 接入收拢、令牌界面操作权限与归档 ADR 合入

项目代号：MRouteAgent
来源：NAS 归档 `nlagent-A2A-ADR-20261230.zip`（15 篇 ADR：新增 5 篇、修订 10 篇），经助手盘点后由老板要求「开新分支做完这批 ADR 的实现，全部实现测试好部署交付」
日期：2026-12-30
状态：需求成稿，口径待老板确认；实现范围以本 brief + 合入后 ADR + 架构师方案/拆票为准
参照基线：当前 HEAD `560d278`（分支 `feat/inspection-schedule`），`docs/adr` 最新编号 `0141`

---

## 1. 一句话目标与成功标准

**目标**：让别的 agent 能通过 A2A 1.0 调用本服务（通用 Agent + 显式发布的自定义 Agent），让用户能在面板预览/下载 agent 交付的文件并上传非图片文件，把外部入口收拢成一个「API 接入」开关与逐 agent 发布开关，并让令牌可以按「界面操作」收紧权限；同时把归档中另两条分支的改动抽屉读接口拆分与 dx 系列 Agent 改动一并落地。

**成功标准（可判定）**：
1. 归档 15 篇 ADR 按仓库编号映射合入 `docs/adr`，无重号、无同号异文、交叉引用与命名（`mrouteagent` / `MROUTEAGENT_*`）自洽；仓库原有 `0140/0141/0115/0122` 与 `0116` 的决定不丢失。
2. 8 块功能按本文验收标准逐条可测，测试全绿（`pytest tests`、`pytest desktop/tests`、`npm test`、`npm run build`），18730 容器端到端验证通过，部署 8730 交付。
3. 升级路径在真实旧库上验证：不扩大管理员明确关掉的外部入口、默认权限不改变已有令牌能做的事；出现风险时启动日志有可查证据。

---

## 2. 目标用户与使用场景

| 角色 | 场景 |
|---|---|
| 外部 agent（A2A 客户端） | 读名片/目录，发任务给通用 Agent 或已发布的自定义 Agent；轮询任务状态与结果；拿到的结果链接能预览/下载共享文件 |
| 老板 / 面板用户 | 在「Agents」页管理自定义 Agent、子智能体设置与任务、MCP 服务、A2A 逐个 agent 开关、A2A 对话与提示词预览；在对话里上传报告/表格、预览/下载模型生成的 HTML/Markdown/图片/PDF/音视频、复制链接分享 |
| 管理员 | 发一个令牌给外部程序并按需取消「界面操作」；填「对外地址」并点「验证」确认反向代理放行 |
| 本机维护者 | 用 `mrouteagent session-says --data-dir <数据目录>` 只读查看对话中人说的话；在改动抽屉里按需加载文件 diff；按 Agent YAML 层级管理几十个 Agent |
| 未装面板的接收者 | 打开分享的 `/shared/<share_id>/<path>` 链接，只读预览/下载，脚本在沙箱里运行但碰不到面板 |

---

## 3. 编号映射与文档合入口径（对齐架构师）

| 归档文件 | 仓库合入目标 | 处理方式 |
|---|---|---|
| 新增 0140 A2A 服务端 | `0142-...` | 新增，按终态（含 0142/0143/0144 修订块改写后正文） |
| 新增 0141 共享文件 | `0143-...` | 新增，含 `/shared/-/ping` 修订 |
| 新增 0142 API 接入三合一与 Agents 页 | `0144-...` | 新增，含 0143 修订 |
| 新增 0143 只看令牌/对外地址验证/A2A 开关与对话页 | `0145-...` | 新增 |
| 新增 0144 令牌界面操作权限 | `0146-...` | 新增 |
| 修订 0115 改动抽屉双栏与读接口拆分 | `0147-...` | **整篇新增**；仓库 0115《供应商多协议适配》保留不动 |
| 修订 0122 承载 dx 系列 Agent 的六处改动 | `0148-...` | **整篇新增**；仓库 0122《成员会话广播群上下文》保留不动 |
| 修订 0116 YAML Agent | 仓库现有 `0116` | **只合入 `a2a` 修订与交叉引用**，不整篇覆盖（仓库已有 12-11/12-12 委派、删 `prompt_file`、0127 显示名、大写名放宽；归档是旧基线） |
| 修订 0053/0057/0058/0061/0073/0091/0110 | 各自同名文件 | 合入修订块与指针，保留仓库既有正文 |

**交叉引用修正**：归档 0140「追加消息送进任务（ADR 0120）」→ 仓库 `0126`；归档 0140「0122 指 dx 系列」→ 仓库 `0148`；归档 0140/0141「0115 指改动抽屉」→ 仓库 `0147`；归档 0140「本分支还没有 0127 name key」删除（仓库 `0127` 与 `agents.py` 已实现 display name）；归档中的 `nlagent`/`NLAGENT_*` 按 ADR 0011 改 `mrouteagent`/`MROUTEAGENT_*`，ping 返回键改 `mrouteagent`。更早 ADR、specs、原型是当时的记录，不改。

---

## 4. 范围拆分（8 块）与可判定验收标准

优先级说明：P0 = 本轮必须交付，缺一不可；P1 = 本轮交付但允许在架构师拆票中排后；P2 = 明确留待后续或用户决策，本轮不做。票 00–13 与 8 块的对应见 `docs/specs/0142-a2a-shared-files.md` §9。

### 块 1｜P0｜A2A 服务端（归档 0140 → 仓库 0142，按 0143/0144 修订后终态）

**背景**：别的 agent 框架用 A2A 派活；现在只能走 MCP 工具集。智能体任务只用通用 Agent（ADR 0133），自定义 Agent 走对话会话，两条执行路径必须分开。

**做什么**：
- 主服务同进程集成，必装依赖 `a2a-sdk`；协议层用 SDK，任务状态以本服务任务表为唯一真源，不另存任务副本。
- 地址：`/a2a/agents/<名字>`（JSON-RPC + HTTP+JSON 两种绑定）、其下 `.well-known/agent-card.json`、根 `/.well-known/agent-card.json`（通用 Agent）、自加目录 `GET /a2a/agents`。名片带 `Cache-Control: public, max-age=60` 与 ETag。
- 开关与鉴权顺序：没有任何令牌勾「API 接入」时全部 A2A 地址 404（含名片与目录）；任务接口按无有效令牌 401 → 未勾 403 → agent 不存在/未发布 404，三种前置错误带 `UNAUTHENTICATED`/`A2A_NOT_ALLOWED`/`AGENT_NOT_FOUND`（HTTP+JSON 同 SDK 错误结构，JSON-RPC `-32000`、`id: null`）。名片与目录免令牌。协议版本取 `A2A-Version` 头或同名查询参数。
- 发布：通用 Agent 默认对外、设置 `a2a_main` 可关；自定义 Agent 仅系统目录且 YAML `a2a: true` 且定义无误者发布；项目 Agent 一律不发布；不看 `internal`/`parent`；名片 `name` 用显示名（ADR 0127），`skills` 取 YAML `skills`（缺省列 Agent 自己一项）。
- 执行：通用 Agent → `submit`（不带 `agent`），`contextId` 只归组；自定义 Agent → 绑定 Agent 的对话会话里一轮，同令牌+同 Agent+同 `contextId` 复现上文；固定关 7 项（项目 MCP/Skills/说明文件、图片、定时任务含 `exec_run_then`、记忆默认关、任务工具需 `subagents: true` 且 submit_tasks 无 `agent` 参数）；`subagents: true` 时 `send_message` 只发本会话派出的任务。外来 `/技能名` 不点名技能。模型每轮按 YAML `model` 核对（`pin` 找不到/停用退回对话设置并记过程说明；`auto: random` 建会话抽一次钉死）。这些轮次不算「上次使用的模型」和沟通次数，用量照常统计。
- 状态映射与错误：排队/运行→SUBMITTED/WORKING，成功→COMPLETED，超限有结论→COMPLETED（`metadata.partial=true`+`reason`），失败/超限无结论→FAILED，已取消→CANCELED；结论放产出物并同文本放 `status.message`；失败原因仅 `status.message` 首行≤300字且去网址；不产生 INPUT_REQUIRED、不返回 `history`。**已结束任务不重新打开**（带 `taskId` 均拒绝）。任务 id = 回执；重复 `messageId` 幂等返回首次任务。
- 阻塞等待上限 120s（**有意偏离 A2A 规范 3.2.2**），超时返回当时未结束任务；`returnImmediately=true` 不等；停服务时在等请求立即拿到当时状态。
- 工作目录不接受调用方传入；通用 Agent `<数据目录>/a2a/<令牌名>-<令牌编号>/`，自定义 Agent 其下 `<agent 名>/<contextId>-<摘要>/`；非法字符换 `_`、按字节截短、避开 Windows 保留名；不进「最近用过的目录」。
- 面板对这些 `source='chat'`、`caller` 以 `a2a:` 开头的会话只读受限：写操作（发消息/插队/压缩/改名/标记/换模型/换 Agent/改开关/refresh/定时任务新建修改/改动抽屉保存撤销丢弃）回 409；允许取消任务、撤回排队消息、终止后台 shell、停用删除定时任务、删会话/恢复/彻底删除。它们不进对话页列表，通用 Agent 的 A2A 任务是普通智能体任务（`source='a2a'`），在「子智能体任务」页签。

**明确不做（第一期）**：流式（SendStreamingMessage、SubscribeToTask）、推送通知、扩展名片、文件与数据段、A2A 0.3 兼容、本服务作为 A2A 客户端调用别的 agent；第二监听端口（`--a2a-port`/`--a2a-host` 报错退出，`MROUTEAGENT_A2A_PORT`/`MROUTEAGENT_A2A_HOST` 告警后照常启动）；`a2a_cwd` 设置。

**验收标准（操作 → 预期结果，票 02/03）**：
- A1：全新库、无令牌勾「API 接入」时 `GET /.well-known/agent-card.json`、`GET /a2a/agents`、`POST /a2a/agents/main` 均返回 404。
- A2：管理员创建并勾选 `api` 的令牌后，`GET /a2a/agents` 与名片匿名 200；无令牌 `POST /a2a/…` 401 且错误码 `UNAUTHENTICATED`；未勾 `api` 有效令牌 403 `A2A_NOT_ALLOWED`；不存在/未发布 agent 404 `AGENT_NOT_FOUND`；缺 `A2A-Version: 1.0` 返回版本不支持。
- A3：向 `main` 发一条消息得到 `SUBMITTED/WORKING` 并映射到本服务智能体任务（无 agent 参数），轮询到 COMPLETED 时 `status.message` 与产出物文本一致；发带已结束 `taskId` 的消息返回不支持的操作。
- A4：给 YAML 写 `a2a: true` 的系统 Agent 发同 `contextId` 两条消息，第二轮能引用第一轮上文；该项目 MCP/Skills/图片/定时任务/记忆均不可用，未写 `subagents: true` 时 `submit_tasks` 不可用；写 `subagents: true` 时派出的任务由通用 Agent 执行。
- A5：令牌甲创建的任务用令牌乙的 A2A 接口查询返回「任务不存在」；进回收站的任务同样查不到。
- A6：`a2a_main=false` 后根名片、`/a2a/agents/main/…` 全 404，目录不列 `main`，但 `GET /a2a/agents` 仍返回 200（全关时为空列表）。
- A7：面板对 A2A 会话执行发消息/改名/改开关/改动抽屉保存等返回 409；取消任务、撤回排队消息、删除会话成功。
- A8：调用方传工作目录被忽略，实际目录按令牌规则生成；启动传 `--a2a-port 12345` 报错退出并说明，传环境变量仅告警不阻断启动。

**依赖**：`a2a-sdk` 可安装（@ops-engineer 核实）；块 3 的 `api` 令牌列与 `a2a_main` 设置；块 8 的 `0116` `a2a` key；块 7 的 `MROUTEAGENT_*` 环境变量口径。

### 块 2｜P0｜共享文件（归档 0141 → 仓库 0143）

**背景**：模型生成的报告/HTML/表格用户在面板里既看不到也下载不了，对话里也无法上传非图片文件。

**做什么**：
- 每会话共享目录 `<数据目录>/shared/<会话 id>/`，随机 32 位 hex `share_id` 存会话（旧会话首次用到时补），允许子目录；无总开关、首次用到时建；只有人说话的对话可上传（含面板），智能体任务/接入/A2A 对话上传与发消息带 `shared_files` 回 409。
- `GET/HEAD /shared/<share_id>/<相对路径>`（`?download=1`、`?raw=1`），其余方法 405，不验令牌、不列目录、不跟随符号链接、路径含 `.` 开头段或冒号段不提供、解析越界 404、支持单段 Range；`/shared/-/ping` 固定地址返回本进程启动随机标识（键 `mrouteagent`），在查 `share_id` 之前回答。
- 每个 `/shared/` 响应都带 `Content-Security-Policy: sandbox`（`allow-scripts allow-forms allow-popups allow-downloads`，**不放开 allow-same-origin**）、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、`X-Robots-Tag: noindex`、不缓存、允许任意来源读取。纯文本/代码/JSON 被当页面打开时（按 `Sec-Fetch-Dest`，http 局域网上按 `Accept` 含 `text/html`）返回自带深浅配色的 `<pre>` 页面；超 2MB 或 `?raw=1`/`?download=1` 原样给。Markdown 页面内联渲染脚本与原文，超 5MB 或非文本退回原文。
- 模型侧不加工具，靠提示词占位符 `{shared}`（按轮渲染、不进快照；存过的提示词/自定义 Agent 提示词缺它时自动补在 `{scratch}` 后）与命令环境变量 `MROUTEAGENT_SHARED_DIR`（无上级任务的轮次才有）。
- 回复定稿时识别一次共享目录中完整相对路径（含扩展名，行内代码认、代码块/URL/引用式链接定义/HTML 属性/JSON 整段/已有链接文字不认；中文字紧贴不认，`report.html.bak` 不算；同名多子目录时只写文件名不认；最多看 20000 项，识别在线程里做），记入任务 `shared_files`（重新打开清空、结束时重认、补结论再认）。前后端共用 `tests/shared_refs.json`。
- 有前端的读接口原文输出并给 `share_id` 与本轮 `shared_files`/`uploads`，前端拼链接；无前端出口（`shared_links=1`、MCP/A2A 结果总是替换）原地换成 `[文件名](完整地址)`（Markdown 已有链接只换目标、保留 `#片段`），存下来的原文不变；主机部分 `public_url` 优先，其次当前请求地址，两者都无则保持原文。没有有效令牌时不给 `share_id`，`shared_links=1` 不起作用。
- 上传复用输入框入口（按钮/粘贴/拖入）：**图片分流按会话图片开关**（2026-12-30 产品+架构定稿，取代「一律附件」的早期实现）：图片开关**开**→图片按 ADR 0053 作附件（规则不变）；图片开关**关**→图片（非 SVG/HEIC）与其它文件一样进共享目录作共享文件，并给纯提示「图片开关关着，按共享文件发送（模型可用路径读取）」，取代旧 `/api/files` 文件引用、不因 vision 关而拒发；**SVG/HEIC 一律按 ADR 0053 提示不支持**，不转共享文件。其他进共享目录，重名自动 `-1.ext`/`-2.ext`，上限 `shared_upload_max_mb`（1～10240，默认 50MB，边收边计数超限立即 413），需写令牌；上传后 `<uploaded_files>` 附在消息后给模型路径/大小/磁盘位置，不把内容放进上下文；上传后点 × 仅不随消息发出，文件留存。带文件消息必须有文字，`/compact` 不能带文件。
- 生命周期跟会话：回收站中一律 404、恢复后可用；硬删或定时清理删共享目录，留痕归档不留文件。

**明确不做**：共享文件总开关、逐个收回的管理列表、目录打包下载、上传期限、给模型加「展示文件」工具、图片转为共享文件、PDF 免沙箱（**留待用户决定**）。

**验收标准（票 04/05/11）**：
- B1：对话中上传 `report.xlsx` → 进 `<数据目录>/shared/<会话 id>/` 并在模型消息里出现 `<uploaded_files>`（含相对路径、大小、磁盘位置）；上传 51MB 文件返回 413；重复上传同名文件得到 `report-1.xlsx`。
- B2：模型在回复中写 `` `report.html` `` 且文件在共享目录 → 前端显示可点预览链接；`GET /shared/<share_id>/report.html` 匿名 200 且带全套 5 个响应头；`?download=1` 带附件头；`?raw=1` 给原文；`GET /shared/<share_id>/` 与 `POST /shared/...` 分别 404/405。
- B3：符号链接指向共享目录外、`../` 越界、`.hidden` 段、含冒号段 → 均 404；`GET /shared/-/ping` 匿名 200，返回 `{"mrouteagent":"<启动随机串>"}`。
- B4：回复定稿后删除 `report.html`，旧回复链接仍显示、点开提示不存在；回复后才生成的同名文件不会让旧回复变成链接；`report.html.bak` 不当作 `report.html`。
- B5：带 `shared_links=1` 读同一会话，回复中文件名原地变成 `[report.html](<public_url 或请求地址>/shared/<share_id>/report.html)` 且数据库原文不变；无有效令牌时 `share_id` 为空串、链接不替换。
- B6：HTML 在预览层与浏览器新标签页打开均能运行脚本、加载 `assets/chart.png`，但脚本调用面板接口被 CSP 阻止（无法携带同源 Cookie/登录态）；纯文本被当页面打开时显示自带配色的 `<pre>`，作为样式表或 `?raw=1` 时按原类型返回。
- B7：会话进回收站后共享链接 404，恢复后 200；硬删会话或定时清理后共享目录被删。

**风险与待定**：PDF 在 CSP `sandbox` 下 Chrome/Edge 很可能不显示——**本轮默认全部响应带沙箱、PDF 在预览层只给「新标签页打开」「下载」与说明**；是否对 PDF 免沙箱需老板另定（选项与代价见 §7）。

**依赖**：块 3 的 `public_url`、块 7 的 `MROUTEAGENT_SHARED_DIR`、块 8 的 `0110` `{shared}` 与 `0115` 共享文件指针。

### 块 3｜P0｜API 接入收拢、对外地址验证、「Agents」页与 A2A 逐 agent 开关（归档 0142/0143 → 仓库 0144/0145）

**背景**：接入、值守 webhook、A2A 三个入口各有令牌勾选项与系统开关，对外地址也拆成两份，面板设置分散。

**做什么**：
- 令牌三勾选（`external`/`webhook`/`a2a`）合成 `api`；`api = external OR webhook OR a2a` 一次性迁移（加列与合并在一个事务，标记防重入），旧列留库不读写。新/改令牌接口仍收旧名按「或」并入 `api`（同时给 `api` 以 `api` 为准；只给旧名且全 false 时 `api=false`），响应只有 `api`。
- **没有 `api_enabled` 总开关**：现查 `SELECT 1 FROM tokens WHERE api LIMIT 1`，不缓存；`/api/meta` 保留 `api_enabled` 字段为算出的值；写 `api_enabled`/`a2a_cwd`/`integration_enabled`/`a2a_enabled`/`shared_public_url`/`a2a_public_url` 到设置接口回 400 并写明现在怎么办。升级前 `api_enabled` 关着但有令牌勾 `api` 的，去掉勾并记警告日志（列令牌名），写标记 `api_switch_retired` 只做一次。值守仍保留 `assistant_enabled` 总开关，webhook 需要「它开着 + 令牌勾 `api`」。没有任何令牌勾 `api` 时三入口 404、顶栏不显示「接入」页、值守不主动外发；已连着的接入事件流每次发送前重查令牌，取消或删除即断开。
- 对外地址统一为 `public_url`（仅管理员可改，严格校验 http(s)+主机名+可选端口/路径前缀，拒凭据/查询串/引号/反斜杠/括号/空白/控制/不可见字符）；升级取 `shared_public_url` 再 `a2a_public_url`，不同或格式不合规记日志；地址旁「保存」只提交该项，页底保存仅在改动时带上。
- 「验证」：`POST /api/settings/public-url/verify`（仅管理员），验输入框当前值（可先验再存）；服务端同时取 `<public_url>/shared/-/ping` 与（有令牌勾 `api` 时）`<public_url>/.well-known/agent-card.json`，不跟随重定向、不走代理、`SSL_CERT_FILE` 生效、每项最多 5 秒、最多 64KiB、不收压缩；原因代码 `timeout`/`certificate`/`tls`/`dns`/`connect`/`not_http`/`redirect`/`status`/`not_mrouteagent`（归档原名 `not_nlagent`）/ `other_instance` 及名片 `not_card`/`card_address`/`card_unsaved`；验哪张名片=通用 Agent 开时根名片，否则第一个已发布自定义 Agent，全关则 `card: null`；结果不存，页面写明「从服务所在机器验，别的机器还受网络/防火墙影响」。
- `a2a_cwd` 取消：升级时记警告（原目录与现规则），原目录文件不动，已有 A2A 自定义 Agent 会话保留建会话时目录；写该键 400。
- A2A 设置页逐 agent 开关：`GET /api/a2a/agents`（`name`/`main`/`a2a`/`description`/`icon`/`status`/`problems`/`card_url`，上限 100）；通用 Agent 走 `PUT /api/settings` 的 `a2a_main`（默认开、管理员专属、关时根名片与 main 接口 404）；自定义 Agent 走 `PUT /api/agents/system/{name}` 仅 `{"a2a": true|false}` 原位改 YAML（保留其它内容/注释/顺序/换行符，写前核对解析结果除 `a2a` 外不变，定义有误 400），与 Agent 编辑器同一开关；项目 Agent 不列。
- 「Agents」页六页签：`custom`（`#/settings/agents`）、`subagents`（`#/settings/task`）、`tasks` 与 `tasks/<回执>`（`#/tasks`）、`mcp`（`#/mcp`）、`a2a`（`#/settings/a2a`）、`a2a-sessions`；旧地址自动跳转，`#/agents/servers` 跳回 `#/settings/mcp`；「MCP 设置」（本服务接了哪些服务器）仍留系统设置 `#/settings/mcp` 排在「SKILL 设置」前。顶栏显示名中文「智能体」、英文 Agents，紧挨在「模型设置」前（2027-01-02 校正：对话 / 接入* / 值守* / 记忆 / 统计 / 智能体 / 模型设置 / 系统设置）。
- 「A2A 对话」页签：`GET /api/a2a/sessions`（每行多 `context_id`）、`GET /api/a2a/prompt-preview?session=<id>` / `?agent=<名字>`（返回 `system_prompt`/`tools`/`tool_groups`/`variables`/`tokens`；`?agent=main` 走 `preview_task`、来源 `a2a`、不看 `a2a_main`），页面顶部可按 agent 看预览，预览不出现共享 id；通用 Agent 任务不在此列表，附「子智能体任务」链接。「A2A 设置」页顶加「接口地址与用法」（目录/名片/接口地址可点开复制、四步用法、两段调用示例）。
- 术语：中文界面「主 agent」改「通用 Agent」，英文 general agent，界面/终端/报错/说明/注释同步；保留名 `main` 与代码名不变；**给模型看的文字暂写 main agent**。

**明确不做**：`api_enabled` 总开关（含 `GET /api/settings` 返回它）、`a2a_cwd`、第二监听、按入口单独关某一通道（值守总开关除外）。

**验收标准（票 01/03/09/10/12）**：
- C1：旧库 `api_enabled=0` 且某令牌 `external=1` → 升级后该令牌 `api=0`、启动日志列出令牌名；重复启动不再重复处理；`PUT /api/settings {"api_enabled":true}` 回 400；`GET /api/meta` 的 `api_enabled` 随令牌勾选实时变化。
- C2：旧库 `api_enabled=1` 且 `external=1, webhook=0` → 升级后 `api=1`，接入/webhook（需值守开关）/A2A 三入口均可用；新建令牌只传 `{"webhook":true}` 得到 `api=true`，响应不含 `webhook`；全传 false 时 `api=false`。
- C3：`public_url` 填代理地址后点「验证」，代理放行 `/shared/` 与名片时显示「验证有效」；代理只放行 `/shared/` 时 ping 通过、名片单独报原因；填不可达地址报 `connect`/`timeout`；未保存也能验；管理员以外令牌改 `public_url` 被拒。
- C4：`PUT /api/agents/system/<name> {"a2a":true}` 后 YAML 仅 `a2a` 值变化、注释与换行符不变；在 Agent 编辑器拨关后 `GET /api/a2a/agents` 同步；拨 `a2a_main=false` 后根名片 404、目录不列 main；全关时目录 200 `[]`。
- C5：在面板依次访问六页签与全部旧地址（`/#/settings/agents`、`/#/settings/task`、`/#/tasks`、`/#/mcp`、`/#/settings/a2a`、`/#/agents/servers`）→ 到达对应新页签或 `#/settings/mcp`；顶栏中文显示「智能体」、英文 Agents，位于「模型设置」前；「A2A 对话」行能打开只读查看与提示词预览，预览无共享 id。
- C6：任意中文界面文本（面板/终端/报错/说明）不出现「主 agent」；传给模型的文字仍写 main agent。

**依赖**：块 1、块 2、块 4（管理员令牌仍含 `panel`）。

### 块 4｜P0｜令牌「界面操作」权限（归档 0144 → 仓库 0146）

**背景**：`panel` 未区分时，一个只为 A2A 发出的令牌拿去登录面板即可新建对话、改设置、删会话；对个人是多给权限，对共享给一个组等于交出整机操作权。

**做什么**：
- `tokens` 加 `panel` 列，默认 true；新建令牌默认勾、升级已有令牌一律补上（不改变任何令牌现有能力）；列表里排在「管理员」前；只有管理员令牌能改。
- **电脑专用令牌例外（安全复核补充，已写入 ADR 0146）**：只勾 `computer`（`computer=1` 且 `admin/external/webhook/terminal` 全 0）的旧令牌升级时 `panel=0`，新建时只给 `computer`、未给 `panel` 且无 `api/admin/terminal` 的令牌 `panel=0`——保持 ADR 0130 的 computer-only 隔离，不改变既有能力。
- 无 `panel`：`POST /api/auth/check` 403 且登录框说明「这个令牌只用于 API 接入」；`/api` 写方法 403；网页终端连不上；要令牌才给的读内容（会话 `share_id`、改动抽屉完整文件内容）不给。接入接口、值守 webhook（仍看 `api`+值守总开关）、A2A（看 `api`）、MCP（任何有效令牌）照常。
- 管理员令牌必含 `panel`：勾管理员一并勾 `panel`，取消 `panel` 而仍是管理员回 400；取消 `panel` 连带取消 `terminal` 并立即断开已连终端；无 `panel` 时勾 `terminal`/`admin` 回 400（需先勾 `panel`）。「最后一个管理员不能取消」保证不变。
- 用无 `panel` 令牌登录过的浏览器下次打开回到登录框并清掉存着的令牌。

**明确不做**：`panel` 与 `api` 互斥；把 MCP 并进 `panel` 收紧；默认不给新建令牌 `panel`。

**验收标准（票 00/01/12）**：
- D1：新建令牌默认 `panel=true`（只勾 `computer` 的新建例外为 `panel=false`）；升级前所有旧令牌升级后 `panel=true`，但旧 computer-only 令牌例外为 `panel=0`，且仍只能访问 `/api/computer/*`。
- D2：管理员取消某令牌 `panel` 后，用该令牌 `POST /api/auth/check` 403 且前端提示指定文案，`POST /api/sessions` 等 `/api` 写操作 403；带该令牌调 `/api/integrations/messages`、A2A 任务接口、MCP 照常成功；带该令牌读会话不给 `share_id`，改动抽屉不给全文。
- D3：管理员令牌取消 `panel` 回 400；取消 `panel` 时 `terminal` 自动取消且已连终端断开；无 `panel` 令牌勾 `admin` 或 `terminal` 回 400。

**依赖**：块 3 的 `api` 列与令牌接口合并。

### 块 5｜P0｜改动抽屉读接口拆分（归档 0115 → 仓库 0147）

**背景**：当前仓库 `src/mrouteagent/api.py:1551` 的 `GET /sessions/{id}/changes` 与 `:1596` 的 `GET /sessions/{id}/git-changes`，前端 `ChangesDrawer.vue:105/:196` 按旧路由调用；旧接口整包返回所有 diff，约 100 项改动时一次约 1.3s/近 1MB，切换会话易把浏览器连接池占满并拖慢删会话。

**做什么**：删除合并接口 `GET /sessions/{id}/changes`，拆成 `GET /sessions/{id}/changes/session`（文件、改动记录、状态、shell 候选）、`GET /sessions/{id}/changes/repository`（是否 Git 仓库、Git 报错原话、文件清单与改动块数，不带 diff；同仓库根同刻 2 秒内复用，带 `refresh=1` 重算）、`GET /sessions/{id}/changes/repository/diff?path=`（单文件 diff，选中才取）；写接口（`content`/`apply`/`revert`/`discard`）不变。抽屉只在展开时取、折叠时标过期；历史回放期间不请求、回放完取一次、运行中文件类工具结果后等 2 秒合并刷新；每种请求同一时刻最多一个在途一个待发，切换会话中止在途；删会话判断同仓库其它会话时按工作目录去重放线程算。加上归档 0115 的悬浮覆盖、窄屏铺满、异常 worktree 自救（`--git-dir`/`--work-tree`、`git status` 30s 时限）与行号口径。

**验收标准（票 06）**：
- E1：`GET /sessions/{id}/changes` 返回 404（删除）；`/changes/session`、`/changes/repository`、`/changes/repository/diff?path=a.py` 分别只返回会话改动、仓库文件清单（无完整 diff）、单文件 diff。
- E2：同一仓库根 2 秒内两次请求 `/changes/repository` 只触发一次 `git status`+`git diff HEAD` 计算；带 `refresh=1` 重算。
- E3：抽屉折叠期间 0 次请求；展开后两张清单各取一次、单文件 diff 仅在选中文件时取；运行中收到写文件工具结果后 2 秒内合并为一次刷新；切会话中止在途请求。
- E4：在另一环境建的损坏 worktree（`.git` 指向不存在的 gitdir）打开仓库改动页签时照常显示并写出 Git 报错原话，不隐藏页签；可自救的 worktree 通过显式 `--git-dir`/`--work-tree` 查看/编辑/丢弃。

**依赖**：前端与后端须同版本发布（合并接口删除）。

### 块 6｜P1｜dx 系列 Agent 六处改动与两补充（归档 0122 → 仓库 0148）

**背景**：另一套 Agent 定义（主 Agent + 只读辅助角色 + 各自脚本）在本服务上表达不了或行为不对；系统 Agent 达 49 个后平铺下拉不可用。

**做什么**：
1. `mcp` 名单不滤本服务自己的任务工具 `mcp__mrouteagent__*`；装不装仍看子智能体开关与「只有顶层有」，`tools_allow`/`tools_deny` 照常生效。
2. 任务模式两段格式可被角色提示词或任务书覆盖，否则仍 `Conclusion`/`Evidence`；`submit_tasks` 工具说明同步；面板已存 `mode_prompt_task` 不自动更新。
3. 命令注入 `MROUTEAGENT_SESSION_ID`/`MROUTEAGENT_TASK_ID`/`MROUTEAGENT_AGENT`（主 agent 空串）/`MROUTEAGENT_MODEL`（`供应商/模型`）/`MROUTEAGENT_SLOT`（`chat`/`task`/`integration`/`assistant`），取不到为空串，另给 `MROUTEAGENT_DATA_DIR`；PATH 找不到 `mrouteagent` 时补其所在目录到末尾；无上级任务的轮次另给 `MROUTEAGENT_SHARED_DIR`。
4. `internal: true` 的 Agent 不进 `@` 列表、各处选择框与给模型的可派清单，但 Agent 设置页照常管理并标「辅助」，按名字仍能选能派；列表上限 100。
5. `grep` 仅当本轮选中 Agent 在 `tools_allow` 字面写了 `grep` 才提供（通配符不算），不属于修改执行组，`tools_deny` 写了照样去掉；默认提示词中「没有内容搜索工具，用 shell 里的 grep」在渲染时替换为「用 grep 工具」，不含该原文的在末尾补一句，不进存下的提示词版本。主 agent 仍按 ADR 0018 不给 `grep`。
6. `mrouteagent session-says --data-dir <数据目录>` 只读打印对话里人说过的话（直接只读打开数据库、无 HTTP 接口，输出格式由票 07 在 `--help` 写明并钉入测试），`source` 为 `panel`（消息接口 `caller='panel'` 且带 `Origin`，为此在这样的轮次记 `meta.via='panel'`）/`tui`/`api`/`sentinel_page`/`integration:<来源>`；定时任务、回送、值守 webhook 与巡检、压缩、智能体任务均不算；数据目录依次 `--data-dir`、`MROUTEAGENT_DATA_DIR`、默认目录。
- 补充一：换 Agent 后第一轮就用新提示词——`PUT /api/sessions/{id}` 名字变了标过期（主→主不标）；`assistant_agent`、`integration_agent` 名字变了同步并标过期；以旧 Agent 身份压缩完再核对当前所选，已是主 agent 则重新标过期；换回主 agent 不改会话模型。
- 补充二：YAML 加 `parent`（只影响显示，层数不限，无效/自指/成环降级为一级并提示，同名遮盖按生效者）；`GET /api/agents` 带 `parent` 按树先序排（项目一级在前、系统在后、同级按名字）；`internal` 有上级即在 `@`/选择框/终端中其上级下带「辅助」标记可选，给模型的清单仍不含；列表默认收起、展开状态页面内共用、当前选中之上级自动展开、自绘可搜索下拉；`@` 命中项平铺显示「父 ›」；终端不收起只缩进。同时改新建对话框（标题独立行、Agent 与模型并排、开关一行三个、完整配置收进可展开行、720 高无滚动条）与输入区按钮行不换行。

**明确不做**：任务里再派一层、Agent 自己开顶层会话、让模型切换会话 Agent、命令拒绝名单、给所有轮次或通配符提供 `grep`、面板消息签名。

**验收标准（票 07/08/12）**：
- F1：YAML 写 `mcp: []`、`subagents: true` 的 Agent 仍能调用 `submit_tasks`；`tools_allow: [grep]` 的 Agent 有 `grep` 工具且提示词渲染为「用 grep 工具」，`tools_allow: ['*']` 与主 agent 均没有 `grep`。
- F2：一轮命令的环境变量含上述 6 个 `MROUTEAGENT_*`（无上级任务时含 `MROUTEAGENT_SHARED_DIR`），值与当前会话/任务/Agent/模型/slot/数据目录一致。
- F3：`internal: true` 且无 `parent` 的 Agent 不出现在 `@` 与给模型的清单；写了有效 `parent` 后出现在其上级下、带「辅助」标记，且给模型的清单仍不含；`GET /api/agents` 返回 `parent` 与树先序顺序；成环/自指/指向不存在降级为一级且不影响使用。
- F4：面板浏览器发消息后 `mrouteagent session-says --data-dir <临时数据目录>` 打印该消息；定时器/回送/压缩/智能体任务消息不打印；`source` 列值符合口径。
- F5：选中 Agent 后换回主 agent，下一轮系统提示词是主 agent 的而非旧 Agent 的；`assistant_agent`/`integration_agent` 改名同步并标过期；新建对话框 720 高无滚动条，输入区按钮行不换行。

**依赖**：块 2 的 `MROUTEAGENT_SHARED_DIR`；`0116` 现有仓库版本的委派/显示名实现。

### 块 7｜P1｜0116 只合入 `a2a` key 修订

**做什么**：仓库现有 `docs/adr/0116-用YAML定义可替换主agent的Agent.md` 保留新版正文（委派、删 `prompt_file`、2026-12-21 砍任务位置、2026-12-25 名字可含大写），仅合入归档 2026-12-29 的 `a2a` key 修订与指向仓库 0142 的引用；代码 `src/mrouteagent/agents.py` 增加 `a2a` 布尔 key 校验与读取，不改既有 `prompt_file` 拒收、大小写放宽、`subagents` 委派行为。

**验收标准（票 03）**：G1：YAML 写 `a2a: true` 可通过校验并被 `GET /api/agents` / 详情接口读出；写非布尔值按定义有误处理；`prompt_file` 仍拒收，名字大小写放宽与 `subagents` 委派不变。

### 块 8｜P1｜其余 7 篇修订块合入（0053/0057/0058/0061/0073/0091/0110）

**做什么**：把共享文件指向（0053 输入框收非图片、0091 生成产物由模型放进共享目录、0110 `{shared}` 按轮渲染不进快照）、A2A/API 接入修订指针（0057 三修订块、0058 开关移出与设置页迁移、0061 `api`/`panel` 合并与管理员专属 `public_url`、0073 `webhook` 并入 `api` 且保留值守总开关与 `in_window` 说明）合入对应 ADR；正文其余部分保留仓库现有内容。

**验收标准（票 02–12 与最终审查）**：H1：7 篇 ADR 均含对应修订块，交叉引用指向仓库实际编号（0142–0148），无 `nlagent` 旧名残留；`{shared}` 不进系统提示词快照、快照按 ADR 0110 重建时自动带引导。

---

## 5. 不做项总表（本轮范围边界）

| 不做 | 来源 |
|---|---|
| A2A 流式、推送通知、扩展名片、文件与数据段、本服务作 A2A 客户端 | 0140 第一期不做 |
| 本服务 A2A 服务端只做 1.0；A2A 0.3.0 仅作为「远程 A2A 自定义 Agent」的出站客户端协议支持（ADR 0149） | 0140 / 0149 |
| 电脑设置新增 A2A 后端（老板 2026-12-30 撤回该设定） | 0149 §5 |
| 第二监听端口、`a2a_cwd`、`api_enabled` 总开关 | 0142/0143 |
| 共享文件总开关、逐个收回列表、目录打包、上传期限、模型展示文件工具、图片转共享文件 | 0141 |
| PDF 免沙箱（默认都带沙箱） | 0141 留待用户定 |
| `panel` 与 `api` 互斥、MCP 并入 `panel` | 0144 |
| 给模型看的文字改「通用 Agent」（暂写 main agent） | 0145 §7 |
| 任务再派一层、Agent 自开顶层会话、模型切会话 Agent、命令拒绝名单、通配符带出 `grep`、面板消息签名 | 0148 |
| 整篇覆盖仓库 `0116`、覆盖仓库 `0115`/`0122`、改动更早 ADR/specs/原型记录 | 编号与引用冲突处理口径 |

---

## 5A. 追加需求：远程 A2A 自定义 Agent 与添加电脑弹窗 bug（2026-12-30，ADR 0149）

**背景与口径变更**：老板先在电脑设置提出「新增 A2A-0.3.0 / A2A-1.0 两种后端」，随后明确撤销该设定，改为在「自定义 Agent」里新增一种**远程 A2A Agent**（本地仍是 YAML 配置文件，远程按 A2A 0.3.0 / 1.0 协议调用）。同时保留「添加电脑弹窗输入有效 mrouteagent 地址后不能选 mrouteagent」的 bug 修复。

**做什么（详见 `docs/adr/0149-远程A2A自定义Agent.md`、`docs/specs/0149-remote-a2a-agent.md`、票 14–16）**：
- 新表 `remote_agents`：名称（与本地 YAML 同名互斥，项目 YAML 可遮盖）、显示名、图标、说明、URL、协议 `0.3.0`/`1.0`、可选令牌（明文存库、永不回显）；`GET/POST /api/agents/remote`、`PUT/DELETE /api/agents/remote/{name}`、`POST /api/agents/remote/probe`（取名片校验版本）；`GET /api/agents` 合并本地与远程（`source: "remote"`、协议徽标）。
- 可用位置：对话、agent 团队、接入、值守；**不可用于智能体任务**（ADR 0133）、不参与 A2A 对外发布、层级树、提示词预览/raw/编辑器。
- 轮次执行：`TaskManager._run_one` 分流到 `remote_agent.py`；纯文字进、纯文字出，`contextId` = 本地会话 id、`messageId` 每轮新随机；不调本地模型/不记用量/不动会话模型；状态映射、超时、取消（尽力 `cancel_task`）、不自动重试；远程会话拒附件/共享文件/`/compact`/追加消息。
- 协议 0.3.0 与 1.0 显式配置并与名片声明校验，不自动升降级；`a2a-sdk==1.4.1` 兼容层支持两种；`trust_env=True` 尊重进程代理环境变量（与 LLM 一致），不跟随重定向、超时、名片 ≤256KiB。
- 界面：自定义 Agent 列表混排+协议徽标、添加/编辑/测试连接弹窗、选择器与远程会话禁用项；**电脑设置不加任何 A2A 后端**。
- 添加电脑弹窗 bug（票 16）：复现定位 → 修复 → 回归测试 + 18730 实测证据。

**明确不做**（本追加块）：本服务 A2A 服务端 0.3 兼容、远程 Agent 用于智能体任务/委派/对外发布、流式/文件段/推送、远程 Agent 的 `parent`/`internal`/本地装配键、电脑后端 A2A 类型。

**验收标准（R1–R8，票 14–16）**：
- R1：创建远程 Agent 后 `GET /api/agents` 出现 `source=remote` 项且任何响应无 `token`；与系统 YAML 同名 400；同名项目 YAML 存在时远程项标 `shadowed`。
- R2：`probe` 对 1.0 名片通过，0.3.0 配 1.0 名片报 `protocol_mismatch`，连不上/超时/非 JSON/重定向报对应 reason。
- R3：对话选远程 Agent 发消息 → 远端收到 `contextId = 会话 id` 的文本；回复写回会话与任务；第二轮 `contextId` 相同、`messageId` 不同。
- R4：0.3.0 走 `message/send`/`tasks/get` 且带 `A2A-Version: 0.3`；1.0 走 `SendMessage`/`GetTask`。
- R5：远端 FAILED / 取消 / 超时映射为本地 `failed`/`canceled`/`over_limit`，本地取消向远端发 `cancel_task`，不自动重试。
- R6：远程会话带图片/共享文件/`/compact` 被拒，`send_message` 追加远程轮 409；切回本地后模型恢复、会话模型字段未变。
- R7：远程 Agent 不出现在 `/api/a2a/agents`、名片或委派清单；智能体任务仍只用通用 Agent。
- R8：`/api/computer-backends` 与 `/api/computer/hello` 的 `backends` 不含任何 A2A 值；添加电脑弹窗 bug 在 18730 实测选得到 `mrouteagent`。

## 6. 依赖与实施顺序（建议，最终以架构师拆票为准）

1. 文档合入（编号映射、交叉引用、命名）+ 依赖核查（`a2a-sdk`、部署方式、工作区/分支）。
2. DB / 令牌 / 设置 / 迁移（`api`、`panel`、`public_url`、`a2a_main`、`share_id`、`shared_files`、`api_switch_retired`，一次性事务）→ 块 3、块 4。
3. 可并行轨道：A2A（块 1）、共享文件（块 2）、改动抽屉拆分（块 5）、dx 六处+层级（块 6）、0116 `a2a` key（块 7）与 7 篇修订块（块 8）。
4. 前端「Agents」六页签 + 预览层/上传/复制链接 + 层级下拉与新建对话框布局（与 UI/UX 稿对齐）。
5. 全量自动化测试 → 18730 容器端到端 → 8730 部署交付（先备份 `~/.mrouteagent`，瞬态 `systemd-run` 定时器重启，不直接 restart）。

---

## 7. 风险、含糊处与需要老板定的取舍

### 7.1 必答问题（不替老板拍板）

1. **PDF 预览**：归档 0141 明确「要不要对 PDF 免去沙箱，留待用户定；在那之前每个响应都带沙箱」。选项：
   - A（本轮默认）：全部 `/shared/` 响应带 `CSP: sandbox`，PDF 在预览层只给「新标签页打开」「下载」+说明；安全最稳，Chrome/Edge 很可能不在框里显示 PDF。
   - B：仅 PDF 响应免去 `allow-same-origin` 之外的沙箱限制（或不带 CSP），预览层可内嵌 PDF；代价是 PDF 可与面板同源，若模型生成恶意 PDF 有调面板接口的风险，需要另加隔离手段。
2. **部署中断**：8730 是正式环境，本轮会触发令牌/设置迁移并重启，中断在跑轮次；确认部署窗口并先整目录备份 `~/.mrouteagent`（含活跃 `-wal`/`-shm`）。
3. **对外暴露方式**：A2A 与主端口同监听后，无单独端口可只暴露 A2A；若外部调用方要访问，需反向代理只放行 `/a2a/`、`/.well-known/agent-card.json`、`/shared/`，并把代理地址填 `public_url`。是否由本轮一并配置代理，需确认。
4. **提示词预览读接口的可见性（安全复核风险 4）**：`GET /api/a2a/sessions`、`GET /api/a2a/prompt-preview` 按 ADR 0145 与现有 `/api/agents/{name}/preview`、`/api/tasks/prompt-preview` 一样读不验令牌，能连主端口的人可读完整提示词与真实 cwd。本轮默认按 ADR 0145 执行；若要收紧，选项 A 只收紧这两条（与现有预览不一致，且主端口其它读接口仍免令牌，属假安全），选项 B 统一收紧所有提示词预览与会话读接口（与 ADR 0012/0145 冲突，影响面超出本轮，可能影响现有接入/脚本），需老板拍板。

### 7.2 产品建议但不替老板决定的口径

- **编号映射**（归档 0140–0144 → 仓库 0142–0146；归档 0115/0122 → 0147/0148）由助手按仓库续号提出，与架构师对齐后执行；如老板另有编号偏好，在动仓库文件前提出。
- **权限扩大风险**：`api = external OR webhook OR a2a` 会让原来只开单一入口的令牌升级后三入口全通；`panel` 默认 true 保持旧权限不变。管理员须在升级后复核勾了「API 接入」的令牌；升级日志会列出被取消勾选的令牌。
- **模型侧文本**：0145 §7 明确「给模型看的文字暂写 main agent，另行决定」，本轮按此执行，界面/报错/说明全部改「通用 Agent」。

### 7.3 被忽略的角色与失败场景

- **外部调用方**：A2A 阻塞 120s 有意偏离规范 3.2.2；消掉第二监听后，原来指向第二端口的 `public_url` 会失效，调用方需改到主端口或代理地址。
- **只拿到链接的接收者**：`/shared/` 免令牌、无期限、无访问记录，链接泄露等于文件泄露；沙箱里的 HTML 仍能向外发请求、显示任意内容。
- **管理员**：没有一键关掉所有外部入口的开关；要一次关掉须逐个取消或删除勾了 `api` 的令牌。
- **面板外的使用者**：手机宽度预览层需铺满；PDF 在沙箱下显示受限；无前端出口没填 `public_url` 时共享文件名不会变成链接。
- **维护者**：`a2a-sdk` 大版本升级需跟着改接线；改动抽屉合并接口删除要求前后端同版本发布；8730 升级迁移会中断在跑轮次。
