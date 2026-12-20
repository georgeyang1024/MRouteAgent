# UI 设计规范：MRouteAgent

版本：2026-12-19 · 适用范围：Panel 前端（`frontend/src/style.css`、`frontend/src/**/*.vue`）
本轮对应需求：「已发出的群消息撤回后从消息列表消失」（`docs/briefs/MRouteAgent-brief.md`、`docs/pm/plan-MRouteAgent.md`）。

> 本轮是**移除式改动**，没有新增界面、按钮或组件（见 PM `decision-log.md` D7、方案 §5.2/§10.5）。
> 因此本规范记录两件事：①项目现行的设计与视觉约定（供工程师实现与回归对齐）；②本轮撤回相关的**视觉决策**——
> 取消「已撤回」占位、移除其死文案与死样式，不产出 `prototype.html`，不新增任何 SVG/插画素材。

---

## 1. 设计原则

1. **跟随现有系统，不引入第二套语言**：所有配色、间距、组件沿用 `frontend/src/style.css` 的 CSS 变量与类名，不新增外部字体、图片 URL 或 UI 库。
2. **删除优于占位**：消息撤回后应彻底从时间线消失，不留「已撤回」气泡、空壳或虚线残框；视觉上不做墓碑。
3. **状态可辨但不打扰**：运行中、排队、取消、失败等状态用既有徽标/圆点/提示条表达；普通消息保持安静，避免与状态提示争抢注意力。
4. **浅色/深色等价**：任何颜色都用变量，保证 `prefers-color-scheme: dark` 与 `[data-theme="dark"]` 两套值一致。
5. **可达性优先**：键盘可达、明显 focus、足够对比度；动效只做状态反馈，不承载唯一信息。

---

## 2. 配色（具体 HEX）

取自 `frontend/src/style.css` 的 `:root` / 暗色块；实现一律引用变量名，不写死色值。

### 2.1 浅色（默认）

| 变量 | HEX / 值 | 用途 |
| --- | --- | --- |
| `--background` / `--bg` | `#fafafa` | 页面底 |
| `--foreground` / `--text` | `#09090b` | 主文字 |
| `--card` / `--panel` | `#ffffff` | 卡片、助手气泡底 |
| `--card-foreground` | `#09090b` | 卡片文字 |
| `--primary` | `#18181b` | 主按钮底 |
| `--primary-foreground` | `#fafafa` | 主按钮文字 |
| `--secondary` | `#f4f4f5` | 次级面/提示条底 |
| `--muted-bg` / `--code-bg` | `#f4f4f5` | 弱背景、代码块 |
| `--user-bubble-bg` | `#f4f4f5` | 用户气泡底 |
| `--border` | `#e4e4e7` | 描边、分隔线 |
| `--muted` | `#71717a` | 次要文字 |
| `--accent` / `--info` | `#2563eb` / `#1d4ed8` | 链接、强调、进行中圆点 |
| `--accent-text` | `#ffffff` | 强调底上的文字 |
| `--ring` | `#18181b` | focus 外环 |
| `--ring-soft` | `rgba(24,24,27,0.14)` | 柔和描边 |
| `--ok` / `--ok-bg` | `#15803d` / `#ecfdf5` | 成功 |
| `--err` / `--err-bg` | `#dc2626` / `#fef2f2` | 失败、错误提示条 |
| `--warn` / `--warn-bg` | `#b45309` / `#fffbeb` | 警告、限流命中 |
| `--info-bg` | `#eff6ff` | 信息底 |
| `--idle` / `--idle-bg` | `#52525b` / `#f4f4f5` | 闲置 |
| `--done` / `--done-bg` | `#15803d` / `#dcfce7` | 会话标记：完成（绿） |
| `--follow` / `--follow-bg` | `#7c3aed` / `#f5f3ff` | 会话标记：待跟进（淡紫） |
| `--progress` / `--progress-bg` | `#a16207` / `#fef9c3` | 会话标记：进行中（淡黄） |
| `--topbar-bg` | `rgba(255,255,255,0.88)` | 顶栏（毛玻璃） |

### 2.2 深色（`prefers-color-scheme: dark` 或 `:root[data-theme="dark"]`，两块值必须一致）

