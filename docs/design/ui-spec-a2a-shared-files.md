# UI 设计规范：MRouteAgent · A2A 服务端 / 共享文件 / Agents 页 / 令牌「界面操作」/ 层级下拉

版本：2026-12-30 · 适用范围：Panel 前端（`frontend/src/style.css`、新增 `frontend/src/agents.css`、`frontend/src/**/*.vue`、`frontend/src/i18n.js`）
对应需求：`docs/briefs/MRouteAgent-a2a-shared-files-brief.md`（A–H）
对应 ADR：`docs/adr/0142`–`0148`（修订 0053/0057/0058/0061/0073/0091/0110/0116）
对应规格：`docs/specs/0142-a2a-shared-files.md` §8（前端路由与界面契约）、§4.3/§4.6（共享文件）
对应票：`09`、`10`、`11`、`12`
形态基准：`docs/prototypes/0142-a2a-shared-files/index.html`（六屏静态稿，可直接浏览器打开，含浅/深色）。**具体类名、色值、文案以本文件为准。**
术语遵守 `CONTEXT.md`：**通用 Agent**（英文 general agent，保留名 `main`）/ **经 A2A 对外** / **建议牌**（名片）/ **共享目录** / **共享文件** / **共享 id** / **界面操作** / **API 接入** / **对外地址** / **辅助**。

---

## 0. 风格定位（一句话）

**沿用现有 zinc 中性底 + 蓝色强调的「克制的运维工作台」**：本轮所有新界面分成「配置」（Agents 六页签、A2A 设置、令牌、对外地址）与「只读观看」（A2A 对话、共享文件预览层）两类，**只复用 `style.css` 既有变量与基础类**（`.card`/`.subnav`/`.badge`/`.callout`/`.field`/`.hint`/`.modal*`/`.ui-select*`/`.preview-*`/`.switch-row`/`.agent-*`），新增样式集中在 `frontend/src/agents.css`，用 `ag-`（Agents / A2A / 令牌与验证 / 层级下拉）与 `sf-`（共享文件与预览层）两个前缀，**不新增配色、不写死十六进制、不另起组件语言**。浅色/深色两套变量自动翻转且两块值保持一致。

---

## 1. 设计令牌（全部复用既有变量；新增的只有版面常量）

### 1.1 颜色（来源 `frontend/src/style.css:1-139`，实现一律写变量名）

| 令牌 | 浅色 | 深色 | 本轮用途 |
| --- | --- | --- | --- |
| `--bg` / `--background` | `#fafafa` | `#141518` | 页面底 |
| `--panel` / `--card` | `#ffffff` | `#1b1d21` | 卡片、弹窗、下拉弹层、预览层头 |
| `--border` | `#e4e4e7` | `#2e323a` | 描边、分隔线、iframe 边框 |
| `--text` / `--foreground` | `#09090b` | `#d4d7dd` | 主文字、链接文字（面板内共享链接沿用强调色） |
| `--muted` | `#71717a` | `#8e95a2` | 次要文字、地址前缀、hint、Node/contextId |
| `--accent` | `#2563eb` | `#7aa2e3` | 共享文件链接、可点地址、页签激活竖线 |
| `--primary` / `--primary-foreground` | `#18181b` / `#fafafa` | `#c5cbd6` / `#14161a` | 主按钮、开关轨道、勾选框选中 |
| `--secondary` / `--muted-bg` / `--code-bg` | `#f4f4f5` | `#23262c` | subnav 底、行 hover、代码块、chip 底 |
| `--info` / `--info-bg` | `#1d4ed8` / `#eff6ff` | `#7aa2e3` / `rgba(122,162,227,.15)` | 提示条、选中态、agent chip、`辅助` 证据；**不是**错误 |
| `--ok` / `--ok-bg` | `#15803d` / `#ecfdf5` | `#6ec494` / `rgba(110,196,148,.13)` | 开关开、验证通过、「已复制/已保存」 |
| `--warn` / `--warn-bg` | `#b45309` / `#fffbeb` | `#d9ad62` / `rgba(217,173,98,.14)` | 无令牌的 API 接入提示、名片 `card_unsaved`、警示确认 |
| `--err` / `--err-bg` | `#dc2626` / `#fef2f2` | `#df8080` / `rgba(223,128,128,.14)` | 定义有误、上传失败、验证未通过、只读提示的强调 |
| `--idle` / `--idle-bg` | `#52525b` / `#f4f4f5` | `#8e95a2` / `#282c34` | 未对外、关闭、禁用、未匹配 |

> 对比度约束沿用 `docs/design/ui-spec.md` §7：12.5px 以下的错误文字一律 `--err` on `--card`（不放在 `--err-bg` 上做正文），禁用态靠 `opacity: .45` + `disabled` 属性，不靠颜色单独传达。

### 1.2 字号与字体

沿用 `style.css` 正文族 `Inter, ui-sans-serif, system-ui, …, "PingFang SC", "Microsoft YaHei", sans-serif`、等宽族 `ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`；body 14px / 1.55；不加载外部字体。

| 层级 | 规格 | 本轮用途 |
| --- | --- | --- |
| 页面章标题 `h2` | 16px / 600 / -0.015em | 卡片标题（接口地址与用法、对外 Agent、对外地址…） |
| 子标题 `h3` | 14px / 600 | 弹窗标题（预览层文件名、预览提示词标题） |
| 正文 | 14px / 400 | 说明 |
| 列表主行（agent 名 / 会话标题） | 14px / 600 | A2A 行、对话列表 |
| 角标 / 徽标 | 11.5px / 500 | `.badge`、`未对外`、`辅助`、只读 |
| hint / 次要说明 | 12.5px / 400 / `--muted` | 卡片说明、验证说明、行内描述 |
| 等宽（地址 / contextId / 令牌名 / 代码） | 12.5px（代码 12px） | `.mono`、地址行、示例代码 |

### 1.3 间距、圆角、阴影、动效

| 令牌 | 值 | 说明 |
| --- | --- | --- |
| `--radius` | `8px` | 卡片、列表项、下拉弹层 |
| 控件圆角 | `6px` | 输入框、按钮、`UiSelect` 触发器、代码块 |
| 弹窗圆角 | `12px` | `.modal`（含预览层、预览提示词） |
| 胶囊 | `999px` | `.badge`、`sf-chip`、tag |
| 卡片内边距 | `18px 20px`（沿用 `.card`）；紧凑卡片 `14px 16px` | `ag-card` 仅改内边距，不改颜色 |
| 行间距 | 列表行 `padding: 12px 4px`，行间 `border-bottom: 1px solid var(--border)`（末行去线） | A2A Agent 行、A2A 对话行 |
| `--shadow-xs` / `--shadow-sm` / `--shadow-md` | `style.css:14-16` | 卡片 / 弹窗 / 下拉弹层与 `.ui-popover` |
| `--chip-height` / `--chip-gap` | `24px` / `8px` | agent chip 与 pc-chip 成对对齐（沿用） |
| 动效 | hover/开关 `0.15s`；弹层/下拉即时；弹窗无长淡入；`ui-spin 1s`、`working 1.2s`、`blink 1s` | 验证按钮 loading 用 `UiIcon name="loader"` 的 `.ui-icon-spin`；`prefers-reduced-motion: reduce` 关闭开关过渡与循环动画 |

**`frontend/src/agents.css` 只新增以下版面常量**（不含新颜色）：

```css
:root {
  --ag-row-pad: 12px 4px;
  --ag-indent: 18px;          /* 层级树每级缩进 */
  --ag-tree-row-h: 32px;      /* 下拉树单行高 */
  --ag-tree-max-h: 320px;     /* 下拉树列表上限（弹层总高 ≤ 400px） */
  --ag-preview-h: calc(100vh - 64px);
  --sf-chip-h: 30px;
}
```

---

## 2. 顶栏、路由与「智能体 / Agents」六页签（票 09）

### 2.1 顶栏顺序与显示条件

- 中文导航：`对话 / 接入* / 值守* / 记忆 / 统计 / 智能体 / 模型设置 / 系统设置`；英文：`Chat / Integrations* / Sentinel* / Memory / Stats / Agents / Model settings / System settings`。
- **「智能体」紧挨在「模型设置」前面**（2027-01-02 校正：此前误放在「对话」之后；中文显示名「智能体」，英文 `Agents`）；原顶栏「任务」「智能体服务」两个入口移除。
- `接入*` 显示条件由 `integrationsOn` 改为 **`meta.api_enabled`**（`/api/meta` 现算：任一令牌勾着 `API 接入`）；`值守*` 仍看 `meta.assistant_enabled`。
- 外观沿用 `.topbar nav a`（13.5px / 500，active 用 `--secondary` 底 + 600）。

### 2.2 六页签（`#/agents/<tab>`）

页面外壳：现有 `.subnav`（`margin-bottom:16px`），页签顺序固定：

| 序号 | 页签（中 / 英） | 地址 | 原地址（自动改写，`location.replace`） |
| --- | --- | --- | --- |
| 1 | 自定义 Agent / Custom agents | `#/agents/custom` | `#/settings/agents` |
| 2 | 子智能体设置 / Sub-agent settings | `#/agents/subagents` | `#/settings/task` |
| 3 | 子智能体任务 / AgentTasks | `#/agents/tasks`、`#/agents/tasks/<回执>` | `#/tasks`、`#/tasks/<回执>` |
| 4 | MCP 服务 / MCP service | `#/agents/mcp` | `#/mcp` |
| 5 | A2A 设置 / A2A settings | `#/agents/a2a` | `#/settings/a2a` |
| 6 | A2A 对话 / A2A conversations | `#/agents/a2a-sessions` | —（新页签） |

- `#/agents`（无页签）→ 落到 `custom`；未知页签同样落 `custom`。
- `#/agents/servers` → `#/settings/mcp`（`MCP 设置` 回系统设置）。
- 页签正文**直接复用**现有 `AgentSettings.vue` / `TaskSettings.vue` / `TaskList.vue`（含 `TaskDetail.vue`）/ `Mcp.vue`，不重写布局：
  - 列表页去掉各自旧 `<h2>` 重复标题可保留（与现有设置分区一致），页签条是唯一导航。
  - 子智能体任务详情（`#/agents/tasks/<回执>`）仍渲染 `TaskDetail`，页签条高亮「子智能体任务」。
- 系统设置 `#/settings/<section>` 去掉 `agents`、`task` 两项；`mcp`（MCP 设置）保持在 `skills`（SKILL 设置）**前**（现有顺序已如此，只需删两项）。
- 旧地址改写后浏览器后退不回到旧地址（`location.replace`）。
- 卡片与正文沿用现有 `main` 宽 1200px、页面留白 `22px 24px`。

### 2.3 术语统一

- 中文界面、终端、报错、说明中「主 agent」「主Agent」一律改「**通用 Agent**」（含 `i18n.js`，`chat.agentMain` 由 `'通用Agent'` 改为 `'通用 Agent'`）；英文统一 `General agent`（句首大写、句中小写）。
- 保留名 `main`、URL、YAML 键、代码标识符不变；给模型看的文字仍写 `main agent`（不改 i18n 里发给模型的默认提示词）。
- 改动落点：`i18n.js`（`chat.agentMain`, `login.*`, `settings.*`, `agentSettings.*`, `tasks.*`, `chat.*` 等）、`AgentSettings.vue` 状态/提示、A2A 设置/对话页、终端欢迎/提示文本、报错 detail 的前端映射。
- 测试断言：中文 i18n 字符串中不出现 `/主\s*[Aa]gent/`（排除模型侧提示词 key）。

