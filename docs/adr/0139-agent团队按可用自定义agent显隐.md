# 「agent团队」只在有可用自定义 agent 时出现在新建对话下拉

日期：2026-12-27 · 状态：已定 · 承接 ADR 0116、ADR 0121

## 背景与待决问题

老板 2026-12-27 消息第 3 项：如果系统和项目都没有自定义 agent，创建和设置对话时不要出现「agent团队」（有通用 agent 和其它 agent 时，才能显示 agent 团队）。

现状（已核对源码）：

- `frontend/src/team.js:20-27` 的 `teamOptions(options, label)` **无条件**把 `{ name: '__team__', label: '👥 agent团队', … }` 放在下拉首项；它只被 `Chat.vue:844` 的 `dialogAgentOptions` 使用，即新建对话弹窗的原生 `<select>`（`Chat.vue:3509-3510`，选项只显示 `{{ a.icon }} {{ a.label }}`）。
- 设置对话弹窗的下拉（`Chat.vue:3791-3796`）用 `agentOptions`，本来就没有 agent团队；agent 胶囊弹层与 `@` 补全同样不含该项。**「设置对话时不要出现」现状已满足**。
- 判定数据现成：`loadAgents(cwd)`（`Chat.vue:852-866`）调 `GET /agents?cwd=…`，返回 `items` 里每条有 `ok`（坏 YAML 为 `false` 并带 `errors`）；后端建群（`api.py:933-938`）拉成员用 `agents.available(cwd)`（`agents.py:272-275`，只取 `ok` 的）。
- 现状问题：`loadAgents` 失败时 `catch { agentCandidates.value = [] }`、不区分「成功返回空」与「请求失败」，也没有请求序号；`Chat.vue:404-410` 切 cwd 时不清旧候选；原生 `<select>` 在 `v-model` 值不在选项里时显示空白，且提交仍会走 `isTeamChoice(form.agent)` → `team:true`。

## 决定

### 1. 判定口径（与建群完全同口径）

当前新建对话框所选工作目录下，`/agents?cwd=…` **成功返回**的 `items` 中**至少存在一条 `ok === true`** 的自定义 agent 才显示「👥 agent团队」。

- 通用 agent（前端合成的首项，`source: 'main'`）**不算**自定义 agent。
- 加载失败的坏 YAML（`ok === false`）**不计入**——建群用的 `agents.available(cwd)` 只取 `ok`，坏 YAML 进不了群；坏 YAML 候选仍按现状列在下拉里（原生 option，不额外标红）。
- 同名被项目覆盖（shadowed）等清单语义沿用 `agents.list_agents`，不改。

### 2. 纯函数与签名（`frontend/src/team.js`）

- 新增 `hasUsableAgent(items)`：入参是 `/agents` 返回的原始 `items`，返回 `(items || []).some(a => a && a.ok === true)`。
- `teamOptions(options, label, showTeam = true)`：第三参缺省 `true`（保持旧调用与既有测试兼容）；`showTeam` 为真时首项插 `__team__` 项，为假时不插、其余原样。
- 判定与拼装都是纯函数，`node --test` 直接覆盖；不新增后端接口、不新增数据面、不新增 i18n 键。

### 3. `Chat.vue` 的加载态、竞态与重置

- 新建对话弹窗用一份加载状态 `agentLoad = { seq, cwd, status: 'loading' | 'ready' | 'error' }`：
  - `loadAgents(cwd)` 每次调用自增 `seq` 并记下 `cwd`；响应回来（成功或失败）时若 `seq` 不是最新或 `cwd` 不是当前 `form.cwd`，**丢弃**（A→B 切目录时 A 的慢响应不覆盖 B）；成功则写 `agentCandidates`、`status='ready'`；失败则清空 `agentCandidates`、`status='error'`。
  - 切 cwd 时立即设 `status='loading'` 并清空旧候选（旧目录的 agent 不可选），不闪现旧结果。
- **fail-open**：`showTeam = agentLoad.status !== 'ready' || hasUsableAgent(agentCandidates)`——加载中、失败都保持显示；**只有当前 cwd 成功返回且 0 条 `ok===true`** 才隐藏。
- **隐藏即重置**：`watch(showTeam)`，只要 `showTeam` 变为假且 `form.agent === TEAM_VALUE`，立即重置为 `MAIN_AGENT_NAME`（通用 agent）——覆盖切 cwd、首次加载完成、失败后重试成功三条路径。原生 `<select>` 不会出现空白选中，也不会在无可用自定义 agent 时仍按 `team:true` 提交。
- `teamPickHint`（`Chat.vue:3533`，`v-if="isTeamChoice(form.agent)"`）随重置自然消失。

### 4. 位置与边界（明确不做）

