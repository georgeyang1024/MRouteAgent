STATUS: PASS

# 安全复检报告：多电脑（电脑 / 电脑绑定 / 电脑传输）

项目代号：MRouteAgent · 分支 `feat/computers` · 日期 2026-12-20
复检对象：ADR 0130、规格 0130（票 01–09、AC1–AC16）、PM 方案/决策记录、QA 报告（`docs/qa/test-report-MRouteAgent.md`）与 `feat/computers` 上的实际实现。
复检方式：逐文件读实现 + `grep` 检索 + 实跑测试（非仅凭口头结论）。

**结论：PASS（无高危/中危发现；4 条低危均不阻塞，已给出修复建议）**

---

## 一、实跑命令与结果

| 命令 | 结果 |
| --- | --- |
| `python -m pytest tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py tests/test_tokens.py -q` | **31 passed**（36.5s） |
| `grep -rn "v-html\|innerHTML\|insertAdjacentHTML\|document.write" frontend/src/` | 仅既有 3 处（ChangesDrawer/DiffModal 的 diff 渲染、MarkdownView，均非本轮改动，且 MarkdownView 先转义） |
| `grep -nE "eval(\|exec(\|os.system\|subprocess\|pickle\|yaml.load(\|shell=True" computers.py computer_transport.py` | 0 命中；agent YAML 用 `yaml.safe_load`（agents.py:128） |
| `grep token`（computer_transport.py 日志/输出） | 令牌只进 `Authorization` 头，不进日志、事件、载荷、提示词 |
| `git status --porcelain` | 全部改动未提交、在 `feat/computers` 分支工作区（符合流程） |

## 二、ADR/规格安全约束落实核对（逐条）

