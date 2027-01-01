// 票 12（部分）：令牌勾选、对外地址验证、接入设置退役键与登录 403（ADR 0144/0145/0146）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('SystemSettings token card uses panel/api flags and drops external/webhook', () => {
  const src = read('../src/views/SystemSettings.vue')
  assert.match(src, /<div v-if="tokens\.length" class="table-wrap">[\s\S]*?<table/)
  assert.match(src, /<\/table>\s*<\/div>/)
  assert.match(src, /newTokenPanel/)
  assert.match(src, /newTokenApi/)
  assert.doesNotMatch(src, /newTokenExternal|newTokenWebhook|tokenExternal|tokenWebhook/)
  assert.doesNotMatch(src, /tok\.external|tok\.webhook/)
  assert.match(src, /setFlag\(tok, 'panel'/)
  assert.match(src, /setFlag\(tok, 'api'/)
  assert.match(src, /panel: false, admin: false/)
  assert.match(src, /admin: true, panel: true, terminal: true/)
  assert.match(src, /:disabled="!tok\.panel \|\| lastAdmin\(tok\)"/)
  assert.match(src, /panelOffConfirm/)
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
  assert.match(text, /tokenComputerOnlyHint: '电脑专用令牌只能调 \/api\/computer\/\*（不能登录\/写面板、\/mcp、终端、API 接入、webhook）/)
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
