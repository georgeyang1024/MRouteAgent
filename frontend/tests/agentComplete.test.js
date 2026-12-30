// agentComplete (spec 0116): the chat editor's "@" agent popup and the agent
// chip. What is tested is the decision logic alone — when the list is open,
// what it filters to, what confirming does to the draft, and how a long name
// or a broken agent is shown.
import test from 'node:test'
import assert from 'node:assert/strict'
import { MAIN_AGENT_NAME, agentQuery, filterAgents, completionList, applyAgent, applyMention, mentionList, mentionTarget,
  chipName, chipText, chipTitle, agentModelText } from '../src/agentComplete.js'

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

test('in a team, confirming keeps the @name in the draft and puts the caret after it', () => {
  assert.equal(applyMention('@co', 'code-reviewer'), '@code-reviewer ')
  assert.equal(applyMention('评审完之后 @bu', 'build-fixer'), '评审完之后 @build-fixer ')
  assert.equal(applyMention('@', 'main'), '@main ') // 通用成员：服务端把 @main 解析到 agent=''
  assert.equal(applyMention('  @writer', 'a1'), '  @a1 ') // @ 前的空白和其它文字保留
  assert.equal(applyMention('@a @bu', 'b2'), '@a @b2 ') // 只替换正在输入的那一个
  assert.equal(applyMention('@co 剩下的字', 'x'), '@co 剩下的字') // 没有正在输入的 @：原文返回
  assert.equal(applyMention('', 'x'), '')
  assert.equal(applyMention(null, 'x'), '')
})

test('the team mention list is general first, members with icon, broken ones disabled', () => {
  const labels = { general: '通用 agent', generalHint: '点名它即由通用 agent 处理',
    broken: '{name} 不可用：{error}', invalid: '定义有误' }
  const list = mentionList([
    { agent: '', name: '', icon: '🤖', status: 'ok' }, // 通用成员只出一次
    { agent: 'writer', name: 'writer', icon: '📝', status: 'ok', description: 'writes' },
    { agent: 'broken', name: 'broken', icon: '💥', status: 'missing', error: 'not found' },
    { agent: 'bad', name: 'bad', icon: '💥', status: 'error' },
  ], labels)
  assert.equal(list.length, 4)
  assert.deepEqual(list[0], { name: MAIN_AGENT_NAME, label: '通用 agent', icon: '🤖',
    description: labels.generalHint, source: 'main', status: 'ok', error: '', disabled: false })
  assert.equal(list[1].name, 'writer')
  assert.equal(list[1].label, 'writer')
  assert.equal(list[1].icon, '📝')
  assert.equal(list[1].disabled, false)
  assert.equal(list[2].label, 'broken ⚠')
  assert.equal(list[2].status, 'error')
  assert.equal(list[2].disabled, true)
  assert.equal(list[2].error, 'broken 不可用：not found')
  assert.equal(list[3].error, 'bad 不可用：定义有误')
  // 与单聊共用同一套过滤：照名字或显示名筛，坏成员仍在列表里但被禁用
  assert.deepEqual(filterAgents(list, 'writer').map((a) => a.name), ['writer'])
  assert.deepEqual(filterAgents(list, '通').map((a) => a.name), [MAIN_AGENT_NAME])
  assert.deepEqual(mentionList(null).map((a) => a.name), [MAIN_AGENT_NAME])
  assert.equal(mentionList([{ agent: 'w', status: 'ok' }])[0].label, '通用 Agent') // 默认中文文案
})

test('display_name (YAML name) is shown while the agent key stays the identity', () => {
  assert.equal(chipText({ name: 'analyst', display_name: '数据分析师', icon: '📊' }, 'main agent'), '📊 数据分析师')
  assert.equal(chipTitle({ name: 'analyst', display_name: '数据分析师', status: 'ok' }, 'main agent'), '数据分析师')
  const list = mentionList([{ agent: 'a1', name: 'a1', display_name: '数据分析师', icon: '📊', status: 'ok' }], {})
  assert.equal(list[1].name, 'a1')
  assert.equal(list[1].label, '数据分析师')
  // 2026-12-27：@ 点名词固定用 agent 名（YAML 文件名），显示名只用于列表标签与气泡渲染
  assert.equal(list[1].mention, 'a1')
  assert.equal(filterAgents(list, '数据')[0].name, 'a1')
  assert.equal(mentionList([{ agent: 'a2', display_name: 'Data Analyst', status: 'ok' }], {})[1].mention, 'a2')
  assert.equal(mentionList([{ agent: 'a3', display_name: 'main', status: 'ok' }], {})[1].mention, 'a3')
  // 通用成员的点名地址固定是 @main
  assert.equal(mentionTarget({ agent: '' }), MAIN_AGENT_NAME)
  assert.equal(mentionTarget({ agent: 'a1', display_name: '数据分析师' }), 'a1')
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
