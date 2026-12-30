// A2A 面板页的纯逻辑（票 10）：地址拼装、开关路由、预览页签与调用示例。
// 契约：docs/specs/0142-a2a-shared-files.md §5/§8.2，UI 规范 §3–§4。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  a2aBase, directoryUrl, cardUrl, endpointUrl, endpointFromCard,
  toggleBlocked, toggleWrite, publishedAgents, addressRows,
  previewTabs, previewQuery, exampleAgent, rpcExample, httpExample,
} from '../src/a2a.js'

const mainOn = { name: 'main', main: true, a2a: true, display_name: '通用 Agent', icon: '🤖', status: 'ok', problems: [], card_url: 'https://x.example/.well-known/agent-card.json' }
const pub = { name: 'translator', main: false, a2a: true, display_name: '翻译', icon: '🌐', status: 'ok', problems: [], card_url: 'https://x.example/a2a/agents/translator/.well-known/agent-card.json' }
const off = { name: 'helper', main: false, a2a: false, display_name: 'helper', status: 'ok', problems: [] }
const bad = { name: 'broken', main: false, a2a: true, status: 'error', problems: ['YAML 里 a2a 附近有错'] }

test('base: saved public url wins and trailing slashes are cut; without one the current origin is used', () => {
  assert.equal(a2aBase('https://a.example/', 'http://127.0.0.1:8730'), 'https://a.example')
  assert.equal(a2aBase('', 'http://127.0.0.1:8730'), 'http://127.0.0.1:8730')
  assert.equal(a2aBase(null, 'http://127.0.0.1:8730/'), 'http://127.0.0.1:8730')
})

test('directory, card and endpoint addresses follow ADR 0142/0145', () => {
  const base = 'https://x.example'
  assert.equal(directoryUrl(base), 'https://x.example/a2a/agents')
  assert.equal(cardUrl(base, 'main', true), 'https://x.example/.well-known/agent-card.json')
  assert.equal(cardUrl(base, 'translator', false), 'https://x.example/a2a/agents/translator/.well-known/agent-card.json')
  assert.equal(endpointUrl(base, 'translator'), 'https://x.example/a2a/agents/translator')
  assert.equal(endpointFromCard('https://x.example/a2a/agents/translator/.well-known/agent-card.json'), 'https://x.example/a2a/agents/translator')
  assert.equal(endpointFromCard('https://x.example/.well-known/agent-card.json'), 'https://x.example')
})

test('the switch of the general agent goes to the system setting, a custom agent writes its own YAML key', () => {
  assert.deepEqual(toggleWrite(mainOn, false), { path: '/settings', body: { a2a_main: false } })
  assert.deepEqual(toggleWrite(pub, true), { path: '/agents/system/translator', body: { a2a: true } })
  // 令牌名带空格等也不影响：路径段转义
  assert.deepEqual(toggleWrite({ ...off, name: 'a b/c' }, true), { path: '/agents/system/a%20b%2Fc', body: { a2a: true } })
})

test('toggle gating: broken definitions are off-limits, the general agent row needs an admin token', () => {
  assert.equal(toggleBlocked(bad, true), true)
  assert.equal(toggleBlocked({ ...mainOn, a2a: false }, false), true) // 非管理员不能拨通用 Agent
  assert.equal(toggleBlocked({ ...mainOn, a2a: false }, true), false)
  assert.equal(toggleBlocked(off, true), false)
  assert.equal(toggleBlocked({ ...off, problems: ['缩进错误'] }, true), true)
})

test('published agents list the general agent first and only published custom agents after it', () => {
  assert.deepEqual(publishedAgents([pub, mainOn, off, bad]).map((r) => r.name), ['main', 'translator'])
  assert.deepEqual(publishedAgents([off, bad]), [])
  assert.deepEqual(publishedAgents([off]).length, 0)
})

test('address rows: the directory is always there; card/endpoint rows only for published agents, endpoint is plain text', () => {
  const rows = addressRows([mainOn, pub, off], 'https://x.example')
  assert.deepEqual(rows.map((r) => r.key), ['directory', 'card', 'endpoint', 'card', 'endpoint'])
  assert.equal(rows[0].href, 'https://x.example/a2a/agents')
  assert.equal(rows[1].url, 'https://x.example/.well-known/agent-card.json')
  assert.equal(rows[2].href, null) // 接口地址不可点
  assert.equal(rows[2].url, 'https://x.example/a2a/agents/main')
  // 没有任何对外时只剩目录一行，页面据此显示「还没有 Agent 对外」
  assert.deepEqual(addressRows([off], 'https://x.example').length, 1)
})

test('preview tabs: the general agent first (even unpublished), then published sound custom agents', () => {
  const tabs = previewTabs([mainOn, pub, bad, off])
  assert.deepEqual(tabs.map((r) => r.agent), ['main', 'translator'])
  assert.equal(tabs[0].published, true)
  const hidden = previewTabs([{ name: 'main', main: true, a2a: false, status: 'ok', problems: [] }, bad])
  assert.equal(hidden.length, 1)
  assert.equal(hidden[0].published, false) // 未对外仍显示，走 ?agent=main
})

test('preview query: sessions by id, the general agent is pinned to ?agent=main', () => {
  assert.equal(previewQuery({ kind: 'session', id: 's1' }), 'session=s1')
  assert.equal(previewQuery({ kind: 'agent', agent: 'main' }), 'agent=main')
  assert.equal(previewQuery({ kind: 'agent', agent: 'translator' }), 'agent=translator')
  assert.equal(previewQuery({ kind: 'agent', agent: 'we:hook' }), 'agent=we%3Ahook')
})

