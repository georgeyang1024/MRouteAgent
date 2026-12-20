STATUS: DONE

设计师阶段：按 ADR 0130、规格 0130（票 08 / AC13）、PM 方案与决策记录、`docs/pm/prototype.html` 四屏原型完成「多电脑」界面设计规范与产品可用样式 / 矢量素材。本轮为新增界面（电脑设置页、agent 运行电脑字段、团队执行电脑徽标、任务详情执行电脑与产物），非移除式改动。

产物路径：
- `docs/design/ui-spec.md` — 重写本轮规范：设计原则；浅色/深色完整配色 HEX（对齐 `frontend/src/style.css` 变量，含电脑状态→色映射与失败码映射）；字体与字号阶梯；间距/圆角/阴影；组件规范（电脑设置页列表/表单/测试/删除/准备说明、agent 运行电脑、团队徽标与失败 notice、任务详情事实表与产物卡片、令牌「电脑」列）；响应式断点（900/760/640px、暗色两套）；无障碍（实测对比度、键盘、focus、语义、状态不靠颜色单独传达）；动效约束；P0 交互视觉覆盖对照；与原型/上游的差异说明。
- `frontend/src/computers.css` — 产品实际使用的样式（本轮新增，全部 `comp-`/`pc-` 前缀，颜色仅引用现有 CSS 变量、自动适配深浅主题；不与 `style.css` 既有 `.tag/.switch/.dot` 冲突）。工程师在 `main.js` 的 `import './style.css'` 后加一行 `import './computers.css'`。
- `frontend/src/assets/computer-monitor.svg` — 电脑图标矢量素材（`currentColor`，零依赖、不外链）；应用内优先用 `UiIcon.vue` 已有 `name="monitor"` 内联 SVG，不用 emoji。

实现要点（交工程师）：
1. 类名与 `docs/design/ui-spec.md` §5 一致：电脑设置 `.comp-page/.comp-item/.comp-dot/.comp-badge/.comp-result/.comp-empty/.comp-switch/.comp-form/.comp-testbox/.comp-prep`；电脑徽标 `.pc-chip`(.offline/.missing)/`.pc-cell`；agent 行 `.pc-bind-row/.pc-warn`；任务详情 `.comp-facts/.comp-files/.comp-file/.comp-result-box/.comp-error-box`。复用既有 `.card/.badge/.field/.hint/.callout/.warn-line/.modal*/.subnav/.ui-select/.team-*`。
2. 响应式：≤900px 列表卡 4 列折叠为单列、表单 .row2 单列；沿用 ≤760/≤640px 既有断点；暗色两套变量值保持一致。
3. 图标：`<UiIcon name="monitor"/>`，SVG 零依赖；公网 `http://` 显示警告不阻断；令牌密码框留空/掩码不改；P1 后端置灰标「后续支持」；值守电脑行标钳制「值守不跨机」。

本轮未改 `docs/pm/`、`docs/adr/`、规格文档、业务代码与测试；未提交 git（保留工作区既有改动）。

@engineer 请接手
