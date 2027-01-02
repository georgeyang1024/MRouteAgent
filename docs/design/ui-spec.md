# UI 设计规范：MRouteAgent · 多电脑（电脑 / 电脑绑定 / 电脑传输）

版本：2026-12-20 · 适用范围：Panel 前端（`frontend/src/style.css`、`frontend/src/**/*.vue`、新增 `frontend/src/computers.css`）

对应需求：`docs/briefs/MRouteAgent-computers-brief.md`（P0-1…P0-10）
对应 ADR：`docs/adr/0130-多电脑-电脑绑定与电脑传输.md`
对应规格：`docs/specs/0130-多电脑-电脑绑定与电脑传输.md`（票 08 可见性、AC13）
形态基准：`docs/pm/prototype.html`（四屏：电脑设置 / agent 运行电脑 / 团队群聊 / 任务详情）；**具体类名、色值与文案以本文件为准**。
术语遵守 `CONTEXT.md`「电脑」一节：电脑 / 电脑绑定 / 电脑传输 / 电脑设置 / 电脑令牌 / 远程工作区。本文件替代上一轮（群消息撤回）的同名规范。

---

## 1. 设计原则

1. **沿用系统，不造第二套语言**：颜色/间距/圆角/组件全部引用 `frontend/src/style.css` 既有 CSS 变量与基础类（`.card`/`.badge`/`.field`/`.hint`/`.callout`/`.warn-line`/`.modal*`/`.subnav`/`.ui-select`/`.team-*`）。电脑专属样式集中在 `frontend/src/computers.css`，用 `comp-`/`pc-` 前缀避免与既有 `.tag`/`.switch`/`.dot` 冲突。
2. **状态可辨但不打扰**：在线/离线/认证失败/不兼容/停用用「圆点 + 文字 + 徽标」三通道表达；未绑定电脑的 agent、未出问题的轮次保持安静，不显示电脑徽标。
3. **失败要可见、可读、不静默**：电脑不可用、绑定失效、产物校验失败一律就地给出带电脑名与机器码分类原因的提示（红/黄提示条），不自动回退本机、不伪装成功（ADR 0130 §3、规格 AC10）。
4. **凭据只写不读，界面不诱导误用**：令牌输入用密码框；编辑时留空/掩码=不改；公网明文 `http://` 给警告但不阻断；反复强调「只勾电脑=电脑专用令牌」「管理员令牌不要填进来」（规格 AC2/AC15）。
5. **浅色/深色等价**：所有颜色走变量，`@media (prefers-color-scheme: dark)` 与 `[data-theme="dark"]` 两块值一致；新增样式不写死十六进制。
6. **图标矢量零依赖**：电脑图标复用 `UiIcon.vue` 已有的 `name="monitor"` 内联 SVG（`stroke="currentColor"`），**不用 emoji 🖥**；仅在需要独立 `<img>` 的场景用 `frontend/src/assets/computer-monitor.svg`。不联网、不外链、不引图标库。
7. **可达性优先**：键盘可达、明显 focus、足够对比度；动效只做状态反馈，不承载唯一信息。

---

## 2. 配色（具体 HEX，实现一律引用变量名）

取自 `frontend/src/style.css` 的 `:root` / 暗色块；下表为电脑界面实际用法。语义色文字必须落在对应 `*-bg` 底上。

### 2.1 浅色（默认）