---

## 3. A2A 设置页（`#/agents/a2a`，票 10）

页面自上而下：**顶部提示（条件）→ 卡片「接口地址与用法」→ 卡片「对外 Agent」**。全部用 `.card` + `agents.css` 的 `ag-*` 版面类。

### 3.1 无令牌提示（`api_enabled=false` 时显示）

- 位置：页签条下、卡片 1 之上。
- 外观：`ag-notice`（info 底 `--info-bg`、左边 4px `--info`、`1px solid color-mix(in srgb, var(--info) 30%, transparent)`、`padding:10px 14px`、圆角 6px、13px 正文，与 `.key-note` 同几何）。
- 文案：**「还没有任何令牌勾选「API 接入」，外部调用方现在进不来。」** 开关仍可拨（提示里写明「开关可以先拨好」）。
  - 管理员（`permissions.admin`）：后接链接「去系统配置 → 访问令牌勾选」（`#/settings/system`）并注明「在『访问令牌』卡片勾选」。
  - 非管理员（令牌卡片不渲染，`SystemSettings.vue:192`）：**不给链接**，改为纯文字「需要管理员在 系统设置 → 访问令牌 给令牌勾上「API 接入」」（ux-review H1）。

### 3.2 卡片「接口地址与用法」

- 卡片头：`h2` 左「接口地址与用法」；右侧 `ag-base`（12.5px muted「地址前缀：」+ `.mono` 当前前缀 + 来源说明）：
  - 已填 `public_url`：`<public_url>`，tail 文案「使用对外地址（系统配置里修改）」；
  - 未填：`location.origin`，tail 文案「未填对外地址，按当前访问地址生成」。
- **地址行**（`.ag-addr-row`：grid `max-content minmax(0,1fr) auto auto`，12.5px）：
  - 标签（min-width 72px，muted）：`目录地址` / `名片地址` / `接口地址`。
  - `.mono` 可点链接（`target="_blank" rel="noopener"`；接口地址为纯文本不可点），超长 `text-overflow: ellipsis`，`title` 完整地址。
  - 复制按钮：`.ghost.small`，沿用 `copyText`，点击后按钮文字 2s 变为「已复制」，与现有复制交互一致。
  - 目录地址始终显示；名片/接口地址只在「至少一个 agent 对外」时列出：通用 Agent 排第一（名片 `<base>/.well-known/agent-card.json`、接口 `<base>/a2a/agents/main`），随后已发布的自定义 Agent（名片 `<base>/a2a/agents/<name>/.well-known/agent-card.json`、接口 `<base>/a2a/agents/<name>`）。
  - `api_enabled=false` 时地址行照常显示，但卡片头旁加 `.badge.disabled`「目前回 404」；无任何对外的 agent 时地址块只显示一行 hint：「还没有 Agent 对外：打开下面任意一行的开关。」
- **用法与调用示例折叠区**（`<details class="ag-usage-fold">`，默认**收起**；`summary` 一行「用法与调用示例（四步 + 两段可复制示例）」，沿用现有 `details` chevron 样式）：目录地址/名片地址/接口地址行始终在折叠区**外**可见，四步用法与两段示例在折叠区**内**，保证 1280×720 首屏能看到下方「对外 Agent」至少一行开关（ux-review M2）。
  - **四步用法**（`ol.ag-steps`，13px，`padding-left: 20px`，行距 6px）：
    1. 「在 系统设置 → 访问令牌 给调用方的令牌勾上「API 接入」；只有管理员令牌能改。」
    2. 「在下面打开要对外提供服务的 Agent 的「经 A2A 对外」开关。」
    3. 「把该 Agent 的名片地址填进调用方；支持读目录的调用方填目录地址即可。」
    4. 「调任务接口时带上 `Authorization: Bearer <令牌>` 与 `A2A-Version: 1.0`。」
  - **两段可复制调用示例**（上下两段，`ag-code`：`position: relative`；`pre` 沿用 `--code-bg`、12px、`max-height: 260px`；右上角 `.ghost.small` 复制按钮，复制整段）：
    - 小标题 1（13px/600）：「调用示例 · JSON-RPC」；示例目标为当前第一个对外 Agent（默认通用 Agent），使用 `POST <base>/a2a/agents/<agent>`。
    - 小标题 2：「调用示例 · HTTP+JSON」；同样是 `POST <base>/a2a/agents/<agent>/…`，带 `Content-Type: application/json`、`A2A-Version: 1.0`。
    - **无对外 Agent 时**：示例目标用 `<agent>` 占位并在示例上方写一行 hint「先用下方开关打开一个 Agent，再把 `<agent>` 换成它的名字」；不生成指向未对外 `main` 的具体地址（ux-review M2）。
    - **注意**：示例里的方法名与绑定路径以票 02 落地后的 SDK 实际挂载为准（i18n 里集中一处生成，避免硬编码多处）；示例中的 `messageId` 用固定的示意 UUID，`contextId` 示意，令牌写 `<令牌>` 占位。

### 3.3 卡片「对外 Agent」列表

- 卡片头：`h2`「对外 Agent」+ `.badge.disabled` 或 `.badge.available` 计数（`{n} 个对外`）；右侧 `ghost` 按钮「刷新」（`UiIcon name="repeat"`，加载中转 `loader`）。
- 卡片说明（`.hint`）：「自定义 Agent 的开关写进它的 YAML `a2a` 键（与 Agent 编辑器里的「经 A2A 发布」是同一项）；通用 Agent 的开关是系统设置 `a2a_main`。项目 Agent 不能经 A2A 发布，不在此列表。」
- **每行 `ag-row`**（grid：`28px minmax(0,1fr) auto`，列间距 12px，`padding: var(--ag-row-pad)`，行分隔 `1px solid var(--border)`，最后一行去线）：
  - **图标位**：`.ag-ico`（28×28，圆角 6px，`--idle-bg` 底，居中显示 `icon` 字段的 emoji，缺省 🤖，17px）。
  - **主体**：
    - 首行 `.ag-name`（flex wrap，gap 6px，14px/600）：显示名（`display_name || name`）；通用 Agent 追加 `.mono` 小字 `main` + `.src-tag`「通用 Agent」；自定义 Agent 若 `name !== display_name` 追加 `.mono` muted `name`。
    - 次行 `.ag-desc`（12.5px muted，最多 2 行省略，`title` 完整）：`description || '—'`。
    - 状态/问题行：`problems` 非空时逐条 `.ag-problem`（12.5px `--err`，前加 `UiIcon name="alert" :size="13"`）；`status !== 'ok'` 时在首行追加 `.badge.failed`（`ok` 不画状态徽标，保持安静）。
    - **地址行** `.ag-addr`（仅 `a2a=true` 且定义无错时显示；12.5px，flex wrap gap 8px）：`名片` + `.mono` 可点链接 + 复制小按钮；`接口` + `.mono` 文本 + 复制小按钮。关闭时整块不显示（安静）。
    - 主 Agent 且 `a2a=false`、或自定义 Agent `a2a=false`：不显示地址行，行右侧只留开关与预览按钮。
  - **操作列** `.ag-actions`（flex nowrap，gap 10px，`align-items:center`）：
    - 「提示词预览」：`.ghost.small`（`定义有误` 时不渲染，位置由 `enabled` 提示占位）；
    - 开关：原生 `input[type=checkbox].toggle`（36×20，`--primary` 轨道，沿用 `style.css:401-413`），`aria-label` 与 `title` 均为「经 A2A 对外」/「关闭后外部调用方读不到名片与接口（404）」。
  - **禁用规则**：
    - 定义有误（`problems` 非空或 `status==='error'`）：开关 `disabled`，行首图标块叠 2px `--err` 描边？——不叠色块，改 `.ag-row.bad { border-left: 3px solid var(--err); padding-left: 10px; }`（只加左侧色条，与既有 `.ev.bad` 同语言）；禁用原因写在 `problems` 行；提示词预览按钮隐藏（`title` 仍可看原因）。
    - 通用 Agent 行：`!permissions.admin` 时开关 `disabled`，`title`=「只有管理员令牌可以修改通用 Agent 的 A2A 开关」。
    - 自定义 Agent 行：面板令牌可拨（沿用 Agent 编辑权限）；无 panel 的令牌进不来面板，不额外处理。
  - **开关交互**：拨动后按钮进入 `disabled` + `--muted`（等待 PUT），成功保持新状态；失败：开关回到原值，行下就地出现 `.error-text.small` 报错（3 秒后或下次操作清除），不弹窗。
  - **加载/错误/空态**：
    - 加载：卡片内 `.history-loading`（居中 loader +「加载中…」）。
    - 请求失败：`.error-text` + 「重试」`.ghost`。
    - 自定义 Agent 为空：列表仍显示通用 Agent 行，其下 `.hint`：「还没有系统级自定义 Agent，去「自定义 Agent」页签新建 →」链接 `#/agents/custom`。
    - 页脚 `.hint`（`margin-top: 8px`）：「开关改的是 Agent 的 YAML 文件；文件里其它内容、注释与顺序不变。」

### 3.4 提示词预览弹窗（A2A 设置行 / A2A 对话页共用）

- 外壳复用 `.modal-mask.fit` + `.modal.info-modal.preview-modal`（980px，`max-height: calc(100vh - 48px)`，flex 列）。
- 头部 `.modal-head`：`h2`「提示词预览 · {icon} {显示名}」+ `muted.small`「约 {tokens} tokens」+ `.spacer` + `.ghost`「复制」（复制全部段落文本，2s「已复制」）+ `.ghost`「关闭」。
- 说明（`.hint`）：
  - 自定义 Agent（`?agent=<name>`）：「新开一个 A2A 对话时实际会用的系统提示词与工具。A2A 会话固定关闭项目 MCP、项目 Skills、项目说明文件与图片，定时任务、记忆与子智能体默认关闭（Agent YAML 可开）。红色的是变量。」
  - 会话（`?session=<id>`）：「这个对话下一轮实际会用的系统提示词与工具；`{cwd}`、`{session_id}` 已是真实值。」
  - 通用 Agent（`?agent=main`）：「通用 Agent 收到一条 A2A 消息时，作为智能体任务会用的系统提示词与工具（按「子智能体设置」组合），不看它是否对外。」
- 正文：复用 `PromptSections`，两段：`系统提示词`（`system_prompt`）、`工具定义`（`tools`，`note` 用 `tool_groups` 生成的统一说明，与 TaskList 预览同一写法，见 `TaskList.vue:174-181`）；`variables` 红色高亮；默认全部折叠、显示字数；保留展开状态只在弹窗存活期间。
- 错误/加载：加载 `muted`「加载中…」；400（Agent 已删/有误）显示服务端 detail 于 `.error-text`。
- 预览不出现共享 id（不渲染任何 `share_id`，也不在说明里提）。

---

## 4. A2A 对话页（`#/agents/a2a-sessions`，票 10）

自上而下：**卡片「提示词预览」→ 卡片「A2A 对话」**。

