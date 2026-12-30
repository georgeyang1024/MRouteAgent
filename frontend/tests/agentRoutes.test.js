// node --test: Agents 页路由归一（票 09；ADR 0144 §6、spec §8.1）。
// 覆盖旧地址改写、未知页签落点、六页签顺序，以及 i18n 术语断言
//（中文界面字符串不出现「主 agent」，ADR 0145 §7）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { AGENT_TABS, hashParts, normalizeHash } from '../src/agentRoutes.js'

test('agentRoutes: old addresses rewrite to the Agents page tabs', () => {
  assert.equal(normalizeHash('#/tasks'), '#/agents/tasks')
  assert.equal(normalizeHash('#/tasks/abc123'), '#/agents/tasks/abc123')
  assert.equal(normalizeHash('#/tasks/'), '#/agents/tasks')
  assert.equal(normalizeHash('#/mcp'), '#/agents/mcp')
  assert.equal(normalizeHash('#/settings/agents'), '#/agents/custom')
  assert.equal(normalizeHash('#/settings/task'), '#/agents/subagents')
  assert.equal(normalizeHash('#/settings/a2a'), '#/agents/a2a')
  assert.equal(normalizeHash('#/agents/servers'), '#/settings/mcp')
})

test('agentRoutes: bare and unknown agents tabs fall back to custom', () => {
  assert.equal(normalizeHash('#/agents'), '#/agents/custom')
  assert.equal(normalizeHash('#/agents/'), '#/agents/custom')
  assert.equal(normalizeHash('#/agents/nope'), '#/agents/custom')
  assert.equal(normalizeHash('#/agents/tasks/abc'), '') // known tab with a receipt id: no rewrite
})

test('agentRoutes: everything else is left alone', () => {
  assert.equal(normalizeHash('#/chat'), '')
  assert.equal(normalizeHash('#/chat/s1'), '')
  assert.equal(normalizeHash('#/agents/custom'), '')
  assert.equal(normalizeHash('#/agents/subagents'), '')
  assert.equal(normalizeHash('#/agents/mcp'), '')
  assert.equal(normalizeHash('#/agents/a2a'), '')
  assert.equal(normalizeHash('#/agents/a2a-sessions'), '')
  assert.equal(normalizeHash('#/settings/mcp'), '')
  assert.equal(normalizeHash('#/settings/system'), '')
  assert.equal(normalizeHash(''), '')
  assert.equal(normalizeHash('#/'), '')
})

test('agentRoutes: the six tabs in fixed order, hashParts splits cleanly', () => {
  assert.deepEqual(AGENT_TABS, ['custom', 'subagents', 'tasks', 'mcp', 'a2a', 'a2a-sessions'])
  assert.deepEqual(hashParts('#/agents/tasks/abc'), ['agents', 'tasks', 'abc'])
  assert.deepEqual(hashParts('#/'), [])
  assert.deepEqual(hashParts(''), [])
})

// 术语（ADR 0145 §7）：中文界面字符串一律「通用 Agent」，不再有「主 agent」。
// 给模型看的文字仍写 main agent，且保留名 main 不变——这里只扫 i18n 全文。
test('i18n: no "主 agent"/"主Agent" left in any interface string', () => {
  const text = readFileSync(fileURLToPath(new URL('../src/i18n.js', import.meta.url)), 'utf8')
  assert.doesNotMatch(text, /主\s*[Aa]gent/)
})

test('i18n: Agents nav tab and the six subnav labels exist in both languages', () => {
  const text = readFileSync(fileURLToPath(new URL('../src/i18n.js', import.meta.url)), 'utf8')
  assert.match(text, /agents: 'Agents'/)
  assert.match(text, /agents: '智能体'/)
  for (const key of AGENT_TABS) {
    const present = text.includes(`${key}: '`) || text.includes(`'${key}': '`)
    assert.ok(present, `agentsNav.${key} present in both languages`)
  }
  // 通用 Agent（带空格）与保留名 main 不变
  assert.match(text, /agentMain: '通用 Agent'/)
  assert.match(text, /agentMain: 'General agent'/)
})
