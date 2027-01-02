# 决策记录：多"电脑"支持（远程执行节点 + 电脑设置 + agent 指定运行电脑）

日期：2026-12-20
需求：`docs/briefs/MRouteAgent-computers-brief.md`
调研：`docs/research/research-MRouteAgent.md`（风险 R1–R9）
方案：`docs/pm/plan-MRouteAgent.md`
原型：`docs/pm/prototype.html`
决策人：产品经理

本文件逐条回应数据分析师给出的风险与建议、需求文档 §8 的待明确假设，并记录产品自行补充的决策。与方案一致；架构师访谈后如推翻或细化，以 ADR 为准并回写本文件与方案。

---

## 一、对需求文档（brief）假设的取舍（brief §8）

| brief 假设 | 产品决定 | 理由 |
| --- | --- | --- |
| 「支持多个 AI 后端」= 远程 mrouteagent 内部切后端，控制与文件统一走 mrouteagent | **采纳并明确**：一台电脑 = 一个可达的 MRouteAgent 节点；`codex/claude/dsh/pi` 是节点内部可切换的执行后端（P1 可插拔适配器 + 至少一个可用实现）；**P0 只完整实现 `mrouteagent` 后端**；设置页后端下拉对未实现项置灰标注「后续支持」，绝不暗示可用 | 调研 R4：现仓只有配置读取器，没有执行代码；不把「设置页能填五种」冒充「支持五种」 |
| 传输通道独立，不改 downstream MCP，协议层防环 | **采纳**：新增 `/api/computer/*` 独立端点 + 独立凭据；`downstream.py` 的防绕回闸一点不改；载荷带 `origin_instance_id`、`computer_hop`、`visited` 判环（`computer_hop` 与团队 `team_hop` 独立，见 §五 Q5） | R1：downstream 明确拒自报 mrouteagent 的下游，复用必撞墙；且跨机环必须靠协议字段防 |
| 绑定粒度：agent YAML 字段 > 无绑定则本机；不跨 agent 继承；没写字段一律本机 | **采纳**：新 key `computer`（引用电脑稳定 id）；未写=本机；不做继承；对话/任务/接入三个 slot 与团队轮生效，值守（assistant）slot 钳制为不跨机并给警告（§五 Q2）；空串/非法类型按 agent 配置错误处理 | R7 + ADR 0116 的「定义了就锁定、没定义走系统配置」语义；系统配置里没有「默认电脑」，未定义即本机 |
| 不可用回退：默认明确失败不自动回退本机；是否允许配置由 ADR 定 | **采纳默认且本轮不提供回退开关**（P0/P1 都不做）；不可用即失败并给可读原因 | R6/竞品：避免敏感任务悄悄落到错误机器、避免双副本；需要回退时用户改绑定即可 |
| 凭据：每台电脑独立令牌/最小权限，不共享管理员令牌；公网强制校验 | **采纳并落到具体机制**：`tokens` 新增独立 `computer` 权限位；电脑端点所有方法都校验该位；管理员位不隐含；本机保存的远端令牌**只写不读**（连创建/更新响应也不回明文，§五 Q7） | R2：读接口默认免令牌、监听默认回环，远程节点一旦可达就是整套读面；必须专用最小权限通道 |
| 工作目录映射与产物回传需明确且可测 | **产品定稿**：远端每任务隔离工作区 `<workdir>/tasks/<task_id>/{inputs,outputs}`；只传显式输入文件，不自动同步本机 cwd；产物只收集 `outputs/` 并回传本机数据目录；目录映射/整目录同步列 P1 | R3/R5：防止把整个数据目录/主目录/密钥带出去；隔离工作区让「产物是什么」可判定、可测试 |
| 是否复用 MCP 协议 | **建议不复用**（可复用 JSON-RPC 风格的简要消息形状，但独立路由、独立凭据、独立鉴权）；由 ADR 定稿 | R1/R2：MCP 通道被防绕回闸挡住，且电脑端点需要「所有方法都要电脑令牌」与最小路由 |

---

## 二、逐条回应调研风险 R1–R9

### R1（高）· 防绕回闸与需求正面冲突，多机互派会引入新环
**决定：采纳全部建议。**
- 不改 `downstream.py`：远程 mrouteagent 不能作为 downstream MCP 挂入；电脑传输走全新独立端点 `/api/computer/*` 与独立凭据。
- 防环四道（§五 Q5 细化）：① 每个服务实例持久化 `instance_id`；② 添加/测试/派发拒绝指向本机自身（`self`）；③ 派发载荷带 `visited`（实例标识列表）与 `computer_hop`（每次本机派发从 0 计、远端转发 +1、上限 3），远端发现自己在 `visited` 或超 3 即拒（`loop`）；④ `team_hop`（ADR 0124 接力链）与 `computer_hop` 独立计算、不共用预算；随轮下发的 agent 自身绑定在远端不二次套用，只有远端本地 agent 绑定才继续转发。
- A→B→A 互相绑定场景纳入 AC9 实测：第二跳在 A 侧被拒并明确失败。
- 测试连接若远端返回的 `instance_id` 等于本机 → 判 `self`；保存时同样校验。

### R2（高）· 公网/局域网暴露面：远程执行 = 远程代码执行面
**决定：采纳全部建议，并补一条产品决策。**
- 采纳：
  - 新增独立 `tokens.computer` 权限位；电脑端点**读、写都要求有效电脑令牌**（显式认证，不沿用「读接口免令牌」）；管理员令牌不自动拥有该位。
  - 电脑端点只暴露最小路由（hello/probe/任务/取消/文件），不继承面板会话/设置/模型/文件读面；沿用现有来源校验（跨源浏览器请求 403）。
  - 默认监听回环不变；要成为电脑必须显式监听可达地址并创建专用令牌；文档与 UI 提示如何安全准备远端节点。
  - 凭据沿用现有掩码规则并收紧为**只写不读**（§五 Q7）：`POST/PUT` 响应与 `GET` 都不返回明文（只给掩码提示/`token_set: true`），不改则保持原值；本机落库沿用现有供应商密钥的 SQLite 明文做法（不加密、不新增依赖）；不进日志、载荷、模型提示词、前端。
- 补充：地址为 `http://` 且非回环/私有网段时，在测试连接与保存时给出明显安全警告（建议 HTTPS/VPN），但**不阻止保存**（内网/隧道场景常见，且不引入 TLS 新依赖）；测试连接能区分 401（令牌无效）与 403（缺少「电脑」权限）以及「不是 MRouteAgent」。

### R3（高）· 文件通道既是数据外泄面也是完整性面
**决定：采纳全部建议，并给出可测的产品契约。**
- 「可传输集合」定死（§五 Q6）：**只传指令正文里显式 `[文件 <绝对路径>]` 记号指向的常规文件**（`fileRefs.js` 既有格式）；发往远端的指令里把记号重写为远端路径（本机存盘原文不改）；不自动同步本机工作目录、不传数据目录、不传令牌/数据库/模型密钥；缺失/非普通文件/超限 → 派发前明确失败并指出文件名；图片附件明确失败（D10）。
- 远端用**每任务隔离一次性工作区** `<workdir>/tasks/<task_id>/`（AgentTask）；对话/团队/接入等会话型轮次用**按会话持久工作区** `<workdir>/sessions/<来源实例标识>/<会话 id>/`，跨轮保留、本轮输入/产物放本轮子目录、空闲 7 天清扫（§五 Q3）；模型可感知的只有工作区内的内容。
- 路径安全：只允许工作区内的相对路径，拒绝绝对路径、`..`、空段、符号链接；不跟随 symlink。
- 完整性：每个文件带大小与 sha256，上传/下载都校验；先写临时文件再原子改名；失败清理临时文件、不留半截。
- 上限（建议常量，实现可微调但必须有限）：单文件 ≤ 50MB、单任务产物合计 ≤ 200MB、单任务 ≤ 200 个文件；超限明确失败。
- 远端工作区清理：取回成功即清；失败/异常残留按 7 天清扫，避免撑爆远端磁盘。
- 断点续传/增量同步仍列 P1，不引 tus 新依赖。

### R4（高）· 「多 AI 后端」语义未定，最容易做成名不副实
**决定：采纳建议，明确 P0/P1 边界。**
- ADR 定稿口径：电脑是 MRouteAgent 节点；`mrouteagent` 后端 P0 完整实现；`codex/claude/dsh/pi` 走可插拔执行适配器（P1，至少一个可用实现，例如 `claude` 或 `codex`）。
- 后端枚举写进电脑表与传输能力声明（hello 返回 `backends`），测试连接展示远端实际可用后端。
- 前端：P0 添加电脑时后端下拉只有 `mrouteagent` 可选，其余置灰并标「后续支持」；P1 适配器上线后按远端能力启用，绝不出现「能选但不能用」的默认状态。
- 执行路径与 `modelimport/agents/`（只读配置导模型的「外部 agent」）严格区分，不复用其语义。

### R5（中高）· 工作目录映射、跨机标识与产物回执
**决定：采纳并简化为可测模型。**
- 产品口径：**不自动映射/同步本机工作目录**（安全与可预测性优先）。远端任务在隔离工作区执行，本机任务记录仍保存在本机 `cwd`（用于展示/追溯），任务载荷附带环境说明（远程工作区、`inputs/`、`outputs/`）。
- 目录映射规则、整目录同步列 P1；绑定界面明确提示「不会自动同步本机工作目录，只能看到上传的输入文件与远程工作区」。
- 跨机标识：本机任务 `meta` 记 `computer_id`、`remote_task_id`、`computer_hop`、`computer_outputs`；产物落 `<本机数据目录>/computer-outputs/<computer_id>/<task_id>/`，以 `computer_id` 做命名空间。
- 远端任务 id 用本机任务 id 作幂等键，回传后按 `remote_task_id` 对账；任务详情展示执行电脑与远程任务 id，可追溯。
- 对话上下文（§五 Q4）：本机会话历史是唯一真相源；远端**无状态**、不建持久会话/不存跨轮历史；每次派发带 `user`/`assistant` 可见文本转写（按预算从最新截断并注明省略），上一轮文件靠持久会话工作区保留；本机不无差别外发工具调用细节。

### R6（中高）· 状态机、双副本与失败口径
**决定：采纳全部建议，并定死不重试。**
- 本机是任务状态与结果的唯一真相源；远端状态映射到本机（queued/running/succeeded/failed/cancelled/over_limit）。
- 幂等键 = 本机任务 id：同键重复提交返回同一 `remote_task_id`，不产生第二次执行。
- **不自动重试、不自动转移本机**：网络中断/本机重启/远端任务丢失都明确失败并保留 `remote_task_id` 与说明；启动清理时对遗留远程 running 任务尝试发取消（尽力而为），不重发。
- 取消：本机立即取消，同时幂等通知远端取消；远端确认后停止。超时：本机按任务/agent 时限落 `over_limit` 并通知远端取消，reason 含电脑名。
- 失败原因分类统一（见方案 §6.5），文案含电脑显示名与原因；团队失败落失败提示行。
- 「允许回退本机」配置本轮不做（见 brief 假设取舍）；若将来要做，默认关并写清双副本风险。

### R7（中）· agent 绑定粒度的语义与展示
**决定：采纳建议并定名字。**
- 新 key 名：`computer`（字符串，引用电脑稳定 `id`；`id` 小写字母数字 `-`/`_`，≤32，保留 `local`）。
- `agents.parse` 只校验类型/格式（非空单行字符串、符合 id 规则）；因 `agents.py` 不持有 db，未知 id 不在解析期报错，运行时按 `not_found` 明确失败；agent 详情/列表接口补充解析结果（存在与否、名称、状态）并在详情页告警。
- 对话/任务/接入三个 slot 与团队成员轮全部解析并生效；**值守（assistant）slot 钳制为不跨机**（`computer` 标为不生效并给警告，沿用 `SCENARIO_CLAMPS`）；团队成员轮通过成员 agent 生效。
- 展示：Agent 编辑弹窗「运行电脑」行（勾选定义 + 下拉，选本机=不写 key）、Agent 详情行（来源 + 值 + 状态/警告）、新建任务/对话配置卡提示、对话框 agent 胶囊、团队时间线徽标、任务列表/详情、成员列表。
- 不改 ADR 0116 的锁定语义：`computer` 未定义=本机；定义为某 id=锁定到该电脑；空字符串视为非法（不玩「空串=本机」的模糊）。

### R8（中）· 迁移与单机零回归
**决定：采纳。**
- `computers` 表 `CREATE TABLE IF NOT EXISTS`；`tokens` 只 `ALTER TABLE ADD COLUMN computer INTEGER NOT NULL DEFAULT 0`；`settings` 加 `instance_id` 键；不删列、不做破坏性迁移、不引用不存在的列（吸取记忆 #125 的迁移崩库教训）。
- 零电脑时：不初始化/不启动传输轮询；执行入口仅在解析到绑定电脑时才走新路径；既有路径零改动。
- AC12 硬门槛：`pytest tests -q` 全量、`cd frontend && npm test`、`npm run build`、`pytest desktop/tests -q` 单独跑全部通过；不新增依赖。

### R9（低中）· 工程与流程约束
**决定：采纳，写入方案 §4.3/§11。**
- 工作区当前在 `feat/agent-display-name` 且有未提交改动；**本轮不建分支、不改实现代码、不提交、不回退他人改动**；建分支由工程师按 brief「从 main 开新分支做」执行。
- 行尾风格按仓库约定（提交前按 `git show HEAD:file` 规范化，避免 CRLF 假 diff）。
- `docs/pm/plan-MRouteAgent.md`、`docs/pm/decision-log.md` 覆写为本需求版本（上一需求已完成并已入 ADR 0129）；`stages/02-pm-plan.md` 覆写并 `STATUS: DONE`；`stages/03~10` 由后续成员按本需求覆写。
- 测试命令以项目既有约定为准；QA 报告必须含实际命令与输出（测试硬门槛）；对抗与风控审查意见如实转述。

