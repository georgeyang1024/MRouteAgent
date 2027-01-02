// 2026-12-31 UI 调整（ADR 0144/0146/0148/0149 修订）：
// ① 顶栏「智能体」排在「模型设置」前面；② 添加/编辑远程 Agent 弹窗图标在前、协议对齐、
// 表单错误文案齐全；③ 电脑令牌并入 API 接入后的文案；④ 使用说明卡片标准。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('top navigation places 智能体 immediately before 模型设置 (ADR 0144/0145 revision)', () => {
  const app = read('../src/App.vue')
  // 对话 / 接入* / 值守* / 记忆 / 统计 / 智能体 / 模型设置 / 系统设置
  const tabsLine = app.slice(app.indexOf('const tabs = computed'), app.indexOf('const views ='))
  assert.match(tabsLine, /\['chat',\s*\.\.\.\(apiOn\.value \? \['integrations'\] : \[\]\),\s*\.\.\.\(assistantOn\.value \? \['assistants'\] : \[\]\),\s*'memory', 'stats', 'agents', 'models', 'settings'\]\)/)
  const order = ['chat', 'integrations', 'assistants', 'memory', 'stats', 'agents', 'models', 'settings']
  const positions = order.map((k) => tabsLine.indexOf("'" + k + "'"))
  assert.ok(positions.every((p, i) => p > 0 && (i === 0 || p > positions[i - 1])), 'tabs appear in the expected order')
  assert.ok(tabsLine.indexOf("'agents', 'models'") > 0, 'agents is immediately before models')
  const i18n = read('../src/i18n.js')
  assert.match(i18n, /nav: \{ chat: '对话', agents: '智能体', integrations: '接入', assistants: '值守', memory: '记忆', stats: '统计', models: '模型设置', settings: '系统设置' \}/)
  assert.match(i18n, /nav: \{ chat: 'Chat', agents: 'Agents', integrations: 'Integrations', assistants: 'Sentinel', memory: 'Memory', stats: 'Stats', models: 'Model settings', settings: 'System settings' \}/)
})

test('remote agent dialog: icon before name, aligned protocol radios, no duplicate label, readable form errors', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  const filename = fileURLToPath(new URL('../src/components/RemoteAgentEditor.vue', import.meta.url))
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  assert.deepEqual(errors, [])
  compileScript(descriptor, { id: 'remote-editor-test' })
  const out = compileTemplate({ source: descriptor.template.content, filename, id: 'remote-editor-test' })
  assert.deepEqual(out.errors, [])

  // 首行：图标在前（72px 定宽列），名字在后；与 Agent 编辑弹窗首行同构
  const idRow = source.slice(source.indexOf('<div class="remote-id-row">'), source.indexOf('remoteAgent.displayName'))
  assert.ok(idRow.indexOf('remoteAgent.icon') > 0, 'icon field is inside the id row')
  assert.ok(idRow.indexOf('remoteAgent.name') > idRow.indexOf('remoteAgent.icon'), 'icon comes before name')
  assert.ok(idRow.indexOf('remote-icon-field') < idRow.indexOf('remote-name-field'))
  // 协议：独立的 .proto-options 单选组（不再嵌在 <label class="field"> 里），选项只写 1.0 / 0.3.0
  assert.match(source, /<div class="proto-options" role="radiogroup" :aria-label="t\('remoteAgent\.protocol'\)">/)
  assert.match(source, /<label class="proto-opt"><input v-model="form\.protocol" type="radio" value="1\.0" \/><span>1\.0<\/span><\/label>/)
  assert.match(source, /<label class="proto-opt"><input v-model="form\.protocol" type="radio" value="0\.3\.0" \/><span>0\.3\.0<\/span><\/label>/)
  assert.doesNotMatch(source, /t\('remoteAgent\.protocol'\) \}\} 1\.0/)
  assert.doesNotMatch(source, /<span class="row" style="gap: 14px">/)
  // 清除令牌复选框用 inline-flex 且不撑满宽度
  assert.match(source, /<label class="remote-clear-token"><input v-model="clearToken" type="checkbox" \/><span>\{\{ t\('remoteAgent\.tokenClear'\) \}\}<\/span><\/label>/)

  // CSS：radio/checkbox 不被 width:100% 撑开；标签与提示/错误文字在 .agent-dialog .field 里保持本来的字号与颜色
  const style = read('../src/style.css')
  assert.match(style, /\.agent-dialog select, \.agent-dialog input:not\(\[type=radio\]\):not\(\[type=checkbox\]\), \.agent-dialog textarea \{ width: 100%; \}/)
  assert.match(style, /\.agent-dialog input\[type=radio\], \.agent-dialog input\[type=checkbox\] \{ width: auto; flex: none; margin: 0; \}/)
  assert.match(style, /\.remote-id-row \{ display: grid; grid-template-columns: 72px minmax\(0, 1fr\); gap: 10px; align-items: start; \}/)
  assert.match(style, /\.agent-dialog \.proto-options \{ display: flex; align-items: center; gap: 18px; min-height: 32px; flex-wrap: wrap; \}/)
  assert.match(style, /\.agent-dialog \.proto-opt \{ display: inline-flex; flex-direction: row; align-items: center; gap: 6px; margin: 0; font-size: 13px;/)
  assert.match(style, /\.agent-dialog \.field > \.field-label \{[^}]*font-size: 12\.5px; font-weight: 500; margin-bottom: 0; color: var\(--muted\); \}/)
  assert.match(style, /\.agent-dialog \.field > span\.hint \{ color: var\(--muted\); \}/)
  assert.match(style, /\.agent-dialog \.field > span\.error-text \{ color: var\(--err\); \}/)

  // i18n：remoteAgents.js 会返回的全部原因码在中英都有文案（不出现原始 key）
  const i18n = read('../src/i18n.js')
  for (const [needleZh, needleEn] of [
    ["empty: '必填'", "empty: 'Required'"],
    ["chars: '地址不能包含空白", "chars: 'The URL must not contain spaces"],
    ["fragment: '地址不能包含 #'", "fragment: 'The URL must not contain #'"],
    ["query: '地址不能包含 ?'", "query: 'The URL must not contain ?'"],
    ["scheme: '地址必须以 http:// 或 https:// 开头'", "scheme: 'The URL must start with http:// or https://'"],
    ["credentials: '地址不能包含账号密码（user@）'", "credentials: 'The URL must not contain credentials (user@)'"],
    ["host: '地址的主机或端口不合法'", "host: 'The URL has an invalid host or port'"],
  ]) {
    assert.ok(i18n.includes(needleZh), `zh missing: ${needleZh}`)
    assert.ok(i18n.includes(needleEn), `en missing: ${needleEn}`)
  }
})