| 变量 | HEX / 值 | 电脑界面用途 |
| --- | --- | --- |
| `--background` / `--bg` | `#fafafa` | 页面底 |
| `--foreground` / `--text` | `#09090b` | 主文字 |
| `--card` / `--panel` | `#ffffff` | 卡片、气泡、弹窗底 |
| `--primary` / `--primary-foreground` | `#18181b` / `#fafafa` | 主按钮、启用开关轨道 |
| `--secondary` / `--muted-bg` / `--code-bg` | `#f4f4f5` | 弱背景、标识 chip 底、结果块 |
| `--border` | `#e4e4e7` | 描边、分隔线 |
| `--muted` | `#71717a` | 次要文字（id/URL/延迟/未绑定提示） |
| `--accent` / `--info` | `#2563eb` / `#1d4ed8` | 链接、后端徽标（mrouteagent）、信息提示条 |
| `--accent-text` | `#ffffff` | 强调底上文字 |
| `--ring` / `--ring-soft` | `#18181b` / `rgba(24,24,27,.14)` | focus 外环 / 柔光 |
| `--ok` / `--ok-bg` | `#15803d` / `#ecfdf5` | 在线、连接成功、产物校验一致 |
| `--err` / `--err-bg` | `#dc2626` / `#fef2f2` | 离线、失败、认证失败、错误提示条/结果 |
| `--warn` / `--warn-bg` | `#b45309` / `#fffbeb` | 认证/权限异常、不兼容、目录不可用、公网 http 警告 |
| `--info-bg` | `#eff6ff` | 信息提示条底（安全说明） |
| `--idle` / `--idle-bg` | `#52525b` / `#f4f4f5` | 未知/未检测、已停用圆点 |
| `--shadow-xs/sm/md` | 见 `style.css:14-16` | 卡片 xs / 弹窗 md |

### 2.2 深色（`prefers-color-scheme: dark` 或 `:root[data-theme="dark"]`，两块必须一致）

| 变量 | HEX / 值 |
| --- | --- |
| `--background` / `--bg` | `#141518` |
| `--foreground` / `--text` | `#d4d7dd` |
| `--card` / `--panel` | `#1b1d21` |
| `--primary` / `--primary-foreground` | `#c5cbd6` / `#14161a` |
| `--secondary` / `--muted-bg` / `--code-bg` | `#23262c` |
| `--border` | `#2e323a` |
| `--muted` | `#8e95a2` |
| `--accent` / `--info` | `#7aa2e3` |
| `--ring` / `--ring-soft` | `#8f98a8` / `rgba(143,152,168,.22)` |
| `--ok` / `--ok-bg` | `#6ec494` / `rgba(110,196,148,.13)` |
| `--err` / `--err-bg` | `#df8080` / `rgba(223,128,128,.14)` |
| `--warn` / `--warn-bg` | `#d9ad62` / `rgba(217,173,98,.14)` |
| `--info-bg` | `rgba(122,162,227,.15)` |
| `--idle` / `--idle-bg` | `#8e95a2` / `#282c34` |

### 2.3 状态映射（电脑状态 → 色）

`status` → 圆点类 + 文案徽标（文案走 i18n，不解析 API detail）：

| status | 圆点 | 语义色 | 文案（中） |
| --- | --- | --- | --- |
| `online` | `.comp-dot.online` | ok 绿 | 在线 |
| `offline` | `.comp-dot.offline` | err 红 | 离线 |
| `unauthorized` / `incompatible` / `error` | `.comp-dot.warn` | warn 黄 | 认证失败 / 不兼容 / 异常 |
| `unknown` | `.comp-dot`（idle） | 中性 | 未检测 |
| `disabled`（`enabled=0`） | `.comp-dot.disabled` + `.comp-item.disabled` | muted 灰 | 已停用 |

产品级失败码（`not_found`/`disabled`/`self`/`bad_url`/`unreachable`/`timeout`/`unauthorized`/`forbidden`/`incompatible`/`workdir`/`loop`/`remote_error`/`transfer`/`too_large`/`bad_path`/`checksum`/… ，规格 §6.5）按同一语义色显示，文案带电脑显示名；`meta.computer_error_code` 是机器真相源，界面只渲染其映射结果。

---

## 3. 字体与字号阶梯

沿用 `style.css`；正文族 `Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`（不加载外部字体），等宽族 `ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`。body 基准 14px / 1.55，`-webkit-font-smoothing: antialiased`。