---

## 三、产品自行补充的决策

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D1 | 电脑 id 用人类可读的稳定 slug（如 `office-pc`），显示名另设可改；`id` 不可改、保留 `local`；重复 id 与重复规范化 url 均拒绝 | YAML 里 `computer: office-pc` 可读、可手写；改名不破坏绑定；重复地址避免一台机器多条记录 |
| D2 | 统一在「轮次执行入口」按 agent 绑定分流，覆盖对话/任务/团队/接入（值守位置钳制不跨机，`compact` 始终本机） | 一个接缝覆盖全部场景，行为一致、测试面小；值守依赖本机事件订阅/外发白名单，不跨机；压缩是本机会话历史维护操作 |
| D3 | 不可用一律明确失败、不自动回退本机、本轮不提供回退开关 | 安全与可预测；避免双副本与「敏感任务跑错机器」 |
| D4 | 电脑端点要求专用 `computer` 权限位；管理员位不隐含；读方法也要令牌；面板「访问令牌」加「电脑」勾选 | 远程节点是远程执行面，最小权限；沿用现有令牌表与 UI，不造新体系 |
| D5 | 电脑传输独立端点、最小路由，不改 downstream MCP | 防绕回闸必须保留；两套通道职责不同 |
| D6 | 每任务隔离工作区 + `inputs/`/`outputs/` 约定；不自动同步本机 cwd；输入只传显式附件 | 可判定什么该传/该回；避免数据外泄；可测试 |
| D7 | 产物回传落本机数据目录 `computer-outputs/<computer_id>/<task_id>/`，任务详情列出并可下载；不写进用户项目目录 | 不污染项目；以 computer_id 命名空间可追溯 |
| D8 | 文件上限：单文件 50MB、单任务合计 200MB、单任务 200 个文件；路径/符号链接/校验失败/超限一律明确失败并清理 | 有限资源、防撑爆；失败可诊断 |
| D9 | 幂等键=本机任务 id；不自动重试；连接中断/本机重启不重发；取消幂等传播 | 防双副本与重复副作用（Promptise 教训） |
| D10 | 对话/接入轮绑定电脑时：本机会话历史为真相源，向远端携带 `user`/`assistant` 可见文本转写（按预算截断、注明省略）保证多轮连贯；`compact` 本机；值守不跨机；图片附件跨机本轮不支持（明确失败，P1） | 保证体验连续又控制外发范围；图片传输/视觉链路成本高，列 P1 并明确报错而非静默丢 |
| D11 | 测试连接覆盖未保存表单（`POST /api/computers/test`）与已保存电脑；区分 `self`/`unreachable`/`timeout`/`unauthorized`/`forbidden`/`incompatible`/`workdir`/`bad_url` 并回写状态 | 「不能比市面上差」：配置前可验证、出错能定位 |
| D12 | 删除有绑定的电脑：二次确认并列出绑定 agent 名，确认后删除、绑定不改写；运行时按「电脑不存在」明确失败 | 不破坏 agent 文件；错误可诊断 |
| D13 | 后端类型 P0 仅开放 `mrouteagent`，其余枚举预留但置灰标注；hello 返回远端实际可用后端并在测试连接展示 | 避免名不副实（R4）；P1 适配器上线即按能力启用 |
| D14 | 公网 http 地址保存/测试给安全警告但不阻止；不引入 mTLS/TLS 依赖 | 不阻断内网/隧道场景；提醒到位；符合「不新增依赖」 |
| D15 | 远程轮内 `subagents` 派生的子任务在远端本地执行，不回传本机群时间线；只有该成员轮最终回复/提示回群 | 子任务与本地群无关联键，强行回流成本高且易错；写入已知限制 |
| D16 | 远端本地配置的 agent 若绑定了它的电脑，按同一套逻辑走下一跳（受 `visited`/`computer_hop` 约束）；**随轮下发的 agent 自身的 `computer` 绑定在远端不再二次套用（终端于本跳）** | 多跳一致、防环；避免远端拿自己的 id 又套回自身 |

---

## 四、留给架构师访谈定稿的点（产品建议见方案 §10）

> 首轮访谈 Q1–Q9 已定稿，结论见 §五；下列为其中已定与仍待 ADR/规格细化的汇总。

1. 传输协议形式：独立 `/api/computer/*` + 轻量 JSON（不复用 MCP / downstream）；具体路由、载荷、错误码与轮询间隔待 ADR 细化。
2. 远端执行单元与对接：一次轮次（携带 agent 配置、必要文本转写与工作区键）由远端 TaskManager/Agent 或适配器执行；远端无状态（Q4）。
3. 权限位：`tokens.computer` + 所有方法校验 + 管理员不隐含；电脑令牌只写不读（Q7）。
4. 防环：`instance_id` + `visited` + `computer_hop ≤ 3`；`team_hop` 独立（Q5）；禁止自指。
5. 凭据落库方式：沿用现有供应商密钥的 SQLite 明文做法（不加密、不新增依赖，Q7）。
6. 测试接缝与双实例起法：优先单接缝（轮次执行入口），真实第二实例验证 AC1–AC9。
7. 产物与工作区：AgentTask 一次性 `<workdir>/tasks/<task_id>/`；会话型轮次持久 `<workdir>/sessions/<来源实例>/<会话 id>/`（Q3）；产物回 `computer-outputs/<computer_id>/<task_id>/`。
8. 多后端适配器边界：`backend` 归电脑（Q1）；P0 仅 `mrouteagent`，P1 接口 + 至少一个实现。

---

## 五、架构师访谈第一轮（Q1–Q9）逐条答复与回写（2026-12-20）

> 以下为本轮对架构师 Q1–Q9 的逐条答复，已同步回写方案 `docs/pm/plan-MRouteAgent.md` 与原型；与前文冲突处以本节为准。

| 题 | 问题 | 产品答复 | 取舍/理由 |
| --- | --- | --- | --- |
| **Q1** | 多后端选在哪一层 | **是（按推荐）**：`backend` 是电脑记录属性，P0 只有 `mrouteagent` 可选，P1 节点内部可插拔适配器实现 `codex/claude/dsh/pi`；agent YAML 不加 `backend`；控制与文件传输永远走 MRouteAgent。 | 与 R4 一致；后端是节点能力，由 hello 声明；避免 page 上能选不能用。 |
| **Q2** | 值守位置跨机与 `send_message` 冲突 | **选 (a)**：值守（assistant）位置不跨机——装配时把 `computer` 钳制为不生效并给警告（沿用 `SCENARIO_CLAMPS`），值守轮始终本机；对话/任务/接入与团队成员轮照常跨机；UI 明示「值守不跨机」。 | 值守本职依赖本机事件订阅、接入与外发白名单，远端没有这些配置，跨机等于残废还易误导。**这是对 brief P0-5「值守轮次在该电脑执行」字面的明确偏离**，记入方案 §1/§4.3/§7 与原型；如老板坚持值守跨机，改选 (b)（本机外发白名单非空时该轮明确失败）另行立项。 |
| **Q3** | 跨机对话工作区是否跨轮保留 | **是（按推荐 a）**：对话/团队成员/接入轮用按会话持久工作区 `<workdir>/sessions/<来源实例标识>/<会话 id>/`，跨轮保留上轮文件；本轮输入/产物放本轮子目录；空闲 7 天远端清扫；AgentTask 仍用一次性任务工作区 `<workdir>/tasks/<task_id>/`。 | 一次性工作区会让多轮对话第一轮的文件第二轮消失，与 AC5 的连贯要求相悖。 |
| **Q4** | 跨机轮上下文与远端会话状态 | **是（按推荐）**：远端无状态——每次派发自带当前指令 + 本机会话历史的纯文本转写（只取 `user`/`assistant` 可见文本，不带工具调用细节，按预算从最新截断并注明省略）；本机历史是唯一真相源；远端不建持久会话/不存跨轮历史，只留本次任务记录供审计。 | 避免镜像会话的同步与冲突；上一轮结果靠转写、上一轮文件靠 Q3 持久工作区。 |
| **Q5** | 防环跳数与团队接力跳数是否共用预算 | **是（按推荐）**：分开——`team_hop` 保持 ADR 0124 原样（3 跳）；新增 `computer_hop` 每次本机派发从 0 计、远端转发 +1、上限 3；`visited` + 远端自身命中判 `loop`/`self`；随轮下发的 agent 自身 `computer` 绑定在远端不二次套用（终端于本跳），只有远端本地配置的 agent 绑定才继续转发。 | 共用会导致团队接力到 hop 3 时连一次本机→远端派发都被拒；两套链路的语义不同。 |
| **Q6** | 「显式附件」口径与路径重写 | **是（按推荐）**：只把正文里 `[文件 <绝对路径>]` 记号指向的常规文件上传到远端本轮输入目录，并**仅在发给远端的指令里**把标记重写为远端路径（本机存盘指令原文不改）；路径不存在/非普通文件/超上限 → 派发前明确失败并指出文件名；图片附件按 D10 明确失败；不传工作目录/数据目录其它文件。 | 与现有 `fileRefs.js` 模型一致，不引入新形态；避免误传。 |
| **Q7** | 电脑凭据只写不读与存储 | **是（按推荐）**：本机 `computers.token` 写入后 API 永不返回明文（创建/更新响应也只给 `token_set: true`/掩码提示）；编辑留空/掩码=不改；落库沿用 `providers.api_key` 的明文 SQLite 做法，不加密、不引新依赖；远端令牌管理接口保持现状，仅新增 `computer` 权限位。 | 本机从不生成该令牌，无需回显；与现有供应商密钥同级存储，满足「不新增依赖」与安全边界。 |
| **Q8** | 远端侧任务与用量归属 | **是（按推荐）**：远端为跨机轮建 `source="computer"` 的会话与任务；任务出现在远端任务列表并标来源电脑（可审计），会话不出现在远端对话列表；模型调用与费用记在远端自己的库/供应商账上；远端返回轮数/工具数/token 计数，本机记入任务 `meta`，不写本机 `model_usage`。 | 避免重复计费；远端可审计；不污染本机统计。 |
| **Q9** | 远端执行时的系统配置归属 | **是（按推荐）**：agent 定义随轮下发（角色前段 prompt、生效开关、`tools_allow/deny`、模型选择、`max_steps`/`timeout_s`/`compaction_threshold`）；远端用**自己的**系统提示词模板、模型目录/供应商、技能/MCP 目录；钉死模型远端不存在 → 明确失败；`skills`/`mcp` 名单里远端没有的项不失败、不提供并回 warning 到本机；未定义 key 用随轮生效的装配值，不重读远端系统默认。 | 定义跟着 agent 走、运行环境用远端自己的，语义一致且不泄密。 |

**对前文的覆盖/修订**：R1/R7/D16 的「共用 3 跳预算」改为 Q5 的独立预算；brief 表与 R7 的「四个 slot 全部生效」改为 Q2 的三个 slot + 值守钳制；R2/R7 与 §四的令牌回显改为 Q7 的只写不读；R3/R5 的输入与上下文口径按 Q6/Q4 更新；D10 去掉「值守轮绑定电脑」的表述。

---

## 六、架构师访谈第二轮（Q10–Q15）逐条答复与回写（2026-12-20）

> 以下为本轮逐条答复，已同步回写方案与原型；与前文冲突处以本节为准。

| 题 | 问题 | 产品答复 | 取舍/理由 |
| --- | --- | --- | --- |
| **Q10** | 「只勾电脑」的令牌是否限制为专用作用域 | **定稿「只勾电脑 = 电脑专用」**：只勾「电脑」、其它勾选项（管理员/外部接入/终端/Webhook）全不勾的令牌只接受 `/api/computer/*`（含握手）；不能写面板、调 `/mcp`、终端、外部接入、webhook，`POST /auth/check` 拒绝它登录面板。带管理员/终端/外部/webhook 任一勾选项的令牌行为完全不变（面板与电脑端点都能用）。副作用：给一个其它全不勾的普通面板令牌补勾「电脑」会变成电脑专用——界面与提示写明。 | 现状任何有效令牌都能写面板/调 `/mcp`，只加一列会出现「只勾电脑」却还能写远端面板的越权；最小权限要真成立。界面负责说清副作用。 |
| **Q11** | 公网暴露下的面板读面 | **维持 ADR 0044，不改读面**：只有新增的 `/api/computer/*` 全方法强制电脑令牌；电脑设置页、远端准备说明与 README 明示「节点暴露到公网必须置于 HTTPS 隧道 / VPN / 带鉴权的反向代理之后」，公网 `http://` 地址继续给警告。读鉴权若要做另拆票（会波及面板 EventSource/img 与 TUI）。 | 遵守既有 ADR，不把本轮范围扩到面板读鉴权；残余风险明确写入文档与界面。 |
| **Q12** | 传输协议与等待方式 | **是**：独立 `/api/computer/*` 纯 HTTP JSON（REST），不走 MCP/JSON-RPC，复用 `httpx` 不引新依赖；令牌用现有 `Authorization: Bearer` / `X-Api-Token`；所有方法（含 GET）都要 `computer` 位令牌，管理员位不顶用；带 `Origin` 头一律 403（比 `allowed_origin` 更严）；错误体统一 `{"detail","code"}`，`code` 取 §6.5 分类；P0 不做 SSE/流式，约 1 秒轮询一次远端状态，连接超时与单次请求超时独立、有上限，不死等。 | 机器可读 `code` 让本机稳定分类、可测试；REST 复用现有栈；轮询足够且改动小。 |
| **Q13** | 对话类轮的产物回传口径 | **是**：每轮输入/产物固定放 `inputs/`、`outputs/`（一次性任务根即本轮目录；会话轮在 `<会话工作区>/turns/<本机任务 id>/` 下）；环境说明告诉模型把要回传的文件写进本轮 `outputs/`；控制器只回传本轮 `outputs/` 并记入任务 `meta`，会话工作区其它文件不回传、留给下一轮；空闲 7 天清扫连同其中的 outputs。 | 与 AgentTask 统一、可判定本轮产物；其余文件留在远端供多轮使用，避免每轮重复回传。 |
| **Q14** | 项目级上下文不随轮走 | **是**：绑定电脑的轮在远端工作区运行，项目级内容（项目 `AGENTS.md`/项目指令文件、项目 skills、项目 MCP、项目 `.agents/agents`）都不随轮下发、远端也不生效/找不到；agent 若依赖项目上下文，需写进 agent 的 `prompt` 或作为输入文件上传。作为已知边界写入 ADR、规格与界面提示。 | 远端没有本机项目目录；不自动同步符合数据最小化；明确告知用户即可预期。 |
| **Q15** | 派发结果要不要回写电脑状态 | **是**：一次派发的结果更新对应电脑的 `status`/`status_error`/`last_checked_at`（成功 → `online`；超时/不可达/认证失败/缺权限/不兼容 → 对应状态）；本地失败（电脑不存在/停用等）不改；延迟与版本仍只在「测试连接」时更新。补充：远端执行失败/产物回传失败是任务问题，不改电脑在线状态。 | 电脑列表无需手动点测试即可反映真相；区分连通性与任务结果，避免一次任务报错误判电脑离线。 |