- 只影响**新建对话弹窗**的 agent 下拉。设置对话弹窗、agent 胶囊弹层、`@` 补全维持不含 agent团队（D11，满足「设置对话时不要出现」）。
- **不**把下拉升级为自定义菜单：仍是原生 `<select>`，选项只显示 `icon + label`。
- **不**改后端建群逻辑：不在后端拒绝无自定义 agent 的 `team:true` 请求（直接调接口仍可建出只有通用成员的群，与今天一致）。
- 不因「没有自定义 agent」隐藏坏 YAML 候选或改变 `agentOptions` 的其它内容；不新增设置项或开关。

### 5. 测试口径

- `frontend/tests/team.test.js`：既有 `teamOptions(agents, label)` 调用保持通过；新增 `showTeam=false` 不插项、`hasUsableAgent` 空列表 / 全 `ok:false` / 含 `ok:true` / 缺 `ok` 字段、坏数据不抛错。
- `Chat.vue` 侧验收以方案 §9 AC3-T1..T10 为准：无 `ok` 隐藏、有 `ok` 显示、加载/失败 fail-open、A→B 慢响应丢弃、首次加载窗口选中 `__team__` 后结果无 `ok` 被重置且不以 `team:true` 提交、失败重试成功同口径、切 cwd 出现/消失与重置、设置对话/胶囊/`@` 不含该项、原生 `<select>` 不变。

## 谁拍的板与依据

- 老板 2026-12-27 消息第 3 项原话（「如果系统和项目，都没有自定义 agent，创建和设置对话时，不要出现agent团队（有通用agent和其它agent时，才能显示agent团队）」）。
- 产品方案 `docs/pm/plan-MRouteAgent-queue-prompt-team.md` §4.1 P0-3、D10–D12、E13–E15/E21、AC3-T1..T10；`docs/pm/decision-log.md` §7.1 R8、§7.2 D10–D12、§7.3 U3/U4；UX 评审 `docs/ux/ux-review-MRouteAgent.md` P1-2/P1-3；调研 `docs/research/research-MRouteAgent-queue-prompt-team.md` §1.4。
- 2026-12-27 架构师访谈（Q7）定稿：`hasUsableAgent(items)` + `teamOptions(options, label, showTeam = true)` 签名、`agentLoad` 三态 + seq/cwd 防竞态、隐藏即重置走 `watch(showTeam)`。

## Considered Options

- **在后端拒绝无可用自定义 agent 的 `team:true` 请求**：老板说的是「创建和设置对话时不要出现选项」，是界面可见性；后端拦截会牵动接口契约、建群测试与直接调接口的既有行为。否决（维持现状）。
- **`/agents` 失败时按「没有自定义 agent」隐藏**：网络抖动或服务重启瞬间会让能力凭空消失，比多显示一个选项更糟。否决：fail-open。
- **坏 YAML 计入「有自定义 agent」**：界面上出现了 agent团队，建群却拉不到任何自定义成员（`agents.available` 只取 `ok`），与建群口径不一致。否决。
- **在 `Chat.vue` 里内联判断 `agentCandidates.value.some(a => a.ok)`**：判定散在组件里没法 `node --test` 单测，也容易与建群口径漂移。否决：纯函数放 `team.js`。
- **把 `showTeam` 作为 `teamOptions` 的必填参数**：所有现有调用与测试都要改，默认 `true` 更稳（旧调用语义不变）。否决必填。
- **设置对话弹窗也加 agent团队入口或显隐**：设置对话本就没有该选项，老板要的是「不要出现」；加进去反而扩大范围且要重新定义建群语义。否决。
- **顺手把新建对话下拉改成自定义菜单（带描述/错误态）**：换控件超出本轮范围（方案 §4.3 明确不做），还会与原型、既有样式脱节。否决。
- **切目录请求返回前先隐藏**：会闪现；加载中按 fail-open 显示，成功返回再按结果隐藏/显示。否决。

## Consequences

- 新建对话弹窗在无可用自定义 agent 的目录下不再出现「👥 agent团队」；有 ≥1 个 `ok` 自定义 agent 时照常首项显示。
- 原生 `<select>` 不再出现空白选中，`team:true` 只会在选项可见且被选中的情况下提交；`form.agent` 因隐藏被自动改回通用 agent。
- 加载中/失败短暂显示 agent团队，结果返回后不满足条件即隐藏并重置（若用户已选）；旧目录的慢响应不会覆盖新目录。
- 只改前端：`team.js`、`Chat.vue`（`agentLoad`、`loadAgents`、`dialogAgentOptions`、`watch`）与 `frontend/tests/team.test.js`；后端、接口、i18n 零改动；设置对话、胶囊、`@` 补全行为不变。