| 层级 | 字号 / 字重 | 用途 |
| --- | --- | --- |
| 页面标题 `.comp-head h1` | 20px / 600 / -0.01em | 电脑设置页标题（原型 `page-head h1`） |
| 章节标题 `h2` | 16px / 600 / -0.015em | 卡片内小节 |
| 子标题 `h3` | 14px / 600 / -0.01em | 弹窗/产物卡片标题 |
| 正文 | 14px / 400 | 说明段落 |
| 电脑名 `.comp-name strong` / 团队署名 | 14.5px / 600 | 列表项、成员名 |
| 提示条/结果 `.comp-notice`/`.comp-result` | 13px / 400 | 安全说明、测试连接结果 |
| 小字（id/URL/状态明细/产物元数据） | 11.5–12.5px / 400 | `.comp-slug`/`.comp-url`/`.comp-status-detail`/`.pc-chip` |
| 等宽（id/sha256/路径/端口） | 12px–12.5px | `.mono`、`code`、`.comp-slug` |

---

## 4. 间距与圆角

- 圆角：`--radius:8px`；卡片/列表项/空状态 `10px`；弹窗 `12px`；徽标/chip `999px`（胶囊）与 `6px`（小标签）；输入框/select `6–7px`。
- 常用间距：页面 `padding:22px 22px 60px`、`max-width:1120px` 居中；列表卡 `padding:14px 16px`、`gap:12px`；页面头 `margin-bottom:14px`；提示条 `padding:11px 14px`、`margin-bottom:16px`；表单 field `margin-bottom:12–14px`；`.row2` 两列 `gap:12px`。
- 团队/任务：成员栏沿用 `style.css` 的 `.team-head-members`（`padding:8px 0`、`gap:6px 10px`）；群时间线 `.team-timeline` `max-width:900px`，气泡 `max-width:85%`；事实表 `.comp-facts` 单元格 `padding:6–8px`。
- 阴影：卡片 `xs`、弹窗 `md`；提示条不用阴影，用边框 + 底色。
- 底部分隔： Fleet 列表项之间只用 `gap`，不画多余分隔线。

---

## 5. 组件规范（类名与 ui-spec 对应；实现见 `frontend/src/computers.css`）

### 5.1 电脑设置页 `ComputersSettings.vue`（P0-1/P0-2，AC2/AC3）

- 页面骨架：`.comp-page` > `.comp-head`（`h1` + `p` 说明 + `.comp-actions`「刷新状态」次级按钮 +「＋ 添加电脑」主按钮）。
- 安全说明条：`.comp-notice`（info 底）固定展示「电脑专用令牌 / 不可用不回退本机 / 公网须 HTTPS 隧道·VPN·带鉴权反代」；`.comp-notice.warn` 用于表单内公网 `http://` 警告。图标位 `.ico` 用 `UiIcon name="alert"` / `name="monitor"`。
- 列表：`.comp-list` > `.comp-item`（4 列 grid：名称列 / 状态列 / 元信息列 / 操作列）；停用项加 `.comp-item.disabled`。
  - 名称列：`.comp-name`（`strong` 显示名 + `<UiIcon name="monitor">` + `.comp-slug` 标识）、`.comp-url`（截断）、`.comp-badges`（`.comp-badge`/`.comp-badge.mra` 后端徽标，`codex/claude/dsh/pi` 在 P0 置灰标「后续支持」）。
  - 状态列：`.comp-status`（`.comp-dot` + 文案）、`.comp-status-detail`（失败原因，`.err` 红）、`.comp-meta`（延迟 / 远端版本 / 上次检测）。
  - 元信息列：`.comp-bound`（「绑定 agent：」+ 名称列表，来自 API `bound_agents`）。
  - 操作列：`.comp-actions`（「测试连接」「编辑」「删除」次级/危险按钮），启用开关 `.comp-switch`（原生 checkbox，键盘可达）。
  - 测试连接就地结果：`.comp-result`（跨列 `.ok/.bad/.warn`），失败时展示机器码分类文案。