| 变量 | HEX / 值 |
| --- | --- |
| `--background` / `--bg` | `#141518` |
| `--foreground` / `--text` | `#d4d7dd` |
| `--card` / `--panel` | `#1b1d21` |
| `--primary` / `--primary-foreground` | `#c5cbd6` / `#14161a` |
| `--secondary` / `--muted-bg` / `--code-bg` / `--user-bubble-bg` | `#23262c` |
| `--border` | `#2e323a` |
| `--muted` | `#8e95a2` |
| `--accent` / `--info` | `#7aa2e3` |
| `--ring` | `#8f98a8` |
| `--ring-soft` | `rgba(143,152,168,0.22)` |
| `--ok` / `--ok-bg` | `#6ec494` / `rgba(110,196,148,0.13)` |
| `--err` / `--err-bg` | `#df8080` / `rgba(223,128,128,0.14)` |
| `--warn` / `--warn-bg` | `#d9ad62` / `rgba(217,173,98,0.14)` |
| `--info-bg` | `rgba(122,162,227,0.15)` |
| `--idle` / `--idle-bg` | `#8e95a2` / `#282c34` |
| `--done` / `--done-bg` | `#6ec494` / `rgba(110,196,148,0.15)` |
| `--follow` / `--follow-bg` | `#b29ee0` / `rgba(178,158,224,0.16)` |
| `--progress` / `--progress-bg` | `#d6bd68` / `rgba(214,189,104,0.16)` |
| `--topbar-bg` | `rgba(27,29,33,0.88)` |

---

## 3. 字体与字号阶梯

- 正文族：`Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif`（系统字体栈，不加载外部字体）。
- 等宽族：`ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`（`code/pre/.mono`）。
- 正文：14px / line-height 1.55（`-webkit-font-smoothing: antialiased`）。

| 层级 | 字号 / 字重 | 备注 |
| --- | --- | --- |
| 正文 | 14px / 400 | body 基准 |
| 品牌名 `.brand` | 14.5px / 650 / letter-spacing -0.02em | 顶栏 |
| 章节标题 `h2` | 16px / 600 / -0.015em | margin-bottom 12px |
| 子标题 `h3` | 14px / 600 / -0.01em | margin-bottom 8px |
| 运行中尾巴 `.team-run-tail` | 13.5px / 1.55 | 打字机光标 |
| 代码 / 等宽 | 12.5px | `pre`、`.mono` |
| 辅助小字（选择器/分组/署名） | 12px | `.pick-item .ds`、`.pick-wrap .grp` |
| 群摘要条 `.team-summary` | 0.9em（约 12.6px） | 居中弱文字 |

---

## 4. 间距与圆角

- 圆角变量 `--radius: 8px`；气泡 `.bubble` `10px`；`pre`/选择器/输入框 `6px`；小控件 `4px`。
- 常用间距：群时间线 `.team-row` 底部 `18px`；气泡 `padding: 10px 14px`、`margin: 6px 0`；成员栏 `padding: 8px 0`、`gap: 6px 10px`；提示条 `padding: 8px 12px`。
- 时间线宽度 `.team-timeline` `max-width: 900px` 居中；成员回复/运行气泡 `max-width: 85%`；用户气泡普通会话 `margin-left: 15%`，群聊右对齐 `margin-left: 0`。
- 阴影：`--shadow-xs/sm/md`（见 `style.css` 顶部），卡片用 xs、弹层用 md。

---

## 5. 组件规范（类名与 ui-spec 对齐）

类名沿用现有 kebab-case 与「基础类 + 状态/角色修饰类」组合，不新造命名体系。

### 5.1 群时间线（本轮核心）

- `.team-timeline` → 行 `.team-row`。
- 用户消息：`.team-row.team-user`（右对齐），气泡 `.bubble.user`。
- 成员回复：`.team-row.team-reply`，气泡 `.bubble.assistant`，署名 `.team-speaker`。
- 提示行（统一卡片，ADR 0125）：`.bubble.team-notice-bubble`，状态修饰 `.cancelled`（中性）/ `.failed`（错误色 `--err-bg`+`--err`）/ `.progress`（弱文字）；文字区 `.team-notice-text`；群顶停止取消仍照常写 notice。
- 运行中：`.team-run-row`，气泡 `.bubble.assistant`（`opacity: 0.92`），尾巴 `.team-run-tail` + `.cursor`（打字机），署名旁 `.badge.working`；思考文字 `.thinking`。
- 成员栏：`.team-head-members` / `.team-member` / `.team-dot`（`.run` 为进行中转圈）。
- 群摘要边界条：`.team-summary`（虚线 `--accent` 边框，居中弱文字，不替代旧气泡）。

**撤回相关视觉决策（本轮）**：
- **不再有「已撤回」样式**：`--` 以下三项为待移除的死样式/死文案，工程师实现时删除，ui-spec 不保留其用法：
  - `style.css` 的 `.team-withdrawn`（原 `opacity: 0.6; border-style: dashed;`）——删除；
  - `i18n.js` 的 `chat.teamWithdrawn`（en `Withdrawn` / zh `已撤回`）——删除；
  - `Chat.vue` 中两处 `v-if="row.withdrawn"` 的占位气泡分支——删除。