### 4.1 顶部「提示词预览」条（紧凑卡片，`padding: 12px 16px`）

- 第一行（flex wrap，gap 8px，align center）：
  - 标签 `strong` 13.5px「提示词预览」+ `.hint`（`margin:0`）「按 Agent 看它在 A2A 里会拿到的提示词与工具。」
  - 右侧（`margin-left:auto`，flex wrap，gap 6px）：按 agent 的按钮组 `.agent-tabs`（沿用 `style.css:1430-1432`：未选 `--card` 描边、hover `--secondary`；这里做成按钮，点了直接打开预览弹窗）：
    - 第一个固定为 `🤖 通用 Agent`；当 `a2a_main=false` 时在其后加 `.badge.muted-badge`「未对外」（仍可点，走 `?agent=main`）。
    - 随后为 `GET /api/a2a/agents` 中 `a2a=true` 且 `status==='ok'` 的自定义 Agent（`icon + 显示名`）。
    - 无对外自定义 Agent 时只有通用 Agent 一项。
  - 加载中禁用按钮；失败时这一条改为错误提示 + 重试，不影响下方列表。
- 第二行（`.hint`，`margin-top: 6px`）：「通用 Agent 的 A2A 消息是智能体任务，不在下面的列表里 → 子智能体任务」（「子智能体任务」是链接，跳 `#/agents/tasks`）。

### 4.2 「A2A 对话」列表

- 卡片头：`h2`「A2A 对话」+ `.badge.disabled`/`.available` 计数（共 n 条）；右侧 `.ghost.small`「刷新」（同 3.3）。
- 说明 `.hint`：「自定义 Agent 的 A2A 对话，按最近活动倒序。点开只读查看；面板里不能在这里发消息。」
- 列表用 **表格**（复用 `.table-wrap` + `table`，列定义）：
  | 列 | 内容 | 样式 |
  | --- | --- | --- |
  | Agent | `icon + 显示名` | `.ag-chip`（12.5px，`--info-bg` 底 `--info` 字，高 22px，胶囊；无图标用 🤖） |
  | 对话 | 第一行标题（`title || 未命名`，14px/600，省略）；第二行 `.mono.small.muted` `contextId`（超长中间省略 `midEllipsis`，`title` 完整，可复制不需要按钮） | `.ellipsis` |
  | 令牌 | `token_name`（`.mono.small`，省略，`title` 完整） | — |
  | 轮数 | `turns`（`tabular-nums`，右对齐） | `td.nowrap` |
  | 最近活动 | `RelTime`（`updated_at`） | `td.nowrap`，12.5px |
  | 状态 | `StatusBadge`（`running/queued/done/failed/…`，沿用现有映射） | — |
- 行交互：`tr.clickable`（沿用 `style.css:405`），`tabindex="0"` + Enter/Space 打开；hover 整行 `--secondary`；点开 → 只读查看弹窗。
- 实时刷新：订阅 `/stream` 的 `status` 事件，节流 500ms 重载列表（与 `Integrations.vue:36-48` 一致）；查看器打开时同时刷新其轮次。
- 空态：卡片内居中（`padding: 36px 0`）：`UiIcon name="message" :size="22"` muted + 「还没有 A2A 对话。」+ `.hint`「外部调用方用勾了「API 接入」的令牌调用自定义 Agent 的 A2A 接口后，这里会出现对话；通用 Agent 的任务在「子智能体任务」。」
- 错误态：`.error-text` + 重试按钮。
- 移动端（≤640px）：表格包 `.table-wrap` 横向滚动，令牌/轮数列允许隐藏？——不隐藏，表最小宽 `560px` 横向滚动，保持可读。

### 4.3 只读查看弹窗

- 外壳复用 `.modal.integration-viewer`（1000px 宽、`calc(100vh - 48px)` 高、flex 列），内容用 `SessionViewer`（与接入会话查看器完全一致，只读、轮次默认收起、可展开进展、可流式）。
- 头部（不自带写操作按钮）：
  - 左：`.ag-chip`（agent 图标+显示名）+ 标题（`strong`，省略，`title` 完整）；第二行 `.mono.small.muted`：`contextId: {context_id} · 令牌 {token_name}`（`title` 完整）。
  - 右：`.badge.disabled`「只读」→ `.ghost`「提示词预览」（`?session=<id>`）→ `.ghost`「关闭」。
- 头部下方一条 `ag-notice`（info，紧凑 `padding: 6px 10px`，12.5px）：「面板此查看器只读；如需取消任务或删除会话请通过 A2A 调用方或子智能体任务页操作。」——**本轮面板不暴露允许清单里的写操作入口**（见 §11 取舍 2）。
- 主体：`SessionViewer`（`flex:1; min-height:0`）；无输入框、无 composer、无改动抽屉挂载。轮次里若出现共享文件链接，同样走 §6 的预览层。
- 移动端：全屏（`inset:0; width:100vw; height:100vh; max-width:none; border-radius:0`；`modal-mask.fit` 去 padding）。
- 404/加载失败：头部保留，主体显示 `.error-text`「对话不存在或已删除」。

---

## 5. 令牌勾选项与登录 403（`SystemSettings.vue` 的令牌卡片，票 12）

### 5.1 列顺序与勾选项

- 表格列（顺序固定）：`名称 | 令牌 | 最近使用 | 界面操作 | 管理员 | API 接入 | 终端 | 操作`（2026-12-31 修订：去掉「电脑」列，电脑传输并入「API 接入」，见 §5.4）。整张表包 `.table-wrap`（卡片宽度不够时横向滚动）。
- 表头 `title` 提示与新建卡片勾选项**同一份文案**（i18n key `settings.tokenPanel` 等）：

| 勾选项 | 中 / 英 | 位置 | 默认 | 提示文案（中文，节选） |
| --- | --- | --- | --- | --- |
| `panel` | 界面操作 / Panel | 管理员**之前** | **勾选**（新建与升级） | 「这个令牌能不能登录面板、在面板里做操作（写接口）和使用网页终端。取消后只能调 API 接入、A2A 与 MCP，不能登录面板。」 |
| `admin` | 管理员 / Administrator | 紧跟 panel | 不勾 | 「管理访问令牌与管理员专属设置（对外地址、通用 Agent 的 A2A 开关等）。管理员令牌一定有界面操作；勾上时界面操作和终端一并勾上。最后一个管理员不能取消。」 |
| `api` | API 接入 / API access | 替换原 external/webhook/a2a 三列；2026-12-31 起还包含电脑传输 | 不勾 | 「这个令牌能不能用四个对外入口：接入 API、值守 webhook、A2A 与电脑传输（`/api/computer/*`）。至少一个令牌勾着「API 接入」时接入/值守/A2A 入口才开着；没勾的令牌调这些接口回 403。」 |
| `terminal` | 终端 / Terminal | API 接入之后 | 不勾 | 「能不能用「系统设置 → 终端」的网页终端；没有界面操作时不能用。」 |

- 旧的「外部 API 接入」「Webhook」「A2A」列、以及「电脑」列（2026-12-31 并入 API 接入）从界面移除；前端不再发送 `external/webhook/a2a/computer`，只发 `api/panel/admin/terminal`。

### 5.2 行内联动规则（列表与新建行一致）

| 操作 | 界面表现 | 提交 |
| --- | --- | --- |
| 勾上「管理员」 | 「界面操作」「终端」自动变勾选（`terminal` 既有 watch），并保持勾选 | `{ admin: true, panel: true, terminal: true }` 或分两步同现有 `setFlag` |
| 取消「界面操作」（该令牌非最后一个管理员） | 先弹 `askConfirm`（`tone: 'warn'`）：「取消「界面操作」会同时取消管理员与终端；这个令牌以后只能用于 API 接入、A2A 与 MCP。」确认后管理员、终端随同取消 | `{ panel: false, admin: false }`（服务端自动清 terminal 并断终端） |
| 取消「界面操作」（该令牌是最后一个管理员） | 「界面操作」勾选框置灰不可点，`title`「最后一个管理员不能取消：先给另一个令牌勾上管理员」 | — |
| 「界面操作」未勾时 | 「管理员」「终端」置灰且未勾，`title`「要先勾上「界面操作」」 | 提交前不发这两项 |
| 勾上「界面操作」 | 管理员、终端恢复可点（不自动勾） | — |

- 新建令牌行（flex wrap，gap 8px，与现有 `SystemSettings.vue:241-248` 同结构）：`名称输入框` → `界面操作`（默认勾）→ `管理员` → `API 接入` → `终端` → 「新建令牌」按钮。
- 新建行在「界面操作」未勾时，行下显示一条 `.hint`：「不勾「界面操作」= 只用于接口：不能登录面板；仍可用 API 接入、A2A 与 MCP。」
- 「电脑」独立勾选项与 `tokenComputerOnlyHint` 的 `.callout.warn.small` 移除（2026-12-31：电脑传输并入「API 接入」，见 §5.4）。
- 表内所有勾选框沿用 `input[type=checkbox]:not(.toggle)`（16px、选中 `--primary` 打勾，`style.css:237-252`）。

### 5.4 使用说明卡片（标准组件）与「令牌功能说明」（2026-12-31）

**使用说明卡片**是全站说明性折叠卡片的统一标准（先有「电脑设置 → 远程电脑准备说明」，现抽为共用样式类）：

- 结构：原生 `<details class="usage-card">`（**默认收起**，不加 `open`；用户点击 `summary` 展开/收起）+ `<summary><UiIcon name="folder" :size="15" /><span>标题</span><span class="usage-card-chev"></span></summary>` + `<div class="usage-card-body">…</div>`。整卡即 `<details>` 本身（不自造按钮、不写 JS 展开逻辑）。`ComputersSettings.vue` 的「远端电脑准备说明」改用同一组类（`class="usage-card"` / `usage-card-body`），内层列表沿用 `.comp-prep-list` 等。
- 外观（`style.css` 的 `.usage-card*`，全部用 CSS 变量，深浅色自动翻转）：`border: 1px solid var(--border); border-radius: var(--comp-panel-radius, 10px); background: var(--card); overflow: hidden; margin-top: 14px`；`summary`：`display: flex; align-items: center; gap: 9px; padding: 12px 14px; cursor: pointer; font-size: 13px; font-weight: 550; color: var(--text); user-select: none`，hover 底 `var(--secondary)`，focus-visible 内描边 `var(--ring)`，隐藏 `::-webkit-details-marker`；标题前的 `UiIcon name="folder"` 为 `--muted`；右侧 `.usage-card-chev` 是 8×8 的 `border-right/bottom` 折线箭头（`transform: rotate(45deg)`，展开时 `rotate(-135deg)`，过渡 `var(--comp-motion, .15s)`；`prefers-reduced-motion` 下 `transition: none`）；`summary` 整行可点、语义与键盘（Enter/Space）由原生 `summary` 提供。
- 正文 `.usage-card-body`：`padding: 4px 16px 14px; border-top: 1px solid var(--border); font-size: 12.5px; line-height: 1.6; color: var(--muted)`；段落/列表可用 `.hint`、`ul/li`、`strong`（`--text`）、`code`（`--secondary` 底）。
- 以后新增的「使用说明 / 准备说明 / 功能说明」类描述卡片一律用这套类，不再各写一套折叠样式。