- 空状态：`.comp-empty`（虚线框 + monitor 图标 + 「还没有电脑，点『添加电脑』开始」）。
- 准备说明折叠面板（**使用说明卡片标准**，`docs/design/ui-spec-a2a-shared-files.md` §5.4）：`<details class="usage-card">` + `summary`（`folder` 图标 + 标题 + `.usage-card-chev`）+ `.usage-card-body` + `.comp-prep-list` + `.comp-token-table`（2026-12-31 修订：远端令牌权限示意改为只勾「API 接入」、其余列空；电脑传输并入 API 接入，不再有「电脑专用令牌」）。
- 添加/编辑弹窗：复用 `.modal-mask`/`.modal`/`.modal-head`/`.modal-body`/`.modal-foot`；表单 `.comp-form` + `.row2`；字段标识/显示名/后端/地址/令牌（密码框，留空不改）/工作目录/启用开关；`.comp-testbox`（`.show/.ok/.bad/.warn`，未保存也可测试）；`.comp-form-error`；后端 `select` 的 P1 项 `disabled`。

### 5.2 Agent 运行电脑（P0-6，AC6/AC13）

- `AgentEditor.vue`「运行电脑」行：`.pc-bind-row` =「定义」复选框（复用既有 define 勾选语义）+ 下拉（复用 `.ui-select` / `UiSelect.vue`）。下拉项：`本机（不绑定）` / `🖥 电脑名（id）· 状态`；未知 id 项加 `⚠` 并标「电脑不存在」。
- 行下提示：`.hint`（绑定后生效位置：对话/任务/接入/团队成员轮；值守不跨机；项目级上下文不随轮下发）；告警用 `.pc-warn`（配 `UiIcon name="alert"`）。值守 slot 的 computer 行沿用 `SCENARIO_CLAMPS` 的钳制提示，标「不生效：值守不跨机」（brief P0-5 字面偏离，已在 ADR/决策记录定稿）。
- `AgentSettings.vue` 列表/详情、新建任务配置卡、新建对话 agent 选择：显示解析到的 `.pc-chip` + 状态；不存在/停用/离线用 `.pc-chip.offline`/`.missing` 并 `title` 带原因。

### 5.3 团队群聊（P0-7，AC9）

- 成员栏复用 `.team-head-members`/`.team-member`/`.team-dot`；成员胶囊（`.member-pill` 由 `Chat.vue` 既有成员胶囊承载）旁附小字电脑名（无绑定不显示）。
- 成员轮时间线复用 `.team-row`/`.team-reply`/`.bubble.assistant`/`.team-speaker`/`.team-meta`；署名旁加 `.pc-chip`（`title`=「执行电脑：<名>（id）· <状态>」）。运行中加既有 `.badge.working`；远端 token/工具统计进 `.team-meta`。
- 电脑不可用时：`.bubble.team-notice-bubble.failed` + `.team-notice-text` 写明「电脑『名』不可用：<分类原因>。本轮未执行、未回退本机」；不影响其他成员与接力。团队群顶停止/撤回照旧。远端 subagents 不逐条回流。
- 不做远程进度流（P1）：运行中只显示既有三点/打字机态，不假装实时 token 流。

### 5.4 任务列表 / 详情 / 对话（P0-7，AC12/AC13）

- 任务列表行（`TaskList.vue`）与新建任务配置卡：`item.computer` 存在即显示 `.pc-chip`。
- `TaskDetail.vue`：事实表用 `.comp-facts`，新增「执行电脑/来源电脑」列（`.pc-cell`：电脑名 + `.mono` id）、远程任务 id、hop 数；`computer_stats`（轮数/工具/token，标注「来自远端」）在表内；状态区用既有 `StatusBadge.vue`（`.badge`/`.badge.working`）。
- 产物卡片 `.comp-files` > `.comp-file`：`.comp-file-icon`（`UiIcon name="file-text"`/`name="image"`）、`.comp-file-name`、`.comp-file-meta`（大小 + sha256 前 12 位 + 相对路径）、`.comp-file-dl` 下载按钮（链接指向 `GET /api/tasks/{id}/computer-outputs/{path}`）。卡片下 `.hint` 写「单文件 50MB / 合计 200MB / 200 文件；仅 outputs/、逐个校验、原子落盘」。
- 结果 `.comp-result-box`；失败 `.comp-error-box`（含电脑名）。远端任务（`computer_remote`）显示来源电脑/实例 + `remote_task_id`。
- 对话 agent 胶囊/会话头：绑定电脑时附 `.pc-chip`；轮次 meta 行在 `task.computer` 存在时显示执行电脑（同 `.pc-chip`）。

