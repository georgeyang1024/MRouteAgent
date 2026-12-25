STATUS: DONE

架构师阶段：多「电脑」支持（远程执行节点 + 电脑设置 + agent 指定运行电脑）。以 grill-with-docs 两轮访谈产品经理（Q1–Q9、Q10–Q15）定稿，产出 ADR 与术语。

产物：
- `docs/adr/0130-多电脑-电脑绑定与电脑传输.md`：电脑定义与数据表/迁移、独立 `/api/computer/*` 端点与 `tokens.computer` 凭据/电脑专用令牌、防绕回与防环（`instance_id` + `visited` + 独立 `computer_hop ≤ 3`）、HTTP JSON 传输协议与错误码、执行单接缝（`TaskManager._run_one` 之前）、无状态远端与上下文转写、值守位置钳制、工作区与文件通道（输入重写 / outputs 回传 / 安全校验）、P1 多后端适配器边界、备选否决与后果。
- `CONTEXT.md` 新增「### 电脑」术语：电脑 (Computer)、电脑绑定 (Computer binding)、电脑传输 (Computer transport)、电脑设置 (Computer settings)、电脑令牌 (Computer token)、远程工作区 (Computer workspace)。根 `GLOSSARY.md` 只覆盖生成服务词条，未混入。
- 决策记录同步：`docs/pm/decision-log.md` §五/§六（产品经理回写）。

访谈定稿要点：
- `backend` 归电脑、agent 不选后端（P0 仅 `mrouteagent`，P1 节点内适配器）。
- 值守（assistant）位置钳制为不跨机；对话/任务/接入与团队成员轮跨机；`compact` 恒本机。
- 电脑传输独立于 downstream MCP（`downstream.py` 防绕回闸不改）；所有方法要 `computer` 位令牌；只勾「电脑」的令牌为电脑专用；带 `Origin` 一律 403；读面维持 ADR 0044。
- 远端无状态 + 会话文本转写；`team_hop` 与 `computer_hop` 独立各 3 跳；随轮下发的 agent 绑定在远端不二次套用。
- 会话型轮次持久会话工作区、AgentTask 一次性任务工作区；只传正文 `[文件 …]` 引用的常规文件并仅改写发远端指令；只回传本轮 `outputs/`。
- 电脑令牌只写不读、SQLite 明文同供应商密钥；派发结果回写电脑状态（延迟/版本只在测试连接更新）；远端任务与用量归远端；项目级上下文/记忆等不随轮走。

下一步：产品经理用 to-spec 产出规格文档。
