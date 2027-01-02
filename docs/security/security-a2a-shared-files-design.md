# 设计期安全风险清单：A2A / 共享文件 / Agents 页批次

- 来源：@security-audit 群聊广播（第 4 条，2026-12-30），由 @secretary 按原文转写落盘，未删改严重级别与引用。
- 审阅对象：已合入的 `docs/adr/0142`–`0146`、`docs/specs/0142-a2a-shared-files.md`、票 00/04/13，并对照现有代码核实。
- 票 13 交付时按本清单逐条打勾。

## 风险（按严重级）

**1.【高】电脑令牌 × `panel` 迁移相互作用——既有 computer-only 令牌升级后自动获得全面板写权限**
- 位置：`docs/specs/0142-a2a-shared-files.md:51`（panel 列 `DEFAULT 1`，全部已有令牌一律 panel=1）+ `:105`（computer_only 新规则含「无 panel」）+ `.scratch/a2a-shared-files/issues/00-db-settings-migrations.md:16`；现有判定在 `src/mrouteagent/app.py:197`（`computer_only` 为真时拒绝访问 `/api/computer/*` 以外一切）。
- 攻击场景：发给远端电脑节点、只勾 `computer` 的令牌，升级时被自动补 `panel=1` → `computer_only()` 变 False → ComputerGate 不再拦它 → 持有该令牌的远端机器可直接调面板写接口（改设置、执行命令类工具、读全部会话）。
- 修复：迁移加列**前**先按旧规则算出 computer-only 令牌，对这些行 `panel=0` 并记日志（与 0145 第 2 节「不悄悄打开」同一精神）；票 00 测试加一条「旧 computer-only 令牌迁移后仍只能 `/api/computer/*`」。

**2.【中】新建电脑令牌默认 `panel=1`，默认不再是 computer-only**
- 位置：spec §2（computer_only 看「无 panel」）+ ADR 0146「新建默认勾着」。
- 场景：新建只勾 `computer` 的令牌，从 ADR 0130 时期的「锁死在电脑接口」变成默认能操作面板，收紧方向反了。
- 修复：请求体只给 `computer` 时不自动给 `panel`，或令牌界面在这一组合上明确提示。

**3.【中】A2A 令牌隔离若靠解析 `caller="a2a:<令牌名>:<编号>"` 会被冒号令牌名打歧义**
- 位置：spec §3.3（隔离要求 `task.caller` 的令牌编号==当前编号）；`src/mrouteagent/db.py:903` 令牌名只 `strip()[:60]`，允许含 `:`。
- 场景：令牌名 `we:hook` 时 `a2a:we:hook:12` 按冒号切分会取错编号，隔离判定错位（放行或错拒）。
- 修复：提交任务时把 `token_id` 单独存进任务行/meta，隔离按它判；若坚持解析必须 `rsplit(":",1)` 且票 02 测试用含冒号令牌名钉住。

**4.【中】`GET /api/a2a/sessions`、`GET /api/a2a/prompt-preview` 读不验令牌，暴露完整系统提示词与真实路径**
- 位置：spec:272–273、ADR 0145 第 6 节。
- 场景：能连主端口的任何局域网设备 curl 即可拿到每个 A2A 对话的完整提示词、工具清单、真实 cwd（含数据目录绝对路径）和令牌名。
- 修复：这两接口要求有效令牌（至少 panel）——与 ADR 0145「面板读接口不要令牌」的既定口径冲突，需 @architect @product-manager 回 ADR 拍板，实现前钉死。

**5.【中·已接受风险，需写进部署检查】共享文件无配额无期限**
- 位置：ADR 0143 Consequences（有意不设）；`shared_upload_max_mb` 上限 10240MB（spec §1.2）。
- 场景：panel 令牌反复传大文件填满数据目录所在盘（`data.db` 同盘，441MB 正式库会一起遭殃）。
- 修复：不必加配额（ADR 已否决），但票 13 部署检查加磁盘监控/水位提醒一条。