### 5.5 令牌设置（`SystemSettings.vue`，P0-3，AC4）

- **2026-12-31 修订**：电脑传输的令牌权限并入「API 接入」（详见 `docs/adr/0144`、`0146` 修订与 `docs/design/ui-spec-a2a-shared-files.md` §5.1/§5.4）。令牌表不再有「电脑」列，新建令牌不再有「电脑」勾选；使用电脑传输的令牌只勾「API 接入」（不要勾界面操作）。原「电脑专用令牌」与 `.callout` 合规提示取消。

---

## 6. 响应式规则

断点沿用 `style.css`（`640`/`760px`），电脑列表额外在 `900px` 折叠（与原型一致）：

- `max-width:900px`：`.comp-item` 由 4 列改单列（`gap:10px`），操作列左对齐；`.comp-form .row2` 单列。
- `max-width:760px`：`.chat` 单列、`.sessions` 去右边框改底部分隔、`max-height:260px`；`.team-*` 时间线气泡 `max-width:85%` 继续生效。
- `max-width:640px`：`.comp-head` 纵向排列、`.comp-actions` 取消 `margin-left:auto`；`.comp-meta` 缩小 gap；既有 `id-row` 等栅格单列化。
- 主题模式另有 `@media (prefers-color-scheme: dark)` 与 `:root[data-theme="dark"]`，两套变量值保持一致。

---

## 7. 无障碍要求

- **对比度**（实测）：正文 `#09090b/#fafafa` ≈ 19:1；次要 `#71717a/#fafafa` ≈ 4.6:1（AA 临界，故小字避免更浅）；信息 `#1d4ed8/#eff6ff` ≈ 6.2:1；ok `#15803d/#ecfdf5` ≈ 4.8:1；warn `#b45309/#fffbeb` ≈ 4.8:1；深色 `#8e95a2/#141518` ≈ 6.1:1、ok/warn/err/info on `#1b1d21` 均 ≥ 6:1。浅色 err `#dc2626/#fef2f2` ≈ 4.4:1 略低于 4.5，**小号错误文字改用 `--err` on `--card`（≈4.8:1）或用 12.5px+ 加粗**，不得更浅。
- **不靠颜色单独传达**：状态一律「圆点 + 文字 + 徽标」；测试连接结果同时有底色与分类文案；产物校验失败同时有红框与「校验失败」字。
- **键盘可达**：所有按钮/开关/输入框/选中项原生可聚焦；`.comp-switch` 用原生 checkbox；下拉用 `UiSelect.vue`（自持键盘导航）；成员胶囊、产物下载链接可 Tab 到达并 Enter/Space 触发；弹窗打开焦点入内、关闭回落触发按钮。
- **focus 样式**：沿用 `style.css` 的 `button:focus-visible`、`input/select/textarea:focus`、`button.link:focus-visible` 双层 `box-shadow: 0 0 0 2px var(--background), 0 0 0 4px var(--ring)`；`.comp-switch input:focus-visible` 同款；不用默认 outline。
- **语义**：提示条/结果/失败 notice 用可读纯文本供读屏；图标 `UiIcon` 已 `aria-hidden="true"`，状态文字另给 `aria-label`/`title`；禁用项用 `disabled` 而非仅视觉变灰。

---

## 8. 动效约束

