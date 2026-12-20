// Switching an existing conversation's agent changes the system prompt and
// resets the upstream prompt cache: the panel must ask first (ADR 0116).
// There is no component test harness here, so the decision helper and the
// call-site wiring are checked at the seams this repo can test.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { MAIN_AGENT_NAME, agentSwitchNeedsConfirm } from '../src/agentComplete.js'

test('a real switch needs a warning, picking the agent already in use does not', () => {
  assert.equal(agentSwitchNeedsConfirm('', 'qa'), true) // main → an agent
  assert.equal(agentSwitchNeedsConfirm('qa', ''), true) // an agent → main
  assert.equal(agentSwitchNeedsConfirm('qa', 'engineer'), true)
  assert.equal(agentSwitchNeedsConfirm('qa', 'qa'), false)
  assert.equal(agentSwitchNeedsConfirm('', MAIN_AGENT_NAME), false)
  assert.equal(agentSwitchNeedsConfirm(undefined, ''), false)
})

test('both languages explain that the context and cache change', async () => {
  globalThis.localStorage = { getItem: () => 'zh', setItem() {}, removeItem() {} }
  globalThis.document = { documentElement: {}, createElement: () => ({}) } // vue's runtime-dom touches a template at import
  const { t, setLang } = await import('../src/i18n.js')
  setLang('zh')
  const zh = t('chat.agentSwitchWarnText', { from: '通用', to: '助手' })
  assert.match(zh, /上下文/)
  assert.match(zh, /缓存/)
  assert.match(zh, /通用.*助手/)
  setLang('en')
  const en = t('chat.agentSwitchWarnText', { from: 'General', to: 'Assistant' })
  assert.match(en, /context/i)
  assert.match(en, /cache/i)
  assert.match(en, /General.*Assistant/)
})

test('the settings dialog and the composer both route switching through the warning', () => {
  const src = readFileSync(new URL('../src/views/Chat.vue', import.meta.url), 'utf8')
  assert.match(src, /agentSwitchNeedsConfirm\(/)
  assert.match(src, /askConfirm\(\{[^}]*chat\.agentSwitchWarnTitle/s)
  const switchAgent = src.slice(src.indexOf('async function switchAgent'), src.indexOf('async function pickAgent'))
  assert.match(switchAgent, /askConfirm/)
  assert.match(switchAgent, /agentSwitchNeedsConfirm/)
})