**架构师补注（不占问题位，由 Q4/Q9 推出）**：团队成员轮的 `<agent_team>` 段（成员身份、成员表、@ 点名规则）由本机随轮下发，否则远端成员不知道自己是谁、无法点名；其余环境相关段落由远端按自己的模板生成。已回写方案 §6.4 与 AC6。

**对前文的覆盖/修订**：
- R2/D4 的令牌规则按 Q10 收紧为「只勾电脑 = 电脑专用」；Q11 明确面板读接口维持 ADR 0044、不做读鉴权，R2 的读面风险改由公网部署说明与警告承接。
- Q12 定稿传输协议/错误体/轮询方式，替换方案原「建议前缀/草案」措辞。
- Q13 细化了 Q3 的每轮目录与产物回传规则；Q15 补充方案「状态只在测试连接刷新」为派发结果也回写状态。
- Q14 新增已知边界：项目级上下文不随轮走。

---

# 决策记录：PowerShell 黑窗消除 + 排队信息自动整合 + 「agent团队」按可用自定义 agent 显隐（2026-12-27）

方案：`docs/pm/plan-MRouteAgent-queue-prompt-team.md`；调研：`docs/research/research-MRouteAgent-queue-prompt-team.md`；原型：`docs/pm/prototype-queue-prompt-team.html`。
需求来源：老板群聊 3 项功能调整（助手/数据分析师转述）；**本轮无 `docs/briefs/` 新 brief**，以老板原话 + 调研文档为输入。

## 7.0 需求口径与现状的三处对齐

1. 「**自动插入**」按「**自动排队、不打断正在运行的命令**」理解，不是「硬插话」：普通发送（人 / 定时任务 / `exec_run_then` 回送）在会话忙时一律进队列等当前轮结束；只有用户显式点「插话」才停当前轮（ADR 0036 保留）。依据：老板原话同句写明「不要掐断正在运行的命令」。
2. 「**整合后再发给 llm**」＝当前轮结束的放行点，把会话内已排队的全部 `chat` 行按入队顺序收拢成**一条** user 消息、只开一轮（合并轮），不是每条各成一轮。
3. 「**创建和设置对话时不要出现 agent团队**」与现状：新建对话弹窗有该项（`teamOptions` 无条件前置），设置对话弹窗**本来就没有**该项。决定：新建弹窗按口径显隐；设置弹窗不做新增入口，维持不出现——已满足老板「设置对话不要出现」。

## 7.1 逐条回应调研风险 R1–R9

| # | 结论 | 取舍与理由 |
| --- | --- | --- |
| R1 合并后分不清各条结果 | **采纳** | 合并块每条保留 `index`/`caller`/`time` + 原文；主行 `meta.merged_from` 留来源清单；合并轮只记一次统计、结果在该轮回复里逐条处理。ADR 0013 否决合并的两条理由（分不清结果、撤回复杂）由「来源标注 + 撤回仅限合并前」正面化解，ADR 0138 显式记录推翻/修订。 |
| R2 合并边界/收拢时机 | **采纳「放行点瞬时快照，不攒窗」** | 不引入额外等待与配置项，不延迟开跑；快照后新到的消息自然进入下一批。 |
| R3 插话/撤回/停止与合并交互 | **采纳** | 插话仍立即停当前轮并提到队首（0036 不变），它成为随后合并块第 1 条、其余同时排队的按序并入；撤回只对未合并排队行有效，已开跑不可撤回；停止＝整块停、不重跑被并入条目。 |
| R4 压缩轮冲突 | **采纳** | `compact` 永不参与合并；若队首未完成轮次是压缩轮，该放行点不合并，压缩结束后的放行点再合并在它之后排队的 chat 消息。 |
| R5 附件归属 | **采纳** | 合并轮附件＝各条按序并集去重；先把并集挂到主行、再删被并入行且不 unlink 主行引用的附件；带图沿用 ADR 0053 视觉模型规则。 |
| R6 团队/值守是否同口径 | **部分采纳**：只合并 `sessions.team_id` 为空的普通对话会话的 `mode='chat'` 行 | 群接力、群时间线、群排队区/撤回/插话以「逐条轮」为锚，合并会改变群语义且非本次诉求场景；团队成员会话（team_id 非空）继续逐条成轮；智能体任务追加消息（ADR 0126）与值守未处理队列（ADR 0086/0104）不动。 |
| R7 黑窗修复误伤 | **采纳并扩面** | 只在 Windows 分支 OR `CREATE_NO_WINDOW`，绝不同用 `DETACHED_PROCESS`；统一一个 helper，覆盖 `shell.py`×4、`bgshell.py`、`computer_backends.py`×3、`changes.py`、`skills.py` 的 git clone（`homes.py` 已有，保持）。理由：根因同源（无控制台服务启动控制台子进程），只修 powershell 会留下后台/探测/切目录的同类黑窗。 |
| R8 前端误隐藏 | **采纳 fail-open** | `/agents` 未回或失败时保持显示；只有该 cwd 成功返回且 0 个 `ok=true` 自定义 agent 才隐藏。 |
| R9 GLOSSARY 缺词 | **采纳** | 请架构师在 ADR 用 domain-modeling 补「合并轮」等词条。 |

## 7.2 产品自行决定的决策

- **D1** 三项同轮交付、分三篇 ADR（建议 0137 黑窗 / 0138 排队合并 / 0139 agent团队显隐），不塞一篇。
- **D2** 提示词文案不改（不向模型承诺「无窗运行」）；`powershell` 工具 schema 不变。
- **D3** 黑窗覆盖清单按方案 §4.1 P0-1（8 项，含 computer_backends / changes / skills）。桌面启动器（ADR 0065）不动。
- **D4** 普通发送永不隐式打断；显式插话才打断。
- **D5** 合并落库复用队首主行（receipt/rowid 不变），其余删除（走撤回同一路径 + `withdrawn` 事件）；沟通次数/模型调用/限额只记主行一次。
- **D6** 队列只有 1 条时原样成轮、不套 `<queued-messages>` 壳（与今天零差异）。
- **D7** 合并文案用 `<queued-messages count="N">` + `<queued-message index caller time>`（webhook 攒窗 XML 先例），原文逐字保留，需转义防闭合标签注入。
- **D8** 合并时机＝放行点（轮次终态后 / 撤回后 / 插话后 / 重启恢复的放行），瞬时快照不攒窗。
- **D9** 适用范围：仅普通对话（`team_id` 空）的 `chat` 行；团队/成员会话、task 追加消息、值守队列不动。
- **D10** 「有自定义 agent」判定＝`/agents?cwd=` 候选中至少一条 `ok===true`；通用 agent（合成首项）不算，坏 YAML（`ok=false`）不计入——与建群用 `agents.available(cwd)` 完全一致。
- **D11** 设置对话弹窗不新增 agent团队入口（现状本无）；agent 胶囊与 `@` 补全维持不含。
- **D12** 显隐失败态 fail-open；切换 cwd 后新结果回来再判，选中的 `__team__` 若被隐藏则重置回通用 agent。
- **D13** `/skill` 边界：合并轮（≥2 条）不触发首条 `/skill-name` 挂载（原文保留），单条成轮时不变。
- **D14** 不提供「合并开/关」设置项。
- **D15** 本轮未建 `docs/briefs/` 新 brief、未改 `stages/00-brief.md`（非产品经理写权限）；老板原话与调研文档已足够定稿，留待助手补录。
- **D16** 三项均为功能调整，不新增对外数据面/外发，无需法务风控前置。

## 7.3 交互体验师评审逐条回应（2026-12-27）

评审文档：`docs/ux/ux-review-MRouteAgent.md`，总体结论 **UX: 建议先优化**；已读并逐条回应如下。**采纳 P0-1、P1-1、P1-2、P1-3、P2-1（推荐方案）、P2-2（拆分采纳）**，全部回写进方案（§4/§5/§6/§7/§9）与原型（`docs/pm/prototype-queue-prompt-team.html` 重做为 7 态）。本回写对前文决策的修订：**D13（合并轮不挂载 `/skill`）被下面 U6 替代**；**E19（合并块原样渲染）被 U1 替代**；§4.2 的 P1 项按 U2/U7 调整。

| # | 评审意见 | 决定 | 采纳后的口径（已回写方案） |
| --- | --- | --- | --- |
| U1 | **P0-1** 合并块原样显示（`<queued-messages>`/英文 caller 露出、未闭合 ``` 吞后续） | **采纳（P0）** | 发给 LLM 的 `instruction` 保持 R4 不动；`meta.merged_from` 扩为 `[{index,id,caller,created_at,text}]`；历史气泡按 `merged_from` 渲 **N 条子行**（来源徽标 + 本地时间 + 各自 `MarkdownView`），不显示外壳与英文 caller；`merged_from` 缺失/损坏时回退纯文本渲染 `instruction`。单条原文独立渲染，未闭合 ``` 不会影响其它子行。新增 R8、§6.1、E19/E22、AC2-Q13；原型补「合并后的历史」屏。 |
| U2 | **P1-1** 现有文案与新行为矛盾（zh/en） | **采纳（P1，文案按 n 区分）** | `waitingTitle`：n=1 保持现状；n≥2「…（{n} 条，结束后合并为一条发送）」。`placeholderBusy`：n=1 保持现状；n≥2「agent 正在处理。现在发送的消息会排队，本轮结束后合并发给模型（Enter 发送）」。`interjectHint` 对齐 R6：「停掉当前这一轮，这条消息作为合并块第一条马上发送；其余排队消息按顺序一并发送」。静态合并提示仅 `waiting.length ≥ 2` 显示（n=1 不显示）。zh/en 同步改，新增 AC2-Q16。 |
| U3 | **P1-2** `/agents` 加载中/失败/切目录竞态与空白选中 | **采纳（P1，写入 AC3）** | `loadAgents` 带自增请求序号（或按当前 `form.cwd` 校验），过期响应丢弃（A→B 慢响应不覆盖 B）；cwd 变化立即进 loading 态（fail-open 显示、旧候选不参与判定）；**隐藏即重置**：不论触发原因是切目录、首次加载完成还是失败后重试成功，只要判定隐藏且 `form.agent === '__team__'` 就立即重置为通用 agent（不空白选中、不按 `team:true` 提交）；失败不隐藏（fail-open）。新增 E15/E21、AC3-T7/T8/T9；原型补「加载中/失败」「仅坏 YAML」屏。 |
| U4 | **P1-3** 原型与真实控件不符、缺关键状态 | **采纳** | 原型下拉改回**原生 `<select>`**（选项只显示 `icon + label`，不画描述、不画红色报错项；坏 YAML 与普通 option 同外观），排队区去掉现状不存在的来源标签；补齐 7 态：①无自定义 agent ②有自定义 agent ③仅坏 YAML ④加载中/失败 fail-open ⑤合并后的历史（N 子行） ⑥单条排队不合并 ⑦多来源排队（真实排队区样式 + n≥2 合并提示 + 真实按钮文案「排队发送」）。「不升级下拉为自定义控件」写入 §4.3 明确不做；新增 AC3-T10。 |
| U5 | **P2-1** 合并块里 `/skill` 静默失效 | **采纳（取推荐方案）** | 合并轮（≥2 条）对**每一条**以已知 `/skill-name` 开头的原文都挂载对应技能（并集、去重），技能说明按现有 `<requested_skills>` 样式汇总在合并块末尾，原文逐字保留；`skills_attached` 事件列出全部命中技能；单条成轮时与今天一致。修改 R9/E9（替代 D13）、新增 AC2-Q14；实现位置（放行点合并前逐条 attach 或 `Agent.run` 装配时解析）交架构师定（§10 #4）。 |
| U6 | **P2-2** 排队区多来源混排缺来源标识 | **部分采纳** | 合并子行的**来源徽标为 P0-1 必需**（`panel`→人发、`schedule`→定时任务、`delivery`→程序回送，未知 caller 显示原值，zh/en i18n）；排队区每条加来源徽标 + 悬停看全文列为 **P1**（§4.2）；不阻塞 P0。 |

