---
spec: 0116-Agent
adr: 0116
triage: ready-for-agent
date: 2026-12-11
---

## Problem Statement

本服务改造前，干活的只有一个「主 agent」：提示词设置里的一份模板，加上对话、智能体任务（ADR 0035）、接入（ADR 0057、0058）、值守（ADR 0073）各处自己的一套全局设置。想让它换一种做法干活——比如只读评审、只管发版——就只能去改这些全局设置，改完别处也跟着变。另外主 agent 无法委派一个「配置不同的执行者」：对话派出去的智能体任务永远只有主 agent 一副样子，调用方想要不同提示词、不同工具集、不同模型，只能自己在指令里写，且工具与开关收不到。

## Solution

引入 **Agent**：一个 YAML 文件定义的一组配置，配置项和主 agent 一样多（提示词、工具开关、Skill、MCP、记忆、压缩阈值、步数、时限等）。在**对话、智能体任务、接入、值守**四个位置上选中它，它就代替主 agent：定义了的 key 覆盖系统配置并锁定，没定义的 key 走该位置的系统配置并显示系统当前值（置灰不可改）。每个位置同一时刻只用一个 agent。agent 来源两处：系统 agent（`<数据目录>/agents/`）与项目 agent（`.agents/agents/`，随工作目录解析，项目优先）。**agent 可以委派 agent**：`subagents: true` 的 agent 拿到智能体任务工具，`submit_tasks` 每一项可用 `agent` 参数点名下一个 agent，不填就是主 agent；不引入新编排机制、不设层数上限，树的收敛靠每层 agent 自己的步数与时限。界面原则：agent 定义了的项锁定（唯一例外：对话输入框旁的模型下拉可临时手动换，且静默切换、不显示来源标）；置灰标注只用图标悬停，不改变界面长宽。原型见 [0116-agents](../prototypes/0116-agents/index.html)（v3.2）。

## User Stories

1. As a 面板里对话的人, I want 在输入框敲 `@` 从列表选一个 agent，so that 这个会话从下一轮起按它的配置干活
2. As a 面板里对话的人, I want 点输入框行内模型下拉左边的 agent 胶囊打开同一份列表, so that 不用记 `@` 也能换
3. As a 面板里对话的人, I want 胶囊在名字过长时截断加省略号、悬停看全名, so that 输入框行不被撑高
4. As a 面板里对话的人, I want 切 agent 后模型静默换成它的配置（不显示来源标）, so that 界面干净，行为仍然可预期
5. As a 面板里对话的人, I want 切 agent 后仍能在模型下拉里临时手动换模型, so that 重问一次换个模型是顺手的事
6. As a 面板里对话的人, I want 选了 agent 的会话不再出现会话开关与单次限额入口, so that 界面只剩「Agent 定义」和「系统配置」两种来源
7. As a 面板里对话的人, I want 实际配置卡片逐 key 标明「Agent 定义／系统配置」, so that 一眼知道这一轮怎么跑
8. As a 面板里对话的人, I want `@` 列表按名字不区分大小写过滤、支持键盘操作, so that 选择快
9. As a 面板里对话的人, I want 会话列表和轮次头上看得见正在用的 agent, so that 回看时知道哪轮是谁干的
10. As a 面板里对话的人, I want 切换 agent 只影响下一轮、历史不动, so that 已有上下文不丢
11. As a 调用方, I want `submit_tasks` 每一项可选 `agent`，不填用主 agent, so that 一个批次里能混派不同配置的执行者
12. As a 调用方, I want 点名的 agent 找不到时整批拒收并列出可用 agent, so that 不会悄悄降级成主 agent
13. As a 对话里的模型, I want 委派段列出当前工作目录下可用的 agent（名字＋说明）, so that 我知道能派给谁
14. As a `subagents` 开着的 agent, I want 在跑任务时拿到智能体任务工具并继续委派, so that 树状协作能长出来
15. As a `subagents` 没开的 agent, I want 看不到委派段和智能体任务工具, so that 我就是终点、不会越权派活
16. As a 面板里建任务的人, I want 新建任务弹窗里选 agent 后时限输入框消失、改显只读来源, so that 不会填一个被忽略的时限
17. As a 面板里看任务列表的人, I want 搜索框旁用 agent 过滤下拉筛任务, so that 列表不因多一列变宽
18. As a 面板里看任务详情的人, I want 信息表「调用方」后看到这一轮实际用的 agent（主 agent 显式标出）, so that 排查时有据可查
19. As a 维护 agent 设置的人, I want 系统设置里有一个 Agent 设置页, so that 系统 agent 的增删改查、导入都在一处
20. As a 维护 agent 设置的人, I want 编辑表单每个 key 一行、前面勾「定义」, so that 「定义没定义」一眼看出
21. As a 维护 agent 设置的人, I want 没勾的行显示所选位置的系统当前值并置灰, so that 不勾也知道现在系统里是什么
22. As a 维护 agent 设置的人, I want 提示词是一个大输入框（placeholder 给示例）整段编辑, so that 角色＋规则一次写完，YAML 仍是一个 key
23. As a 维护 agent 设置的人, I want Skill、MCP 用多选弹窗选（Skill 可排序、显示合计字数与上限）, so that 不手输名字、不出错
24. As a 维护 agent 设置的人, I want 删除 agent 前看到谁在用（接入值守用着不能删）, so that 不误删
25. As a 维护 agent 设置的人, I want 项目 agent 只读并可复制为系统 agent, so that 仓库里的好配置能收编
26. As a 配置接入的人, I want 接入设置里选一个非主 agent 后被覆盖的项置灰加 🚫（悬停看「Agent 已覆盖：谁」）, so that 知道哪些项不再归这页管
27. As a 配置值守的人, I want 值守设置同样处理且模型对齐到 agent 定义的模型, so that 巡检轮按 agent 跑
28. As a 任何位置的人, I want 选中的 agent 文件被删或出错时这一轮失败且不退回主 agent, so that 权限不被悄悄放宽
29. As a 部署的人, I want 系统关掉的 Skill、停用的 MCP 任何 agent 都拿不到, so that 系统设置始终是上限
30. As a 终端用户, I want `/agent` 列出、切换、`/agent main` 切回, so that 终端和面板能力一致
31. As a 维护者, I want 装配逻辑集中在一个纯函数内核并按位置参数化, so that 四个位置共用一套规则、测试集中

