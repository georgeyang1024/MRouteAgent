STATUS: DONE

产品经理阶段：多"电脑"支持（远程执行节点 + 电脑设置 + agent 指定运行电脑）。

产物：
- `docs/pm/plan-MRouteAgent.md`：目标、场景、用户故事、P0/P1 范围、交互与流程、数据结构与接口（`computers` 表、`tokens.computer` 权限位、`/api/computers` 与 `/api/computer/*` 契约草案、失败分类）、边界与异常、明确不做、AC1–AC12 可测验收标准、待架构师裁决的开放点。
- `docs/pm/decision-log.md`：逐条回应 brief §8 假设与调研风险 R1–R9（全部采纳并细化），补充产品决策 D1–D16。
- `docs/pm/prototype.html`：离线高保真静态原型，覆盖电脑设置（列表/添加编辑/测试连接/删除确认/远程令牌「电脑」权限示意）、多 agent 设置运行电脑字段、团队群聊执行电脑徽标与失败提示、任务详情执行电脑与产物列表。

关键产品取舍：
- 一台电脑 = 可达的 MRouteAgent 节点；传输走独立 `/api/computer/*` + 独立 `tokens.computer` 权限位，不改 downstream MCP 防绕回闸；防环用 `instance_id` + `visited` + `hop ≤ 3`（与团队接力共用预算）。
- P0 只完整实现 `mrouteagent` 后端；`codex/claude/dsh/pi` 为 P1 可插拔适配器，UI 不误导。
- agent YAML 新 key `computer`（电脑稳定 id）；未定义=本机；四个 slot 与团队成员轮全部生效；不可用一律明确失败、不自动回退本机。
- 文件通道：每任务隔离工作区 `inputs/`/`outputs/`，只传显式附件；路径/符号链接/大小/数量/sha256 校验、原子落盘、失败清理；产物回落本机数据目录并在任务详情列出。
- 单机零回归（无电脑不介入）、旧库平滑升级（只建表/加列）、不引入新依赖。

对应 brief 验收：AC1–AC8 见方案 §9 的 AC1–AC12；AC9/AC10（术语/ADR/规格/QA/安全与风控复核/验收发布）在方案 §11 交付物中列明，由后续成员完成。
本轮未改实现代码、未建分支、未提交；工作区既有未提交改动保持原样。

下一步：架构师用 grill-with-docs 访谈产品经理，产出 ADR（建议 0130）与术语更新。

访谈进展（2026-12-20 第一轮 Q1–Q9 已答复并回写方案/决策记录/原型）：
- 采纳：`backend` 归电脑、agent 不选后端（Q1）；远端无状态 + `user`/`assistant` 纯文本转写（Q4）；`team_hop` 与 `computer_hop` 独立各 3 跳、随轮下发 agent 绑定在远端不二次套用（Q5）；只认 `[文件 …]` 记号并仅改写发远端指令（Q6）；电脑令牌只写不读、SQLite 明文同供应商密钥（Q7）；远端 `source="computer"` 任务/会话归属与计费归远端（Q8）；定义随轮走、运行环境用远端的（Q9）。
- **Q2 取舍**：值守（assistant）位置不跨机——装配时钳制 `computer` 不生效并给警告，值守轮始终本机，UI 明示；对话/任务/接入与团队成员轮照常跨机。此决定**偏离 brief P0-5「值守轮次在该电脑执行」字面**，已在方案 §1/§4.3/§7 与 decision-log §五记明；如老板坚持值守跨机，改选 (b)（本机外发白名单非空时该轮明确失败）。
- Q3：会话型轮次用按会话持久工作区（跨轮保留、本轮子目录、空闲 7 天清扫），AgentTask 用一次性工作区。

访谈第二轮 Q10–Q15 已答复并回写（2026-12-20）：
- Q10 只勾「电脑」= 电脑专用令牌（仅 `/api/computer/*`；带任一其它权限位则行为不变；界面写明补勾副作用）。
- Q11 维持 ADR 0044、不改面板读接口；公网部署必须 HTTPS 隧道/VPN/带鉴权反向代理（界面与 README 明示）。
- Q12 `/api/computer/*` 纯 REST + 现有 Bearer/X-Api-Token + 全方法（含 GET）校验 `computer` 位 + 带 `Origin` 一律 403 + 错误体 `{"detail","code"}` + P0 无 SSE、约 1s 轮询。
- Q13 每轮固定 `inputs/`/`outputs/`（一次性任务根即本轮目录；会话轮 `turns/<本机任务 id>/`），只回传本轮 `outputs/`，其余留远端会话工作区、空闲 7 天清扫。
- Q14 项目级上下文（AGENTS.md/项目指令、项目 skills、项目 MCP、项目 agents）不随轮下发、远端不生效，写入 ADR/规格/界面提示。
- Q15 派发结果回写电脑 `status`/`status_error`/`last_checked_at`；延迟/版本仍只在测试连接更新；远端执行/回传失败不改在线状态。
- 补注：团队成员轮 `<agent_team>` 段（成员身份/成员表/@ 规则）由本机随轮下发，其余环境段落由远端模板生成。
