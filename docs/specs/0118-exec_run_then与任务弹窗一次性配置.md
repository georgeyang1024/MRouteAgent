---
spec: 0118-exec_run_then与任务弹窗一次性配置
adr: 0119 / 0120
triage: ready-for-agent
date: 2026-12-13
---

## Problem Statement

四件互相独立但同期提出的事：

1. **run_then 误导模型**。`bash_run_then`（ADR 0117）把"跑完接着干"挂在一条 shell 命令上，命令本身的语法重量把模型的注意力拉回"怎么写命令"，实测（智能体任务回执 `rcpt_845807c04a02756d`）模型被误导、摇摆。
2. **文案名不达意**。各设置页与弹窗里的图片开关都叫「图片」，人无法分辨它管的是"视觉输入"还是别的图片功能。
3. **任务弹窗缺一次性配置**。面板新建智能体任务只有指令、目录、agent 和时限，而新建对话弹窗从 ADR 0059 起就能配模型钉定、步数上限和压缩阈值——任务恰恰是"要它自己跑很久"的那类，却配不了。
4. **智能体设置页控件不一致**。压缩阈值是数字输入，对话弹窗同一项是滑块条。

## Solution

1. 执行体从 shell 命令换成**程序文件**：删除 `bash_run_then`/`powershell_run_then`，换成全平台单一工具 `exec_run_then(program, continue_with)`，类型按扩展名识别，id 为 `exec_{类型}_{pid}`，回送消息固定为「[程序运行完成 exec_…] / 要接着做的事 / 完成时间 / 结果码 / 输出」；`exec_` 条目与查询、终止工具不联动，提前结束靠 shell 里的 `kill <pid>`。
2. 六处「图片」标签中英文统一改为「图像视觉」（Image vision）。
3. 任务弹窗补齐 agent、模型、工具次数限制、时限、压缩阈值五项，样式照新建对话弹窗（跟随默认勾选框 + 滑块条）；后端 `POST /tasks` 与任务轮取值链同步支持。
4. 智能体设置页压缩阈值换成与对话弹窗同款的滑块条。

决定记录见 ADR 0119（exec_run_then）与 ADR 0120（任务弹窗一次性配置）；CONTEXT.md 词条（后台 shell、执行完成回送、回送消息、定时任务、内置工具、图片开关、压缩阈值、模型调度、智能体任务、任务加载规则）已同步，**不另立 ADR**。

## User Stories

1. As a 会话里的模型, I want 用一个工具把一个程序文件放到后台跑并声明跑完要接着做的事, so that 不用占一轮轮询、结果到了自动接着干
2. As a 会话里的模型, I want 程序跑完收到格式固定的回送消息（要接着做的事、完成时间、结果码、输出）, so that 被叫醒后第一眼就知道该干什么、干到哪
3. As a 会话里的模型, I want 程序类型按扩展名识别、不支持时立刻报错, so that 起错程序时当场知道而不是干等
4. As a 会话里的模型, I want `exec_` 条目不能用查询/终止工具（报错并指向回送与 `kill <pid>`）, so that 不在两个入口之间摇摆
5. As a 会话里的模型, I want 起程序的回执里带提前结束的 kill 指引, so that 需要中止时有明确手段
6. As a 会话里的模型, I want 输出超长时回送附全量输出文件路径, so that 不丢细节
7. As a 面板里的人, I want 「后台活动」照常显示 exec 程序的路径、状态和输出尾巴并可以 kill, so that 人侧监督不因模型侧接口调整而缩水
8. As a 面板里的人, I want 人在面板 kill 后模型照样收到回送, so that 不会"人停了程序但模型不知情"
9. As a 维护者, I want 轮询三件套与 exec 共用注册表、每会话 10 条上限与生命周期, so that 后台对象只有一套存活规则
10. As a 维护者, I want 提示词段落只在工具可用时出现, so that 拿不到工具的会话一字不被误导
11. As a 使用中文界面的人, I want 各设置页与弹窗里的图片开关统一显示「图像视觉」, so that 一眼知道它管视觉输入
12. As a 使用英文界面的人, I want 英文标签同步（Image vision 等）, so that 中英同义
13. As a 维护者, I want 只改标签与指开关本身的 hint 措辞, so that 运行时消息（占位、报错）不动、改动面最小
14. As a 面板里的人, I want 新建任务弹窗能一次配好 agent、模型、工具次数限制、时限和压缩阈值, so that 发起前就配好而不必事后进设置
15. As a 面板里的人, I want 一个「跟随默认」勾选框覆盖模型/步数/压缩阈值/时限, so that 不改就全跟系统任务设置、只动要动的项
16. As a 面板里的人, I want 选中具体 agent 时这四项交给 agent 配置、弹窗只显示配置卡, so that 不出现两处来源打架
17. As a 面板里的人, I want 没改的项创建时不传, so that 后端默认语义不被意外覆盖
18. As a 面板里的人, I want 钉死的模型被删除/不可用时照聊天钉定的既有规则报错, so that 行为可预期
19. As a 面板里的人, I want 压缩阈值用 20–95% 滑块条并实时显示百分数, so that 与对话弹窗交互一致
20. As a 维护者, I want 模型钉定复用任务会话的 `model_id`、限额复用会话 options, so that 不加列不加表
21. As a 维护者, I want MCP 的 `submit_tasks` 不加这三个参数, so that 模型不能给自己钉模型、放开限额
22. As a 使用智能体设置页的人, I want 压缩阈值用滑块条, so that 三个地方（对话弹窗、任务弹窗、agent 设置）一个交互
23. As a 维护者, I want 智能体设置页只换控件、范围与校验不变, so that 纯 UI 替换无行为风险