## Implementation Decisions

- **装配内核（唯一新 seam）**：新模块承载「按（位置 slot、agent 名、cwd、当前系统设置）解析出一轮的装配参数」的纯函数：两级查找（项目 `.agents/agents/` 优先，查找层级与 Skill 的 `skills._levels` 一致）、key 覆盖（空列表也算定义）、系统上限收口（`system_skills_off`、停用系统 MCP、未配置的生成服务）、位置硬限制收口（任务位置无定时任务工具；值守无定时任务工具、`send_message` 仍走外发白名单；接入不收图片）。对话、任务、接入、值守四处的装配全部改调这个内核；主 agent 不选 agent 时走原路径不变。解析失败（文件缺、YAML 错、类型越界、`description` 缺）整个文件判为有误。
- **提示词合成**：定义了 `prompt` 时取当前模板（提示词设置里存的，没存过用默认模板），从第一行 `<environment>` 切开，前段（角色＋`<rules>`）整段替换，后段（环境、模式、工具纪律、委派）原样保留；`prompt` 支持 `{cwd}`、`{date}`、`{os}`、`{session_id}`。定义了 `skills` 时按列出顺序把各 `SKILL.md` 全文放进 `<agent_skills>` 段（每个前写明所在目录），此时无 `load_skill` 工具与按需清单；单文件 ≤40000 字、合计 ≤120000 字，超出判文件有误。系统提示词快照（ADR 0110）带上 agent 内容与 Skill 全文；切 agent、改文件都产生新快照版本。
- **委派**：`submit_tasks` 每项加可选 `agent`（名字），提交时按该项工作目录解析（先项目后系统），找不到或有误整批拒收并报可用清单；批次里没写的项用主 agent，**不继承**发起方的 agent。装配出的配置里 `subagents` 开着才注入智能体任务工具与委派段（委派段列该 cwd 下可用 agent）；任务位置不设额外层数上限。委派链路上每层就是一次普通智能体任务，`tasks.agent` 记实际用的 agent。
- **工具集**：按合成后的开关装出工具集（分组沿用现有 toolset），再按 `tools_allow` 只留、`tools_deny` 去掉（支持 `*`）。
- **MCP**：定义了 `mcp` 只连列的服务器：先找该 cwd 仓库的 `.mcp.json`，再找系统服务器（停用的跳过），项目同名优先；`[]`＝不连。任务位置「agent 定义了 `skills`/`mcp`/`project_instructions: true` 才加载项目对应配置」是 ADR 0035 的 keyed 例外，其余规则不变；ADR 0035 已加 2026-12-11 修订块（委派层数保证改为「agent 没开 `subagents` 时任务不委派」）。
- **存储**：`sessions.agent`（TEXT，空＝主 agent）、`tasks.agent`（TEXT，这一轮实际用的）、设置 `integration_agent`、`assistant_agent`（默认空）。
- **对话切换**：会话记住 agent，下一轮生效，正在跑的轮次与排队消息用开始那一刻的 agent；切换同时把会话模型设为 agent 的 `model`（`auto: random` 按 ADR 0033 抽一个钉死），此后人可在输入框旁下拉临时手动换——**下拉旁不显示来源标**；再次切换 agent 重新套用；切回主 agent 模型不变。选了 agent 的会话拒绝会话开关与会话限额修改。`@` 补全与技能补全（ADR 0090）同款交互，确认即切换并删掉 `@…`。
- **任务界面**：新建任务弹窗 Agent 下拉（带实际配置卡片，选了 agent 不显示时限输入框，接口收到 `agent` 忽略 `timeout_s`）；任务列表**不加** Agent 列，搜索框旁加 agent 过滤下拉（`GET /api/tasks` 加 `agent` 参数，按 `tasks.agent` 筛）；任务详情信息表在「调用方」后加「agent」项，指定显示「图标 名字」，主 agent 显式显示灰字「🤖 主 agent」。
- **Agent 设置页**：系统设置子导航新增；列表两页签（系统／项目，项目先选目录、只读、可复制为系统 agent）；详情按位置逐 key 显示取值与来源，不生效项划掉；编辑表单每个 key 一行前勾「定义」，**没勾的行显示所选位置的系统当前值、置灰只读**（表单顶部位置下拉，默认对话）；`prompt` 是**一个大输入框**（placeholder 给示例：角色＋`<rules>` 分节＋占位符说明），另有 `prompt_file` 单选（填了文件忽略输入框）；Skill、MCP 用多选弹窗（按来源分组、被系统关停的显示但不能勾、Skill 可上下移并显示合计字数/上限、列表外名字可补记）；删除前提示谁在用（接入值守用着不能删；会话用着可删但写明那些会话会失败）。
- **接入／值守**：两个下拉存 `integration_agent`、`assistant_agent`，可选范围为系统 agent＋各自固定工作目录（`<数据目录>/integrations`、`<数据目录>/assistant`）下的项目 agent；改了下拉下一轮生效；该页上 agent 定义了的项置灰＋项尾 🚫 图标（悬停「Agent 已覆盖：<图标 名字>」），不插文字、不变长宽；机制类设置（总开关、时间段、攒窗、巡检内容、Webhook、外发白名单）不归 agent 管。值守每轮对齐模型（ADR 0080）时 agent 定义了 `model` 就对齐到它。
- **API**：`GET /api/agents?cwd=`（列表带状态与模型）、`GET /api/agents/{名}?cwd=&slot=`（逐 key 取值与来源）、`GET /api/agents/{名}/preview?slot=&cwd=`（提示词预览）、`GET /api/agents/catalog?cwd=`（多选弹窗数据）、`POST/PUT/DELETE /api/agents/system/{名}`、`POST /api/agents/import`、`PUT /api/sessions/{id}` 的 `agent`、`submit_tasks` 与面板建任务的 `agent`、`GET /api/tasks` 的 `agent` 过滤。
- **失败语义**：每轮现读文件，改了下轮生效；选中的 agent 缺失或有误→该轮失败、不退回主 agent（值守接入照走告警）；列的 Skill/MCP 找不到或被关停、`model.pin` 失效→照跑并记说明，设置页标「有提示」。
- **界面细节（原型 v3.2 定稿）**：agent 胶囊嵌在输入框 composer-row（上下文计量之后、模型下拉之前），max-width 截断＋省略号＋title 全名；会话列表信息行与标题旁同款（主 agent 不显示，有误红色「⚠ 名字」）；所有置灰标注只用图标悬停。
- **文档**：CONTEXT.md 词汇表补「Agent／主 agent／系统 agent／项目 agent／委派」条目并修订「顶层智能体任务」的委派表述。