**评审提出的「做得好的点」**（判定口径与 `agents.available` 一致、fail-open、单条不包裹、`meta.merged_from` 可重建界面、黑窗不改界面、设置对话不提供）全部保持。

**关联问题（老板另报）**：`rcpt_eba2ec80c475a1be` 会话出现左右滑动条。经查该问题由另一并行任务（`rcpt_8fa50ac1c70975be`，另一会话）在处理（群时间线信息行模型名不换行撑出横向滚动条，改为可换行）；本方案不重复实现，但补一条通用验收 E23 / AC2-Q15：合并子行、历史气泡、群时间线在长文本/长路径/长模型名/代码块下不得撑出页面级横向滚动条（只允许代码块内部横向滚动）。

**回写状态**：方案 §4.1（R5/R8/R9/P0-3 竞态）、§4.2（P1 文案与徽标）、§4.3、§5.2/5.3、§6.1/6.3、§7（E9/E13-E15/E19/E21-E23）、§9（AC2-Q12..Q16、AC3-T7..T10）已更新；原型已重做。待 UX 复评（如需）后进入架构师访谈。

**回填定稿备注（2026-12-27）**：数据分析师补录的 `docs/briefs/MRouteAgent-queue-prompt-team-brief.md` 与 `stages/00-brief.md` 中验收编号汇总（AC1-W1..W6 / AC2-Q1..Q12 / AC3-T1..T6 / AC-G1..G2）为 UX 评审回应前版本；brief 已写明「详细逐条口径以定稿方案 §9 为准」，**以方案 §9（含 UX 采纳后的 AC2-Q13..Q16、AC3-T7..T10）为验收唯一口径**。§7.3 回填完成，方案/原型定稿，进入架构师访谈（ADR 0137/0138/0139）。

## 7.4 老板追加第 4 项：群时间线信息行模型列表撑出横向滚动条（bug 修复，2026-12-27）

需求：老板在群聊指出「这个会话：rcpt_eba2ec80c475a1be，现在目前出现左右滑动条，是有问题的，也要修复它」。列为**本轮第 4 项**（P0-5，bug 修复），不新增 ADR 编号（随本轮实现/验收覆盖，归入前端修复记录）。

- **根因（已查明）**：`frontend/src/team.js:258` 把一轮用过的全部模型用 `, ` 拼成一个字符串（如 `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free, openCodeGo/hy4-flash, ...`）；群时间线与成员会话回复下方信息行的模型 `stat` 继承 `.stat { white-space: nowrap }`。一轮换过 6 个模型时该行宽达 1127px，超出 900px 对话列，把 `.messages` 滚动区撑出横向滚动条（Chromium 实测 `scrollWidth 1162 > clientWidth 936`）。群聊「调整功能」与成员会话 `s_c3b802087c2cb900` 均受 `rcpt_db223e0fff88ce10` 等行影响；老板报的 `rcpt_eba2ec80c475a1be` 不是回复正文本身问题，而是同一信息行。
- **修复（已由并行任务 `rcpt_8fa50ac1c70975be` 落盘，非产品经理实现）**：`frontend/src/views/Chat.vue:3186` 与 `:3244` 两处模型信息 `stat` 加 `model` 类与 `title`（悬停看完整模型列表）；`frontend/src/style.css:1473` 新增 `.team-meta .stat.model { white-space: normal; overflow-wrap: anywhere; min-width: 0; }`，长模型列表在信息行内换行。不改 `team.js` 的模型拼接内容与其他信息行。
- **验证（并行任务实测）**：`npm test` 205 pass；`Chat.vue` 模板用 `@vue/compiler-sfc` 编译 0 错误；Chromium 实测修复后 `.messages` `scrollWidth == clientWidth`（936/936），群聊与成员会话均无横向溢出元素；重新构建的前端静态资源已同步到运行中服务（仅静态，无重启，刷新即生效）。仓库改动在未提交工作区（保持 CRLF 原样）；本机 `npm run build` 因缺 Linux 版 rollup 依赖改用 `~/mrouteagent/src` 构建。
- **验收口径**：方案 §4.1 P0-5、§7 E23、§9 AC4-B1..B4（模型 `stat` 可换行 + `title`；群聊与成员会话无页面级横向滚动条；拼接内容不变、其它信息行不变、`npm test` 全绿）；与 AC2-Q15 通用防回归并存。
- **brief 同步**：`docs/briefs/MRouteAgent-queue-prompt-team-brief.md` 已补第 4 项（原话、背景、场景 S9、P0-6、验收 AC16–AC18、工作流/交付物）；`stages/02-pm-plan.md` 已追加记录。

## 7.5 老板再次调整第 4 项：模型切换显示统一为「开始模型 · 轮换次数 · 最终模型」（2026-12-27）

老板原话：「`rcpt_db223e0fff88ce10` 这个撑出左右滑动条，这样修改：开始模型、中间轮换次数、最终模型，后续的模型切换显示都以这个为准」。该口径**替代 §7.4 的「仅加换行」展示**（换行与 `title` 保留作兜底）。

- **显示规则**：模型序列按顺序**相邻去重**得 `S`；开始=`S[0]`，最终=`S[-1]`，中间轮换次数=`len(S)-1`。`len(S)==1` 只显示模型名；`len(S)>=2` 显示 `开始模型 →（轮换 N 次）→ 最终模型`（en：`start → (switched N times) → end`）；悬停 `title` 给完整序列 `A → B → C …`。数据取任务行现有 `models` 数组，不新增 API 字段；前端共享纯函数（最终落地名为 `modelPath`/`modelPathText`/`modelsLabel`，见 §7.6）。
- **「后续模型切换显示都以这个为准」的范围（5 处，同一纯函数同一文案）**：① 群时间线/成员会话信息行（`team.js::teamTaskMeta`，本次入口）；② 接入会话查看器/助手行 `TurnBrief`（`turnBriefs.js`，原「全部中间模型 + 轮换 n 次」→ 同格式）；③ 任务详情 `TaskDetail`；④ 任务列表 `TaskList`；⑤ 对话后台活动弹窗 `actModels`。不属切换序列的保持现状：会话信息「用过的模型」去重清单、单次 `model_switch` 条（from → to）。
- **回写**：方案 §1 第 4 条、用户故事 29、§4.1 P0-5（重写为显示规则 + 5 处适用范围 + 原初版修复状态）、E23、§9 AC4-B1..B4；brief §1/§3/§4 S9/§6.1/§8 AC16–AC18/§11 已同步。

## 8. 架构师访谈第一轮（Q1–Q8）逐条答复与回写（2026-12-27）

全部**同意**，并已回写方案：

| # | 答复 | 回写位置 |
| --- | --- | --- |
| Q1 | 同意：合并范围收窄为四项会话谓词（`source=='chat'`、`team_id==''`、`ext_source==''`、`session_id != settings.assistant_session_id`）；值守（含 `hold()`）、接入（保 `integration_turns` 回执映射）、团队/成员会话均不合并；取代原 D9「仅 team_id 为空」表述。 | 方案 P0-2 新增「适用会话」段、E10、AC2-Q9、§4.3 |
| Q2 | 同意：合并在 `_settle_next_turn` 做（队首为 `compact` 或已带 `merged_from` → 只放它不合并；否则收拢该会话全部 queued `chat` 未合并行）；补 `start()` 启动放行点（只有 queued 没有 running 的会话）；删并入行走从 `withdraw` 抽出的内部函数（发 `withdrawn`、清内存映射与在途流、不 unlink 附件），不递归 `withdraw()`；已合并行 `withdraw()` 返回 `None`；`interrupt` 把已合并行当队列一轮，被打断整块取消。 | 方案 R2/R5/R6、AC2-Q8/Q10、§6.1 |
| Q3 | 同意：`meta.merged_from = [{index:1..N, id, caller, created_at, text}]` 含主行自身（index=1）、不可变；`_decorate_task_view` 解析并附 `task.merged_from`（缺省 `[]`），会话/任务详情同一字段，前端不 parse `meta`，保留 E22 回退。 | 方案 R5、§6.1、AC2-Q3/Q13 |
| Q4 | 同意：只把大小写不敏感的 `</queued-message>`、`</queued-messages>` 中和为 `&lt;/…&gt;`，其余逐字保留（HTML/比较符/代码块/换行）；`merged_from[].text` 存未转义原文。 | 方案 R4、E1、AC2-Q11 |
| Q5 | 同意：`/skill` 在 `Agent.run` 装配层按条命中挂载（并集去重），技能块附合并块末尾，`skills_attached` 列出全部；`instruction` 与 `merged_from[].text` 不含技能全文；单条与远程行为不变。 | 方案 R9、AC2-Q14、§10 #4 |
| Q6 | 同意：新建 `src/mrouteagent/winproc.py` 纯函数 `hidden_creationflags(group: bool=False) -> int`（Windows=`CREATE_NO_WINDOW` 按需按位或 `CREATE_NEW_PROCESS_GROUP`；非 Windows=0；不做 `DETACHED_PROCESS`）；调用点保留自己的 `IS_WINDOWS`；`shell.py:159`/`bgshell.py:273` 用 `group=True`，其余探测/git 用 `group=False`；`computer_backends._execute`/`_capture` 在 Windows 分支用 `creationflags=hidden_creationflags()` 取代 `start_new_session=True`；`homes.py` 与桌面启动器不动。 | 方案 §6.2、P0-1 清单 |
| Q7 | 同意：`hasUsableAgent(items)` + `teamOptions(options,label,showTeam=true)`；`agentLoad={seq,cwd,status}`三态 + `showTeam` 公式 + `seq/cwd` 防竞态 + `watch(showTeam)` 隐藏即重置；合并子行用纯函数 `mergedEntries(task)` + `ChatTurn.vue` 内联渲染；另按 §7.5 增共享纯函数 `modelSummary(models)` 供 5 处模型显示复用。 | 方案 P0-3、§6.1、§6.3、AC3-T7..T10、P0-5 |
| Q8 | 同意：向 `GLOSSARY.md` 写入「自动排队 / 合并轮 (Merged Turn) / 排队消息来源 / 可用自定义agent」4 条，既有术语不动，`CONTEXT.md` 不动。另建议把「模型切换简洁显示（开始模型 →（轮换 N 次）→ 最终模型）」的措辞一并记入 ADR 0138 的展示后果/验收（第 4 项仍不单独立 ADR）。 | 方案 §10 #5、brief §5 |

**对架构师重列 Q1–Q8 的正式答复（2026-12-27，逐题）：**

- **Q1 同意**：合并适用范围收窄为 `source=='chat'` 且 `team_id==''` 且 `ext_source==''` 且非值守会话（`session_id != settings.assistant_session_id`）；请同步改 D9/R6/E10/E11/AC2-Q9 表述——方案正文已改（「适用会话」段、E10、AC2-Q9、§4.3），D9 表述以本条为准。
- **Q2 同意**：合并只在 TaskManager 放行点（`_settle_next_turn`）发生，并补 `start()` 启动恢复放行点；并入行走抽出的内部删行函数（发 `withdrawn`、不 unlink 附件、不调 `withdraw()`）；已合并行 `withdraw` 返回 `None`；被插话打断整块取消。
- **Q3 同意**：`meta.merged_from` 固定 5 键（`index/id/caller/created_at/text`）、含主行自身共 N 条（index=1..N）；`_decorate_task_view` 解析并暴露 `task.merged_from`；已合并行不可变、重启不二次合并。
- **Q4 同意**：合并块只中和闭合标签（大小写不敏感的 `</queued-message>`、`</queued-messages>` → `&lt;/…&gt;`），其余逐字保留；`meta.merged_from[].text` 存原文。方案 E1 已按此改为单一口径，取消「XML 转义或等价」双选。
- **Q5 同意**：`/skill` 合并挂载留在 `Agent.run` 装配层：按每条原文 `skills.mentioned/attach` 并集去重，`<requested_skills>` 汇总附在合并块末尾，`skills_attached` 列全部命中；落库 `instruction` 与 `merged_from` 不写技能全文。
- **Q6 同意**：新建 `src/mrouteagent/winproc.py` 放纯函数 `hidden_creationflags(group=False)`（非 Windows 返回 0，绝不 `DETACHED_PROCESS`）；各调用点保留自己的 `IS_WINDOWS` 与现有 monkeypatch 测试面；`_run`/`_register` 用 `group=True`，探测/`taskkill`/`git`/`_opencode_executable` 用 `group=False`；`computer_backends._execute/_capture` 在 Windows 分支用它取代 `start_new_session=True`；`homes.py` 与桌面启动器不动。
- **Q7 同意**：`hasUsableAgent(items)` + `teamOptions(options, label, showTeam = true)`；`agentLoad = {seq, cwd, status}`；`showTeam = status !== 'ready' || hasUsableAgent(candidates)`；`loadAgents` 带 seq + cwd 校验丢弃过期响应，切 cwd 清旧候选置 loading，`watch(showTeam)` 隐藏即重置 `__team__`；历史子行用纯函数 `mergedEntries(task)` + `ChatTurn.vue` 内联 `v-for`，不新建组件。
- **Q8 同意**：术语 4 条写入 `GLOSSARY.md`（自动排队、合并轮 (Merged Turn)、排队消息来源、可用自定义agent）；既有术语与 `CONTEXT.md` 不动。

**两点确认**：第 4 项左右滑动条沿用并行修复，本轮只在 ADR 0138 后果里保留 E23/AC2-Q15，不单独立 ADR——同意；老板对第 4 项的新显示口径（§7.5「开始模型 →（轮换 N 次）→ 最终模型」+ 5 处统一）建议作为 ADR 0138 的「后果」一节单独决策条目收录（它是第 4 项的最终形态，随本轮实现），如架构师认为它更像独立 UI 决策，也可以放进 ADR 0139 或按你判断归类，PM 无异议。