**「令牌功能说明」卡片**（`SystemSettings.vue` 的访问令牌卡片内，表格与新建区之后）：

- `<details class="usage-card">`（默认收起），`summary`：图标 `folder` + 文案「令牌功能说明」（i18n `settings.tokenGuideTitle`）。
- 正文（`usage-card-body`）逐项说明四个勾选项与规则，文案走 i18n（`settings.tokenGuide*`，中英成对）：
  1. **界面操作**：登录面板、在面板里操作（写接口）和使用网页终端；新建默认勾上；取消后只能调 API 接入、A2A 与 MCP，不能登录面板。
  2. **管理员**：管理访问令牌与管理员专属设置（对外地址、通用 Agent 的 A2A 开关等）；一定有界面操作，勾上时终端一并勾上；最后一个管理员不能取消。
  3. **API 接入**：一个开关管四个对外入口——接入 API、值守 webhook、A2A 与电脑传输（`/api/computer/*`，远程电脑用它）；至少一个令牌勾着时接入/值守/A2A 入口才开着；不勾界面操作也可以只开这一项，作纯接口令牌；管理员令牌不会自动拥有它。
  4. **终端**：网页终端（服务所在机器的 shell）；没有界面操作时不能用。
  5. 令牌只在创建时显示一次明文；升级与「电脑」的旧勾选按 ADR 0144/0146 迁移。

### 5.3 登录框与 403 回退

- `checkToken`（`api.js:37-51`）：
  - `401` → 无效令牌（现状）。
  - `403`（body 带 `detail` 文案键）→ 视为「令牌没有界面操作」：清掉已存令牌，登录框展示错误行 `login.panelOnly`：「这个令牌只用于 API 接入，不能登录面板。」（`.login-error`，`--err`）。
- 用户提交登录：403 时输入框保留内容？不留：清空输入、错误行显示；再次输入其它令牌可直接登。
- `restoreLogin`（打开页面时带旧令牌）：403 时同样清掉旧令牌并回到登录框；**自动检测时不显示错误行**，只回登录框（下次打开同样回登录框）。
- 已登录会话中令牌被取消「界面操作」：`refreshPermissions`（令牌卡片改勾选后调用）遇 403 → `logout()` 并回登录框显示同一条 `login.panelOnly`。
- 面板写接口偶发 403：`api.js` 现有错误抛出服务端 detail，不自动登出（避免误清）。

---

## 6. 共享文件前端（票 11）

### 6.1 输入框上传入口（`Chat.vue`）

**分流规则**（与 `images.js` 的 `classifyFile` 一致）：

| 类型 | 去向 | 界面 |
| --- | --- | --- |
| 图片（`image/*` 且非 SVG/HEIC），**会话图片开关开着** | 现有 `/api/attachments` | 现有 `.attach-strip` 缩略图（不变） |
| 图片（非 SVG/HEIC），**会话图片开关关着** | `POST /api/sessions/{id}/shared-files`（与其它文件同路） | `.sf-strip` 胶囊 + `composer-note` 纯提示「图片开关关着，按共享文件发送（模型可用路径读取）」；不因开关关着而拒绝发送（ADR 0053/0103 旧能力保留） |
| SVG / HEIC | 拒绝（一律，不看开关） | 现有 `composer-note` 提示「不支持」，不转成共享文件 |
| 文件夹 | 拒绝 | 现有提示（不变） |
| 其它任何文件 | `POST /api/sessions/{id}/shared-files`（multipart `file`） | 新增 `.sf-strip` 文件胶囊（下方） |

- 入口复用现有三处，**不新增界面按钮**：
  - `＋` 菜单：**「上传图片或文件」置首（已定）**，菜单顺序为 `上传图片或文件 → 语音输入 → 技能 → 定时任务 → 压缩`；文案「上传图片或文件」/ hint「图片作为附件；其它文件存为共享文件，随这条消息发给模型」（图片开关关着时按上表改走共享文件，提示里不改写）；点击后文件选择器不再限制 `accept`（可多选）。理由：附件上传是最高频动作，ADR 0143 也把它列为三个入口之首；语音输入依赖麦克风可用性，留在其后。视觉沿用 `.plus-item` 与 `UiIcon name="image"`。
  - 拖入输入框：`classify` 后按上表分流。
  - 粘贴：含文字仍按文本粘贴；纯文件按上表分流。
- **远程 A2A Agent 会话**：不需要/不允许任何上传入口——`＋` 菜单的上传项置灰并写「远程 A2A Agent 只收文字」，拖入/粘贴/选中的文件一律走 `composer-note`「远程 A2A Agent 只收文字」、不上传；草稿里的旧 `[文件 path]` 引用 chip 标红并拦截发送（见 §12.5）。
- **浏览器与桌面版一致（ux-review M4，已钉）**：桌面版拖入/粘贴的非图片也上传为共享文件（不再用本机路径引用）；超过 `shared_upload_max_mb` 按 413 明示「文件超过共享文件上限（{max} MB）：{文件名}」，**不静默复制**。旧草稿里已有的 `[文件 path]` 保留解析、显示（`.ref-chip`）与发送兼容，但输入框**不再新插入** `[文件 path]`；`/api/files` 接口保留。旧草稿的 `.ref-chip` 与新 `.sf-chip` 仍分区显示，`.sf-chip` 右上角可加一个小 `.src-tag`「共享」以区分语义（可选，一行）。
- **文件胶囊 `.sf-strip` / `.sf-chip`**（放在 `.attach-strip` 之上或同一区域，`padding-top: 6px`，flex wrap gap 6px）：
  - 胶囊几何：`inline-flex; align-items:center; gap:6px; height: var(--sf-chip-h); max-width: 280px; padding: 0 4px 0 10px; border: 1px solid var(--border); border-radius: 999px; background: var(--idle-bg); font-size: 12.5px;`（与 `.ref-chip` 同一语言，但用 `file-text` 图标与等宽文件名截断）。
  - 内容：`UiIcon name="file-text" :size="13"`（muted）→ 文件名（`.ellipsis`, `title` 全名+大小）→ 大小（`.small.muted`，如 `2.4 MB`）→ `×` 移除按钮 `.ref-x`（20px 圆形，hover `--err`；`title`「从这条消息移除（文件仍留在共享目录）」）。
  - 状态：
    - `uploading`：胶囊 `opacity: .75`，右侧显示百分比小字（`tabular-nums`）或 `loader` 小图标；底部一条 2px `.sf-chip-bar`（`--accent`，宽按进度，轨道透明）。
    - `done`：恢复 100%，无进度条。
    - `error`：胶囊 `background: var(--err-bg); border-color: color-mix(in srgb, var(--err) 45%, var(--border));`，图标换 `!` 圆圈（`.attach-err` 同款 16px）；`title` 写明原因；`×` 可移除。
  - 数量：不设前端数量上限（单文件上限由服务端 `shared_upload_max_mb` 控制）；胶囊区超 2 行时最大高 `72px` 纵向滚动。
- **错误提示**：
  - 413（超过 `shared_upload_max_mb`）：`composer-note`（warn 底）显示「文件超过共享文件上限（{max} MB）：{文件名}」（服务端 detail 带了上限则以 detail 为准）；胶囊留在 `error` 态，用户 `×` 清掉。
  - 其它失败（网络、409 会话不允许、401）：`composer-note` 显示服务端 detail；胶囊 `error` 态。
- **发送校验**（ux-review H2，已钉）：
  - 发送请求体：`shared_files: [相对路径]`（按胶囊顺序），图片照旧 `attachments`。
  - 有共享文件但文字为空：发送按钮置 `disabled`，`title`「带共享文件的消息也要写点文字」；胶囊区下方出现 `.hint`「带文件的消息也要写点文字」。有文字后解除。
  - **任一胶囊 `uploading`**：拦截发送（沿用图片 `chat.imageUploading` 的做法，`composer-note` 显示「文件还在上传，稍后再发」），`title` 同文案。
  - **存在 `error` 胶囊**：拦截发送并提示「{n} 个文件上传失败，点 × 移除后发送」；error 胶囊**不随消息发出**；**不提供**「继续发送不含失败文件」分支（省掉一个让人误以为发全了的选项）。服务端对不存在路径仍回 400/404 兜底。
  - 发送中/成功后：与图片一致——成功后清空文字、图片与胶囊；失败时**文字与胶囊都保留**；已在共享目录的文件不重复上传。
  - 上传完成但用户点 `×`：只从本条消息移除，文件仍在共享目录（不调用删除接口）。
- 仅当会话允许上传（普通对话、团队会话、值守会话）时显示上传入口；只读会话（A2A 对话查看器、接入会话查看器）没有输入框。

### 6.2 回复里的共享文件链接

- 数据来源：会话/任务对象的 `share_id` + 每轮 `shared_files`（相对路径数组）。**`share_id` 为空串时不渲染任何链接**，回复保持纯文字。
- 渲染规则（前端 `sharedRefs.js`，与后端共用 `tests/shared_refs.json` 用例）：把回复文本中被识别出的共享文件完整相对路径渲染为链接；点击后由前端拦截 `click` 打开预览层（`preventDefault`），不在本页跳转。
  - 链接外观：与 `.md a` 一致（`--accent`，默认无下划线，hover 下划线；深色自动翻转）；`title`「预览 {相对路径}」；链接文字保持回复原文（文件名或路径）。
  - 位于行内代码中的识别结果：保留代码样式（`--code-bg` 圆角 4px、等宽）并着 `--accent`、可点（`code.sf-inline-link`）。
  - 代码块内、已有 Markdown 链接的文字、HTML 属性、整段 JSON 等不认（由后端 `shared_files` 识别决定，前端只按 `shared_files` 与原文匹配渲染，匹配规则与后端同源）。
- 链接地址：`/shared/{share_id}/{path}`（路径逐段 `encodeURIComponent`，保留 `/`）；下载 `/shared/{share_id}/{path}?download=1`；Markdown 包装页预览直接同一地址（后端按 `Sec-Fetch-Dest` 返回包装页）。
- 用户消息若带 `uploads: [{path, size}]`：在用户气泡顶部显示不可编辑的 `.sf-chip` 小胶囊列表（无 `×`，可点开预览层；`share_id` 为空时不可点）。非必须增强，但实现成本低，与回复一致。

### 6.3 预览层（`SharedFilePreview.vue`）

- 触发：点回复中的共享文件链接（或上传胶囊）。
- 外壳：`.modal-mask.fit` + `.modal.sf-preview-modal`（`max-width: 1100px; width: calc(100vw - 40px); height: var(--ag-preview-h); max-height: calc(100vh - 48px); padding: 0; display:flex; flex-direction:column; overflow:hidden; border-radius: 12px;`）。**不点遮罩关闭**（沿用 ADR 0136：只有显式按钮/ Esc 关闭）。
- 头部 `.sf-head`（`padding: 10px 14px`，`border-bottom: 1px solid var(--border)`，flex nowrap，gap 8px，背景 `var(--panel)`）：
  - 左：`UiIcon name="file-text" :size="16"`（图片类型用 `image`）+ 文件名（14px/600，`.ellipsis`，`title` 完整相对路径）+ 相对目录（`.small.muted.mono.ellipsis`，来自 path 去掉文件名，可省）+ 文件大小（`.small.muted`，能拿到时显示）。
  - 右（`margin-left:auto`，flex nowrap，gap 6px）：
    1. 「新标签页打开」`.ghost.small`（`<a>` 样式的按钮，`target="_blank" rel="noopener"`，href = 预览地址）；
    2. 「下载」`.ghost.small`（href = `?download=1`，`download` 属性不必设，服务端给 `Content-Disposition`）；
    3. 「复制链接」`.ghost.small`（`copyText`；成功后 2s 文字「已复制」）；
    4. 「关闭」`.ghost.small`。
  - 窄屏（≤640px）：头部允许换行；按钮只保留图标/短文字？——保持文字，「复制链接」「新标签页打开」缩短为「复制」「新标签页」，整头两行内放下。