| # | 约束 | 结论 | 证据 |
| --- | --- | --- | --- |
| 1 | `/api/computer/*` 全方法（含 GET）强制 `computer` 位令牌 | ✅ | `app.py:161-202` `ComputerGate` 最外层：`has_computer(row)` 否则 403；路由内 `computer_transport.py:887-896` `guard()` 二次校验（深层防御） |
| 2 | 带 `Origin` 的浏览器请求一律 403 | ✅ | `app.py:177-180`（scope 头）+ `computer_transport.py:888-889`（Request 头），双处拒绝 |
| 3 | 电脑专用令牌（只勾电脑）不能碰其它 API/`/mcp`/面板登录 | ✅ | `auth.py:46-50` `computer_only`；`app.py:193-201`：任何非 `/api/computer/*` 路径带电脑专用令牌即 403（含 `POST /api/auth/check`）；`/mcp` 另有 `McpSwitch`（app.py:144-158） |
| 4 | 管理员位不隐含 `computer` 位 | ✅ | `app.py:187` 只查 `has_computer`；`db.py:884-887` 各位独立落库 |
| 5 | `computers.token` 只写不读、不回显明文 | ✅ | `computers.py:309-328` `public_item` 只出 `token_set`/`token_mask`；创建/更新响应均经 `public_item`（api.py:3227-3246）；掩码检测「留空/带掩码=不改」（computers.py:190-195） |
| 6 | 令牌不进日志/事件/任务载荷/提示词 | ✅ | 载荷只含 `token` 之外字段（computer_transport.py:438-456）；emit 只有 `status` 事件（:1082）；grep 无 token 打日志 |
| 7 | `status_error` 脱敏 | ✅ | `record_dispatch_result` 只写固定文案（computers.py:390-404）；`write_connect_result` 的 message 来自错误体/连接异常文本，不含本机令牌（客户端令牌只在请求头） |
| 8 | 公网 `http://` 警告 | ✅ | `computers.py:89-104` `is_public_http`（回环/私网/链路本地豁免）；api.py:3253-3256 注入 `warning`；前端 ComputersSettings.vue `formPublicHttp` |
| 9 | 远端读面维持 ADR 0044、不改 | ✅ | api.py 中间件 `local_origin_only`（:586-602）未改读逻辑；README 中英均明示「公网必须 HTTPS 隧道/VPN/带鉴权反代」（README.zh-CN.md:324） |
| 10 | 防环/自指：`instance_id`+`visited`+`computer_hop≤3`，`team_hop` 独立 | ✅ | 提交校验 `computer_transport.py:939-951`（`origin==local`→`self`；`hop>3` 或 `visited` 命中→`loop`）；握手自指检测（:616-617、computers.py:558-559）；`team_hop` 未动 |
| 11 | 随轮下发的绑定不在远端二次套用 | ✅（更保守） | `tasks.py:1623-1631`：`computer_remote` 任务 `_remote_target` 直接返回 `""`——远端根本不再转发，比 ADR「可按远端本地绑定转发一跳」更严，无环风险 |
| 12 | `downstream.py` 防绕回闸一字不改 | ✅ | 文件头注释与闸门原样（downstream.py:1-6）；git diff 未含该文件 |
| 13 | 值守钳制不跨机 | ✅ | `agents.py:43,49` `SCENARIO_CLAMPS`（computer→assistant）；`tasks.py:1656` slot==assistant 返回 `""` |
| 14 | 输入路径安全：拒绝绝对/`..`/反斜杠/符号链接/超限 | ✅ | `safe_relative_path`（computers.py:462-472）；`prepare_inputs`（computer_transport.py:309-368）：必须绝对路径、`os.path.islink` 拒绝、50MB 上限、文件名去路径 |
| 15 | 产物路径安全 + sha256 + 大小 + 数量限制 | ✅ | `scan_outputs`（:722-757）拒 symlink（含目录）、50MB/200MB/200 文件；下载逐项校验 sha256+size（:536-537）；本机 `_atomic_write` + 逐组件 symlink 拒绝（:538-548） |
| 16 | 本机产物下载端点防越界 | ✅ | `resolve_output`（computers.py:475-494）：safe_relative_path + 逐组件 symlink + resolve 包含检查；`task_output_dir` 校验 id |
| 17 | 隐藏会话/可审计任务 | ✅ | `db.insert_session(..., "computer", ...)`；对话列表过滤 `s.source != 'computer'`（api.py:633）；任务列表含远程任务（api.py:2159-2161） |
| 18 | 幂等 + 同键异载荷 409 | ✅ | `computer_transport.py:1022-1034,1067-1077`：payload 规范化 sha256，锁内二次复查 |
| 19 | 输入就绪门（未传齐不入队） | ✅ | `computer_inputs_pending` 门（:1083-1087,1152-1159；tasks.py:1155-1156,1497） |
| 20 | 失败不回退本机、明确失败 | ✅ | `run_remote_turn` 全部 `fail()` 路径直接落 failed/over_limit（computer_transport.py:572-712），无本地兜底执行 |
| 21 | 前端 XSS | ✅ | 电脑相关全部模板插值（Vue 自动转义）；`outputUrl` 逐段 `encodeURIComponent`（computerForm.js:93-95）；无新增 v-html/innerHTML |
| 22 | 破坏性操作确认 | ✅ | 删除电脑走 `askConfirm`（ComputersSettings.vue:7,139） |
| 23 | 无新依赖、无外发到非必要端点 | ✅ | 复用 httpx；`follow_redirects=False`、`trust_env=False`（computer_transport.py:172-176，防重定向泄令牌/代理环境污染） |
| 24 | 旧库平滑迁移、单机零回归 | ✅ | `db.py:253-277,769-771`（PRAGMA 检查后 ADD COLUMN）；未配电脑时 `_run_one` 不进新分支（tasks.py:1684） |

SQL 注入面：`insert_computer`/`update_computer`（db.py:962-977）列名来自服务端校验后的固定字段集（`validate_new`/`validate_update` 白名单构造），值全部参数化；查询全参数化。无命令/模板注入面：新代码无 eval/exec/subprocess。日志注入面：`log.exception` 只用内部 receipt。

