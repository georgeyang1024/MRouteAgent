// 票 12（部分）：令牌勾选、对外地址验证、接入设置退役键与登录 403（ADR 0144/0145/0146）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('SystemSettings token card uses panel/api flags and drops external/webhook/computer', () => {
  const src = read('../src/views/SystemSettings.vue')
  assert.match(src, /<div v-if="tokens\.length" class="table-wrap">[\s\S]*?<table/)
  assert.match(src, /<\/table>\s*<\/div>/)
  assert.match(src, /newTokenPanel/)
  assert.match(src, /newTokenApi/)
  assert.doesNotMatch(src, /newTokenExternal|newTokenWebhook|tokenExternal|tokenWebhook/)
  assert.doesNotMatch(src, /tok\.external|tok\.webhook/)
  // 2026-12-31：电脑传输并入 API 接入，令牌表不再有「电脑」列与「电脑」勾选
  assert.doesNotMatch(src, /newTokenComputer|tokenComputer|tok\.computer|setFlag\(tok, 'computer'/)
  assert.match(src, /setFlag\(tok, 'panel'/)
  assert.match(src, /setFlag\(tok, 'api'/)
  assert.match(src, /panel: false, admin: false/)
  assert.match(src, /admin: true, panel: true, terminal: true/)
  assert.match(src, /:disabled="!tok\.panel \|\| lastAdmin\(tok\)"/)
  assert.match(src, /panelOffConfirm/)
})

test('access token card has a collapsed usage card「令牌功能说明」and the standard usage-card adopted', () => {
  const src = read('../src/views/SystemSettings.vue')
  // 默认收起的 details.usage-card，summary 文件夹图标 + 标题 + 箭头，正文列出四项权限
  const card = src.slice(src.indexOf('<details class="usage-card">'), src.indexOf('</details>', src.indexOf('<details class="usage-card">')))
  assert.match(card, /<summary>[\s\S]*?<UiIcon name="folder" :size="15" \/>[\s\S]*?settings\.tokenGuideTitle[\s\S]*?class="usage-card-chev"/)
  assert.doesNotMatch(card, /<details class="usage-card" open/)
  for (const key of ['tokenGuidePanel', 'tokenGuideAdmin', 'tokenGuideApi', 'tokenGuideTerminal', 'tokenGuideNote']) {
    assert.match(card, new RegExp('settings\\.' + key))
  }
  assert.match(card, /class="usage-card-body"/)
  // 电脑设置页的「远程电脑准备说明」改用同一套使用说明卡片标准
  const computers = read('../src/views/ComputersSettings.vue')
  assert.match(computers, /<details class="usage-card comp-prep">/)
  assert.match(computers, /class="usage-card-chev"/)
  assert.match(computers, /class="usage-card-body"/)
  assert.doesNotMatch(computers, /comp-prep-chev|comp-prep-body/)
  // 标准样式在 style.css：默认收起由 details 决定，箭头展开旋转，全部变量无裸十六进制
  const style = read('../src/style.css')
  assert.match(style, /\.usage-card \{ margin-top: 14px; border: 1px solid var\(--border\)/)
  assert.match(style, /\.usage-card > summary \{[^}]*display: flex; align-items: center; gap: 9px; padding: 12px 14px/)
  assert.match(style, /\.usage-card > summary::-webkit-details-marker \{ display: none; \}/)
  assert.match(style, /\.usage-card-chev \{[^}]*transform: rotate\(45deg\)/)
  assert.match(style, /\.usage-card\[open\] \.usage-card-chev \{ transform: rotate\(-135deg\); \}/)
  assert.match(style, /\.usage-card-body \{[^}]*border-top: 1px solid var\(--border\)/)
  const rules = style.slice(style.indexOf('.usage-card {'), style.indexOf('@media (prefers-reduced-motion: reduce) {\n  .usage-card'))
  assert.doesNotMatch(rules, /#[0-9a-fA-F]{3,8}\b/)
})

test('SystemSettings adds public address card, verify and shared upload limit; footer save omits unchanged keys', () => {
  const src = read('../src/views/SystemSettings.vue')
  assert.match(src, /api\.post\('\/settings\/public-url\/verify', \{ public_url: value \}\)/)
  assert.match(src, /settings\.publicUrlHint/)
  assert.match(src, /verifyResult\.url/)
  assert.match(src, /verifyReason\(verifyResult\.ping\)/)
  assert.match(src, /verifyReason_card_unsaved/)
  assert.match(src, /shared_upload_max_mb/)
  assert.match(src, /delete body\.public_url/)
  assert.match(src, /delete body\.shared_upload_max_mb/)
  assert.match(src, /key === 'public_url' \|\| key\.endsWith\('_api_key'\)/)
  assert.match(src, /verifying \? 'loader' : 'check'/)
})

test('IntegrationSettings removes the retired master switch and points at token API access', () => {
  const src = read('../src/views/IntegrationSettings.vue')
  assert.doesNotMatch(src, /integration_enabled/)
  assert.doesNotMatch(src, /integrationsOn/)
  assert.match(src, /integrations\.apiNotice/)
  assert.match(src, /href="#\/settings\/system"/)
})

test('api.js turns auth/check 403 into panel-only and App shows the agreed login text', () => {
  const api = read('../src/api.js')
  const app = read('../src/App.vue')
  assert.match(api, /res\.status === 403\) return 'panel-only'/)
  assert.match(api, /export const loginBlocked = ref\(false\)/)
  assert.match(api, /if \(result !== 'ok'\)[\s\S]*loginBlocked\.value = true/)
  assert.match(app, /loginBlocked/)
  assert.match(app, /login\.panelOnly/)
  assert.match(app, /loginError \|\| loginBlocked/)
})

test('i18n has the panel-only login text and every verify reason in both languages', () => {
  const text = read('../src/i18n.js')
  assert.match(text, /panelOnly: 'This token is for API access only/)
  assert.match(text, /panelOnly: '这个令牌只用于 API 接入/)
  // 2026-12-31: token guide card keys exist in both languages, old computer-only hint removed
  for (const key of ['tokenGuideTitle', 'tokenGuidePanel', 'tokenGuideAdmin', 'tokenGuideApi', 'tokenGuideTerminal', 'tokenGuideNote']) {
    const hits = text.split(key + ':').length - 1
    assert.equal(hits, 2, `${key} exists in en and zh`)
  }
  assert.match(text, /tokenGuideTitle: '令牌功能说明'/)
  assert.match(text, /tokenGuideTitle: 'What each token permission does'/)
  assert.match(text, /tokenApiHint: '这个令牌能不能用四个对外入口：接入 API、值守 webhook、A2A 与电脑传输/)
  assert.doesNotMatch(text, /tokenComputerOnlyHint|tokenComputerHint/)
  for (const key of ['idlePromptTitle', 'idlePromptHint', 'inputPromptTitle', 'inputPromptHint']) {
    const hits = text.split(key + ':').length - 1
    assert.ok(hits >= 2, `${key} exists in en and zh`)
  }
  for (const code of ['timeout', 'certificate', 'tls', 'dns', 'connect', 'not_http', 'redirect',
    'status', 'not_mrouteagent', 'other_instance', 'not_card', 'card_address', 'card_unsaved', 'other']) {
    const hits = text.split('verifyReason_' + code + ':').length - 1
    assert.ok(hits >= 2, `verifyReason_${code} in en and zh`)
  }
})

test('the changed SFCs compile (SystemSettings / IntegrationSettings / App)', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  for (const file of ['../src/views/SystemSettings.vue', '../src/views/IntegrationSettings.vue', '../src/App.vue']) {
    const filename = fileURLToPath(new URL(file, import.meta.url))
    const source = readFileSync(filename, 'utf8')
    const { descriptor, errors } = parse(source, { filename })
    assert.deepEqual(errors, [], `${file} parses`)
    compileScript(descriptor, { id: 'settings-test' })
    const out = compileTemplate({ source: descriptor.template.content, filename, id: 'settings-test' })
    assert.deepEqual(out.errors, [], `${file} template compiles`)
  }
})