- 过渡 `0.12s–0.26s`：开关轨道/滑块 `0.15s`，hover 颜色 `0.15s`；抽屉/侧栏沿用 `cubic-bezier(0.22,1,0.36,1)`。
- 既有关键帧复用：`ui-spin`（成员在跑点 `0.8s`）、`working`（`1.2s`）、`blink`（光标 `1s`）、`session-flash`。不为电脑状态新增循环动画；在线/离线切换是静态色变。
- 测试连接就地出结果：即时显隐（`.show`），不做长淡入；列表项增删不强制位移动画。
- `prefers-reduced-motion: reduce`：取消 `.comp-switch` 过渡与既有 `ui-spin`/`working`/`blink` 循环，保留静态圆点/文案。

---

## 9. 视觉素材与接入方式

- **样式表**：`frontend/src/computers.css`（本轮新增，类名全部 `comp-`/`pc-` 前缀，颜色仅引用变量）。工程师在 `frontend/src/main.js` 现有 `import './style.css'` 之后加一行 `import './computers.css'`；勿把电脑样式塞进 `style.css` 以免 CRLF 文件大段改动。
- **图标**：应用内统一 `<UiIcon name="monitor" :size="14"/>`（`UiIcon.vue:22-24` 已有内联 SVG，`stroke="currentColor"`，随文字色与主题变化）。独立 `<img>` 场景（文档/导出）用 `frontend/src/assets/computer-monitor.svg`（同样 `currentColor`，纯矢量）。**不使用 emoji 🖥、不下载图片、不引外部字体/图标库**。
- 产物文件图标复用 `UiIcon name="file-text"` / `name="image"`；告警 `name="alert"`；删除确认沿用 `ConfirmDialog.vue`。

---

## 10. P0 交互视觉覆盖对照（设计已覆盖全部 P0）

| P0 / 用户故事 | 视觉落点 | 对应类 / 屏幕 |
| --- | --- | --- |
| P0-1 电脑注册表 | 列表卡、状态点、绑定 agent、空状态 | §5.1 `.comp-item`/`.comp-dot`/`.comp-bound`/`.comp-empty` |
| P0-2 电脑设置页 | 四屏之①完整形态 | §5.1 全节 |
| P0-2 添加/编辑/测试/删除 | 表单弹窗、测试成功/各失败态、删除二次确认 | §5.1 `.comp-form`/`.comp-testbox`/`ConfirmDialog` |
| P0-3 电脑令牌（2026-12-31 并入 API 接入） | 令牌只勾「API 接入」；公网 http 警告保留 | §5.5、`.comp-notice.warn` |
| P0-4/P0-5 控制与文件通道 | 失败分类提示（不在界面直露协议）、产物卡片 | §2.3、§5.4 |
| P0-6 agent 绑定电脑 | 运行电脑行、下拉、告警、列表/详情徽标 | §5.2 `.pc-bind-row`/`.pc-chip` |
| P0-7 团队联动与可见性 | 成员胶囊/署名徽标、失败 notice | §5.3 |
| P0-7 任务/对话可见性 | 事实表执行电脑、产物卡片、对话轮次 meta | §5.4 |
| P0-8 安全边界/防环 | 安全说明条、准备说明、状态映射 | §5.1 `.comp-notice`、§2.3 |
| P0-9 单机零回归 | 未绑定不显示电脑徽标（默认安静） | §1.2、§5.2 |
| P0-10 文档与交付 | README 文案风格与本规范一致 | 规格票 09 |

真人验收路径见规格 AC1–AC16；视觉验收以 AC13 与本规范为准。

---

## 11. 与原型/上游的差异说明（供工程师参考，非冲突）

1. 原型用 emoji `🖥`，本规范改用 `UiIcon name="monitor"`（矢量、随主题变色）——视觉语义不变，更一致。
2. 原型内联类 `.tag`/`.switch`/`.dot`/`.banner`/`.page-head` 与既有 `style.css` 的 `.tag`/`.switch*` 等存在命名重叠；本规范改用 `comp-`/`pc-` 前缀，避免全局污染与覆盖。
3. 原型「值守也不跨机」在 agent 行提示中体现；brief P0-5 的「值守轮在该电脑执行」字面偏离已在决策记录 §五 Q2 与 ADR 0130 定稿为「钳制不生效 + 警告 + UI 明示」，本规范据此设计，非未决问题。
4. 原型 `codex/claude/dsh/pi` 后端项在 P0 置灰标「后续支持」，与 ADR「P0 仅 mrouteagent、API 对其余值 400」一致，界面不暗示已可用。