## 三、发现（低危，均不阻塞）

**L1（低）远端请求体无预读上限**
- 位置：`computer_transport.py:1130-1135`（Content-Length 头存在才预检；chunked/无长度时 `await request.body()` 全量读入内存后才查 50MB 上限）；`:898-905` `body_json` 同理。
- 风险：持电脑令牌的对端（或被攻陷的控制器）可用超大请求体造成节点内存耗尽。
- 定级说明：电脑令牌的对端本就获得「在该节点跑一轮 agent（含 shell 工具）」的能力（这是功能本身），同一信任级别下 DoS 边际风险有限，故定低危。
- 建议：改为流式读取并逐块计数、超限即断连；或拒绝无 Content-Length/chunked 的输入上传。

**L2（低）`GET /api/computers` 读面无令牌，新增暴露电脑清单**
- 位置：`api.py:3222-3225`；读面策略维持 ADR 0044（GET 不验令牌）。
- 风险：能连上本节点的任何人可读到已登记电脑的 id/名称/URL/workdir/远端版本/实例 id/绑定 agent/状态——即本机对外拓扑。令牌本身只给掩码，不泄凭据。
- 说明：与既有读面策略一致、ADR 已声明该边界，但这是新增的信息暴露面。
- 建议：在 README/界面已明示的基础上，后续拆票考虑把电脑清单读纳入令牌（需解决面板 EventSource/`<img>` 场景，属 ADR 0044 同题）。

**L3（低）`task_output_dir` 的 task_id 正则未锚定结尾**
- 位置：`computers.py:457` `re.match(r"[A-Za-z0-9_.-]+", task_id)`——前缀匹配，`"abc/../x"` 也能过。
- 现状不可达：下载端点先用 `db.get_task(task_id)` 404 拦截（api.py:2331-2334），URL path 段也不含 `/`；但属脆弱写法。
- 建议：补 `\Z` 锚定，与 `SEGMENT_RE` 一致。

**L4（低）`prepare_inputs` 只检查路径末段的符号链接**
- 位置：`computer_transport.py:332-333`；中间目录组件是 symlink 时不拒绝。
- 风险：本机语义下仅同用户权限读文件，且文件由指令显式引用，非安全边界；仅与 ADR「拒绝符号链接」的字面有偏差。
- 建议：逐组件 `os.path.islink`（与产物回传侧 `_fetch_outputs`/`resolve_output` 的做法对齐）。

**备忘（非缺陷）**
- 远端无法约束控制器提交的 `workdir`（`_probe_workdir` 会在任意可写绝对路径建目录，computer_transport.py:141-156）——同一信任级别（对端已可执行命令），建议 P1 提供节点侧 workdir 允许目录白名单。
- `mask_token` 露首 4（固定前缀 `nat_`）+ 末 4（computers.py:135-142），与现有 `mask()` 风格一致，可接受。
- `POLL_MAX_S=24h`（computer_transport.py:43）：无时限的远程轮最多轮询 24h，有上限、不无限，可接受。

## 四、信任模型备注（写入报告供后续评估）

一块「电脑令牌」= 对端可在本节点驱动一轮带内置工具（含 shell）的 agent 运行，等效于对本机的代码执行授权。因此：令牌的保管（本机 SQLite 明文，同供应商密钥，ADR 已接受）、最小权限（电脑专用令牌不能碰面板/MCP）、以及公网暴露警告（HTTPS/VPN/反代）是这套功能真正的安全边界；本轮在这三处均已落实并有测试覆盖（test_computer_transport.py 的令牌门/Origin 403/电脑专用令牌用例等）。

## 五、结论

ADR 0130 与规格 0130 的安全约束（凭据门、Origin 拒绝、只写不读、防环/自指、文件通道路径/校验/限额、防绕回闸不动、值守钳制、失败不回退）**全部落实且有自动化测试佐证**；未发现高危/中危漏洞，4 条低危均不阻塞合入，修复建议已列。**安全复检：PASS**。