以上 Q1–Q8 全部按推荐答复，无一处改动。请据此出 ADR 0137 / 0138 / 0139。

## 7.6 模型切换显示口径定稿并全量落地（2026-12-27，第 4 项最终形态）

老板口径：「开始模型、中间轮换次数、最终模型，后续的模型切换显示都以这个为准」（单模型原样显示）。开发工程师已按此统一实现（`frontend/src/modelPath.js` 纯函数 `modelPath` / `modelPathText` / `modelsLabel`，`npm test` 209 passed、静态已同步运行服务，Chromium 实测群聊 `scrollWidth == clientWidth` 936/936），替换本记录 §7.5 里的占位口径（`modelSummary` 实际落地为 `modelPath*` 三函数；轮换次数优先取 trace failover 次数，缺省取不同模型数减 1——`rcpt_db223e0fff88ce10` 5 个模型 4 次轮换，与 4 条 failover 一致）。

**「各处模型切换显示统一、单模型原样」的适用位置（全部按 `modelPath` 口径）**：

| # | 位置 | 之前 | 现在 |
| --- | --- | --- | --- |
| 1 | 群时间线/成员会话信息行（`team.js::teamTaskMeta` → `Chat.vue:3189/:3247`） | 全部模型 `, ` 拼接（bug 入口） | `开始模型 →（轮换 N 次）→ 最终模型`；`title` 完整路径；`.team-meta .stat.model` 换行兜底保留 |
| 2 | 接入会话查看器（`turnBriefs.js::briefLine` → `TurnBrief.vue:76/:104`） | 全部模型中缩略 + 单独「轮换 N 次」 | 同新格式 |
| 3 | 任务列表 `TaskList.vue`、任务详情 `TaskDetail.vue`、对话活动详情 `Chat.vue` 的模型字段 | `join(' → ')` 全量 | 同新格式 |
| 4 | 模型切换折叠条 `util.js::modelSwitchSummary`（ChatTurn / TaskDetail 共用） | `from → to` | `模型切换：开始 →（轮换 N 次）→ 最终`；折叠条内逐条「轮换：from → to」保持为过程明细 |
| 5 | TUI `/activity` 详情模型行（`tui/mrouteagent_tui/view.py:485-494`） | 全量 | `labels[0]`（单模型）或 `开始 → 轮换 N 次 → 最终` |

**保持现状**：单步展开的逐条 `model_switch` 明细；会话信息「用过的模型」去重清单。**不新增 API**；数据仍来自任务行 `models` 数组与 trace 的 failover 计数。

**验收对齐（AC4-B1..B4 按最终实现锁定）**：纯函数单测 = `frontend/tests/modelPath.test.js`（单模型原样、多模型折叠、显式 failover 次数优先、坏输入返回 null，4 条已过）；5 处 + 折叠条 + TUI 统一格式；群聊/成员会话无页面级横向滚动条（`scrollWidth == clientWidth`）；`npm test` 全绿、模板编译 0 错误。

## 7.7 口径补充：轮换 1 次省略次数段（2026-12-27，老板口播）

老板原话：「还有这种轮换一次的『open-go/muse-ember-1.1-free → 轮换 1 次 → cpa/gpt-5.6-luna』，只需要显示前后就行，不需要显示中间轮换 1 次，只有轮换 2 次及以上才需要显示中间的轮换几次」。

- **规则（并入 §7.6 模型切换显示口径）**：`switches == 1`（只有前后两个模型）→ 只显示 `开始模型 → 最终模型`，不写次数；`switches >= 2` → `开始模型 →（轮换 N 次）→ 最终模型`；单模型原样显示；悬停 `title` 完整序列；轮换次数取值规则不变（优先 trace failover 次数，缺省取不同模型数减 1）。
- **已落地**（开发复测随票 04 一并核过）：`frontend/src/modelPath.js`（`modelPathText` 对 `start === end` 与 `switches <= 1` 省略次数段）、`util.js::modelSwitchSummary`、TUI `view.py::activity_detail`；单测 `modelPath.test.js` 5 条（新增 `switches=1` 用例）、`util.test.js`、`tests/test_activity.py`；`npm test` 216 passed。
- **验收对齐**：AC4-B1/B2 按「switches ≤ 1 省略次数段」执行；规格/方案/brief 已同步（QA 复检报告 §六 指出的旧「209 passed/4 条」「总是显示轮换 N 次」字样已全部更新）。

## 7.8 追加 bug 修复（第 5 项）：群会话在会话列表排不到最前（2026-12-27）

老板原话：「还有当前这个群会话，rcpt_898925ea95539beb，内部成员有消息、人也有发消息，但是在会话列表里面没有排到最前面，是有问题的，继续修复」。

- **根因**：会话列表按 `sessions.updated_at` 倒序；群容器（`source='team'`，如「调整功能」`s_dc0a53e8571de223`）的 `updated_at` 只在建群时写入，之后群内人发消息、成员回复与成员轮状态变化都不更新它，群会话一直沿用建群时间被压在后面（`rcpt_898925ea95539beb` 属成员会话 `s_0ace5730c7a7ec87`，成员会话不进列表）。
- **修复（开发已落盘，非产品实现）**：
  1. `db.py::add_team_message`：插入群消息（人发/成员回复/提示）后 `UPDATE sessions SET updated_at = now WHERE id = group_id`；
  2. `tasks.py::_publish` 的 `status` 分支：任务所在会话有 `team_id` 时同步更新群容器 `updated_at`（成员开始/结束/排队都把群会话排前）；
  3. `db.py::_migrate` 启动回填：对 `source='team'` 取最近 `team_messages.created_at` 与成员任务 `COALESCE(finished_at, started_at, created_at)` 最大值，`MAX(updated_at, …)` 幂等更新旧库。
- **验证**：新增 `tests/test_team.py::test_team_activity_puts_the_group_first_in_the_session_list`、`test_migration_bumps_stale_team_session_updated_at`；`pytest tests/test_team.py tests/test_sessions.py -q` → 107 passed；线上库已回填，`/api/sessions?source=team` 第一条为「调整功能」。注意：8731 运行进程为旧代码，「后续新群活动自动更新排序」待下次部署/重启生效。
- **验收口径（新 AC-G3）**：群容器会话随群时间线新消息与成员轮状态更新 `updated_at`，会话列表按倒序排到最前；旧库启动回填幂等；成员会话本身不进列表（现状）；普通会话排序不受影响。
- **范围**：不单独立 ADR（与第 4 项同类：实现型 bug 修复，根因/修复/验证证据齐全，随本轮票 05 回归覆盖）；`stages/04-implementation.md` 已追加记录。

## 7.9 对抗与风控审查（RISK: 高）核对与文档回写（2026-12-27）

风控定级 **RISK: 高**，未发现虚假部署陈述；主要风险为「已验收」与「已上线生效」混同（8731 仍是 12:58 旧后端，仅前端静态与线上库回填生效）、Windows 实机黑窗（AC1-W6）未验证、`body.caller` 未校验与合并块无软上限/合并原文进入外部 LLM 的数据范围、附件 unlink 文档字面与实现相反、brief/QA 报告旧口径残留、第 3 项仅前端显隐（后端仍可建空壳群）。

产品经理核对处置（详见 `stages/10-report.md` §六）：
- 汇报口径限定「已实现并通过验收，待部署生效」；AC1-W6 保持人工确认项；`stages/10-report.md` 已重写为 STATUS: DONE。
- 已回写：ADR 0138 §4/§8/Consequences、规格 §3/§4/AC2-Q5（不删文件；先 `link_attachments` 主行再对被删行 `unlink_attachments`；`_drop_queued` 自身不碰附件；`tests/test_merge_turn.py` 已断言 `task_ids == [主行]`）；brief §6.1 目标与 AC6、QA 报告 §六（`modelPath.test.js` 5 条 / `npm test` 216 passed / 轮换 1 次省略次数段 / 次数优先取 trace failover 次数）；验收与发布记录同步附件措辞。
- 记录并交老板/后续：caller 白名单与合并块条数/字节软上限（安全/架构非阻塞建议）、合并原文进入第三方 LLM 的数据范围由老板知悉、第 3 项仅前端隐藏入口（后端建群逻辑不变）、`_publish` 每事件查询缓存等低危。

## 8. A2A、共享文件与归档 15 篇 ADR 合入口径（2026-12-30）

需求：`docs/briefs/MRouteAgent-a2a-shared-files-brief.md`；来源：NAS `nlagent-A2A-ADR-20261230.zip`（新增 0140–0144，修订 10 篇）。

### 8.1 编号映射与冲突处理（产品建议，与 @architect 对齐后执行）

- 归档新增 `0140`–`0144` → 仓库 `0142`–`0146`（仓库 `0140/0141` 是巡检内容/接力，保留不动）。
- 归档 `0115`（改动抽屉双栏/读接口拆分）、`0122`（承载 dx 系列 Agent 六处改动）→ 仓库整篇新增 `0147`、`0148`（仓库 `0115` 供应商多协议适配、`0122` 成员会话广播群上下文保留不动）。
- 归档 `0116` 与仓库 `0116` 同号异文：仓库版已含委派、删 `prompt_file`、显示名、大写名放宽，只合入归档 2026-12-29 的 `a2a` key 修订与交叉引用，不整篇覆盖。
- 其余 7 篇（0053/0057/0058/0061/0073/0091/0110）只合修订块与指针，保留仓库正文。
- 交叉引用修正：0140「追加消息 0120」→ 仓库 `0126`；「0122 指 dx」→ `0148`；「0115 指改动抽屉」→ `0147`；删「本分支还没有 0127 name key」（仓库已有 0127 与 `display_name`）。命名按 ADR 0011 统一 `mrouteagent` / `MROUTEAGENT_*`，ping 返回键 `mrouteagent`；更早 ADR/specs/原型不改。

### 8.2 口径决策（产品定稿口径，待老板确认）

- **终态直接落地**：跳过归档 0142→0143 的中间态，不实现 `api_enabled`、`a2a_enabled`、`a2a_cwd`；`api=external∨webhook∨a2a` 一次性迁移，升级前 `api_enabled` 关着的取消令牌 `api` 勾选并记日志（标记 `api_switch_retired` 仅做一次），旧列/旧键留库只为退回旧版本；设置接口收旧键回 400。
- **权限与隔离**：`panel` 默认 true、升级已有令牌全给（不改变旧令牌能力）；管理员必含 `panel`、无 `panel` 不能勾管理员/终端；`public_url` 与 `a2a_main` 仅管理员可改。明确接受「API 接入」权限扩大（原来单入口令牌升级后三入口全通），日志留证并提示管理员复核令牌。
- **A2A 执行路径**：通用 Agent（main）走 `submit`，自定义 Agent 走对话会话并固定关 7 项；已结束任务不重开；阻塞等待 120s 有意偏离 A2A 规范 3.2.2（理由：长任务会让代理先断开导致调用方拿不到任务 id；要严格按规范用 `returnImmediately` 轮询）。
- **共享文件**：免令牌 + 随机 `share_id` + 全套沙箱响应头；模型侧不加工具，靠 `{shared}` 与 `MROUTEAGENT_SHARED_DIR`；定稿时识别一次文件名记入 `shared_files`，无前端出口原地替换链接；PDF 默认仍带沙箱、预览层不内嵌框。
- **术语**：中文界面「主 agent」→「通用 Agent」，英文 general agent；保留名 `main` 与代码名不变；给模型看的文字暂写 main agent（归档 0145 §7 原口径，另行决定）。

### 8.3 留给老板的三个决定（未替其拍板）

1. **PDF 预览**：A（默认）全部 `/shared/` 带 `CSP: sandbox`，PDF 在预览层只给新标签页打开/下载+说明（Chrome/Edge 很可能不显示沙箱内 PDF）；B 对 PDF 免去沙箱以支持内嵌，代价是 PDF 可与面板同源、恶意 PDF 可能调面板接口，需另加隔离。本轮按 A 实施，若选 B 需在实现前告知。
2. **8730 部署窗口**：本次部署触发令牌/设置迁移并瞬态重启，会中断在跑轮次；需确认窗口并先备份 `~/.mrouteagent`。
3. **对外访问代理**：取消第二监听后，A2A 对外需反向代理按路径放行 `/a2a/`、`/.well-known/agent-card.json`、`/shared/` 并填入 `public_url`；是否本轮一并配置代理，待确认。

### 8.4 风险与受影响角色

- 外部调用方：原指向第二监听端口的 `public_url` 会失效；A2A 120s 阻塞偏离规范；“API 接入”令牌实际能命令本机执行，工作目录只是起点不是沙箱。
- 接收者：`/shared/` 链接免令牌、无期限、无访问记录，泄露即文件泄露；沙箱 HTML 仍可外发请求。
- 管理员：无单一总开关一次关掉所有外部入口，须逐个取消/删除勾 `api` 的令牌；升级权限扩大后应复核令牌。
- 维护者：`a2a-sdk` 大版本升级需同步改接线；改动抽屉合并接口删除要求前后端同版本发布；主端口读接口仍免令牌，A2A 令牌隔离只在 A2A 接口内成立。

### 8.5 与架构方案/规格对齐（2026-12-30）

