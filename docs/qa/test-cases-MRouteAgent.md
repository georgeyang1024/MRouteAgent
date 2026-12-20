# 测试用例：多电脑（电脑 / 电脑绑定 / 电脑传输）

项目代号：MRouteAgent · 版本 0.6.1 · 分支 `feat/computers` · 日期 2026-12-20
依据：规格 0130（票 01–09、AC1–AC16）、ADR 0130、brief、设计 ui-spec。
拆票：`.scratch/0130-computers/issues/01..09-*.md`。
测试命令约定（见 README §Testing）：`~/mrouteagent/venv/bin/python -m pytest tests -q`、`cd frontend && npm test`、`npm run build`、`~/mrouteagent/venv/bin/python -m pytest desktop/tests -q`（desktop 单独跑）。

说明：本项目以 pytest（`node --test` 前端）为可执行用例载体。下表把每条用例映射到实际测试函数/断言与票号、验收标准；编号 TC-01xx 与票号对应。字符串占位见各测试文件。

---

## TC-01 数据与存储（票 01 · AC1/AC2）

- **前置条件**：临时数据目录；可构造缺 `computer` 列的旧 `tokens` 表。
- **步骤 1（边界/迁移）**：建旧库（tokens 无 computer 列，含一行 token），以 `Database(path)` 启动。
- **预期**：启动不报错；`PRAGMA table_info(tokens)` 含 `computer`，旧行 `computer=0`；`computers` 表存在；重复 `Database(path)` 幂等。
- **步骤 2（边界/实例标识）**：`instance_id(db)` 两次；再对不同 DB 求值。
- **预期**：同为 32 位十六进制、同库重启稳定、异库不同。
- **对应**：`tests/test_computers.py::test_migration_adds_computer_table_and_column`；票 01；AC1。
- **步骤 3（正向/CRUD+掩码）**：`POST /api/computers` 合法项（URL 大写带端口与尾斜杠、workdir 尾斜杠）→ `GET` → `PUT`（空/掩码/新令牌）→ `PUT enabled:false` → 写 agent 后 `GET` 看 bound_agents → `DELETE` → 再 `DELETE`。
- **预期**：URL/workdir 规范化；`token_set:true` 且 `token_mask` 含 `•`、响应无 `token` 明文；列表无明文；空/掩码令牌保持原值、新值替换；停用项 `status=disabled`；bound_agents 含 worker；删除后列表空、重复删除 404。
- **步骤 4（异常/校验）**：分别提交重复 id、重复归一化 URL、`id=local`/`Bad`、`ftp://` URL、相对 workdir、`backend=codex`。
- **预期**：前两者 409，其余 400。
- **对应**：`tests/test_computers.py::test_crud_mask_validation_and_bound_agents`；票 01；AC2。

## TC-02 凭据与访问控制（票 02 · AC4）

- **前置条件**：真实服务（live_server），管理员令牌；可创建带各权限位的令牌。
- **步骤（正向）**：`POST /api/tokens {computer:true}` → `GET /api/tokens`；用该令牌依次请求 hello、sessions 读写、auth/check、/mcp、webhook；再建 admin+computer 令牌、补勾普通令牌的 computer。
- **预期**：令牌列表回 `computer:true`；只勾电脑令牌仅 hello 200，其余 403；admin+computer 令牌面板/MCP/电脑端点均可用；补勾电脑后普通令牌变专用（sessions 写变 403）。
- **步骤（异常/门）**：无令牌、管理员令牌（无 computer 位）、带 `Origin` 头请求 `/api/computer/hello`；不带令牌 `GET /api/sessions`。
- **预期**：分别 401/403/403；面板读维持 200（ADR 0044）。
- **对应**：`tests/test_computer_transport.py::test_computer_token_rules_and_gate`；票 02；AC4。

## TC-03 管理 API 与测试连接（票 03 · AC3/AC12）