- 撤回后：用户行及其直接派生的 `reply`/`notice` 行从时间线消失；`teamRows` 对带 `withdrawn` 真值的异常/旧快照行做**防御过滤（直接不渲染）**，绝不退化成占位或空壳。
- 实时移除：SSE `team_message{id, deleted:true}` 到达后按 id 从 `rows` 与 `queue` 同步移除，界面立即且干净地收起该行（不复现、不留残框）。
- **不新增撤回按钮/入口、不新增弹窗、不改布局**；跑完的历史消息界面仍无撤回按钮（产品已接受，见方案 §5.2）。

### 5.2 通用组件（沿用，不改动）

- 按钮/输入框/选择器/开关/复选框/徽标/日期选择器/分页器：见 `style.css` 既有 `.btn*`/`input`/`select`/`.ui-select*`/`.toggle`/`.badge`/`.ui-date*`/`.pager*`。
- 弹窗 `.modal`（`.modal-head/.modal-body/.modal-foot`）、确认弹窗 `ConfirmDialog`、图标 `UiIcon`（内联 SVG，`UiIcon.vue`）。
- 图标规范：统一用项目自带 `UiIcon.vue` 的内联 SVG，`stroke="currentColor"` 继承文字色；**不联网下载、不外链图片、不新增图标库**。本轮无需新增图标。

---

## 6. 响应式规则

断点取自 `style.css` 现有 `@media`：

- `max-width: 760px`：`.chat` 变单列；`.sessions` 去右边框改底部分隔、`max-height: 260px`；`.drawer-toggle` 改到右下。
- `max-width: 640px`：`id-row` 等栅格单列化、末尾元素跨列；`.info-grid` 变 `max-content minmax(0,1fr)`；`.pick-field` 允许换行。
- 群时间线：用户/回复气泡 `max-width: 85%` 在窄屏下继续生效，避免溢出；成员栏 `.team-head-members` 始终 `flex-wrap`。
- 颜色模式另有 `@media (prefers-color-scheme: dark)` 与 `:root[data-theme="dark"]`，两套值保持一致。

---

## 7. 无障碍要求

- **对比度**：正文 `--text` 对 `--bg`、次要文字 `--muted` 对底色需满足 WCAG AA（浅色 `#71717a`/`#fafafa` ≈ 4.7:1；深色 `#8e95a2`/`#141518` ≈ 6:1）。语义色文字用对应 `*-bg` 底，避免仅靠颜色传达状态（取消/失败/进度同时有文案与徽标）。
- **键盘可达**：所有可交互元素原生 `button`/`input` 或用 `tabindex`；撤回、取消、成员胶囊均可 Tab 到达并 Enter/Space 触发；删除消息后焦点不要丢失到已移除节点，回落到时间线容器或输入框。
- **focus 样式**：`button:focus-visible`、`input/select/textarea:focus`、`.toggle:focus-visible` 等沿用现有双层 `box-shadow: 0 0 0 2px var(--background), 0 0 0 4px var(--ring)`（或边框+柔光），不用默认 outline；弹层触发器 `.ui-select-trigger/.ui-date-trigger:focus-visible` 已有高亮。
- **语义**：状态用文字+颜色双通道；群摘要/提示条用普通文本可被读屏朗读；移除动画不阻断读屏更新。

---

## 8. 动效约束

- 过渡时长统一 `0.12s–0.26s`；抽屉/侧栏用 `cubic-bezier(0.22, 1, 0.36, 1)`，常规 hover/颜色 `0.15s`。
- 既有关键帧：`ui-spin`（`1s`/成员点 `0.8s` 线性旋转）、`working`（`1.2s` 三点跳动）、`blink`（`1s steps(2)` 光标）、`changes-blink`（`0.6s×3`）。
- 消息撤回是**即时移除**：不加淡出/折叠动画残留占位；移除后布局自然收拢，不让用户误以为「还在」。
- 尊重 `prefers-reduced-motion: reduce`： reduced 模式下取消 `ui-spin`/`working`/`blink` 等循环动画，保留静态状态指示（圆点/文案）。

---

## 9. 本轮交付边界

- 新增文档：本文件 `docs/design/ui-spec.md`。
- 视觉素材：**无新增**。本轮为移除式改动，不新增 SVG/插画/图片，不下载任何素材；图标继续使用 `UiIcon.vue` 内联 SVG。
- 样式表改动：本轮**不新增样式**，仅由工程师在实现阶段删除死样式 `.team-withdrawn`（见 §5.1）；设计师不改前端源码。
- 不产出 `prototype.html`（无新增界面，PM D7 / 方案 §10.5）。
- 实现以 PM 方案 AC8/AC9 与前端测试 `frontend/tests/team.test.js` 为准。