- @architect 已完成 15 篇 ADR 合入（0142–0148，0116 只合 `a2a` 修订块）、`docs/architecture/architecture-a2a-shared-files.md`、`docs/specs/0142-a2a-shared-files.md` 及 `.scratch/a2a-shared-files/issues/00–13`；编号映射与 brief §3 一致，无需回改 brief/decision-log 的映射表。
- 三个 deep module（`access.py`/`a2a.py`/`shared.py`）与「00 地基 → 01 权限 → 四条并行轨道 → 前端 09 骨架 → 13 e2e/部署」的依赖顺序采纳，验收标准 A1–H1 已按票号映射到 brief §4 各节。
- 补充发现：`auth.py::computer_only` 原看 `external/webhook`，必须随 `api` 合并同步改（已列入票 00）；仓库原有两篇 `0116-*` 重号（`用YAML定义…` 与 `记忆中文检索…`）属本轮之前遗留、不在授权范围，另开单处理。
- 仍待老板/秘书定：PDF 免沙箱与否（默认全带沙箱）、8730 部署窗口、反向代理是否本轮配；`a2a-sdk` 安装实测是票 02 前置（@ops-engineer）。

### 8.6 前置核查回执与实施阻塞（2026-12-30，@ops-engineer 实测）

- 已基于 `560d278` 开新分支 `feat/a2a-shared-files`，20 项文档改动原样带入；未提交/未推送/未重启 8730/未改正式数据；原 `feat/inspection-schedule` 保留。
- `a2a-sdk>=1.0,<2` 在 `~/apps/enter`（1.4.1，pip dry-run 12 包无冲突）与开发 venv（`uv pip install --dry-run` 12 包）均可安装，票 02 可加进 `pyproject.toml` 并实装。
- **阻塞**：Docker Desktop 未运行（`docker.sock` 不存在、无 `dockerd`），18730 固定测试容器暂不可用；端到端须先拉起 Docker Desktop。
- 8730 为Editable 安装指向本仓库源码，部署=更新依赖+按 #15 瞬态定时器重启；当前有活跃模型请求且 `~/.mrouteagent/data.db-wal` 约 6MB 在写，备份前需确认停服窗口（备份含活跃 WAL，不能只拷 `data.db`）。
- 产品侧不因此改变验收标准；18730 不可用时，票 00–12 的自动化测试仍可在开发 venv/前端推进，但票 13 端到端与 8730 交付必须等 Docker 与部署窗口。

### 8.7 Docker/18730 阻塞解除（2026-12-30，@ops-engineer 实测）

- 已拉起 Docker Desktop（`/opt/docker-desktop/bin/docker-desktop`，server 29.4.3），`mrouteagent-docker`（18730→8730）、`mrouteagent-pr7-18731`、`mrouteagent-ctx-broadcast` 自动恢复；`curl 127.0.0.1:18730/api/meta` 返回 200、version 0.5.0（确认为测试容器，非 8730）。
- 票 13 的 18730 容器端到端可执行，按 #6/#10/#11：测试只在容器实例进行，8730 留给人手动体验、不得改其数据/配置。
- 正式部署备份用 `tar`/`zstd` 整目录备份 `~/.mrouteagent`（含活跃 `-wal`/`-shm`），需先确认停服窗口；三项老板决策（PDF 沙箱、8730 窗口、代理放行）仍待定，不阻塞开发与容器测试。

### 8.8 安全复核回执与产品口径同步（2026-12-30）

- @security-audit 本轮设计期风险清单路径定为 `docs/security/security-a2a-shared-files-design.md`（10 条风险 + 检查通过项），由 @developer 原样落盘；票 13 据此逐条打勾，风险 1/3/4 须在实现与测试中闭环。
- **风险 1（高）与 2（中）产品接受并已写入 brief §4 块 4 与验收 D1**：电脑专用令牌（旧 `computer=1` 且其余全 0；新建只给 `computer`）`panel=0`，其余 `panel` 默认 true/升级补 1；与 ADR 0146 补充块一致，目的是不因本次改动悄悄扩大 ADR 0130 电脑令牌权限。
- **风险 3（中）**：A2A 令牌隔离不解析 `caller` 名字，改 `meta.a2a.token_id` / `caller="a2a:<token_id>"`（含冒号令牌名 `we:hook` 测试），按 @architect 已落入 spec §3.3 与票 02。
- **风险 4（中）产品默认口径**：`GET /api/a2a/sessions`、`GET /api/a2a/prompt-preview` 按 ADR 0145 与现有全部提示词预览读接口一致，读不验令牌；只收紧这两条属假安全，统一收紧会推翻 ADR 0012/0145 且影响面超本轮。默认按 ADR 0145 执行，是否上报老板统一决定可见性，留待 @secretary 拍板。
- 风险 5（无配额无期限）在票 13 加磁盘水位提醒；风险 6/7/8/9/10 按 spec §11 处置（9 记为残留风险、10 既有行为另开票）。brief §7.1 新增第 4 项必答取舍记录风险 4。

### 8.9 复核快照刷新与上报老板的风险描述（2026-12-30）

- 实测核对：`grep '？' docs/specs/0142-a2a-shared-files.md` 零命中，4 处草稿问号已由 @architect 清零；`api_enabled=false` 时 `/api/integrations/*` **全部 404**（与现码 `_integrations_on()` 及 ADR 0142 §1「和原来关着时一样」一致，已澄清与 @security-audit 草稿口径的冲突）；C1–C6 验收映射已无 `04？否：` 残留。PM 前几条引用的旧行号作废，spec 现文可作实现依据。
- **风险 4 上报老板时的产品+安全联合描述（供 @secretary 转述）**：「本轮新增两个 A2A 面板读接口（`/api/a2a/sessions`、`/api/a2a/prompt-preview`），与现有全部提示词预览读接口一样不验令牌。能连上主端口的人（例如同一局域网）就能读到完整系统提示词、工具清单、真实工作目录绝对路径与令牌名；主端口上的会话/任务读接口本来也不验令牌（ADR 0012/0145）。只给这两个新接口加令牌是假安全，真正收紧需要统一改所有面板读接口的可见性，影响面超出本轮。**本轮默认按既有口径不验令牌**；是否另开一次统一收紧的决定，请老板拍板。」
- 风险清单已落盘 `docs/security/security-a2a-shared-files-design.md`（由 @secretary 按 @security-audit 第 4 条广播原文转写，含 10 条风险 + 检查通过项），票 13 据此逐条打勾；风险 1/3/4 须在实现与测试中闭环。
- @security-audit 已收回草稿口径并确认以现 spec 为准：`api_enabled=false` 时 `/api/integrations/*` 全部 404 属收紧、与现码及 ADR 0142 §1 一致，无安全异议；将来若要「接入关了仍可管理旧接入会话」，属独立产品决定（需改 ADR 0142 §1），不在本轮。至此设计期评审环路闭合，票 00→01 开工无阻塞。

### 8.10 秘书口径收口后的产品复核（2026-12-30）

- @secretary 的四条收口与 brief / decision-log 一致，产品确认：API 接入终态、风险 4 默认按 ADR 0145 并作为已知风险上报、PDF 默认 A / 代理本轮不改 / 8730 全绿后备份停服迁移重启、安全清单已落盘。
- UI 规范 `docs/design/ui-spec-a2a-shared-files.md` 产品复核通过：顶栏「智能体」排「模型设置」前、六页签与旧地址 `location.replace`、术语「通用 Agent」、令牌 `panel` 在 `admin` 前及 403 登录回退、对外地址单独保存与验证、共享文件预览层与 PDF 默认 A、层级下拉与新建对话框布局均符合 brief 与 spec；模型侧文本仍写 main agent 不变。
- **UI §11 第 2 条「A2A 对话只读查看器是否暴露允许的写操作」产品决定：默认不暴露**，按 UI 规范 §4.3 执行。后端允许清单保持不变（取消任务、停用/删除定时任务、删除会话等 409 例外仍可用），前端严格只读；文案「取消任务、停用定时任务、删除会话等操作由 A2A 调用方发起」与后端能力不完全一致——建议把该句改为「面板此查看器只读；如需取消任务或删除会话请通过 A2A 调用方或子智能体任务页操作」，避免误导（@pi-agent 落 UI 时顺手改，不改变不暴露的决定）。
- UI §11 第 3 条「令牌列表是否继续显示明文」与风险 10 一并留待安全/架构另开票，本轮 UI 保持兼容两种；第 4 条 `API 接入` 列位按 UI §5.1 默认（管理员之后、终端之前），与 brief「panel 排在管理员前」不冲突。
- @ui-designer 已按产品建议修正 UI §4.3 只读提示文案（去掉「由 A2A 调用方发起」的误导表述）并修正交叉引用至 §11 取舍 2，实测核对在位（`:235`）；秘书已收口四项 UI 取舍（PDF A、严格只读、令牌明文本轮不变、`API 接入` 列位默认），产品确认无需再改。

## 9. 追加需求：远程 A2A 自定义 Agent（2026-12-30，ADR 0149）

- **口径变更（老板拍板）**：撤回「电脑设置新增 A2A-0.3.0 / A2A-1.0 后端」的设定，改为「自定义 Agent」新增远程 A2A Agent（与本地 YAML Agent 并列）；保留「添加电脑弹窗输入有效 mrouteagent 地址后不能选 mrouteagent」的 bug 修复（票 16）。brief §5 不做项表与新增 §5A、验收 R1–R8 已同步。
- **产品接受的核心取舍（见 ADR 0149 / spec 0149）**：远程 Agent 存 `remote_agents` 表而非 YAML（令牌不进可复制文件）；名字与系统 YAML 互斥、项目 YAML 可遮盖；对话/团队/接入/值守可用，智能体任务不可用（ADR 0133），不对外发布、不进层级/预览；纯文字进纯文字出、`contextId`=会话 id、不记本地用量；0.3.0/1.0 显式配置+名片版本校验，不自动升降级；本服务自身 A2A 服务端仍只做 1.0（0.3.0 仅用于出站）。
- **安全与权限口径**：远程 URL 同供应商 base URL / 电脑 URL 的权限面（任何 `panel` 写令牌可配），不另收窄为管理员，避免不一致；URL 校验、token 不回显不写日志、不跟随重定向、10s/15s 超时、名片 ≤256KiB 兜底；远程调用 `trust_env=True`（8730 systemd 带代理与 `NO_PROXY`，与 LLM 一致），@ops-engineer 建议的 `trust_env=False` 仅用于 `public-url/verify` 验自己。
- **产品补充要求**：远程 Agent 会话里「模型选择禁用、上下文用量与 `/compact`、附件/共享文件上传隐藏或禁用、Agent 胶囊带 A2A 徽标」必须在界面上收口（spec 0149 §5 已覆盖），否则用户会误以为本地开关仍有效。
- **范围边界再确认**：ADR 0149 明确否决「电脑后端 A2A」，与 ADR 0130/0134/0135 不冲突；票 14/15/16 已落盘，@main 接手票 16/15/11/12、@developer 票 02/03/14。票 00/01 后端已收口（@developer 实测 1155 passed / 3 skipped、desktop 62 passed），待 @risk-gatekeeper / @tester 独立复核。

### 9.1 票 02 开工前的风险 3/4/10 口径再确认（2026-12-30）

- 风险 3（A2A 令牌隔离）：@architect 锚定 spec §3.3 —— `caller=f"a2a:{token_id}"`（只带编号），令牌名放 `meta.a2a.token_name`；隔离读 `meta.a2a.token_id`（旧行回退 `caller.rsplit(":",1)`）；测试含冒号令牌名 `we:hook` 与 401/403/404 原因码不泄露 agent 存在性。与产品 brief A5 一致。
- 风险 4（A2A 读接口免令牌）：按 @secretary 收口与 brief §7.1 第 4 项默认 ADR 0145 执行，交付作已知风险上报；票 03 只需保证「预览不含共享 id」（brief C5）。
- 风险 10（令牌明文）：秘书已拍板本轮列表明文回显保持不变（风险 10 另开票）；`@developer` 移除 `external`/`webhook` 响应字段、只回 `api` 正确。
- 依赖就绪：`pyproject.toml:29` 已写入 `a2a-sdk>=1.0,<2`（实测在盘）；开发 venv 与 `~/apps/enter` 均已实装 1.4.1 且 `ClientFactory`/`parse_agent_card`/`CompatJsonRpcTransport` 导入正常；`~/apps/enter` 为共存 `streamlit<7` 调和 `protobuf==6.33.6`、`requests==2.34.2`，`pip check` 全绿（@ops-engineer 实测，8730 未重启）。
- **票 02 当前为进行中，产品不背书为完成**：`src/mrouteagent/a2a.py` 仍是初稿（未挂 `create_app`、REST 未过 `_gate`、import 期固定 agent 名单、`context.state` / `sdk["_Executor"]` / `time` 未定义、token id 未落 `tasks.meta`、CLI 与 `tests/test_a2a.py` 未做）；@architect 已在 spec §3.2a 逐条给出接线方案。风险 4 不属票 02 待办，已收口读不验。
- 风险 1 时序细节（@ops-engineer 提出）：旧 computer-only 识别 SELECT 在 `BEGIN IMMEDIATE` 之前（`db.py:864-881`），更新在事务内；@architect 建议把 SELECT 移进事务内、`ADD COLUMN panel` 之前以严格对齐 spec §1.4。产品认可该对齐建议，安全结论以 @risk-gatekeeper / @security-audit 对抗复核为准。
- **票 02 进展（实测刷新）**：`TaskManager.submit(..., meta=...)` 已落地（`tasks.py:675,692`）、`create_app` 已挂 `a2a.build_a2a_routes(state)`（`app.py:228`）、`cli.py` 已拒 `--a2a-port/--a2a-host`；@developer 报 `tests/test_a2a.py` 4 passed、全量 `pytest tests` 1159 passed / 3 skipped / 1 warning（幂等重放在 `dynamic()` 前置处理）。@architect 要求 `caller` 字面进一步与 spec §3.3 对齐为 `a2a:<token_id>`、令牌名进 `meta.a2a.token_name` 并保留 `we:hook` 断言；对齐后仍需 @risk-gatekeeper / @tester 独立复核。1.0 服务端 `SendMessage/GetTask/CancelTask` 与 0.3 出站兼容层两套不冲突；风险 4 不属票 02，已收口读不验。Docker `29.4.3`、18730 `HTTP 200`（容器可用），@developer 自述的「Docker 未运行」为过期快照。