- **前置条件**：真实第二实例（独立 DB/FakeLLM、电脑令牌）；本地面板。
- **步骤（正向）**：未保存测试 → 保存电脑 → 已保存测试 → 改错令牌/无电脑位令牌/不可达地址/不可写目录/自身地址依次测试；畸表单测试。
- **预期**：未保存不落库；保存后 status=online 且延迟/版本/实例 id/backends/last_checked_at 写入；错令牌 unauthorized+状态 unauthorized；无电脑位 forbidden+状态 unauthorized 且 status_error 含"权限"；不可达 offline；目录 workdir+error；自身 self 且不改状态；畸表单 400；响应 code 机器可读。
- **对应**：`tests/test_computers.py::test_test_connection_matrix_with_real_remote::test_self_detection::test_public_http_warning`；票 03；AC3。
- **步骤（正向/下载+边界）**：任务产物下载 URL、缺失、越界 `..%2Fsecret`。
- **预期**：下载成功、404、400/404。
- **对应**：`tests/test_computer_files.py::test_input_upload_output_fetch_and_local_rewrite`；票 03；AC12。

## TC-04 传输服务端路由（票 04 · AC4/AC5/AC10/AC12）

- **前置条件**：真实远端服务、电脑令牌。
- **步骤（正向/协议）**：hello、probe(workdir)；提交任务→同键重放→异载荷→轮询终态；release 两次；提交等待输入的 pending 任务→cancel 两次→取消不存在任务。
- **预期**：hello 声明 backends/instance_id；probe ok；提交 200 queued、重放同一 remote_task_id、异载荷 409 conflict；终态 succeeded/result/stats/outputs；release 均 200；pending queued 可取消且幂等；取消不存在 404。
- **步骤（异常/防环）**：origin=远端自身、visited 含远端、`computer_hop=4`、`backend=codex`；各带 Origin。
- **预期**：self / loop / loop / incompatible；Origin 一律 403；错误体含 `code`。
- **步骤（可见性）**：查 sessions 列表与隐藏会话 id、tasks 列表、任务 agent 字段。
- **预期**：隐藏会话不在列表、任务可见且 computer_remote=true、agent=""。
- **对应**：`tests/test_computer_transport.py::test_protocol_submit_idempotency_loop_hidden_and_release`；票 04；AC5/AC10/AC12。

## TC-05 远端执行与装配（票 05 · AC7/AC8）

- **前置条件**：本地+远端双实例、远端 FakeLLM（可检查请求体）、项目目录含 `AGENTS.md` 与项目 agent。
- **步骤（正向）**：提交绑定电脑的 agent 任务 → 等终态 → 查远端请求 system/user、远端会话/任务、两侧 model_usage；提交未绑定 agent；提交钉死缺失模型 agent；提交缺失 skill/MCP agent。
- **预期**：远端成功且 system 含随轮 prompt、不含项目 SECRET_PROJECT_CONTEXT；本机 meta 写电脑字段与 stats、任务显示电脑；远端隐藏会话/可见任务/agent=""；远端计费、本机不增；未绑定任务本机执行无电脑字段；钉死缺失失败且原因含模型+电脑名；缺失 skill/MCP 成功且回 warnings。
- **步骤（上下文）**：`build_context` 用小预算验证只保留 user/assistant 可见文本、带省略说明；两轮对话验证第二轮含第一轮文本、本机历史写回 user/assistant。
- **对应**：`tests/test_tasks_remote.py::test_remote_agenttask_end_to_end_isolation_models_and_warnings::test_remote_sessions_hidden_and_tasks_visible::test_chat_context_budget_and_assistant_clamp`、`tests/test_computer_files.py::test_chat_remote_context_session_workspace_and_compact`；票 05；AC7/AC8。

## TC-06 本机派发接缝与失败口径（票 06 · AC6/AC10/AC15）

