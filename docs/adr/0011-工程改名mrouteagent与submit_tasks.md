# 工程改名为 mrouteagent，批量智能体任务工具改名为 submit_tasks

工程从 nl-async-task 改名为 mrouteagent：Python 包 `mrouteagent`（终端界面 `mrouteagent_tui`、桌面程序 `mrouteagent_desktop`），命令 `mrouteagent`、`mrouteagent-tui`、`mrouteagent-desktop`，MCP 服务名 `SERVER_NAME = "mrouteagent"`，数据目录 `~/.mrouteagent`，环境变量 `MROUTEAGENT_HOME`、`MROUTEAGENT_TOKEN`。批量启动智能体任务的 MCP 工具从 `execute_tasks` 改名为 `submit_tasks`；`wait`、`status`、`cancel` 不变。

改名的直接原因是名字太长。ADR 0010 让本服务的模型用接入方看到的名字 `mcp__<服务名>__<工具>` 调用智能体任务工具，服务名和工具名因此每一轮都出现在工具列表、提示词和处理过程里：`mcp__nl-async-task__execute_tasks` 是 33 个字符，现在 `mcp__mrouteagent__submit_tasks` 是 26 个。四个工具现在是 `mcp__mrouteagent__submit_tasks`、`mcp__mrouteagent__wait`、`mcp__mrouteagent__status`、`mcp__mrouteagent__cancel`。`submit` 也比 `execute` 更贴近这个工具做的事：交出一批智能体任务、立刻拿回 id，结果另用 `wait` 取。它和 ADR 0009 取代掉的旧 `submit`（一次一个智能体任务）不是一回事，带 `_tasks` 后缀、接收数组。

不留旧名的别名。旧工具名、旧命令、旧环境变量都直接失效：接入方在连接时列出工具就能看到新名字，留别名只会让两套名字长期并存。接入方配置里给本服务起的键名需要改成 `mrouteagent`，对内对外的名字才一致（ADR 0010）。

数据目录和浏览器存储同样不做旧名字的兼容：项目没有以旧名字公开发布过，兼容代码对外部使用者没有意义。已有的部署手动迁移一次——把 `~/.nl-async-task` 改名为 `~/.mrouteagent`，面板重新输入一次访问令牌。访问令牌的前缀仍是 `nat_`，已发出的令牌继续有效。

0001 到 0010 号 ADR 是当时的记录，里面的旧名字不改：读到 nl-async-task 和 `execute_tasks` 时，对应的就是现在的 mrouteagent 和 `submit_tasks`。