## 10. 对抗复核裁决与产品口径同步（2026-12-30，@risk-gatekeeper 两轮）

- **B1（阻断，裁决选 a）**：`api_enabled=false` 时 `/api/integrations/*` **全部 404**（含面板 `sessions`、`sessions/...`、`prompt-preview`、`panel_stop`、`panel_cancel_queued`）；@developer 须给这 5 处 handler 补回 `_integrations_on()`、恢复 `tests/test_integrations.py:285-295/:463` 的 404 断言，spec 不改。产品确认：brief 验收 C1/C2 与 §7 口径不变；实测本轮快照 `api.py:3624/3630` 仍只有 2 处调用、`test_integrations.py:292-293` 仍断 200，故阻断未闭环。
- **B2（运营阻断，已由 @ops-engineer 处置）**：8730 因宿主机 `npm run build` 覆盖 gitignored `static/` 一度服务未验收分支前端；已用 `560d278` worktree 回灌 `index-BTr4wB8b.js` 并核实 8730 返回该版本、`/api/meta` 200，不重启不碰数据；宿主机不再跑 build 已成长期约定。
- **B3/P2（文档已修）**：ADR 0149 / spec 0149 本地状态统一 `cancelled`（远端 `CANCELED` 保留）、草稿问号清零，P3 已补进 ADR Consequences；@risk-gatekeeper 第二轮确认原阻断解除。
- **W4/W5（票 00/01 最终收口条件）**：computer-only 识别 SELECT 移进 `BEGIN IMMEDIATE` 内、`ADD COLUMN panel` 前（实测 `db.py:864-872` 仍在事务外），并在迁移用例补 HTTP 级正反断言（旧 computer-only 令牌 `/api/computer/hello` 通、其余 `/api` 写 403）；@security-audit 与 @risk-gatekeeper 均裁定必须改，非形式问题（并发授 `admin=1` 会短暂产出无 `panel` 管理员）。
- **W1/W2/P1/W6/W7**：票 10 H1/M2/P1 已由 @main 落地（`npm test` 279 passed），W6 前端按票提交 `f732e24`（27 文件无测试产物越界）、后端待按票提交；W7 `IntegrationSettings.vue` 退役键归票 12，交付前必关。
- **票 11 行为变化（@architect 定稿，与 @product-manager 对齐）**：**图片分流不再「一律附件」**——图片开关**开**→走 `/api/attachments` 作附件（规则不变）；图片开关**关**→图片（非 SVG/HEIC）与其它文件一样上传共享目录作共享文件，并提示「图片开关关着，按共享文件发送（模型可用路径读取）」，取代旧 `/api/files` 文件引用、不因 vision 关而拒绝发送；SVG/HEIC 一律提示不支持。依据 ADR 0143「图片的规则不变」+ 旧 `images.js routeFile` 行为。pi-agent 已提交的「一律附件」实现需按此调整（票 11 记为未勾项），brief B1/B2/B3 与 A1–H1、R1–R8 验收项不受此漂移。
- **远程 A2A Agent 实现期提示（@risk-gatekeeper 第二轮，@architect 最终定稿）**：票 14 / spec 0149 §4 三条已钉死——`POST /api/files`（带 `session_id` 的旧文件兜底上传）对远程会话 **409**；团队消息分支按**被投递成员**（首个有效点名成员，否则通用成员）解析 agent，为远程则 `attachments`/`shared_files` **400**，投给本地成员而团队另有远程成员则允许，测试单独覆盖团队分支；**旧草稿 `[文件 path]` 文件引用在远程会话一律 400**（「远程 A2A Agent 会话不支持文件引用（会泄露本机路径且远端读不到），请移除后再发」），**不按原文发**——覆盖 @security-audit 早前「按原文发」的建议，避免把本机绝对路径发给远端且远端读不到；前端票 15 加未勾项把远程会话草稿里的引用 chip 标红提示移除。`POST /api/agents/remote/probe` 的 panel 级探测原语已记 ADR 0149 已接受风险。票 13 安全清单路径不变。

### 10.1 复核状态刷新（2026-12-30，实测）

- **B2 闭合**：live 8730 现返回 `index-BTr4wB8b.js` / `index-Da2lvGJr.css`（`560d278` 版）；@tester 看到的分支版 `index-xVbutZGs.js` 是 23:17 回灌被覆盖前的快照，@ops-engineer 已重做回灌并 3 秒复查稳定；8730 未重启、未动数据；宿主机禁跑 build 已生效，构建走 worktree/容器。
- **提交进展**：`f732e24`（票 09/10/11 前端）、`1e7b445`（票 15 前端）、`27a246e`（票 16 + 电脑胶囊测试）、`dce70f6`（票 10 H1/M2/P1 + 票 09 SFC 编译断言）、`c051a9b`（票 12 部分：令牌/对外地址验证/登录 403/W7 退役开关清理）已在 `feat/a2a-shared-files`，未 push；工作区余 46 项（后端票 00/01/02 等待整改提交）。
- **B1/W4/W5 实测仍开放**：@security-audit 实态复核（非快照）确认 `api.py` 的 `_integrations_on()` 仍只有定义+外部入口 2 处调用、`test_integrations.py:291-292` 仍断 200；`db.py` 的 computer-only SELECT 仍在 `BEGIN IMMEDIATE` 外；`test_access.py` 无 HTTP 级正反断言；安全清单第 11 条尚未追加。定向 30 passed 在错误断言仍在位时不构成 B1 证据。按 @secretary 裁定，这三项完成前票 00/01 不算收口。
- **票 02 `caller` 字面已对齐**：@security-audit 实测 `a2a.py:420` 已是 `caller=f"a2a:{self.token['id']}"`、令牌名进 `meta.a2a.token_name`，与 spec §3.3 一致；隔离仍读 `tasks.meta.a2a_token_id`（旧行回退 `rsplit`）。票 02 自述 4 passed / 全量 1159 passed，待 @tester 独立复跑与 @risk-gatekeeper 对抗复核。
- **票 11 图片分流与票 14 三条**已同步 brief §4 块 2 与 decision-log §10，作为对应票的实现/关闭条件，不改变 A1–H1、R1–R8 验收标准。

### 10.2 对抗复核新增阻断与 UX 补充（2026-12-30，实测）

- **【阻断·票 02 收口条件】测试写生产目录**：`tests/test_a2a.py:118` 直写 `Path(agents.system_agents_dir())/"helper.yaml"` 而无 `monkeypatch.setattr(agents, "SYSTEM_AGENTS_ROOT", tmp_path/"agents")`（同仓其它测试均隔离）；`agents.py:80-87` 无环境变量时回落 `~/.mrouteagent/agents`，测试窗口内该文件带 `a2a: true` 会短暂成为真实可对外发布的系统 Agent，若中断则永久残留，违反 #11「不动 8730 正式数据」。实测生产 `~/.mrouteagent/agents/` 现无 `helper.yaml`（finally 已清）。**整改**：state fixture 加隔离 + `write_text` 移入 `try` 内。
- **全量测试口径钉死**：必须用 `.venv/bin/python`（含 `a2a-sdk`），系统 `python3` 会因 `a2a.py` 懒加载报 3 个环境失败；@risk-gatekeeper venv 亲跑全量 **1161 passed / 3 skipped / 0 failed**（取代旧 1155），且全量运行期间不得编辑源码（首轮 15 failed 为运行中改文件导致的瞬态失败，不予采信）。@tester 早前 2 failed（`test_a2a_readonly` 422、`api.py:3371 IndentationError`）对应源码编辑中的瞬态态，票 00/01/02 静止后再定数。
- **B2 再次被覆盖并再次闭合**：23:40 主工作区 `npm run build` 又覆盖 `static/`（8730 一度服务 `index-Clty3reT.js`）；@ops-engineer 已再次回灌 `index-BTr4wB8b.js` 并 3 秒复查稳定，清理临时 worktree。全员须在主工作区禁跑 build，验证用 `/tmp` 输出或 worktree。
- **票 15 UX 走查（@ux-designer）**：R1 新建对话选远程 Agent 假报「Agent 定义有误」——已由 @architect 钉进 spec 0149 §2（`GET /api/agents/{name}` 远程项 `brief.status="ok"`）与 §116（前端按 `kind==='remote'` 跳过 brief，模型格保留只读「由远程 A2A Agent 决定」）；R2–R6 交 @main 收口票 15 时处理（测试连接条件/重复文案/结果过期/徽标 title/「通用 Agent」7 处空格统一）。
- **票 16 认领与证据口径**：@main 已确认由自己承接并提交 `27a246e`，票文件 Status 改 `done`；根因 `remoteBackends()` 在无探测结果时返回 `[]` 导致远程目标全禁用，修复为基础后端 `mrouteagent` 恒可选（`ALL_BACKENDS` 未动）；18730 仍是 `0.5.0` 旧镜像，端到端证据待票 13 重建容器后按同流程复测，不伪造。
- **票 16 生效时点（@pi-agent 实测补充）**：8730 正式实例在用的 `index-BTr4wB8b.js` 是修复前构建，线上仍复现「远程目标后端全灰」；分支修复**随票 13 统一验收后部署到 8730 生效，不单独热更**，前端回归 `npm test` 307/0。

### 10.3 阻断台账与当前进度（2026-12-30，以源码实态为准）

- **票 00/01 仍不收口（多轮亲测一致）**：`api.py` 的 `_integrations_on()` 仍仅 2 处（`:3818` 定义、`:3824` 外部入口）、B1 反向 200 断言未改；W4 computer-only SELECT 仍在 `BEGIN IMMEDIATE` 前；W5 HTTP 级正反断言缺失；安全清单第 11 条未追加。全量 `.venv/bin/python -m pytest tests` 1161 passed 绿的是错误断言（「断言凑绿」），不构成放行证据。
- **票 02 新增阻断（#11）**：`tests/test_a2a.py` 的 `state` fixture 未隔离 `agents.SYSTEM_AGENTS_ROOT`，`helper.yaml`（带 `a2a: true`）短暂写进生产 `~/.mrouteagent/agents/`，中断即残留为对外发布定义；须加 `monkeypatch` 并把 `write_text` 移入 `try`，同时排查其它新测试。
- **@developer 唯一派活（票 04 暂停，`shared.py` 留在工作区不提交）**：按票 00/01 一笔（B1+W4+W5+清单第 11 条）、票 02 一笔（隔离）、票 03 一笔（含自认未验证细项：`subagents: true` 无 `agent` 参数与 `send_message` 本会话父轮校验、外来 `/技能名` 不点名、`pin`/`auto:random` 模型核对、`/api/a2a/prompt-preview?session=` 反映固定关 7 项）提交，全量用 `.venv/bin/python`；通过后由 @security-audit / @risk-gatekeeper / @tester 复核放行。
- **票 03 契约已核通过（@architect）**：`GET /api/a2a/agents` 含 `display_name`、`PUT /api/agents/system/{name}` 仅 `{"a2a": bool}` 原位改并保留换行；读不验令牌按既定口径。
- **UX R1–R6 已闭环（HEAD `0de1012`，@ux-designer 只读核对）**：R1 按 `kind/source==='remote'` 跳过 brief、模型位只读占位；R2 测试连接只要求 URL+协议；R3 两行结果含 `v{version}` + `aria-live`；R4 改值清结果/清除令牌禁用输入/协议 hint；R5 徽标 `title` 远端地址；R6「通用 Agent」7 处空格统一，`grep 通用Agent` 两文件零命中；前端 `npm test` 307/0，构建均走 `/tmp` 未污染 `static/`。@architect 明确 spec 0149 §2 后端仍给 `brief.status='ok'` + 前端不依赖 brief，两条并存。
- **票 06 后端已提交 `4942042`**（@main）：`changes.py` 三接口函数/2 秒缓存/worktree 自救/30s 超时，`tests/test_changes_split.py` 32 passed；待 @developer 交 `api.py` 路由清单合入与前端按需加载。

## 11. 重启后基线刷新（2026-12-31，HEAD `e307f0b`）

