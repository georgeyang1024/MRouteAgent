# 0029 - 任务改称 AgentTask

日期：2026-11-15

## 决策

本服务的委派单元（原「任务 / Task」）对外改称 **AgentTask**（中文：**智能体任务**），只改用户与模型可见的措辞：

- **面板 UI**（`frontend/src/i18n.js`，中英双语）：导航、任务列表/详情/设置各页标题、按钮、提示文案。中文导航「任务」项保持不变（避免与 MCP 页的「智能体服务」重名），英文导航 AgentTasks；MCP 设置页标题改「Agent service / 智能体服务」。「定时任务 (Scheduled Task)」是另一种东西，不改。
- **提示词与工具描述**（`src/mrouteagent/defaults.py`）：模式段落 task、`parallel_tasks` 段落、四个工具的描述与参数描述改为 AgentTask 语义，`submit_tasks` 描述强调子 agent 触发；系统提示词主体的通用措辞顺带统一。
- **MCP 工具名不改**（`mcp__mrouteagent__submit_tasks` 等），改名收益由描述承担，避免破坏调用方契约。
- **文档**：CONTEXT.md 术语表词条改为 AgentTask/智能体任务；本篇之前的 ADR 正文中「任务」术语同步改为 AgentTask（文件名不改）。

## 不改

- 数据库表、代码标识符（TaskManager、tasks 表、mode='task'、`rcpt_` 回执等）。
- 设置键名（`default_session_tasks`、`task_timeout_s`、`model_sort_task` 等）——只改 UI 标签。
- 已存入数据库的存量数据（会话标题、已保存的描述覆盖、历史设置值）。

## 理由

目的是让 LLM 更好地理解和识别这一概念：AgentTask 在提示词里是一个明确 token，与「子 agent 触发」的语义直接对应；同时守住兼容边界——接口名、键名、存量数据都不动，改动只落在措辞层。