**6.【低】`public-url/verify` 是管理员可用的内网探测原语**（spec:276–281）：原因码能区分 connect/timeout/status。仅管理员可调、可接受；建议加简单频率限制并在页面写明。
**7.【低】`/shared/-/ping` 可指纹识别该地址是本服务**（spec:194）。信息量小，可接受；确认该值每次启动更换、不含版本号即可。
**8.【低】`a2a-sdk` 新依赖面**：实测连带 google-auth/protobuf/json-rpc/requests/urllib3 共 12 包（@ops-engineer dry-run）。修复：`>=1.0,<2` 钉住（已计划）+ 交付前 pip-audit + 关注 SDK 公告。
**9.【低】A2A `contextId` 由调用方提供，每令牌可无限铺会话和工作目录**（spec §3.3）：确认现有按保留期的清理覆盖 `<数据目录>/a2a/`，或加每令牌软上限。
**10.【低·既有问题，非本批引入】令牌明文存库且列表接口回明文**：`db.py:899-916` 落库明文、`db.py:896 list_tokens` 带回、`api.py:3203` `_token_out` 输出 `token`。票 01 本来要重写令牌接口，建议顺手把列表输出改成不再回明文（只在创建时给一次）。

**11.【低·已接受】`POST /api/agents/remote/probe` 是 panel 令牌可用的出站探测原语**（ADR 0149）：与 `/api/computers/probe`、供应商 base URL 同权限面；`trust_env=True` 走运维代理是有意为之（远程 A2A 与 LLM 供应商同类，代理环境变量是运维可控输入，理由见 spec 0149 §3）。约束仍生效：不跟随重定向、超时、名片 ≤256KiB、URL 严格校验、token 不回显不写日志。

## 检查过且未发现问题

- `/shared/` 路径防护（spec §4.2）：空段/`..`/点开头段/冒号段/反斜杠/NUL 全拒、POSIX `O_NOFOLLOW` 逐段 openat、单次打开取类型/大小/内容防 TOCTOU、目录不列、无目录列表——设计到位。
- 沙箱响应头组合：`CSP: sandbox` 不含 `allow-same-origin` + nosniff/no-referrer/noindex/no-store，404/405 也带头；`AAO:*` 只扩大「已知链接者可读」，与免令牌决定一致；`/shared`、`/a2a` 挂 `/api` 外不走 Origin 中间件无妨（两者走 Bearer 头，无 cookie 面，无 CSRF）。
- `share_id`：128bit `token_hex`、非会话 id、只随 panel 令牌的读接口返回、不进模型上下文——枚举面可忽略。
- verify 的 SSRF 经典防护齐：不跟随重定向、5s、64KiB、`trust_env=False`、不收压缩、仅管理员。
- A2A 鉴权顺序 404(全关)→401→403→404(agent)，错误不泄露 agent 存在性；终态不重开；messageId 幂等=重放去重；工作目录不接受调用方传入。
- 迁移顺序：先合并 `api` 再按旧 `api_enabled` 清勾（关着的不会悄悄打开）、`api_switch_retired` 只做一次、`BEGIN IMMEDIATE`、最后管理员保证不变。
- 409 只读清单 + 「枚举 `/api` 全部写路由逐一断言」的防漏测试要求（spec §2/§3.4）——覆盖面好。
- 上传：文件名取 basename 清理、服务端不执行、413 边收边断；取消 panel 联动终端 revoke。

风险 1/2 请 @architect 改进票 00/01 契约后再开工那两票；风险 3、4 分别需要票 02 落地方式和 ADR 口径拍板。

## 票 13 交付检查（2027-01-02，本机可验证部分）

> 证据均在 `feat/a2a-shared-files` HEAD `862d89e` 复跑通过；未验证项写明原因，不当作已通过。