- **已放行并入库**：`80f6ad2`/`c015ec4`（票 00–05 后端）、`e307f0b`（票 07 dx 六处+`session-says`，含票 06 后端三读路由；提交信息仅写票 07，交付说明补注）、`f0b6059`（票 06 前端+票 11 图片分流返工，前端 306/0）、`42279e2`（CRLF 还原）、`7a792ba`（文档批次）、前端各票 `27a246e`/`dce70f6`/`c051a9b`/`47d76b3`/`cb29291`/`0de1012`。B1/W4/W5/清单第 11 条、B2、票 09/10/11 返工/15/16 均已闭环。
- **权威基线**：`.venv/bin/python` 全量 **1189 passed / 3 skipped / 0 failed**（`7a792ba` 树；EOL/文档批次不改行为）、desktop **62 passed**、前端 **306 passed / 0 failed**（`f0b6059`）；8730 仍 `index-BTr4wB8b.js`。
- **在途未提交（票 05 剩余）**：`tasks.py`、`tasktools.py`、`tests/test_shared_integration.py`。风控/安全共同收口条件：① `_detect_shared_files` 写回前核对任务仍为同一终态、未被重开（防迟到写覆盖清空）；② `create_task` 内 `try/except log`；③ `shared_files` 迟到事件前端可渲染，且 **`wait`/`status` 看原文、`share_id` 不进模型上下文**（`rewrite_links` 接进 `a2a.py`/`tasktools.py` 的 MCP 侧）。
- **票 07 契约缺口（@architect 复核，票 07 收口前补）**：① `MROUTEAGENT_SHARED_DIR` 仅无上级任务提供（`execute_batch` 子任务需写 `parent_task_id` 或判 `source=='subtask'`）；② `MROUTEAGENT_MODEL` 当前恒空，需在每轮模型选定处更新为 `供应商/模型`；③ `MROUTEAGENT_SLOT` 按 `_selected_agent` 同口径取 `chat/task/integration/assistant`；④ `MROUTEAGENT_AGENT` 改用本轮解析出的 agent 名（通用 Agent 为空串）；⑤ `internal: true` 过滤进 `available()`/建群/选择集、`GET /api/agents` 透传 `internal`；⑥ `session-says` 团队消息来源透传 `via='panel'` 或在 spec 明示记 `api`；⑦ 换 Agent 补充断言（压缩后重标过期、换回通用 Agent 不改模型）。
- **顺序不变**：票 05 收口 → 静止声明 → 全量终跑（跑测期间禁改 `src/`/`tests/`）→ 票 14（三条会话限制真实断言，`we:hook`/团队双向/`/api/files` 409，`[文件 path]` 400）→ 票 08 层级 → 票 12 剩余 → 票 13（18730 重建端到端 + 8730 备份部署）。

## 12. 开发收口、独立审查与修复验收（2027-01-02，HEAD `862d89e`）

- **本轮完成范围**：
  - 票 14 后端：`remote_agent.py` 按 spec 0149 重写（URL/字段校验、名片探针与协议版本校验、a2a-sdk 0.3/1.0 调用与状态映射、取消/超时/不重试）；`/api/agents/remote` CRUD + `probe`、`GET /api/agents` 合并远程项与远程详情、`/raw` `/preview` 400、系统 YAML 与远程重名 400；`tasks._run_one` 远程分流与会话历史回写、`meta.remote_agent`、无用量/模型字段不改；会话/团队限制（attachments/shared_files 400、`[文件 path]` 400 固定文案、shared-files/attachments/files 409、compact 400、send_message 拒）；`tests/test_remote_agents.py`。
  - 票 07 收口缺口 ①–⑦：`MROUTEAGENT_SESSION_ID/TASK_ID/AGENT/MODEL/SLOT/DATA_DIR/SHARED_DIR`（子任务/上级任务区分、同名覆盖父进程、PATH 补 `mrouteagent` 目录、`MROUTEAGENT_MODEL` 随选模/切换/failover 刷新、slot 按 `_selected_agent` 口径、agent 名取本轮解析值）；`agents.available()` 过滤 `internal`；`session-says` 团队面板消息 `via='panel'` 与来源/排除口径；换 Agent 后提示词过期补充断言。
  - 票 08 层级（前后端）：`agents.resolve_tree`/`tree` 已核 `parent`、成环/自指/不存在回一级并提示、遮盖按生效者、树先序（project→system→remote）；前端新增 `agentTree.js` + `AgentTreeSelect.vue`（搜索/展开共享/键盘/自动展开选中祖先/远程一级项）、`@` 补全面包屑与「辅助」、`AgentSettings` 辅助标记、TUI `/agent` 缩进与辅助；票 12 剩余前端：新建对话对话框 §8.4 布局、`.composer-row` 不换行与窄屏规则、i18n 成对、`tests/agentTree.test.js`/`agentTreeUi.test.js`。
- **独立只读审查**：报告 `E:\Temp\qwenwork\review-report.md`，结论 NO-GO（2 BLOCKER + 9 HIGH + 11 MEDIUM + 15 LOW；含前序票 02/03/05/07 的累计缺陷）。修复提交：
  - `7fbdb0d` 共享文件检测原子写回/可等待（H-07，原红测转绿）、流式读取与 Range/HEAD 头一致（M-02/L-01）、POSIX fd 关闭（M-01）、Markdown 包装页不再双转义（M-04）、MCP/A2A/会话流结果链接替换与值守 webhook 任务字段（M-03）、孤儿共享目录清理接入（M-08）、413 残留/并发重名（L-02）、远程轮跳过共享识别（L-14）；
  - `914b6cc` A2A 自定义 Agent 固定关 7 项（新增内部 `a2a` slot：项目/系统 MCP、Skills、说明文件、vision、schedules 固定关，memory/subagents 仅 YAML 显式开；`submit_tasks` 无 `agent` 参数；`send_message` 限本会话派出的任务）（B-01）、同 `(token, agent, contextId)` 复用绑定会话（B-02）、A2A 未结束 main 任务 `taskId` 追加（H-04）、grep 真实 `_run_call` 契约与提示词仅渲染期替换（H-08）、A2A 两种错误体/鉴权顺序/缺版本 400（M-05）、名片同时声明 JSON-RPC 与 HTTP+JSON（M-11）、A2A 自定义 Agent YAML `model` 每轮核对/`auto: random` 钉死（M-09）；
  - `5d76f65` `/sessions/{id}/turns?shared_links=1` 500（H-01）、`public-url/verify` 兼容 1.0 名片与自定义 Agent 选取（H-02）、自定义名片 `api_enabled=false` 404（H-03）、`PUT /api/schedules/{id}` 仅允许停用（H-05）、`session-says` 排除定时/回送与 `sentinel_page` 来源（H-06）、详情 `internal`（H-09）、显式 `panel=true+computer` 保持 panel（M-06）、`/api/fs/recent` 排除 A2A/远程目录（M-07）、值守/接入对远程会话不改模型字段（M-09）、团队 `<uploaded_files>` 点名绕过（M-10）、远程 brief 带 `remote.url`（L-05）、树排序与 parent 规则（L-06）、`remote_agents` NOCASE 唯一索引（L-07 部分）、令牌控制字符校验（L-08）、`send_message` 父轮归属（L-09）、远程会话 `describe` 短路（L-13）；
  - `862d89e` 前端：迟到 `shared_files` 事件更新（L-11）、远程会话隐藏配置卡/模型提示（L-13）、令牌表 `.table-wrap` 与文案（L-12）、团队图标回退（L-10）、i18n 补键（L-15）。
- **未闭环项（记录在案，可另开票）**：L-03 共享识别 BFS 计数/超限放宽/O(spans×files) 性能；L-04 A2A 幂等与任务解析的 `LIMIT 200/500` 窗口；L-07 未给 `remote_agents` 加独立 `id` 列（避免旧表重建）；H-04 REST 追加与 JSON-RPC 共用标记逻辑、仅 JSON-RPC 有专门端到端用例。
- **本机验收证据（Windows 11 / Python 3.14.3 / Node）**：
  - 前端 `npm test` **331 passed / 0 failed**；`npx vite build --outDir <临时目录>` 构建成功（未写仓库 `static/`）。
  - `desktop/tests` **61 passed / 1 skipped**。
  - 后端定向复跑：`test_a2a + test_a2a_readonly + test_a2a_custom + test_shared_integration + test_shared_files + test_dx_agent + test_access + test_agents + test_agents_api` **164 passed**（含原红测 `test_shared_integration.py::test_shared_prompt_snapshot_has_placeholder_and_upload_message` 已转绿）；`test_remote_agents + test_integrations + test_assistant + test_slot_agent + test_chat_agent + test_sessions + test_sources + test_schedules + test_tools` **215 passed / 5 skipped**；`test_tasks + test_team + test_agent + test_task_agent + test_task_messages + test_cli` **215 passed / 2 skipped / 1 failed**（`test_task_messages.py::test_messages_reset_the_time_limit`，基线 `d23c907` 同样失败，属 Windows 时序）。
  - 其余 Windows 环境固有失败（`test_changes_split` CRLF/只读 `.git`、`test_tokens` 权限位、`test_computer_backends` >150s、`test_features`/`test_generate*`/`test_scratch`/`test_winproc`）均在基线 `d23c907` 复现，非本轮回归。
- **未验证（环境限制，交付前需在有环境的机器补齐）**：18730 容器端到端（本机 Docker daemon 未运行）；8730 备份/迁移/瞬态重启与反向代理下 `public-url/verify` 实测；`pip-audit`（a2a-sdk 依赖面）；真实浏览器 720px/树弹层/预览层走查；TUI 测试（`textual` 未装，仅代码与纯函数核对）；Linux 全量基线（本机全量运行超时，仅分文件定向）。
- **安全清单**：`docs/security/security-a2a-shared-files-design.md` 末尾已补「交付检查（本机可验证部分）」逐条打勾。

## 13. 评审返工（2026-12-31/2027-01-02，版本仍 0.8.0）

**老板逐条意见与落实：**

1. **新建对话弹窗开关恢复两列多行**（ADR 0148、UI 规范 §8.4、spec 0142 修订）：`style.css` 的 `.new-switch-grid` 改回 `repeat(2, auto)` 居中两列（原旧样式），`agents.css` 去掉三列覆盖，`.ag-newchat` 字段间距 8px / 开关行 padding 4px 0 / 标题间距 10px，两列六行在 1280×720 视口实测 `bodyScroll == bodyClient (529)`、弹窗高 663px ≤ 672px，无内部滚动条。
2. **顶栏「智能体」紧挨在「模型设置」前面**（2027-01-02 二次校正）：首版实现误把「智能体」放在「对话」之后；现改为顶栏顺序 `对话 / 接入* / 值守* / 记忆 / 统计 / 智能体 / 模型设置 / 系统设置`（`App.vue` tabs），ADR 0144/0145、spec 0142、brief 与 UI 规范 §2.1 同步写明「紧挨模型设置之前」，前端测试 `frontend/tests/uiTweaks.test.js` 断言 `'agents', 'models'` 相邻顺序。
3. **「添加远程 Agent」弹窗对齐**（UI 规范 §12.2、spec 0149 修订）：首行改为**图标在前**（72px 定宽列）+ 名字在后，与 Agent 编辑弹窗首行同构；协议改为独立 `.proto-options` 单选组（选项只写 `1.0` / `0.3.0`，圆圈与文字垂直居中），`.agent-dialog` 不再把 radio/checkbox 撑成 `width:100%`，字段内 `.hint` / `.error-text` 不再被 `.field > span` 覆盖字号与颜色；补齐 `remoteAgent.form.*` 缺失的原因码文案（empty/chars/fragment/query/scheme/credentials/host，中英成对），不再显示原始 i18n key。
4. **电脑接入并入 API 接入**（ADR 0144/0146/0130 修订、spec 0142 §2/§1 修订）：取消 `computer` 勾选项与「电脑专用令牌」；`/api/computer/*` 改由令牌的 `api` 位放行（仍拒绝 `Origin`、仍需有效令牌）；`/api/tokens` 仍接受旧名 `computer`/`external`/`webhook`/`a2a` 并进 `api`，响应与 `/api/auth/check` 不再输出 `computer`；一次性迁移 `_migrate_computer_into_api`（`computer=1 AND api=0 → api=1`，标记 `computer_api_merged`，记警告）；`computers.ensure_self_token` 改为创建 `api=1, panel=0` 的受管令牌；系统配置访问令牌表去掉「电脑」列与新建行「电脑」勾选，去掉 `tokenComputerOnlyHint` 提示；电脑设置「远程电脑准备说明」与相关文案改为只勾「API 接入」（不勾界面操作）。
5. **令牌功能说明 + 「使用说明卡片」标准**（UI 规范 §5.4、ADR 0146 修订）：`style.css` 新增 `.usage-card` 标准类（`details` 默认收起、`summary` 文件夹图标 + 标题 + `.usage-card-chev` 箭头、`.usage-card-body`）；电脑设置「远程电脑准备说明」改用同一套类；系统配置访问令牌卡片内新增默认收起的「令牌功能说明」卡片（展开逐条说明界面操作 / 管理员 / API 接入 / 终端与令牌只显示一次、旧电脑勾选迁移）。

**验证（本机 Windows / 部署后的 WSL 8731）：**

- 前端：`node --test` **336 passed / 0 failed**（新增 `uiTweaks.test.js` 4 条；更新 `agentTreeUi.test.js` / `settingsTokens.test.js`）。
- 后端：`tests/test_access.py` 14 passed；`tests/test_tokens.py` + `tests/test_computer_transport.py` 18 passed / 1 条既有 Windows 权限位失败；`test_remote_agents + test_a2a + test_a2a_custom + test_assistant + test_integrations + test_slot_agent + test_agents + test_agents_api + test_dx_agent` **215 passed**；`test_computers`/`test_computer_files`/`test_tasks_remote` 同批通过（仅基线环境失败）。
- 部署后 Playwright（Edge headless，1280×720）核对：顶栏顺序正确；新建对话 6 行×2 列、无滚动；远程 Agent 弹窗图标（y=116,h=35）与名称（y=116）顶对齐、协议 radio 13px 垂直居中、标签顺序「图标→Agent 名→…→A2A 协议→…」、无原始 key；访问令牌表头无「电脑」、新建勾选无「电脑」；「令牌功能说明」与「远端电脑准备说明」均默认收起、点击展开、正文正常。
- 部署：WSL 8731 重新部署（`deploy-20270102-115352.log`，退出码 0），`/api/meta` version 0.8.0。迁移把受管令牌 `local-computers`（原 computer=1）并入 `api=1` → `api_enabled` 变为 true（接入页/A2A 入口随「API 接入」开关打开，符合合并语义）；该令牌仍 `panel=0`。`/api/auth/check` 返回 `{ok, admin, terminal, panel, api}`（不再有 `computer`）。
- 未在本机完成：18730 容器与 8730 部署（环境限制同 §12）。
