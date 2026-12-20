STATUS: DONE

设计师阶段：本需求为**移除式改动**（无新增界面/按钮/组件，PM D7 与方案 §5.2/§10.5 明确不产出 prototype.html），已完成界面设计规范，确认撤回相关的视觉决策与现有设计系统约定。

产物路径：
- `docs/design/ui-spec.md` — 设计原则；浅色/深色完整配色 HEX（对齐 `frontend/src/style.css` 的 CSS 变量）；字体与字号阶梯；间距/圆角/阴影；组件规范（含群时间线 `.team-row/.bubble/.team-notice-bubble/.team-run-row` 与本轮撤回决策）；响应式断点（760/640px、暗色两套）；无障碍（对比度、键盘、focus、语义）；动效约束。
- 视觉素材：**无新增**。本轮不新增 SVG/插画/图片，不下载素材；图标继续使用 `UiIcon.vue` 内联 SVG。

设计侧结论：
1. 撤回后彻底删行、不渲染占位：`teamRows` 对带 `withdrawn` 的异常/旧快照行做防御过滤；SSE `deleted` 事件按 id 从 rows/queue 即时移除，不加淡出/折叠残影。
2. 移除三处死样式/死文案：`.team-withdrawn`（style.css:1445）、`chat.teamWithdrawn`（i18n.js en:237 / zh:965）、`Chat.vue:3092/3148` 的「已撤回」占位分支——由工程师在实现阶段删除，设计师不改前端源码。
3. 不新增撤回按钮/入口、不改布局；跑完的历史消息界面仍无撤回按钮（产品已接受）。

本轮仅新增 `docs/design/ui-spec.md` 与本阶段记录，未改代码、未提交工作区既有改动。

@engineer 请接手
