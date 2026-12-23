# 任务子 agent 只用通用 agent

日期：2026-12-21 · 状态：已定

## 背景

ADR 0116 把 agent YAML 铺到四个位置（对话、智能体任务、接入、值守），`submit_tasks` 的每个任务项可以带 `agent` 指定执行者，面板新建任务也有 agent 下拉、任务列表有 agent 过滤、任务详情有 agent 项。实际使用中任务子智能体只需要通用 agent：任务配置统一走「子智能体设置」和任务弹窗一次性配置，不需要按任务换 agent 角色。成员要求砍掉任务子 agent 使用 agent 角色，传参与界面一起砍掉，任务只能使用通用 agent。

## 决定

### 1. 智能体任务一律用通用 agent

- AgentTask（`mode='task'`，含 MCP 提交、对话委派批次、面板新建、重新打开）不再解析 agent YAML，一律按通用 agent 装配：走「子智能体设置」的系统配置、ADR 0120 的面板一次性配置（模型、步数、压缩阈值）与 `timeout_s`。
- 运行时不再读取 `tasks.agent` 选 agent；历史上带 `agent` 的旧任务重新打开时也按通用 agent 跑（`tasks.agent` 列保留，不删列迁移）。`tasks.agent` 继续记录对话轮次实际使用的 agent（ADR 0116 §6 的对话部分不变）。
- agent YAML 的位置收窄为三个：对话、接入、值守。`agents.SLOTS` 去掉 `task`；任务位置的系统配置（`子智能体设置`）仍归通用 agent 的智能体任务使用，但不再参与 agent 装配，也不再作为 agent 的场景约束出现。`scenario_limits` 只保留：`schedules` 值守不适用、`vision` 接入不适用；不再有 `task` 场景和 `subagents` 钳制。

### 2. 传参砍掉

- `submit_tasks` 的任务项 schema、参数说明、工具描述与 `parse_tasks` 去掉 `agent` 字段；`advertised_descriptions` 不再追加工作目录下可用的 agent 清单。旧调用方偷偷带上的 `agent` 字段被忽略，任务照常按通用 agent 执行（不整批拒收）。
- `TaskManager.submit`、`execute_batch` 与 `TaskTools._execute` 去掉 agent 校验与传递；批次项不再有 `agent`。
- `POST /api/tasks` 的 `TaskIn` 去掉 `agent`，总是使用传入的 `timeout_s`（不再因为有 agent 而忽略）。`GET /api/tasks` 去掉 `agent` 过滤参数与响应里的 `agent_filter`。`GET /api/tasks/{id}` 不再附 `agent_brief`（`agent` 字段保留为行记录）。
- agent 的 `subagents: true` 仍决定对话、接入、值守里的 agent 能否拿到智能体任务工具并派任务；派出去的任务由通用 agent 执行。

### 3. 界面砍掉

- 任务列表（`TaskList.vue`）去掉搜索框旁的 agent 过滤下拉、去掉新建任务弹窗的 agent 下拉、配置卡（`AgentConfigCard`）与 agent 配置预读；新建任务弹窗固定显示模型、工具次数限制、时限、压缩阈值四项与跟随默认，样式照旧（ADR 0120）。
- 任务详情（`TaskDetail.vue`）去掉信息表的 agent 列与 `agent_brief` 展示。
- `frontend/src/taskAgent.js` 去掉 `agentOptions`、`taskAgentView` 与 `taskCreateBody` 的 agent 分支；`taskFilterQuery` 只保留 `status`、`q`、`limit`、`offset`。任务相关的 agent 文案从 i18n 清理。
- 多 agent 设置页、对话/接入/值守的 agent 选择与配置卡不变；「被谁用着」里按 `tasks.agent` 统计的运行中轮次保留（对话轮次仍记录 agent）。

## Considered Options

- **只在界面隐藏 agent 选择、后端保留 `agent` 参数**：传参仍在，旧调用方/历史任务仍能改变任务执行者，与「只能使用通用 agent」不符。否决。
- **拒绝带 `agent` 的 `submit_tasks` 批次**：会让旧 MCP 调用方直接失败；忽略未知字段并统一按通用 agent 执行更平滑，且结果符合目标。否决。
- **删除 `tasks.agent` 列**：该列同时记录对话轮次的 agent（`ChatTurn` 轮次头、多 agent 设置页的使用统计），且删列迁移成本高。保留列、任务轮统一写空串。否决。
- **保留 `task` 作为 agent 装配位置**：没有任何入口再选中它，场景约束和 system_config 分支变成死路径并继续误导界面。否决。

## Consequences

- 智能体任务的执行者只有通用 agent 一种；要约束任务的能力/模型/提示词，改「子智能体设置」或面板新建任务的一次性配置，不再写任务专用 agent。
- 对话/接入/值守的 agent 仍可 `subagents: true` 委派任务，但被委派的任务总是通用 agent，不再有「批次里混派不同 agent」。
- 旧数据库里 AgentTask 行的 `tasks.agent` 残留名字不再生效；旧 `agent` 参数被静默忽略。多 agent 设置页删除不存在 agent 时清理 `tasks.agent` 的行为保留（同时清掉历史残留）。
- `GET /api/tasks` 的旧 `agent` 查询参数被忽略，返回不再带 `agent_filter`；脚本若依赖它需改掉。
