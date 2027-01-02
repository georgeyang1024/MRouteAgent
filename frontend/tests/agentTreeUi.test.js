// 票 08/12 前端：层级下拉组件、@ 补全面包屑与辅助/远程标记、Agent 设置页
// 「辅助」标记、新建对话对话框布局（§8.4）、输入区按钮行不换行（§8.5）、
// i18n 新 key 成对与中文文案无「主 agent」。
// 无 DOM 测试环境：SFC 用 @vue/compiler-sfc 编译断言 + 源码结构/CSS 断言。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('AgentTreeSelect.vue compiles and implements the treebox a11y and search contract', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  const filename = fileURLToPath(new URL('../src/components/AgentTreeSelect.vue', import.meta.url))
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  assert.deepEqual(errors, [])
  compileScript(descriptor, { id: 'agent-tree-select-test' })
  const out = compileTemplate({ source: descriptor.template.content, filename, id: 'agent-tree-select-test' })
  assert.deepEqual(out.errors, [])

  // 触发器：沿用 .ui-select-trigger，带 aria-haspopup="treebox" 与 aria-expanded
  assert.match(source, /class="ui-select-trigger ag-tree-trigger"/)
  assert.match(source, /aria-haspopup="treebox"/)
  assert.match(source, /:aria-expanded="open"/)
  // internal 辅助标签与远程紧凑徽标
  assert.match(source, /selected\.internal[\s\S]*?agentAux/)
  assert.match(source, /selected\.remote[\s\S]*?chat\.remoteBadge/)
  // 弹层 fixed 定位按触发器位置计算，宽 max(触发器, 280) 上限 420，高上限 400
  assert.match(source, /class="ui-popover ag-tree-pop"/)
  assert.match(source, /Math\.min\(420, Math\.max\(r\.width, 280\)/)
  assert.match(source, /const maxH = 400/)
  assert.match(source, /position: 'fixed'/)
  // 搜索框：sticky 顶部、role="searchbox"、打开自动聚焦、× 清空、即时过滤（无防抖）
  assert.match(source, /role="searchbox"/)
  assert.match(source, /v-model="query"/)
  assert.match(source, /searchEl\.value\?\.focus\(\)/)
  assert.match(source, /ag-tree-clear/)
  // 树形列表：role=tree/treeitem、aria-level/aria-expanded/aria-selected、高亮、面包屑
  assert.match(source, /role="tree"/)
  assert.match(source, /role="treeitem"/)
  assert.match(source, /:aria-level="row\.depth \+ 1"/)
  assert.match(source, /:aria-expanded="row\.hasChildren \? row\.expanded : undefined"/)
  assert.match(source, /:aria-selected="row\.key === selectedKey"/)
  assert.match(source, /<mark v-if="seg\.hit" class="ag-hit">/)
  assert.match(source, /class="ag-crumb"/)
  assert.match(source, /ag-tree-empty[\s\S]*?agentTreeEmpty/)
  assert.match(source, /UiIcon[^>]*name="check"/)
  // 默认收起 + 共享展开集 + 打开自动展开选中祖先 + 滚入视野
  assert.match(source, /visibleRows\(tree\.value, expandedKeys\)/)
  assert.match(source, /expandAncestors\(tree\.value, selectedKey\.value, expandedKeys\)/)
  assert.match(source, /scrollIntoView\(\{ block: 'nearest' \}\)/)
  // 键盘：Esc/↑/↓/←/→/Enter 与关闭态 ↓/Enter/Space 开弹层
  assert.match(source, /if \(e\.key === 'Escape'\)/)
  assert.match(source, /e\.key === 'ArrowLeft'/)
  assert.match(source, /e\.key === 'ArrowRight'/)
  assert.match(source, /e\.key === 'Enter'/)
  assert.match(source, /\['ArrowDown', 'ArrowUp', 'Enter', ' '\]\.includes\(e\.key\)/)
  // 点击外部关闭
  assert.match(source, /document\.addEventListener\('mousedown', onDocDown, true\)/)
})