- 复制链接的主机：读 `/api/settings` 的 `public_url`（非空）→ `${public_url}/shared/${share_id}/${encodePath(path)}`；为空 → `${location.origin}/shared/...`。`share_id` 为空时链接不渲染，此场景不会出现。
- 主体 `.sf-body`（`flex:1 1 auto; min-height:0; background: var(--code-bg); overflow:auto; display:flex;`）按类型分支：

| 类型（按扩展名/ MIME 判断） | 预览方式 | 说明 |
| --- | --- | --- |
| 图片 png/jpg/jpeg/gif/webp/avif/bmp/ico/svg | `<img class="sf-img">`（`max-width:100%; max-height:100%; object-fit:contain; margin:auto; background:#fff`） | SVG 也走 `<img>`，不内嵌 iframe；加载失败（onerror）→ 404 状态 |
| 音频 mp3/wav/ogg/m4a/flac/aac | `<audio controls src=预览地址 class="sf-media">`（居中，宽 min(560px, 100%)） | 加载失败 → 404 状态 |
| 视频 mp4/webm/mov/m4v/ogv | `<video controls src=预览地址 class="sf-media video">`（居中，max-width 100%，max-height 100%） | 加载失败 → 404 状态 |
| HTML htm/html | `<iframe class="sf-frame" sandbox="allow-scripts allow-forms allow-popups allow-downloads" src=预览地址>` | **不写 `allow-same-origin`**；铺满主体；`background:#fff`；`border:0` |
| Markdown md/markdown | `<iframe class="sf-frame" sandbox="allow-scripts allow-forms allow-popups allow-downloads" src=预览地址>` | 走服务端包装页（自带渲染与配色） |
| 文本/代码 txt/md 以外文本、json/css/js/ts/py/yml/yaml/xml/sh/log/csv/… | `<iframe class="sf-frame" sandbox="allow-scripts allow-forms allow-popups allow-downloads" src=预览地址>` | 走服务端包装页（深浅 `<pre>`）；大文件由服务端回原文 |
| PDF pdf | **不放框**：`.sf-empty`（居中，`UiIcon name="file-text" :size="28"` + 文案「PDF 不内嵌预览」+ `.hint`「请用「新标签页打开」或「下载」查看；如果新标签页为空白，请下载后用本机阅读器打开。」+ 主按钮「新标签页打开」+ `.ghost`「下载」） | 响应带 `CSP: sandbox`，Chrome/Edge 可能不显示；按 ADR 默认全部带沙箱（见 §11 取舍 1，已定方案 A） |
| 其它（zip/docx/xlsx/二进制/无扩展名） | `.sf-empty`：`UiIcon name="file-text" :size="28"` + 「这个类型不能在线预览。」+ 主按钮「下载」 | — |

- **404 / 文件不存在**：打开时先 `fetch(预览地址, { method: 'HEAD' })`（同源，无需令牌）：非 2xx（404）→ 主体换 `.sf-empty`：`UiIcon name="alert" :size="28"` + 「文件不存在」（`.hint`「可能已被删除、改名，或会话在回收站」）；「新标签页打开」「下载」置灰不可点。网络失败按同一状态显示（`title` 带原因）。`HEAD` 进行中主体显示 `.history-loading`（loader +「加载中…」）。
- **交互**：Esc 关闭（弹窗存活期间监听，捕获阶段）；打开时焦点移到「关闭」按钮；关闭后焦点回到触发链接。预加载期间已可点复制链接。
- **移动端（≤640px）**：`.sf-preview-modal` 铺满视口（`inset:0; width:100vw; height:100vh; max-height:none; border-radius:0;`），`modal-mask.fit` 去 padding；头部两行（第一行文件名，第二行按钮横向可滚）；主体铺满。
- iframe 体内的脚本运行在沙箱来源：不能访问面板存储与面板接口；同目录资源相对路径由服务端 `/shared/` 的 `Access-Control-Allow-Origin: *` 放行。

---

## 7. 系统配置页：对外地址、验证与共享文件上限（票 12）

### 7.1 「对外地址」卡片（放在「访问令牌」卡片之后、其余设置卡片之前）

- 始终可见；非管理员（`!permissions.admin`）：输入框 `disabled`，隐藏「保存」「验证」按钮（保留输入框与提示，方便查看当前值），卡片头加 `.hint`「只有管理员令牌可以修改对外地址」。
- 卡片头：`h2`「对外地址」+ `.badge.available`「已设置」/`.badge.disabled`「未设置」（按保存值判断，不是输入框草稿）。
- 说明 `.hint`：「外部调用方访问本服务用的地址，决定 A2A 名片与目录里的网址、共享文件的完整链接和接入回复里的链接。没填时按访问本服务的地址。只收 http:// 或 https:// 加主机名，可带端口和路径前缀；不能带账号密码、查询串或 #。」
- 控件行 `.ag-url-row`（flex wrap，gap 8px，align center）：
  - 输入框（`.mono`，`flex: 1 1 360px; max-width: 560px`，placeholder `https://agent.example.com`，`spellcheck="false"`，`autocomplete="off"`）。
  - 「保存」按钮（主按钮，`disabled` 时不可点；只提交 `PUT /api/settings { public_url: 当前输入值.trim() }`；**只提交这一项**，不连带别的设置）。
  - 「验证」按钮（`.ghost`，`UiIcon name="check"`；只读输入框当前值，**不要求先保存**；空串时禁用，`title`「先填地址」；请求中换 `UiIcon name="loader"` 旋转 + 文字「验证中…」，禁点）。
- 保存反馈：行内 `.ok-text`「已保存」（2s）；失败（400 格式错误）：行下 `.error-text` 显示服务端原因（如「不能包含查询串」），不弹窗。
- **两个保存并存（ADR 0144 §4，不合并；ux-review H3）**：卡片的「保存」只提交 `public_url`；页底保存仍只在 `public_url` 相对加载值改过时才带上。防误导三处：
  1. 输入框 `@input` 一改动就**清空**已有验证结果（或置灰并标「地址已改，请重新验证」；推荐清空），不让旧结论看起来像对新地址的；
  2. 结果块首行 `.hint` 写「验证的地址：{url}」（本次提交验证的地址，`.mono`）；
  3. 页底保存按钮旁加一行 hint「对外地址也可在上方卡片里保存」。
- 验证结果 `.ag-verify`（在控件行下方，`margin-top: 8px`，两条 `ag-verify-row`，每条：图标 + 文案；`ok` 用 `--ok` + `check` 图标，未通过用 `--err` + `alert` 图标，`card_unsaved` 用 `--warn` + `alert`；`aria-live="polite"`）：
  - 第 1 条（ping，必显示：「从服务所在机器验证地址」）：
    - 通过：「验证有效：能连到本服务，`/shared/` 已放行。」
    - 未通过：「验证未通过：{原因}」+ 可选 `.hint`（detail 或 HTTP 状态）。
  - 第 2 条（名片，仅当响应 `card !== null`，即「API 接入开着」且至少有一个对外 Agent）：
    - 通过：「名片有效：`/.well-known/agent-card.json` 可读取，接口地址与对外地址一致。」
    - 未通过：「名片未通过：{原因}」——**不与第 1 条混为一条结论**（第 1 条通过时第 2 条失败仍显示第 1 条绿色）。
    - `card_unsaved`：「名片按已保存的地址生成：先保存，再验证地址是否一致。」（warn 色，不算地址错误）。
- 原因码 → 中文映射（i18n `settings.verifyReason_<code>`，集中映射表）：

| 原因码 | 显示文案 |
| --- | --- |
| `timeout` | 连接超时（5 秒内没有响应） |
| `certificate` | 证书校验失败 |
| `tls` | TLS 握手失败 |
| `dns` | 域名解析失败 |
| `connect` | 连接不上（拒绝连接或地址填错） |
| `not_http` | 不是 http/https 地址 |
| `redirect` | 地址发生了重定向（验证不跟随重定向） |
| `status` | 服务返回了 HTTP {status}（404 常见于反向代理没放行 `/shared/` 或路径前缀不对） |
| `not_mrouteagent` | 返回的内容不是本服务的标识（地址可能指向别的程序） |
| `other_instance` | 连到了另一个 MRouteAgent 实例（标识与本进程不符） |
| `not_card` | 名片内容无法解析 |
| `card_address` | 名片里的接口地址与对外地址不一致 |
| `card_unsaved` | 名片按已保存的地址生成，先保存再验证 |
| `other` | 其它错误（{detail}） |

- 卡片脚注 `.hint`：「验证从服务所在的机器发出：通过说明地址与转发配置正确；其它机器能否访问还取决于网络与防火墙。结果不保存，每次点「验证」都重新检查。」
- 页底「保存」按钮：只在字段相对加载值有改动时才在请求体里带上该项（`public_url`、`shared_upload_max_mb`）；未改动时不带，避免用页面加载时的旧值覆盖别人刚改的值。

### 7.2 「存储」卡片新增 `shared_upload_max_mb`

- 放在「存储」卡片的 `grid2` 里（数据保留天数、留痕归档保存天数之后）：
  - 字段标签「共享文件单文件上限（MB）」；`input[type=number] min=1 max=10240 step=1 required`（默认 50）。
  - `.hint`：「对话里上传的非图片文件存进会话共享目录；单个文件超过这个大小会被拒绝。最大 10240 MB。共享目录不设总配额，随会话硬删除一起清理。」

### 7.3 接入设置页的旧开关

- `IntegrationSettings.vue`：删除「启用接入」勾选（`form.integration_enabled` 与 `watch` 写 `integrationsOn` 的逻辑），改为一段 `.hint`（或 `.ag-notice` info）：「接入入口是否开着由令牌的「API 接入」勾选决定：至少一个令牌勾着时可用；没有时接入接口回 404。去 系统设置 → 访问令牌 勾选。」（链接 `#/settings/system`）。
- 顶栏「接入」页显隐改为 `meta.api_enabled`（见 §2.1）。
- A2A 设置页不出现工作目录（`a2a_cwd` 已取消）；系统配置页不出现 `api_enabled` 总开关。

---

## 8. Agent 层级下拉与新建对话框（票 12 / ADR 0148）

### 8.1 可搜索的层级下拉（新增 `AgentTreeSelect.vue` + 纯函数 `agentTree.js`）

**用途**：新建对话对话框的 Agent、会话设置对话框的 Agent、接入/值守设置页的 Agent、输入框 agent 胶囊弹层（触发外形不变，复用 `.agent-chip`）。终端不用此组件，只缩进（见 8.3）。