---

## 12. 2026-12-23 视觉精修（电脑设置页）

**风格定位一句话**：沿用 `style.css` 的 zinc 中性底色，把电脑设置页做成「克制的运维工作台」——概览计数 + 状态左侧色条卡片 + 语义胶囊，层级清晰、留白稳定、浅深色同一套令牌。

### 12.1 设计令牌（仅 `.comp-page` 作用域，`frontend/src/computers.css`）

| 令牌 | 值（浅色 / 深色） | 用途 |
| --- | --- | --- |
| `--comp-card-radius` | `14px` | 电脑卡片、折叠说明卡 |
| `--comp-panel-radius` | `12px` | 概览计数卡、提示条 |
| `--comp-control-radius` | `8px` | 按钮、输入框、select |
| `--comp-gap` | `14px` | 卡片纵向间距 |
| `--comp-surface` | `var(--card)` | 卡片底 |
| `--comp-surface-subtle` | `secondary 62% + card` | 弹窗头尾、折叠头、概览条 |
| `--comp-surface-inset` | `secondary 78% + card` | 路径/徽标/头像底 |
| `--comp-line` / `--comp-line-strong` | `var(--border)` / `border 55% + muted` | 描边 / hover 描边 |
| `--comp-shadow-card` / `--comp-shadow-hover` | 1px 贴地影 + 22–28px 扩散负值；深色单独加深 | 卡片默认 / hover |
| `--comp-shadow-pop` | 28px/70px 负扩散 | 弹窗 |
| `--comp-motion` | `160ms cubic-bezier(.2,.7,.3,1)` | hover、开关、折叠箭头 |
| `--comp-mono` | `ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace` | id/URL/路径 |

语义色全部复用既有变量：在线 `--ok/--ok-bg`、离线/错误 `--err/--err-bg`、需关注/警告 `--warn/--warn-bg`、信息/主后端 `--info/--info-bg`、停用 `--idle/--comp-surface-inset`。

### 12.2 字号与层级

| 层级 | 规格 |
| --- | --- |
| 页面标题 | 22px / 650 / -0.02em，左侧 42px 渐变图标块 |
| 页面副标题 | 13px / 1.6 / `--muted`，最大宽 640px |
| 概览数字 | 22px / 650 / 等宽数字 `tabular-nums` |
| 卡片名称 | 15px / 600 / -0.01em |
| 字段标签 / 分组标题 | 11.5px / 600 / 字距 0.02–0.04em |
| 正文 / 输入 | 13px；hint 11.5px；路径与 URL 12px 等宽 |

### 12.3 布局与组件

- **页头** `.comp-head`：42px 渐变图标块 + 标题/副标题；右侧 34px 次按钮（刷新，`repeat`/`loader` 图标）与主按钮（`plus` 图标）。
- **概览** `.comp-overview`：4 列计数卡（已登记 / 在线 / 需关注 / 已停用，左侧 3px 语义色条）；下方 `.comp-backends` 展示本机可用后端胶囊。计数均由 `items` 派生，不改数据流。
- **提示条** `.comp-notice`：26px 圆角图标块 + 标题/正文；warn 态用于公网 `http://` 警告。
- **电脑卡片** `.comp-item`（单列，`gap:14px`）：
  - 左侧 3px 状态色条（`is-online/offline/warn/disabled`）+ 36px 头像块（在线染 `--ok-bg`）。
  - 头行：名称 + slug 胶囊 + 后端胶囊（`mrouteagent` 蓝）+ http 警告胶囊；右列状态胶囊（圆点 + 文案 + 底色）与 34×20 开关。
  - 失败明细 `.comp-status-detail.err` 红底条；主体两列：工作目录等宽路径胶囊（`folder` 图标，超长省略）、绑定 agent 胶囊。
  - 脚行：延迟 / 版本 / 检测时间元数据 + 30px 操作按钮（测试 `repeat`、编辑、删除 `trash`）。
  - 测试结果 `.comp-result`：图标 + 分类文案，`ok/bad/warn` 三态。