## Implementation Decisions

**exec_run_then（ADR 0119，改 `src/mrouteagent/tools/bgshell.py` 及其测试）**

- 删除 `bash_run_then`/`powershell_run_then` 两个工具及其启动分支；新增全平台单一工具 `exec_run_then`，参数 `program`（程序文件位置，相对路径按会话工作目录解析）与 `continue_with`（必填、非空、上限 1000 字符、超出报错不截断——沿用 0117）。
- 类型按扩展名：`.py`→python、`.sh`/`.bash`→bash、`.ps1`→powershell；无扩展名、未知扩展名、平台不支持（POSIX 无 powershell、Windows 无 bash）报错不执行。解释器沿用现有查找（`find_bash`/`find_powershell`；python POSIX 用 `python3`、Windows 用 `python`）。
- id `exec_{类型}_{pid}`（pid 为系统进程号）；与 `*_background` 起的条目同一注册表：每会话 10 条上限、记录上限、跨轮存活、会话删除终止、重启消失。
- `*_output`/`*_kill` 对 `exec_` id 一律报错，指向"回送会自动来；要提前结束，用 shell 工具执行 `kill <pid>`（Windows `taskkill /PID <pid> /F`）"；起命令的回执带同一句；回送消息不带（已结束，且回送后 pid 可能被复用）。
- 回送消息固定格式：`[程序运行完成 exec_{类型}_{pid}]` / `要接着做的事：{continue_with}` / `完成时间：` / `结果码：exited N 或 killed` / 输出（超长截尾附全量输出文件路径）。触发只有"程序结束"（正常退出、非零、被 kill 都算）；一次投递；投递只复制未读输出；caller 仍 `delivery`。
- 人侧「后台活动」照旧：exec 条目显示程序路径/状态/输出尾巴，面板 kill 照常（服务端 kill_tree），kill 后照旧投递。
- 工具出现条件不变：对话「后台 shell」+「定时任务」都开，任务跟 `task_bash_background`；`{background_funs}` 提示词段落改写为两条路径（轮询 / 跑完接着干，注明先落程序文件再 `exec_run_then`），工具不可用时一字不提。

**「图像视觉」文案（改 `frontend/src/i18n.js`，中英文各改一处 key 集）**

- 六个 key 改标签：`chat.visionSwitch`（图片→图像视觉 / Images→Image vision）、`settings.sessionVision`、`settings.taskVision`、`models.vision`（支持图片输入→支持图像视觉输入）、`agentSettings.vision`、`prompts.modeVision`（提示词段落：图片→提示词段落：图像视觉）。
- hint 只改指开关本身的措辞（"图片开关"→"图像视觉"）；指实际图片内容的"图片/发图"等保持原词；运行时消息（占位、上传报错等）一律不动。

**任务弹窗五项（ADR 0120，改 `src/mrouteagent/api.py`、`src/mrouteagent/tasks.py`、`src/mrouteagent/agent.py`、`frontend/src/views/TaskList.vue`、`frontend/src/taskAgent.js`）**