- **触发器**：几何沿用 `.ui-select-trigger`（32px 高、圆角 6px、`--card` 底、描边 `--border`、chevron 旋转）；内容=`icon + 显示名`（+ 若为内部 Agent，跟随一个小 `.src-tag`「辅助」）。当前选中为通用 Agent 时显示「🤖 通用 Agent」。
- **弹层**：`.ui-popover.ag-tree-pop`，fixed 定位（按触发器位置计算，**不参与对话框布局**，不撑高页面），宽 `max(触发器宽, 280px)`、上限 `420px`；高上限 400px（搜索框 40px + 列表 `--ag-tree-max-h` 320px）。Z 索引与 `.ui-popover` 一致（950）。
- **搜索框**（弹层顶部，sticky）：`input.ag-tree-search`，placeholder「搜索 Agent（名字或描述）」，打开即自动聚焦；左侧放大镜可省，右侧 `×` 清空。输入防抖 0，即时过滤。
- **树形列表**（`role="tree"`，单行高 `--ag-tree-row-h` 32px，hover/focus 行 `--secondary` 底，选中行 `.selected` 600 字重 + 右侧 `UiIcon name="check"`）：
  - 每行：`缩进（depth × var(--ag-indent)）` + 展开箭头按钮（有子级才画，16×16，`▸`/`▾`，`title` 展开/收起）+ `icon` + 名称（13px，系统/项目同名时保持现有后缀或样式）+ 描述（12.5px muted，单行省略，`title` 完整）+（`internal` 且作为子级显示时）`.src-tag`「辅助」。
  - 排序沿用 `GET /api/agents` 的树先序（项目一级在前、系统在后、同级按名字）；`internal` 仅在其 `parent` 有效时挂到上级下面显示，无有效上级仍隐藏；被同名遮盖的不显示。
  - **默认收起**：首次打开全部节点收起。**展开状态页面内共用**：`agentTree.js` 模块级 `reactive(Set)` 存已展开 key，各下拉共享，刷新页面重置。
  - **打开时自动展开当前选中项的祖先链**（加入共享展开集），并把选中行滚入视野（`block: 'nearest'`）。
- **搜索行为**：
  - 按名字、`display_name`、`description` 匹配（不区分大小写，子串）；命中时命中的子串用 `<mark class="ag-hit">`（`--info-bg` 底、`--info` 字，无边框）标出。
  - 命中下级而上级不命中：上级作为上下文行一起显示并展开（上级行右侧显示 `父 ›` 面包屑维度：以缩进 + 连接线表达；也允许在命中行前显示 `.ag-crumb`「父名 ›」）。
  - 过滤时忽略用户的收起状态，命中路径全展开；清空搜索恢复共享展开状态。
  - 无命中：`.muted.small`「没有匹配的 Agent」。
- **其它选择框**（接入/值守设置）：同样用此组件；主 Agent（`main`）固定排第一；`slotAgentOptions` 的纯函数结构可复用，补 `parent`/`internal` 字段。
- **键盘**：↑/↓ 在可见行间移动（跳过折叠子级）；← 收起当前节点或回到父级；→ 展开/进入子级；Enter 选中；Esc 关闭并回焦点到触发器；触发器处于关闭态时按 ↓/Enter/Space/数字开弹层并聚焦搜索框（与 `UiSelect` 一致）。
- **无障碍**：触发器 `aria-haspopup="treebox"`/`aria-expanded`；搜索框 `role="searchbox"`；行 `role="treeitem"` + `aria-level` + `aria-expanded` + `aria-selected`；`role="listbox"` 可替代（以实现方便为准，但键盘语义必须一致）。
- **与旧原生 `<select>` 的位置替换**：新建对话对话框 Agent 格、会话设置 Agent 行、接入/值守设置 Agent 下拉（`select` → `AgentTreeSelect`）；不改变字段宽度与所在行布局。

### 8.2 `@` 补全与 Agent 设置页的「辅助」

- 输入框 `@` 补全（现有 `.skill-menu` 弹层）：仍为**平铺命中列表**，不画树；每项名字前加面包屑 `.ag-crumb`「父名 ›」（muted 12px；一级 Agent 无前缀）；内部 Agent 在其上级下同样可被 `@` 搜到，项内加 `.src-tag`「辅助」。选中仍插入 `@name`。描述行保留现有「描述 · 模型」。
- Agent 设置页（`AgentSettings.vue`）：「辅助」标记用 `.src-tag`（`--idle-bg` / `--idle`）显示在名称行（列表与详情一致）；照常可编辑、删除、看详情；不改任何管理操作。
- 层级在设置页的提示：`parent` 写错/成环时按现有 `agent-issues` 提示列出（与列表 `warnings` 一致），不新增视觉组件。

### 8.3 终端

- 终端里的 Agent 选择/列表（如 `/agent`）：**不收起**，按层级缩进（每级 2 空格或 2 列，用现有终端字体与颜色）；`internal` 有上级时在其上级下列出并标「辅助」；提示符与报错里统一「通用 Agent」。

### 8.4 新建对话框布局（`Chat.vue` 的 `creating` 弹窗）

目标：**720px 高窗口无滚动条**（`max-height: calc(100vh - 48px)` 内全部内容放下）；仅在用户展开「Agent 完整配置」时内部滚动。

- 弹窗：`.modal.ag-newchat`（`max-width: 600px; width: calc(100vw - 32px); padding: 20px 22px; display: flex; flex-direction: column; max-height: calc(100vh - 48px); overflow: hidden;`），正文区 `.ag-newchat-body`（`overflow-y: auto; min-height: 0;` 作为展开后的兜底）。外层 `.modal-mask.fit`（居中、去遮罩滚动）。
- 结构（自上而下，字段间距 `margin-bottom: 8px`，比现有 14px 收紧；开关行 `padding: 4px 0`）：
  1. **标题独立一行**：`h2`「＋ 新建对话」（18px/600，`margin: 0 0 10px`）；不再与「取消」按钮同行（按钮移到页脚）。
  2. **工作目录**：现有 `input.mono` + 「浏览」`.ghost` 一行（nowrap）；去掉冗余空白。
  3. **标题**：`input`（现在已有的「标题」字段）。
  4. **Agent 与模型并排**：`display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr); gap: 12px;`（与现有 1/3 : 2/3 一致）。
     - 左：Agent（`AgentTreeSelect`；传入团队选项时仍以现有 `teamOptions` 规则置顶「👥 agent团队」）。
     - 右：模型（`UiSelect`）。**选了 Agent（非通用、非团队）时**：`disabled`，显示的取值 = 该 Agent 定义的模型（`pin` → 模型名；`auto` → 跟随系统排序项），无定义时显示「跟随系统默认」；格下 `.hint`「模型由 Agent 定义」（选通用 Agent/团队时恢复原可选状态与「最后使用/随机/…」列表）。模型选择不再被隐藏（旧版选了 Agent 就隐藏模型格，新布局保留格子占位，避免行高跳动）。
     - Agent 无效（`status !== 'ok'`）：在左格下 `.error-text.small`「⚠ {原因}」。
  5. **限额行**（仅非 Agent 模式）：现有 1:1:2 的「工具限制次数 / 对话时限 / 压缩阈值」+「跟随默认」+ 提示 + 预设按钮行，保持一行与紧凑间距（`margin-bottom: 6px`）。
  6. **开关两列多行**（2026-12-31 修订，恢复旧排列）：`.new-switch-grid { display: grid; grid-template-columns: repeat(2, auto); justify-content: center; column-gap: 14px; }`（基础样式在 `style.css`，`agents.css` 不再覆盖列数）；`.switch-row { padding: 6px 0; align-items: center; }`，checkbox 16px + 13px 标签；`.wide` 仍可跨两列（`grid-column: 1 / -1`，目前没有项用）；`vision-notes` 紧随开关区（`.warn-line` / `.hint`，最多 2 行）。按 12–14 个开关两列约 6–7 行 × 28px。
  7. **Agent 完整配置（选了 Agent 时）**：收进可展开的**一行** `<details class="agent-fold ag-newchat-fold">`，`summary`：`查看 Agent 配置（{n} 项）`（沿用 `details` chevron 样式）；展开显示现有 `AgentConfigCard`。默认收起，展开后正文区出现内部滚动（弹窗本身不撑出屏幕）。
  8. **页脚 `.modal-foot`**（`flex: none; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border)`）：左侧错误文案（`.error-text.small`，最多一行省略 `title` 完整）+ `.spacer` + 「取消」`.ghost` + 「创建」主按钮。
- 高度预算（720px 视口 → 弹窗 ≤ 672px；两列多行开关约 6 行）：标题 34 + 目录 50 + 标题 50 + Agent/模型行 58 + 限额/跟随/提示 100 + 预设 26 + 开关 6 行 144 + 配置行 32 + 页脚 48 + 间距 ≈ 596px。**新增错误/提示 1–2 行仍在 672px 内**；展开配置或 vision 多行时正文区滚动。实测验收：720 高视口（1280×720）打开新建对话框 `scrollHeight <= clientHeight`（正文区未溢出）。
- 移动端（≤640px）：Agent/模型改单列（`grid-template-columns: 1fr`）；开关保持两列多行（`repeat(2, minmax(0,1fr))` 占满宽）；弹窗 `max-height: calc(100vh - 24px)`。

### 8.5 输入区按钮行（`.composer-row`）不换行

- `flex-wrap: nowrap`（**不再换行**），`gap: 8px`；子项伸缩优先级（题面「说明文字先截掉，再缩上下文、Agent、模型；停止/发送不缩」）：
  1. **停止、发送**：`flex: none`（`white-space: nowrap`），永不缩、不换行。
  2. **说明性文字**（`模型` 文本框前的 `.small` 标签、缓存命中率 `.cache-hit`、上下文的文字行）：`flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;`——宽度不足时最先被压成省略号。
  3. **上下文用量块 `.ctx`**：`flex: 0 1 150px; min-width: 0;`（文字截断，进度条随宽度收缩）。
  4. **Agent 胶囊**：`flex: 0 1 auto; min-width: 48px;`，名称 `.nm` 已有省略号。
  5. **模型下拉**：`flex: 1 1 72px; min-width: 72px;`（最后被压到 72px 为止，内部已有省略号）。
  6. `＋` 按钮：`flex: none`（32px）。
- 窄屏（≤420px，ux-review M6，已钉）：隐藏缓存命中率 `.cache-hit` 与上下文文字行，**保留 `.ctx` 进度条**（收成约 56px 宽的紧凑块，仅进度条，`title` 仍带完整用量）；不整体隐藏 `.ctx`。发送/停止始终可见。
- 触屏/换行兜底：不设 `flex-wrap: wrap`；若极端窄（<320px）允许横向滚动 `.composer-row { overflow-x: auto; }` 作为保险，不挤压按钮文字。

---

## 9. 响应式、无障碍与动效

### 9.1 响应式断点（沿用 `640px` / `760px`）

