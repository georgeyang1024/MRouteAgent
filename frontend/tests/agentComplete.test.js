// agentComplete (spec 0116): the chat editor's "@" agent popup and the agent
// chip. What is tested is the decision logic alone — when the list is open,
// what it filters to, what confirming does to the draft, and how a long name
// or a broken agent is shown.
import test from 'node:test'
import assert from 'node:assert/strict'
import { MAIN_AGENT_NAME, agentQuery, filterAgents, completionList, applyAgent, chipName, chipText, chipTitle, agentModelText } from '../src/agentComplete.js'

const agents = [
  { name: MAIN_AGENT_NAME, label: 'main agent' },
  { name: 'code-reviewer', label: 'code-reviewer', source: 'system' },
  { name: 'build-fixer', label: 'build-fixer', source: 'system' },
  { name: 'doc-writer', label: 'doc-writer', source: 'project' },
]

test('the list opens at the start or after whitespace, and closes on a space', () => {
  assert.equal(agentQuery('@co'), 'co')
  assert.equal(agentQuery('@'), '') // bare "@": the whole list
  assert.equal(agentQuery('评审完之后 @bu'), 'bu')
  assert.equal(agentQuery('@co\n'), null) // a space closed it
  assert.equal(agentQuery('@code x'), null)
  assert.equal(agentQuery('mail@example.com'), null) // not after whitespace
  assert.equal(agentQuery(''), null)
  assert.equal(agentQuery(null), null)
})

test('filtering is case-insensitive on the name, and the main agent is first', () => {
  const found = filterAgents(agents, 'CO')
  assert.deepEqual(found.map((a) => a.name), ['code-reviewer'])
  assert.deepEqual(filterAgents(agents, '').map((a) => a.name), agents.map((a) => a.name))
  assert.equal(filterAgents(agents, '')[0].name, MAIN_AGENT_NAME)
  assert.deepEqual(filterAgents(agents, 'writer').map((a) => a.name), ['doc-writer'])
  // the main agent is reachable by its label too, in either language
  assert.deepEqual(filterAgents(agents, 'main').map((a) => a.name), [MAIN_AGENT_NAME])
})

test('the popup is open only while a mention is being typed', () => {
  assert.deepEqual(completionList('@b', agents).items.map((a) => a.name), ['build-fixer'])
  assert.equal(completionList('hello', agents), null)
  assert.deepEqual(completionList('@', agents), { query: '', items: agents })
})

test('confirming deletes the typed mention and keeps the rest of the message', () => {
  assert.deepEqual(applyAgent('评审完之后 @bu'), { text: '评审完之后', caret: 5 })
  assert.deepEqual(applyAgent('@co'), { text: '', caret: 0 })
  assert.deepEqual(applyAgent('@co 剩下的字'), { text: '@co 剩下的字', caret: 8 }) // no mention open: untouched
  assert.deepEqual(applyAgent(''), { text: '', caret: 0 })
})

test('a long name is cut with an ellipsis for the chip', () => {
  assert.equal(chipName('code-reviewer'), 'code-reviewer')
  assert.equal(chipName('a-very-long-agent-name-for-the-chip', 12), 'a-very-long…')
  assert.equal(chipName(''), '')
  assert.equal(chipName(null), '')
})

test('the list shows an agent\'s model, and the main agent the system setting', () => {
  const labels = { system: '系统配置', model: '模型 {value}', random: '随机',
    auto: (order) => `自动：${order}` }
  assert.equal(agentModelText(undefined, labels), '系统配置')
  assert.equal(agentModelText(null, labels), '系统配置')
  assert.equal(agentModelText({}, labels), '系统配置')
  assert.equal(agentModelText({ pin: 'p/m' }, labels), '模型 p/m')
  assert.equal(agentModelText({ auto: 'random' }, labels), '模型 随机')
  assert.equal(agentModelText({ auto: 'high' }, labels), '模型 自动：high')
  assert.equal(agentModelText({ auto: 'unknown' }, labels), '模型 自动：unknown')
  assert.equal(agentModelText('p/m', labels), '模型 p/m')
  assert.equal(agentModelText(null), '系统配置')
})

test('the chip shows the main agent or "icon name", and a broken agent says why', () => {
  assert.equal(chipText({ name: 'code-reviewer', icon: '🔍' }, 'main agent'), '🔍 code-reviewer')
  assert.equal(chipText(null, 'main agent'), '🤖 main agent')
  assert.equal(chipTitle({ name: 'code-reviewer', status: 'ok' }, 'main agent'), 'code-reviewer')
  assert.equal(chipTitle({ name: 'gone', status: 'missing', error: 'not found' }, 'x', { missing: 'missing' }),
    'gone · missing: not found')
  assert.equal(chipTitle(null, 'main agent'), 'main agent')
})