test('agent tree CSS: variables, row height, highlight, crumb and dark/light variables (no raw hex)', () => {
  const css = read('../src/agents.css')
  assert.match(css, /--ag-indent: 18px/)
  assert.match(css, /--ag-tree-row-h: 32px/)
  assert.match(css, /--ag-tree-max-h: 320px/)
  assert.match(css, /\.ag-tree-pop \{[^}]*display: flex; flex-direction: column; overflow: hidden/)
  assert.match(css, /\.ag-tree-search-row \{[^}]*height: 40px/)
  assert.match(css, /\.ag-tree-search-row \{[^}]*position: sticky; top: 0/)
  assert.match(css, /\.ag-tree-row \{[^}]*height: var\(--ag-tree-row-h\)/)
  assert.match(css, /\.ag-tree-row:hover, \.ag-tree-row\.cur \{ background: var\(--secondary\)/)
  assert.match(css, /\.ag-tree-row\.selected \{ font-weight: 600/)
  assert.match(css, /\.ag-hit \{ background: var\(--info-bg\); color: var\(--info\)/)
  assert.match(css, /\.ag-crumb \{ color: var\(--muted\)/)
  // 新加的类只用变量，不写裸十六进制（预览层图片白底是既有例外）
  const start = css.indexOf('/* —— 可搜索的层级下拉')
  assert.ok(start > 0)
  assert.doesNotMatch(css.slice(start), /#[0-9a-fA-F]{3,8}\b/)
})

test('Chat.vue compiles and wires AgentTreeSelect into the new-chat dialog and session settings', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  for (const file of ['../src/views/Chat.vue', '../src/views/IntegrationSettings.vue', '../src/views/AssistantSettings.vue', '../src/views/AgentSettings.vue']) {
    const filename = fileURLToPath(new URL(file, import.meta.url))
    const source = readFileSync(filename, 'utf8')
    const { descriptor, errors } = parse(source, { filename })
    assert.deepEqual(errors, [], `${file} parses`)
    compileScript(descriptor, { id: 'fe-08-12-test' })
    const out = compileTemplate({ source: descriptor.template.content, filename, id: 'fe-08-12-test' })
    assert.deepEqual(out.errors, [], `${file} template compiles`)
  }
  const chat = read('../src/views/Chat.vue')
  assert.match(chat, /import AgentTreeSelect from '\.\.\/components\/AgentTreeSelect\.vue'/)
  assert.match(chat, /import \{ agentModelDisplay, flatAgents \} from '\.\.\/agentTree'/)
  // 新建对话 Agent 格：层级下拉，选项来自树先序平铺
  assert.match(chat, /<AgentTreeSelect[\s\S]*?v-model="form\.agent"[\s\S]*?:options="dialogAgentOptions"/)
  assert.match(chat, /\.\.\.flatAgents\(agentCandidates\.value\)\.map/)
  // 会话设置 Agent 行
  assert.match(chat, /<AgentTreeSelect :model-value="session\.agent \|\| MAIN_AGENT_NAME" :options="agentOptions" @change="tuneAgent" \/>/)
  assert.doesNotMatch(chat, /<select v-model="form\.agent"/)
  assert.doesNotMatch(chat, /<select :value="session\.agent \|\| MAIN_AGENT_NAME"/)
  // 接入/值守设置页也换成层级下拉
  for (const rel of ['../src/views/IntegrationSettings.vue', '../src/views/AssistantSettings.vue']) {
    const src = read(rel)
    assert.match(src, /import AgentTreeSelect from '\.\.\/components\/AgentTreeSelect\.vue'/)
    assert.match(src, /<AgentTreeSelect v-model="form\.agent" :options="agentOptions"/)
    assert.doesNotMatch(src, /<select v-model="form\.agent"/)
  }
})

test('new-conversation dialog layout (§8.4): independent title row, agent+model grid, two-column switches, fold, footer', () => {
  const chat = read('../src/views/Chat.vue')
  const css = read('../src/agents.css')
  const start = chat.indexOf('v-if="creating && !browsing"')
  const block = chat.slice(start, chat.indexOf('<div v-if="createBlock"', start))
  // 1. 标题独立一行（不再与取消按钮同行），正文区可滚动兜底，页脚在底部
  assert.match(block, /<form class="modal ag-newchat" @submit\.prevent="createSession">[\s\S]*?<h2>＋ \{\{ t\('chat\.newTitle'\) \}\}<\/h2>[\s\S]*?<div class="ag-newchat-body">/)
  assert.doesNotMatch(block.slice(0, block.indexOf('<h2>')), /common\.cancel/)
  assert.match(block, /<div class="modal-foot ag-newchat-foot">/)
  // 页脚：左侧错误 + spacer + 取消 + 创建
  const foot = block.slice(block.indexOf('ag-newchat-foot'))
  assert.match(foot, /v-if="formError" class="error-text small ag-newchat-foot-err"/)
  assert.match(foot, /<span class="spacer"><\/span>\s*<button type="button" class="ghost" @click="creating = false">\{\{ t\('common\.cancel'\) \}\}<\/button>/)
  assert.match(foot, /<button type="submit" :disabled="!form\.cwd\.trim\(\)">\{\{ t\('chat\.newCreate'\) \}\}<\/button>/)
  // 2-3. 工作目录行 + 标题字段
  assert.match(block, /class="row ag-newchat-cwd"/)
  assert.match(block, /<span>\{\{ t\('chat\.newCwd'\) \}\}<\/span>/)
  assert.match(block, /<span>\{\{ t\('chat\.infoName'\) \}\}<\/span>/)
  // 4. Agent 与模型并排 grid：左 AgentTreeSelect + 错误行；右模型禁用量/远程只读 + hint
  assert.match(block, /<div class="ag-newchat-grid">/)
  assert.match(block, /class="field ag-newchat-agent"/)
  assert.match(block, /<p v-if="dialogAgentError" class="error-text small ag-newchat-err"/)
  assert.match(block, /class="field ag-newchat-model"/)
  assert.match(block, /<template v-if="useDialogAgent && dialogAgentRemote">[\s\S]*?UiSelect[\s\S]*?disabled[\s\S]*?chat\.remoteModelHint/)
  assert.match(block, /<template v-else-if="useDialogAgent">[\s\S]*?dialogAgentModel[\s\S]*?chat\.agentModelHint/)
  assert.match(chat, /agentModelDisplay\(dialogAgentOption\.value && dialogAgentOption\.value\.model/)
  // 5-6. 限额行、跟随默认、预设、三列开关、vision notes
  assert.match(block, /class="row limits-row"/)
  assert.match(block, /class="new-switch-grid"/)
  // 2026-12-31: 开关恢复两列多行（不再一行三个）
  const baseCss = read('../src/style.css')
  assert.match(baseCss, /\.new-switch-grid \{ display: grid; grid-template-columns: repeat\(2, auto\); justify-content: center; column-gap: 14px; \}/)
  assert.doesNotMatch(css, /\.ag-newchat \.new-switch-grid \{[^}]*repeat\(3/)
  assert.match(block, /form\.switches\.vision[\s\S]*?vision-notes/)
  // 7. Agent 完整配置折叠成一行 details，远程不出现
  assert.match(block, /<details v-else-if="dialogAgentFoldCount" class="agent-fold ag-newchat-fold">[\s\S]*?chat\.agentConfigFold[\s\S]*?<AgentConfigCard/)
  // 非 Agent 模式才显示开关和限额
  assert.match(block, /<template v-if="useDialogAgent">/)
  assert.match(block, /<template v-else>[\s\S]*?class="row limits-row"/)

  // 布局常量与响应式（720 高视口 = 672px 内，内容约 540px；只在展开配置时正文区滚动）
  assert.match(css, /\.modal\.ag-newchat \{[^}]*max-width: 600px[^}]*padding: 20px 22px[^}]*display: flex; flex-direction: column; max-height: calc\(100vh - 48px\); overflow: hidden;/)
  assert.match(css, /\.ag-newchat h2 \{[^}]*font-size: 18px[^}]*margin: 0 0 10px/)
  assert.match(css, /\.ag-newchat-body \{[^}]*flex: 1 1 auto; min-height: 0; overflow-y: auto/)
  assert.match(css, /\.ag-newchat-grid \{[^}]*grid-template-columns: minmax\(0, 1fr\) minmax\(0, 2fr\); gap: 12px/)
  assert.match(css, /\.ag-newchat-foot \{[^}]*flex: none; margin-top: 12px; padding-top: 10px; border-top: 1px solid var\(--border\)/)
  assert.match(css, /\.ag-newchat-foot-err \{[^}]*overflow: hidden; text-overflow: ellipsis; white-space: nowrap/)
  assert.match(css, /@media \(max-width: 640px\) \{[\s\S]*?\.modal\.ag-newchat \{ max-height: calc\(100vh - 24px\); \}[\s\S]*?\.ag-newchat-grid \{ grid-template-columns: 1fr; \}[\s\S]*?\.ag-newchat \.new-switch-grid \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); justify-content: stretch; \}/)
  // 720px 视口高度预算（UI 规范 §8.4）：标题/目录/标题/Agent+模型/限额/预设/两列六行开关/配置/页脚 + 间距 ≈ 626 ≤ 672
  const budget = { title: 34, cwd: 50, name: 50, agentModel: 58, limits: 100, presets: 26, switches: 168, fold: 32, foot: 48, gaps: 60 }
  const total = Object.values(budget).reduce((a, b) => a + b, 0)
  assert.ok(total <= 720 - 48, `new-chat dialog budget ${total}px fits 672px at 720-high viewport`)
})

test('new-switch-grid base CSS: two columns multi-row (restored 2026-12-31), wide spans all columns', () => {
  const style = read('../src/style.css')
  assert.match(style, /\.new-switch-grid \{ display: grid; grid-template-columns: repeat\(2, auto\); justify-content: center; column-gap: 14px; \}/)
  assert.match(style, /\.new-switch-grid \.switch-row \{ padding: 6px 0; align-items: center; \}/)
  assert.match(style, /\.new-switch-grid \.switch-row > span \{ display: inline; line-height: 1\.4; \}/)
  assert.match(style, /\.new-switch-grid \.switch-row\.wide \{ grid-column: 1 \/ -1; \}/)
  assert.doesNotMatch(style, /\.new-switch-grid \{[^}]*repeat\(3/)
  // 会话设置弹窗的开关仍是 2 列
  assert.match(style, /\.tune-switch-grid \{ display: grid; grid-template-columns: repeat\(2, minmax\(0, 1fr\)\)/)
})

test('composer-row (§8.5): no wrap, priority flex rules, ≤420px compact ctx and hidden cache-hit', () => {
  const style = read('../src/style.css')
  const agents = read('../src/agents.css')
  const chat = read('../src/views/Chat.vue')
  assert.match(style, /\.composer-row \{ display: flex; gap: 8px; align-items: center; flex-wrap: nowrap; overflow-x: auto; \}/)
  assert.match(style, /\.composer-row > button \{ flex: none; white-space: nowrap; \}/)
  // 说明性文字先截断：模型标签 + 缓存命中率
  assert.match(style, /\.model-pick \.small \{ flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; \}/)
  assert.match(style, /\.cache-hit \{ flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;/)
  // 上下文块 0 1 150、Agent 胶囊 0 1 auto min 48、模型 1 1 72 min 72、＋ 不缩
  assert.match(style, /\.composer \.ctx \{ min-width: 0; max-width: 220px; flex: 0 1 150px; text-align: left; \}/)
  assert.match(style, /\.composer \.agent-slot \{ flex: 0 1 auto; min-width: 48px; \}/)
  assert.match(style, /\.composer \.model-pick \{ flex: 1 1 72px; min-width: 72px; \}/)
  assert.match(style, /\.plus \{ position: relative; flex: none; \}/)
  // ≤420px：隐藏缓存命中率与上下文文字行，保留 .ctx 进度条收成约 56px；title 仍带完整用量
  assert.match(agents, /@media \(max-width: 420px\) \{[\s\S]*?\.composer \.cache-hit \{ display: none; \}[\s\S]*?\.composer \.ctx \{ flex: 0 0 56px; max-width: 56px; min-width: 0; \}[\s\S]*?\.composer \.ctx > \.small \{ display: none; \}/)
  assert.match(chat, /<div v-if="context && !sessionRemote" class="ctx" :title="contextTitle">/)
  assert.match(chat, /const contextTitle = computed\(\(\) => \(context\.value[\s\S]*?fmtContext\(context\.value\.tokens, context\.value\.window\)/)
  // 远程会话收口不回归（票 15）
  assert.match(chat, /<span v-if="!sessionRemote" class="cache-hit small muted"/)
  assert.match(chat, /<div v-if="context && !sessionRemote" class="ctx"/)
})

test('@ completion and chip popup show breadcrumb, aux tag and remote badge (§8.2 / §12.4)', () => {
  const chat = read('../src/views/Chat.vue')
  const start = chat.indexOf('v-if="agentOpen" ref="agentMenuEl"')
  const popup = chat.slice(start, chat.indexOf('v-if="voice.phase"', start))
  assert.match(popup, /<span v-if="a\.crumb" class="ag-crumb">\{\{ a\.crumb \}\} › <\/span>/)
  assert.match(popup, /<span v-if="a\.internal" class="src-tag ag-aux-tag">\{\{ t\('chat\.agentAux'\) \}\}<\/span>/)
  assert.match(popup, /<span v-if="a\.remote" class="a2a-tag" :title="a\.remoteUrl \? t\('remoteAgent\.badgeTitle', \{ url: a\.remoteUrl \}\) : ''">\{\{ remoteBadge\(a\.remoteProtocol\) \}\}<\/span>/)
  // 仍然是平铺命中列表（不画树），描述行保留
  assert.doesNotMatch(popup, /role="tree"/)
  assert.match(popup, /agentListModel\(a\)/)
  // 胶囊弹层同样带面包屑/辅助标记
  const chip = chat.slice(chat.indexOf('v-if="agentMenu"'), chat.indexOf('<!-- 用 div 不用 label', chat.indexOf('v-if="agentMenu"')))
  assert.match(chip, /a\.crumb[\s\S]*?a\.internal[\s\S]*?chat\.agentAux/)
})

test('AgentSettings shows the aux tag on internal agents in list and detail without touching remote rows', () => {
  const src = read('../src/views/AgentSettings.vue')
  assert.match(src, /const detailInternal = computed\(\(\) => !!\(detail\.value\?\.internal \?\? detail\.value\?\.brief\?\.internal\)\)/)
  assert.match(src, /<span v-if="detailInternal" class="src-tag" :title="t\('agentSettings\.internalHint'\)">\{\{ t\('agentSettings\.internal'\) \}\}<\/span>/)
  assert.match(src, /<span v-if="row\.internal" class="src-tag"[^>]*:title="t\('agentSettings\.internalHint'\)">\{\{ t\('agentSettings\.internal'\) \}\}<\/span>/)
  // 远程行已有徽标/遮蔽不回归
  assert.match(src, /remoteBadge\(row\.remote\?\.protocol \|\| row\.protocol\)/)
  assert.match(src, /row\.shadowed/)
  assert.match(src, /agent-issues/)
})

test('i18n: new agent-tree keys exist in both languages and Chinese UI has no 主 agent', () => {
  const text = read('../src/i18n.js')
  for (const key of ['agentAux', 'agentSearchPlaceholder', 'agentSearchClear', 'agentTreeEmpty',
    'agentConfigFold', 'agentModelHint', 'agentModelFollowSystem']) {
    const hits = text.split(key + ':').length - 1
    assert.ok(hits === 2, `${key} should exist in en and zh (found ${hits})`)
  }
  for (const key of ['internal', 'internalHint']) {
    const hits = text.split(key + ':').length - 1
    assert.ok(hits >= 2, `agentSettings.${key} should exist in en and zh (found ${hits})`)
  }
  assert.match(text, /agentAux: '辅助'/)
  assert.match(text, /agentTreeEmpty: '没有匹配的 Agent'/)
  assert.match(text, /agentConfigFold: '查看 Agent 配置（\{n\} 项）'/)
  assert.match(text, /agentModelHint: '模型由 Agent 定义'/)
  assert.match(text, /agentModelFollowSystem: '跟随系统默认'/)
  assert.match(text, /agentSearchPlaceholder: '搜索 Agent（名字或描述）'/)
  assert.match(text, /internal: '辅助'/)
  assert.doesNotMatch(text, /主\s*[Aa]gent/)
})