| 宽度 | 规则 |
| --- | --- |
| `≤760px` | 顶栏 nav 横向滚动（现有）；A2A 设置地址行的地址段可独立换行；系统配置表格 `.table-wrap` 横向滚动 |
| `≤640px` | A2A 行 `.ag-row` 改 `28px 1fr` + 开关与预览按钮换到主体下方右对齐（`.ag-actions { grid-column: 2; justify-content: flex-start; }`）；A2A 对话列表表格最小宽 560px 横向滚动；只读查看器/共享文件预览层全屏；对外地址控件行按钮换行占整行（保存、验证各 flex:1）；新建对话框 Agent/模型单列（开关本来就是两列多行）；composer 隐藏 `.cache-hit` |

### 9.2 无障碍

- 对比度沿用 `docs/design/ui-spec.md` §7（正文 ≈19:1，muted 浅色 ≈4.6:1 临界故小字不再更浅；错误文字 `--err` on `--card`；深色所有语义色 ≥6:1）。
- 状态不靠颜色单独表达：验证结果 = 图标 + 文案；未对外/辅助/只读 = 文字徽标；定义有误 = 左侧色条 + `problems` 文案；开关禁用带 `title` 原因。
- 键盘：树形下拉完整键盘导航（§8.1）；A2A 对话行可 Tab + Enter 打开；预览层 Esc 关闭、焦点入弹窗并回到触发链接；开关为原生 checkbox；`aria-live="polite"` 用于验证结果与复制/保存反馈。
- 语义：`<iframe sandbox>` 自身即沙箱；`title` 给 iframe（文件名）便于读屏；图标 `UiIcon` 已有 `aria-hidden`，按钮带可见文字或 `aria-label`。
- `prefers-reduced-motion: reduce`：关闭开关过渡、loader 外的循环动画保持静态文字。

### 9.3 深色模式覆盖

- 所有新类颜色只用变量与 `color-mix(var(--…), …)`；`agents.css` 不含裸十六进制色值。
- 共享文件预览层主体（iframe 的 HTML/MD/文本包装页）由服务端包装页自带深浅配色（`prefers-color-scheme` 两套），面板只负责外框（`--panel` / `--code-bg` / `--border`）。
- 图片/视频预览底：图片容器 `background: #fff`（浅/深都保持白色画布，避免透明 PNG 在深色底看不清）——这是唯一的固定色，写在 `.sf-img` 容器上；其余全部变量。
- 验证结果、未对外徽标、错误行在深色下的语义色由 `--ok/--err/--warn/--info` 深色值自动翻转。

---

## 10. 改动文件清单与实现落点

> 本轮只出设计稿，不改代码。实现按以下落点：

| 文件 | 改动 |
| --- | --- |
| `frontend/src/agents.css`（**新增**） | `ag-*` / `sf-*` 版面类与 §1.3 常量；`main.js` 在 `computers.css` 后引入 |
| `frontend/src/App.vue` | 顶栏顺序与显示条件（`meta.api_enabled`）、`#/agents/*` 路由与页签壳、旧地址 `location.replace`、`#/agents/servers` → `#/settings/mcp` |
| `frontend/src/i18n.js` | 新增 `nav.agents`、`settingsNav` 去 `agents`/`task`、`agents.*`/`a2a.*`/`sf.*`/`settings.publicUrl*`/`settings.verify*`/令牌新勾选项与提示、登录 `panelOnly`；术语「通用 Agent」 |
| `frontend/src/views/Settings.vue` | sections 去掉 `agents`、`task`（`mcp` 仍在 `skills` 前） |
| `frontend/src/views/A2aSettings.vue`（**新增**） | §3（地址与用法、逐 agent 列表、行内开关、提示词预览） |
| `frontend/src/views/A2aSessions.vue`（**新增**） | §4（顶部提示词预览、列表、只读查看器） |
| `frontend/src/components/AgentTreeSelect.vue` + `frontend/src/agentTree.js`（**新增**） | §8.1 自绘可搜索层级下拉与纯函数（树构建、搜索命中、祖先链、面包屑） |
| `frontend/src/components/SharedFilePreview.vue` + `frontend/src/sharedRefs.js`（**新增**） | §6.2 链接匹配渲染（与后端共用 `tests/shared_refs.json`）+ §6.3 预览层 |
| `frontend/src/views/Chat.vue` | §6.1 上传入口/胶囊/`shared_files` 发送/413 与文字校验；§8.2 `@` 面包屑；§8.4 新建对话框布局；§8.5 composer-row 不换行；Agent 选择换 `AgentTreeSelect` |
| `frontend/src/components/ChatTurn.vue` | 回复按 `shared_files` 渲染共享链接并可唤出预览层；用户消息 `uploads` 胶囊 |
| `frontend/src/views/SystemSettings.vue` | §5 令牌列与联动、§7 对外地址卡片+验证、`shared_upload_max_mb`、页底仅提交改动项 |
| `frontend/src/views/IntegrationSettings.vue` | 移除 `integration_enabled` 开关，改提示+链接 |
| `frontend/src/views/AgentSettings.vue` | 名称行「辅助」标记（`.src-tag`）；§12.1 远程 A2A Agent 行混排与「添加远程 Agent」入口 |
| `frontend/src/components/RemoteAgentEditor.vue` + `frontend/src/remoteAgents.js`（**新增**） | §12.2 远程 Agent 添加/编辑弹窗与校验/payload 纯函数 |
| `frontend/src/views/Chat.vue`、`frontend/src/components/ChatTurn.vue` | §12.4–§12.5 远程 Agent 胶囊徽标、模型禁用、`/compact` 与上传入口收口、草稿引用 chip 标红、任务事实 |
| `frontend/src/api.js` | `permissions` 增 `panel`；403 处理（登录/恢复/刷新权限）；不再读 `integrationsOn` 设置写回 |

复用组件：`UiSelect.vue`、`PromptSections.vue`、`SessionViewer.vue`、`StatusBadge.vue`、`RelTime.vue`、`ConfirmDialog.vue`、`ImageLightbox.vue`、`UiIcon.vue`（现有图标 `file-text`/`image`/`copy`/`check`/`x`/`plus`/`alert`/`loader`/`repeat`/`message` 够用，**不新增 emoji/外链/图标库**）。

**前端测试落点**（`frontend/tests/*.test.js`，`node --test`）：
- `agentTree.test.js`：树先序、祖先自动展开、搜索命中带父级、面包屑、internal 仅有效上级下可见、成环回一级。
- `sharedRefs.test.js`：直接读 `tests/shared_refs.json` 共用用例 + 面板渲染规则（每个路径替换为 `/shared/<id>/<path>`，转义，代码块不认）。
- `routes.test.js`（或随 `App` 路由纯函数）：旧地址 → 新地址映射、`#/agents/servers` → `#/settings/mcp`。
- `i18n.test.js`：中文文案无「主 agent」；新 key 成对齐全（zh/en）。
- 组件/布局断言（按票 12）：新建对话框在 720 高视口无滚动；composer-row 按钮不换行（可对纯函数/layout 常量做断言，或实现后用浏览器走查）。
- `remoteAgents.test.js`（票 15）：远程 Agent URL/名字/表单校验、POST/PUT payload（令牌留空不改、清除发空串）、协议徽标、probe 原因映射。

**验证方式（实现完成后）**：
1. `cd frontend && npm test && npm run build`。
2. 18730 容器（`DOCKER_CONTEXT=desktop-linux`，按 #6/#11，不动 8730）：打开 `http://127.0.0.1:18730/#/agents/a2a`、`#/agents/a2a-sessions`、`#/settings/system`、`#/chat`（新建对话框在 1280×720 查无滚动条）、`#/settings/mcp`；旧地址 `#/tasks`、`#/mcp`、`#/settings/agents` 自动改写。
3. 深色与浅色各看一遍上述页面；手机宽度（390px）看预览层全屏与 A2A 行折叠。
4. 共享文件：在对话框上传非图片 → 胶囊 → 发送 → 回复出现链接 → 点开预览层（HTML iframe sandbox、Markdown/文本包装页、PDF 空白提示、复制链接用 `public_url`、404 态）。
5. 令牌：新建默认勾「界面操作」；取消「界面操作」联动；用无 panel 令牌登录 → 403 与登录框文案。
6. 对外地址：验证成功/失败各态（可用错误地址/未放行反代模拟）。

---

## 11. 取舍（默认口径已由秘书拍板，如无新指示按此执行）

1. **PDF 预览**（已定：方案 A）：默认按 ADR 方案 A（`/shared/` 全带沙箱；预览层不放 iframe，只给「新标签页打开 / 下载」+ 说明）。若选方案 B（PDF 响应免沙箱、框内嵌 PDF 预览），代价是 `/shared/` 的隔离面扩大（PDF 可执行脚本/外链的浏览器行为不受沙箱约束），且需给响应头按类型分叉；界面只需把 `.sf-body` 的 PDF 分支改成 iframe 即可。**默认 A**。
2. **A2A 对话只读查看器是否暴露允许的写操作**（取消任务、停用定时任务、删除会话）（已定：严格只读）：本轮按「严格只读」设计，面板不给写入口（后端允许清单仍在）；查看器提示文案用「面板此查看器只读；如需取消任务或删除会话请通过 A2A 调用方或子智能体任务页操作。」；代价是管理员想停止某个 A2A 任务只能让调用方取消或删会话。若要暴露，代价是查看器头部多两个动作按钮 + 409 边界的前端错误处理测试。**默认不暴露**，可由 PM 决定。
3. **令牌列表是否继续显示可复制的明文令牌**（已定：本轮保持不变，风险 10 另开票）：安全清单建议列表接口不再回明文（只在创建时显示一次）。UI 已兼容两种：若采纳，列表「复制」按钮去掉，只保留「新建成功」卡片里的复制；代价是老令牌无法再从界面取回（需删除重建）。**本轮按现状保留**。
4. **`API 接入` 勾选项的列位置**（已定：列在「管理员」后、「终端」前）：本规范放在「管理员」之后、「终端」之前（与现有 external/terminal 列位相邻过渡顺手）。若希望三入口合并项紧跟「界面操作 / 管理员」成为第 5 列或最前，改 DOM 顺序即可，无样式影响。**默认见 §5.1**。
5. **composer 极窄屏**：默认 ≤420px 隐藏缓存命中率；若希望保留，代价是按钮组横向挤占或出现横向滚动。**默认隐藏**。
6. **深色模式下的图片预览画布**：图片容器固定白底（透明 PNG 可读），其余面板区域随主题翻转；如希望深色下图片区也用深底，改 `.sf-img` 容器 `background` 一行即可。**默认白底**。

---

## 12. 远程 A2A 自定义 Agent（ADR 0149 / spec 0149 / 票 15）

> 口径：老板撤销「电脑后端加 A2A」，改为在「Agents → 自定义 Agent」里新增**远程 A2A Agent**（与本地 YAML Agent 并列，支持协议 **0.3.0** 与 **1.0**）。电脑设置/电脑弹窗**不出现任何 A2A 后端项**（§12.6）。视觉沿用现有 `AgentSettings.vue` 的表格、`.agent-dialog` 表单弹窗、`.src-tag`/`.a2a-tag` 徽标语言，只新增必要的小类（`agents.css` 已有 `.src-tag.a2a` 与 `.a2a-tag`）。

### 12.1 「自定义 Agent」列表混排（`#/agents/custom`，系统页签）