| # | 风险 | 状态 | 证据 / 说明 |
|---|---|---|---|
| 1 | 电脑令牌 × `panel` 迁移（高） | ✅ 已闭环 | `db.py` 迁移在 `BEGIN IMMEDIATE` 内、`ADD COLUMN panel` 前按旧规则识别 computer-only 并置 `panel=0`；`tests/test_access.py::test_migration_keeps_legacy_computer_only_tokens_computer_only`、`::test_migration_http_level_switch_on_and_off` 通过。 |
| 2 | 新建电脑令牌默认 `panel=1`（中） | ✅ 已闭环 | 只给 `computer` 新建时 `panel=false`；显式 `{panel: true, computer: true}` 保持 `panel=true`（`::test_create_token_explicit_panel_with_computer_stays_panel`）。 |
| 3 | A2A 令牌隔离用冒号名歧义（中） | ✅ 已闭环 | `caller=f"a2a:{token_id}"`，隔离读 `meta.a2a.token_id`；`test_a2a.py` 用 `we:hook` 断言；`test_a2a_custom.py` 覆盖跨令牌/团队/追加隔离。 |
| 4 | A2A 读接口免令牌（中） | ⚠️ 按既定口径保留（已知风险上报） | 本轮未收紧（ADR 0145/decision-log §8.8/§11）；如需收紧另开统一面板读鉴权。 |
| 5 | 共享文件无配额无期限（中·已接受） | ⚠️ 接受；部署水位提醒待 8730 部署时落实 | 上限 `shared_upload_max_mb` 1–10240 生效（`test_shared_files.py` 413 用例）；磁盘水位提示属部署检查项，本机未接触 8730。 |
| 6 | `public-url/verify` 内网探测原语（低） | ⚠️ 接受（仅管理员）；正确性缺陷已修 | 管理员专属、5s/64KiB、不跟随重定向、`trust_env=False`；H-02 修复 1.0 名片识别与自定义 Agent 选取（`test_access.py::test_verify_public_url_card_shapes_and_proxy_errors`、`::test_verify_public_url_a2a_main_false_uses_system_custom_agent`）。 |
| 7 | `/shared/-/ping` 指纹（低） | ✅ 核对通过 | 返回键 `mrouteagent`、值为进程启动随机 hex、不含版本号；`test_shared_files.py::test_ping_headers_and_safe_paths`。 |
| 8 | `a2a-sdk` 依赖面（低） | ⚠️ 部分 | `pyproject.toml` 已钉 `a2a-sdk>=1.0,<2`、实装 1.4.1；`pip-audit` 未在本机执行（环境限制，部署前补跑）。 |
| 9 | A2A `contextId` 铺会话/工作目录（低） | ⚠️ 已记录残留风险（接受） | 工作目录按令牌分目录；未加清理/软上限（spec §11 已记录）；同 `(token, agent, contextId)` 现复用同一会话（B-02 修复）降低铺量。 |
| 10 | 令牌明文存库/列表回明文（低·既有） | ⚠️ 按已定口径本轮保留（另开票） | decision-log §9.1、UI 规范 §11 已拍板；本轮未改。 |
| 11 | `POST /api/agents/remote/probe` 出站探测（低·已接受） | ✅ 约束已落地 | panel 令牌写方法、URL 严格校验、不跟随重定向、10s 超时、名片 ≤256KiB、token 不回显不进 detail/日志；`tests/test_remote_agents.py` 覆盖。 |

**本机复跑测试**：前端 `npm test` 331 passed / 0 failed + 构建成功；`desktop/tests` 61 passed / 1 skipped；后端 A2A/共享文件/访问权限/Agents/dx 定向批次 164 passed + 215 passed / 5 skipped + 215 passed / 2 skipped / 1 failed（该 1 failed 为基线 `d23c907` 同样存在的 Windows 时序失败 `test_task_messages.py::test_messages_reset_the_time_limit`）。独立审查发现的 2 BLOCKER + 9 HIGH + 11 MEDIUM 已修复（见 decision-log §12），L-03/L-04 留待后续。