test('computer access folded into API access: no computer-only copy, prep uses API access token', () => {
  const i18n = read('../src/i18n.js')
  assert.doesNotMatch(i18n, /电脑专用|computer-only|computer only/i)
  assert.match(i18n, /prepStep2: '在访问令牌里只勾「API 接入」、不勾「界面操作」创建一个令牌/)
  assert.match(i18n, /tokenApi: 'API 接入', tokenOther: '其它权限'/)
  assert.match(i18n, /tokenApi: 'API access', tokenOther: 'Other permissions'/)
  assert.match(i18n, /只勾「API 接入」（不勾界面操作）的令牌是纯接口令牌/)
  assert.ok(i18n.includes('A token with only "API access" ticked (Panel off) is an API-only token'))
  assert.ok(i18n.includes('只勾「API 接入」（不勾界面操作）的令牌是纯接口令牌'))
  const computers = read('../src/views/ComputersSettings.vue')
  assert.match(computers, /computers\.tokenApi/)
  assert.doesNotMatch(computers, /computers\.tokenComputer\b/)
})

test('using-guide card standard is documented and shared (usage-card) across token and computer cards', () => {
  const style = read('../src/style.css')
  const computers = read('../src/views/ComputersSettings.vue')
  const system = read('../src/views/SystemSettings.vue')
  // 标准类：details.usage-card 默认收起，summary 文件夹图标 + 标题 + 箭头，body 有边框分隔
  assert.match(style, /\.usage-card \{ margin-top: 14px; border: 1px solid var\(--border\); border-radius: var\(--comp-panel-radius, 10px\); background: var\(--card\); overflow: hidden; \}/)
  assert.match(style, /\.usage-card-chev \{[\s\S]*?transform: rotate\(45deg\);[\s\S]*?\}/)
  assert.match(style, /\.usage-card\[open\] \.usage-card-chev \{ transform: rotate\(-135deg\); \}/)
  for (const src of [computers, system]) {
    assert.match(src, /<details class="usage-card/)
    assert.match(src, /class="usage-card-chev"/)
    assert.match(src, /class="usage-card-body"/)
    assert.match(src, /<UiIcon name="folder" :size="15" \/>/)
  }
  assert.doesNotMatch(computers, /prepOpen/)
})