- 工具栏按钮（右对齐，顺序）：`＋ 新建`（主按钮）→ `＋ 添加远程 Agent`（`.ghost`）→ `导入`（`.ghost`）。项目页签不变。
- **远程行**与本地 YAML 行同表混排（`table.agent-list`），保持 8 列对齐：
  | 列 | 远程行内容 | 样式 |
  | --- | --- | --- |
  | 名称 | `icon` + 显示名（可点，打开编辑弹窗）；`display_name !== name` 时右侧 `.mono.muted.small` 写 `name` | `.nowrap` |
  | 来源 | `.src-tag.a2a` 徽标 `A2A 1.0` / `A2A 0.3.0`（`title` = 服务地址）；同名被本地遮蔽时追加 `.src-tag`「被遮蔽」并整行 `.dim`（`title`：同名的项目/系统 Agent 在该目录生效） | 徽标底 `--secondary`、字 `--secondary-foreground`、600 |
  | 说明 | 第一行 `description || '—'`；第二行 `.mono.muted.small` 服务地址（超长省略，`title` 完整） | 2 行内 |
  | 模型 | 灰字「由远程 Agent 决定」 | `.small.muted` |
  | 电脑 | `—` | `.muted` |
  | 状态 | 沿用 `.tag` 状态（正常/被遮蔽/找不到） | 不变 |
  | 使用处 | 同本地（对话/接入/值守/团队成员等标签） | 不变 |
  | 操作 | 「编辑」「删除」文字按钮（`.link` / `.danger`） | **无**「详情 / 提示词预览 / YAML / 复制」入口 |
- 空态/加载/错误沿用 AgentSettings 现有写法；加载后混排顺序沿用 `GET /api/agents`（系统 YAML 与远程同一命名空间）。
- 点远程行名称/「编辑」→ §12.2 弹窗；点本地行仍进现有本地详情页（不混用）。

### 12.2 添加 / 编辑远程 Agent 弹窗（`RemoteAgentEditor.vue`）

- 外壳：`.modal-mask.fit` + `.modal.agent-dialog`（520px，圆角 12px，`--panel` 底，`--shadow-md`）。头部 `.modal-head`：`h3` 标题「添加远程 Agent」/「编辑远程 Agent」+ 当前协议 `.src-tag.a2a` 徽标（随协议选择即时变化）+ `.spacer` + `.ghost`「关闭」。
- 字段（自上而下，`.field` 间距 10px，label 12.5px muted，字段错误 `.error-text.small` 贴在字段下）：
  1. **图标 + 名字** 同一行（2026-12-31 修订：参考 Agent 编辑弹窗首行，**图标排在前面**）：图标（`72px` 固定列，居中，默认 🤖，最多 8 字符）+ 名字（`flex: 1`，`.mono`，新建可填、编辑 `disabled`；placeholder「字母、数字、- 和 _；保存后不可改」）；两格顶部对齐、标签基线一致（`.remote-id-row { display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: 10px; align-items: start; }`）。
  2. **显示名**（placeholder 带 `{name}` 提示留空用名字；≤60 字）。
  3. **说明**（`textarea rows=2`，≤200 字）。
  4. **服务地址**（`.mono`，placeholder `http(s)://主机[:端口][/路径前缀]`，去尾斜杠保存；校验同 spec 0149 §1：仅 http/https、拒凭据/查询串/片段/空白/引号/反斜杠/括号/控制字符、端口 ≤65535；可按需指向 `https://host/a2a/agents/<名字>`）。地址校验的错误文案按 `remoteAgents.js` 返回的原因补全（empty/chars/fragment/query/scheme/credentials/host），不出现原始 i18n key。
  5. **A2A 协议**：单选两个（`1.0` 在前、默认选中；`0.3.0` 在后），选项文字只写 `1.0` / `0.3.0`（不重复字段标签）；单选圆圈与文字垂直居中、横向对齐，`.agent-dialog input[type=radio]` / `[type=checkbox]` 不被 `width: 100%` 撑开（2026-12-31 修订）；行内说明一句 `.hint`：「按所选版本严格校验远端名片，不自动升降级；本服务对外只讲 1.0，连本服务要用 1.0。」。
  6. **令牌（可选）**：`type=password`、`autocomplete="new-password"`、placeholder「每次请求都带 Bearer 头」。编辑时：`has_token` 为真在标签旁显示 `.src-tag`「已设置」；下方 `.hint`「留空表示不改；勾「清除令牌」才删掉」+ 行内「清除令牌」checkbox（勾上后输入框置灰 / 忽略新输入）；**任何位置不回显已有令牌**。新建时留空＝不带令牌。
- **测试连接**（字段区下方，与结果同一行，可换行）：
  - 按钮 `.ghost`「测试连接」→ 请求中 `loader` 旋转 +「测试中…」，禁止重复点；表单（地址/协议/名字）不合法时置灰。
  - 请求 `POST /api/agents/remote/probe`（body：`url`、`protocol`、有填 `token` 才带）。
  - 结果就地显示（`aria-live="polite"`），不改表单：
    - 通过：`.ok-text.small`「已连上。名片：」+ 第二行 `.hint` `名片名 · 描述`（有 `version` 时附版本）。
    - 未通过：`.error-text.small`「连接失败：{原因}」+ 括号 `detail`。原因码 → 中文（i18n `remoteAgent.probe.*`）：`url` 地址无效 / `timeout` 超时没有回应 / `connect` 连不上主机 / `dns` 主机名解析不了 / `tls` TLS 握手失败 / `certificate` TLS 证书被拒 / `redirect` 名片请求被重定向 / `status` 服务返回了 HTTP {n} / `not_card` 返回的不是 agent 名片 / `protocol_mismatch` 协议不匹配：配置 {configured}，对方声明 {offered} / `unauthorized` 令牌被拒（401/403） / `other` 请求失败。
- 页脚 `.modal-foot`：左错误行（`.error-text.small`，服务端 400/409 detail，如重名）→ `.spacer` → `.ghost`「取消」+ 主按钮「保存」；**保存**在表单不合法或提交中置灰。成功后关闭弹窗、列表重载并显示 `.ok-text` 通知（「已保存」/「已删除远程 Agent {name}。」）。
- 移动端（≤640px）：名字+图标行改纵向（图标行内 72px 宽保留）；弹窗 `max-height: calc(100vh - 24px)` 内部滚动。

### 12.3 删除确认

- 用现有 `ConfirmDialog`（`tone: 'danger'`）：标题「删除远程 Agent」；正文「引用 {name} 的会话、接入与值守设置会变为「找不到」。」。确认后 `DELETE /api/agents/remote/{name}`，列表重载。

### 12.4 选择器、层级下拉与 `@` 补全

- 远程 Agent 在各级选择器中作为**一级项**出现（没有 `parent`/`internal`，不画展开箭头；项目 YAML > 系统 YAML > 远程同名时只留生效者；被遮蔽的远程不出现在选择器）。
- 徽标：列表项/下拉项里名字后跟 `.a2a-tag`（`A2A 1.0` / `A2A 0.3.0`，`title` = 服务地址，10px/15px 圆角小标）；**输入框旁 agent 胶囊**宽度有限，只放紧凑 `.a2a-tag`「A2A」（`title` =「远程 A2A Agent：{url}」）。
- 落点：
  - 新建对话对话框 Agent 格（§8.1 `AgentTreeSelect`）：远程一级项，右侧可标「远程」；选了远程时模型格禁用并显示「由远程 A2A Agent 决定」（同 §8.4 的「选了 Agent 模型不可改」规则，文案换为远程语）；Agent 完整配置折叠行不出现（远程无本地配置）。
  - 输入框 agent 胶囊弹层：项行 `icon + 名称 + A2A 徽标`，右侧来源文字「远程 A2A Agent」而非「系统/项目」。
  - `@` 补全（平铺）：命中远程时名称后带 A2A 徽标，无 `父 ›` 前缀。
  - 接入设置/值守设置 agent 下拉：选项 `icon + 显示名 + A2A 徽标`。
  - 团队成员创建/会话设置下拉同理。
- 不存在「提示词预览 / 原始 YAML」入口（远程无本地提示词；服务端对 `/raw`、`/preview` 回 400）。

### 12.5 选了远程 Agent 的会话界面收口（Chat / 值守 / 接入 / 团队成员）

目标：**不让用户以为本地模型、上下文、压缩、附件或共享文件还生效**。依据 ADR 0149 §4、spec 0149 §5。

- 会话头部与输入框旁 agent 胶囊：名称后带 `.a2a-tag`「A2A」（§12.4）。
- **模型**：模型下拉整个换成 `.small.muted` 文本「由远程 A2A Agent 决定」（不可点；`title` 同文案）；不显示上下文用量 `.ctx` 与缓存命中率 `.cache-hit`（`.composer-row` 剩余空间留给 Agent 与按钮）。
- **`＋` 菜单**：`压缩` 项 `disabled` + hint「远程 A2A Agent 会话不支持压缩」；打字输入 `/compact` 被拦截并走 `composer-note` 提示同文案。
- **上传/附件**：不提供上传入口——`＋` 菜单「上传图片或文件」置灰并写「远程 A2A Agent 只收文字」；选文件/拖入/粘贴文件时 `composer-note`「远程 A2A Agent 只收文字」，不上传、不加胶囊；图片附件入口同样不发。草稿里若已有旧 `[文件 path]` 引用 chip：整颗 `.ref-chip` 标红（边框 `--err`、文字 `--err`、`title`「远程 A2A Agent 会话不支持文件引用，发送前请移除」），存在红色引用 chip 时拦截发送并提示移除；若仍提交，服务端 400 detail 照常显示在 `composer-note`。
- **定时任务**：仍可挂到会话（到点发消息跑远程轮），界面不变（不加额外限制）。
- **轮次显示**：用户消息 + 远端回复文本；不画工具调用、步数、模型切换（远程轮 `models=[]`、`tool_calls=0`，现有渲染自然为空）；不显示上下文/缓存条。回复里不出现共享文件链接（远程会话无共享文件）。
- **任务详情/事实表**（有则显示，缺省不占位）：远程名（`.mono` 或现有 agent 单元格）、协议徽标 `A2A 1.0`/`A2A 0.3.0`、远端任务 id（`.mono.small`，省略 + `title`）、`context_id`（即本地会话 id，可不单列）。
- **远程 Agent 被删除/失联**：该会话沿用现有「Agent 找不到/坏了」样式（`.agent-chip.err` + 思路同现有 `agentInvalid`），提示「找不到 Agent {name}」直到重选。
- 切换回普通/本地 Agent 后所有本地控件（模型、上下文、压缩、上传）立即恢复，会话模型字段未被远程改动（后端不写 `last_model_id`/不改 `model_id`）。

### 12.6 电脑设置边界（不变量，票 16 相关）

- 添加/编辑电脑弹窗的后端下拉**只列既有后端**（`mrouteagent` 与各 CLI 后端），不出现 `A2A 0.3.0` / `A2A 1.0` 或任何 A2A 字样；票 16 只修「远程目标未探测前整排禁用、默认停在 dsh」的 bug：切「远程链接」默认且始终可选 `mrouteagent`，其余后端等探测结果（`remoteBackends`）。视觉不变（沿用 `.comp-*` 现有规范，见 `docs/design/ui-spec.md` §5.1）。