test('call examples target the first published agent, else an <agent> placeholder', () => {
  assert.equal(exampleAgent([off, pub]), 'translator')
  assert.equal(exampleAgent([off]), '<agent>')
  assert.equal(exampleAgent([]), '<agent>')
  // 无对外时示例不再生成指向未对外 main 的具体地址（ui-spec §3.2）
  const args = { base: 'https://x.example', agent: exampleAgent([off]), token: '<token>', text: 'T', contextNote: 'C' }
  assert.match(rpcExample(args), /^POST https:\/\/x\.example\/a2a\/agents\/<agent>/)
  assert.doesNotMatch(rpcExample(args), /\/a2a\/agents\/main/)
})

test('both call examples carry the endpoint, token header, version header and fixed demo ids', () => {
  const args = { base: 'https://x.example', agent: 'translator', token: '<token>', text: 'T', contextNote: 'C' }
  const rpc = rpcExample(args)
  const http = httpExample(args)
  for (const s of [rpc, http]) {
    assert.match(s, /^POST https:\/\/x\.example\/a2a\/agents\/translator/)
    assert.match(s, /Authorization: Bearer <token>/)
    assert.match(s, /A2A-Version: 1\.0/)
    assert.match(s, /9f8c1b2a-3d4e-4f56-8a90-1b2c3d4e5f60/) // 示意 messageId 固定
  }
  assert.match(rpc, /"method": "message\/send"/)
  assert.match(rpc, /"jsonrpc": "2\.0"/)
  assert.match(http, /\/v1\/message:send/) // HTTP+JSON 绑定路径（票 02 挂载为准，集中一处）
  assert.match(http, /Content-Type: application\/json/)
})

test('the three A2A views/modal compile: script and template both parse (no router needed)', async () => {
  // 组件级测试的空档（无 vue 测试工具）：三个新 SFC 先过编译，路由由票 09 的骨架接。
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  const files = ['../src/views/A2aSettings.vue', '../src/views/A2aSessions.vue', '../src/components/A2aPromptPreview.vue']
  for (const file of files) {
    const { descriptor, errors } = parse(readFileSync(new URL(file, import.meta.url), 'utf8'), { filename: file })
    assert.deepEqual(errors, [])
    compileScript(descriptor, { id: 'test' })
    const tpl = compileTemplate({ source: descriptor.template.content, filename: file, id: 'test' })
    assert.deepEqual(tpl.errors, [])
  }
})

test('the A2A conversation viewer is strictly read-only: the agreed notice is shown and no write entry exists', () => {
  // spec §3.4 面板对 A2A 会话只读；文案按 decision-log 定稿（取消任务/删除会话去调用方或子智能体任务页）。
  const src = readFileSync(new URL('../src/views/A2aSessions.vue', import.meta.url), 'utf8')
  assert.match(src, /a2a\.viewerNotice/)
  assert.doesNotMatch(src, /api\.post\(|api\.del\(|api\.put\(/) // 本页不发任何写请求
  assert.match(src, /SessionViewer/) // 只读查看器与接入页同一个
})

test('the settings page wires each switch to its own endpoint via the shared helper', () => {
  const src = readFileSync(new URL('../src/views/A2aSettings.vue', import.meta.url), 'utf8')
  assert.match(src, /toggleWrite\(row, next\)/)
  assert.match(src, /api\.put\(path, body\)/)
  assert.match(src, /toggleBlocked\(row, permissions\.admin\)/) // 通用 Agent 行需管理员
  assert.match(src, /a2a\.toggleOnTitle/) // 开关的 aria/title 不缺
})

test('H1: the no-token notice branches on admin, and the general-agent row shows the admin-only hint inline', () => {
  const src = readFileSync(new URL('../src/views/A2aSettings.vue', import.meta.url), 'utf8')
  // 管理员：保留系统配置链接 + 说明；非管理员：纯文字（没有指向仅管理员可见的令牌卡的死链）
  const notice = src.slice(src.indexOf('class="ag-notice"'), src.indexOf('class="card"'))
  assert.match(notice, /v-if="permissions\.admin"[\s\S]*href="#\/settings\/system"[\s\S]*noticeTail/)
  assert.match(notice, /v-else[\s\S]*noticeAdminOnly/)
  assert.doesNotMatch(notice.replace(/v-if="permissions\.admin"[\s\S]*?<\/template>/, ''), /href="#\/settings\/system"/)
  // 通用 Agent 行对非管理员要有可见的行内提示，不只 title
  assert.match(src, /row\.main && !permissions\.admin[^>]*>\{\{ t\('a2a\.adminOnlyToggle'\) \}\}/)
})

test('M2: the four steps and both examples sit in a collapsed <details>, with <agent> placeholder when nothing is published', () => {
  const src = readFileSync(new URL('../src/views/A2aSettings.vue', import.meta.url), 'utf8')
  const fold = src.indexOf('<details class="ag-usage-fold">')
  const rpc = src.indexOf("t('a2a.exampleRpcTitle')")
  const close = src.indexOf('</details>', fold)
  assert.ok(fold > 0 && rpc > fold && rpc < close, 'steps and examples live inside the fold')
  assert.match(src, /<summary>\{\{ t\('a2a\.usageFold'\) \}\}<\/summary>/)
  assert.match(src, /v-if="!published\.length"[^>]*>[\s\S]*?a2a\.examplePlaceholderHint/)
  assert.match(src, /EXAMPLE_AGENT_PLACEHOLDER/)
  const css = readFileSync(new URL('../src/agents.css', import.meta.url), 'utf8')
  assert.match(css, /\.ag-usage-fold > summary/)
})