- `POST /tasks` 的 `TaskIn` 加 `model_id`、`max_steps`、`compaction_threshold` 三字段（null = 跟随默认）；校验：压缩阈值钳 20–95%，模型必须存在，其余沿用现有校验。
- 存储：`max_steps`、`compaction_threshold` 存任务会话 options JSON；`model_id` 存任务会话的 `sessions.model_id`（正数即钉死）。
- 取值链放宽两处："会话 model_id > 0 即钉死"放宽 `_session_choice` 的任务一律自动（钉死后只对它重试，照聊天钉定规则 ADR 0102）；步数与压缩阈值的会话覆盖值读取放宽 `source == "chat"` 限制，任务会话读自己的覆盖值，没有则回落 `max_steps_task` / 固定 85%。
- 弹窗五项：agent（现有下拉）、模型（自动 + 已启用模型）、工具次数限制（数字）、时限（分钟，现有）、压缩阈值（range 20–95% + 百分数 output，照对话弹窗控件）；一个「跟随默认」勾选框覆盖后四项，未改的项不传。
- 选中具体 agent 时四项归 agent 装配值（ADR 0116：`model`/`max_steps`/`timeout_s`/`compaction_threshold` 都是 agent 可写 key），弹窗隐藏这四项、只显示 `AgentConfigCard`——与今天时限的做法一致。
- `frontend/src/taskAgent.js` 的 `taskCreateBody` 扩展：跟随默认的项不出现在请求体；agent 选中时仍不带 `timeout_s`（现有规则）。弹窗状态与校验留在组件里。
- MCP 的 `submit_tasks` 工具与任务设置各开关一律不动。

**智能体设置页滑块条（改 `frontend/src/components/AgentEditor.vue`）**

- 压缩阈值从数字输入换成 `<input type="range" min="20" max="95">` + 百分数显示，与 `Chat.vue` 的滑块同款；取值范围、换算（百分数↔小数）、保存校验全不变。

## Testing Decisions

- 好测试只测外部行为：工具回执与报错的全文、投递消息全文、API 的状态码与落库结果、纯函数的输入输出；不测内部注册表结构或组件内部状态。
- 三条接缝，全部现有：
  1. `tests/test_bgshell.py`（改写）：起命令回执全文（含 kill 指引）、投递消息全文（新格式头/要接着做的事/完成时间/结果码/输出截尾与全量路径）、`*_output`/`*_kill` 拒绝 `exec_` id、扩展名与平台报错、人与模型两种 kill 后照旧投递一次、每会话上限与随会话终止、`{background_funs}` 段落文案。
  2. `tests/test_agent.py` + `tests/test_sessions.py`（扩展）：`POST /api/tasks` 三新字段校验与落库；任务轮钉死模型、覆盖步数与压缩阈值、null 回落默认；选中 agent 时装配值优先的既有用例不破。
  3. `frontend/tests/taskAgent.test.js`（扩展）：`taskCreateBody` 在 agent/时限/模型/步数/压缩阈值组合下发出的请求体（跟随默认的项不出现、agent 选中不带 `timeout_s`）。
- 不建 seam 的部分：六个文案 key、AgentEditor 滑块、TaskList 弹窗画法——按仓库惯例（Vue 模板不测、文案不测），由纯逻辑测试与人工验证兜底。

## Out of Scope

- MCP `submit_tasks` 工具加模型/限额参数（明确不做，见 ADR 0120）。
- 轮超限后"未完成部分"自动续跑（ADR 0117 记下未做，本篇仍不做）。
- TUI 的对应改动（TUI 无任务创建与 agent 编辑界面；`/image` 等运行时消息文案不动）。
- 任务设置的任何开关与默认值变更（`max_steps_task`、`task_timeout_s`、85% 常量原样）。
- 生成开关、模型设置的其它文案；历史会话已存标签值的迁移（无存值，纯前端 key）。

## Further Notes

- 起因是实测：智能体任务回执 `rcpt_845807c04a02756d` 那一轮模型被 `bash_run_then` 误导；grilling 会话（2026-12-13）逐条定案后落成 ADR 0119/0120 与本规格。
- `exec_run_then` 的 id 含 pid 仅供 kill 指引用；回送之后 pid 可能被复用，所以指引不进回送消息。
- 实现时注意 CONTEXT.md 已同步（十个词条），不要再用"后台命令完成"字样与 `bg_` 前缀描述 exec 条目。
