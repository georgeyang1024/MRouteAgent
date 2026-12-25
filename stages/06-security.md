STATUS: PASS

# 06 安全复检（多电脑 / ADR 0130）

- 复检人：安全工程师 · 日期 2026-12-20 · 分支 `feat/computers`
- 报告：`docs/security/security-report-MRouteAgent.md`（首行 STATUS: PASS）
- 结论：**PASS**。ADR 0130 / 规格 0130 的安全约束逐条核对落实（凭据门 `ComputerGate`、电脑专用令牌、Origin 一律 403、令牌只写不读、防环/自指、`downstream.py` 防绕回闸未动、值守钳制、文件通道路径/符号链接/sha256/限额、失败不回退、公网 http 警告、前端无 XSS 新增面）。
- 实跑证据：`pytest tests/test_computers.py tests/test_computer_transport.py tests/test_computer_files.py tests/test_tasks_remote.py tests/test_tokens.py -q` → 31 passed。
- 发现：0 高危 / 0 中危 / 4 低危（均不阻塞，已在报告给修复建议）：
  - L1 远端输入上传/提交请求体无预读上限（chunked 场景，受电脑令牌信任级别限制）；
  - L2 `GET /api/computers` 读面无令牌会暴露已登记电脑清单（与 ADR 0044 读面策略一致，属新增暴露面，建议后续拆票）；
  - L3 `task_output_dir` task_id 正则未锚定结尾（当前不可达，补 `\Z`）；
  - L4 `prepare_inputs` 只检查末段符号链接，建议逐组件检查。