- **前置条件**：本地+远端双实例；可写系统/项目 agent；可配停用/离线/错令牌电脑。
- **步骤（正向/绑定解析）**：`agents.parse`/`assemble` 验证合法/非法 computer、值守钳制；`GET /api/agents` 解析字段。
- **预期**：合法生效、非法（空串/local/Bad/列表）AgentError、未知 id 解析期通过；值守 computer="" + active=false + warning；chat 生效且来源 agent；agent API 返回电脑解析与警告。
- **步骤（异常/失败）**：提交绑定不存在/停用/离线/错令牌电脑的任务。
- **预期**：均 failed、error 含电脑名或"不存在"/"已停用"/"认证失败"、computer_error_code 有码、本地 FakeLLM 零请求（不回退）；离线回写 status=offline 且 latency 不变、错令牌回写 unauthorized。
- **步骤（取消/compact）**：慢远端 chat 任务本机取消→远端取消；compact 不产生远端任务；团队轮随轮 extra_system 含 `<agent_team>`、离线成员失败 notice 含电脑名、3 跳独立。
- **对应**：`tests/test_tasks_remote.py::test_chat_context_budget_and_assistant_clamp::test_failures_no_fallback_and_status_writeback::test_local_cancel_notifies_remote_and_team_remote`、`tests/test_computer_files.py::test_chat_remote_context_session_workspace_and_compact`；票 06；AC6/AC10/AC15。

## TC-07 文件通道与工作区（票 07 · AC11）

- **前置条件**：双实例；远端 FakeLLM 可读输入文件、写 outputs（含二进制）；可创建 symlink。
- **步骤（正向/往返）**：指令含 `[文件 <path>]` 提交任务 → 远端读取输入、写 `out.bin` → 本机等终态 → 校验产物字节/sha256、下载 URL、本机原文不变、一次性工作区释放。
- **预期**：远端读到输入字节、产物清单 name/size/sha256 正确、本地落盘字节一致、instruction 原文未改、下载成功、越界 400/404、tasks 工作区已删除。
- **步骤（边界/规则）**：`prepare_inputs` 用重复路径+同名不同路径、图片附件、目录、symlink、超限；`scan_outputs` 用嵌套文件、symlink、数量超限；`safe_relative_path` 用 `../x`、`/abs`、`a//b`、`a\\..\\b`、空串。
- **预期**：去重/改名 -2、附件 bad_request（含"图片"）、目录/symlink bad_path、超限 too_large；输出扫描正确 sha256、symlink bad_path、数量超限 too_large；非法路径均 ValueError。
- **步骤（异常/上传）**：undeclared 名、错误内容、错误 sha256 头、正确上传。
- **预期**：bad_path / checksum / checksum / 200 且 pending 清空、任务成功。
- **对应**：`tests/test_computer_files.py` 四个用例全部；票 07；AC11。

## TC-08 前端与可见性（票 08 · AC13）

- **前置条件**：构建产物与 i18n 源可读；node 环境。
- **步骤（纯函数/正向）**：运行 `computerForm.test.js`（校验、载荷、掩码、状态/失败码映射、输出 URL 编码）。
- **预期**：4 用例通过；非法 id/url/workdir/backend 返回对应 i18n key；编辑空令牌不写回；outputUrl 逐段编码。
- **步骤（接线/静态核对）**：`grep` 核对 Settings.vue 的 `computers` 子页、main.js 引入 computers.css、SystemSettings 电脑列/勾选、AgentEditor 运行电脑下拉（含未知值警告/值守提示）、TaskDetail 产物卡片与执行电脑、team.js/Chat.vue 电脑徽标、i18n 中英 `computers.*` 键对齐。
- **预期**：各接线在位；中英 19/19 键对齐无缺失。
- **对应**：`frontend/tests/computerForm.test.js`、`npm test`（205 passed）、`npm run build` 成功；票 08；AC13。

## TC-09 文档与单机零回归（票 09 · AC14/AC15/AC16）

- **前置条件**：`feat/computers` 工作树含全部改动。
- **步骤（回归）**：`pytest tests -q`、`npm test`、`npm run build`、`pytest desktop/tests -q`（分开跑）。
- **预期**：1075 passed/3 skipped、205 passed、build 成功、62 passed。
- **步骤（边界/零电脑）**：未配置电脑的既有会话/任务/团队/值守/接入/compact/downstream 测试行为与文案不变。
- **预期**：全量绿、downstream 文件未被改、依赖文件未新增。
- **步骤（安全/隐私）**：扫描日志与测试响应中令牌字面量；核对下游防绕回闸未改；公网 http 判定。
- **预期**：日志/响应零令牌明文、downstream.py 未改、`is_public_http` 仅公网 http 为真（127.0.0.1/https 为假）。
- **对应**：全量命令输出、`git status`、代码证据；票 09；AC14/AC15/AC16。