- **空状态** `.comp-empty`：56px 图标块 + 说明 + 主按钮；加载中显示 `common.loading`。
- **准备说明** `.comp-prep`：卡片化 `<details>`，summary 带 `folder` 图标与旋转箭头（`details[open]` 旋转 -135°），内部步骤列表 + 3 列 token 权限表。
- **添加/编辑弹窗** `.modal.comp-form`：620px 宽、16px 圆角；头部含图标块 + 16px 标题 + 右上关闭；正文分「基本标识 / 连接与目录」两节，两列栅格、36px 输入框；测试按钮与 hint 同行，结果条 `.comp-testbox` 带图标；底部右对齐取消/保存。
- **通用徽标** `.pc-chip` 统一胶囊描边与字重，跨任务/团队/对话保持一致。
- **任务产物** `.comp-facts` 表头底色 + 10px 圆角描边；`.comp-file` 卡片 hover；下载按钮为 28px 描边小按钮。

### 12.4 响应式与动效

- `≤900px`：概览 2 列；卡片头、脚改纵向；操作区左对齐；表单两列改单列。
- `≤640px`：页头操作按钮占满一行；提示条收紧；token 表横向滚动（行保留 340px 最小宽）。
- `prefers-reduced-motion: reduce`：关闭卡片、开关、折叠箭头过渡。
- 深色：`prefers-color-scheme: dark` 与 `[data-theme="dark"]` 两块阴影值保持一致；其余颜色全部由既有变量自动翻转。
- 图标补充：`UiIcon.vue` 新增 `check` / `x` / `plus` 三个 24 格线性图标，沿用 `stroke="currentColor"` 与 1.85 线宽。
- §11 第 4 条「非 mrouteagent 后端置灰」已被多后端 P1 取代：六后端（mrouteagent/dsh/pi/opencode/claude/codex）按节点能力动态启用。

### 12.5 成对胶囊对齐（2026-12-24，`agent-chip` + `pc-chip`）

**规范**：`agent-chip`（agent 署名/切换）与 `pc-chip`（执行电脑徽标）并排出现时，必须同高、垂直居中、留出明确间距，不得只靠行内空白分隔。

| 令牌 / 规则 | 值 | 说明 |
| --- | --- | --- |
| `--chip-height` | `24px` | `.agent-chip` 与 `.pc-chip` 共用高度（`box-sizing: border-box`） |
| `--chip-gap` | `8px` | 成对胶囊之间的水平间距 |

- 两个胶囊统一 `display: inline-flex; align-items: center; line-height: 1; height: var(--chip-height);`；横向内边距保持各自体系：`agent-chip` `0 10px`、`pc-chip` `0 8px`。字号保持 `12.5px` / `11.5px`，高度一致后视觉中心线对齐。
- **顺序**：轮次头、群成员栏、群发言人、会话头统一 `agent-chip → pc-chip`（先主体后环境）。composer 例外：`pc-chip` 在左、`agent-chip` 紧贴右侧模型下拉（`Chat.vue:3403-3406` 的既有布局，弹层锚点由 `Chat.vue:851` 按 `.agent-chip` 实时计算，不受顺序影响）；若改为全站一致，仅需对调 composer 两行模板。
- 承载成对胶囊的容器改为 flex 居中：`.conv-head-text .row`（已有 `align-items:center`）、`.team-head-members .team-member`、`.team-speaker`、`.team-run-row .team-speaker`、`.turn-agent`、composer `.agent-slot`，间距统一 `var(--chip-gap)`，长名场景允许 `flex-wrap: wrap`。
- 代码位置：`.agent-chip` 与容器规则在 `frontend/src/style.css`；`.pc-chip` 在 `frontend/src/computers.css`。