## Testing Decisions

- **后端 pytest**（`tests/test_agents.py`，临时数据目录＋临时项目目录，仿 `tests/test_changes.py` 的夹具风格）：YAML 解析与校验（命名规则、key 类型越界、`description` 缺失、不认识的 key 忽略并提示、`.yml` 后缀）；两级查找与项目优先；key 覆盖合成（空列表、定义空串）；系统上限收口（关停 Skill、停用 MCP、生成服务）；位置硬限制（任务无定时任务工具、接入无 vision）；提示词合成（`<environment>` 切分、占位符替换、`<agent_skills>` 注入与字数上限）；`submit_tasks` 的 `agent` 解析与整批拒收；委派工具与委派段的出现条件（`subagents` 开关）；`sessions.agent`/`tasks.agent` 读写与过滤；失败语义（缺文件该轮失败、不回退）。
- **前端 node --test**（`frontend/tests/`，仿 `changes.test.js` 的模块级纯函数）：`@` 过滤（大小写不敏感子串）、胶囊截断文本的纯函数、任务 agent 过滤参数拼装、来源标注判定（Agent 定义／系统配置／不生效划掉）。
- 只测外部行为：API 响应形状、装配结果（提示词段落、工具名单、限额值），不测内部函数调用关系。

## Out of Scope

- 不兼容 Claude Code 的 `.claude/agents/*.md`。
- 不做 agent 并行编排器、不设委派层数上限、不做环路检测（成员拍板，靠每层限额收敛与人工停止）。
- 不做 agent 之间的直接通信、不做 agent 版本历史、不做 agent 市场/分享。
- TUI 与桌面打包仅做到基础可用（`/agent` 与状态栏），不做 `@` 补全之外的图形界面。
- 单次调整（会话开关、任务单独时限）不对 agent 生效——这不是本规格要扩展的方向。
- 不迁移旧数据：本功能全部是新增列与新增设置，无存量。

## Further Notes

- 票据拆分见 `.scratch/0116-agent/issues/`（本地票据，按依赖顺序编号）。
- 委派多层与不设上限的取舍、以及权限收紧的具体风险，见 ADR 0116「影响与风险」。
- 原型 [0116-agents](../prototypes/0116-agents/index.html)（v3.2）是界面交互的唯一视觉基准；实现以它核对布局与标注方式。
