// node --test: the pure helpers of the Agent settings form (ticket 04).
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  AGENT_KEYS, EDIT_GROUPS, agentCardRows, agentStatus, catalogOptions, clampByKey, configToolCount, detailKeyRows,
  displayValue, filterAgentRows, filterCatalog, foldConfigRows, keyRows, modelText, moveItem, rowSource, rowsToYaml,
  selectedChars, selectedItems, systemValues, toggleSelected, usedParts, usedSummary,
} from '../src/agentForm.js'

test('agentCardRows: per-key rows with human values, sources and the inactive flag', () => {
  const labels = { keyLabel: (k) => 'L:' + k, on: 'on', off: 'off', noLimit: 'no limit',
    modelNone: 'none', modelRandom: 'random', autoOrder: (o) => 'auto:' + o, emptyList: '(empty)' }
  const rows = agentCardRows({ keys: {
    description: { value: 'x', source: 'agent' }, // metadata: not on the card
    icon: { value: '🤖', source: 'agent' },
    model: { value: { auto: 'random' }, source: 'agent', active: true },
    schedules: { value: true, source: 'agent', active: false },
    skills: { value: [], source: 'agent', active: true },
    timeout_s: { value: 0, source: 'system' },
  } }, labels)
  const by = Object.fromEntries(rows.map((r) => [r.key, r]))
  assert.deepEqual(Object.keys(by).sort(), ['model', 'schedules', 'skills', 'timeout_s'])
  assert.equal(by.model.value, 'random')
  assert.equal(by.schedules.active, false)
  assert.equal(by.skills.value, '(empty)')
  assert.equal(by.timeout_s.value, 'no limit')
  assert.equal(by.timeout_s.source, 'system')
})

test('agentCardRows: prompt collapses to its first line, capped at 60 chars', () => {
  const rows = agentCardRows({ keys: {
    prompt: { value: 'first line\nsecond line', source: 'agent' },
  } }, { keyLabel: (k) => k })
  assert.match(rows[0].value, /^first line/)
  assert.doesNotMatch(rows[0].value, /second/)
})

test('keyRows: checked rows use the definition, unchecked rows show the system value and its source', () => {
  const rows = keyRows({ description: '评审者', skills: [] },
    { description: '', skills: null, model: { sort: 'low' }, schedules: false }, '对话设置')
  const by = Object.fromEntries(rows.map((r) => [r.key, r]))
  assert.equal(by.description.defined, true)
  assert.equal(by.description.value, '评审者')
  assert.equal(by.skills.defined, true)
  assert.deepEqual(by.skills.value, [])
  assert.equal(by.model.defined, false)
  assert.deepEqual(by.model.value, { sort: 'low' })
  assert.match(by.model.system, /对话设置/)
  assert.equal(rows.length, AGENT_KEYS.length)
})

test('EDIT_GROUPS: name and icon are combined into the editor first row, not listed separately', () => {
  const head = EDIT_GROUPS.find((g) => g.title === 'agentSettings.group.head')
  assert.equal(head.keys.includes('name'), false)
  assert.equal(head.keys.includes('icon'), false)
  assert.ok(AGENT_KEYS.includes('name') && AGENT_KEYS.includes('icon'))
})

test('name: the edit form has a name row and search also matches display_name', () => {
  const rows = keyRows({ name: '数据分析师' }, { description: '', model: {} }, '对话设置')
  const nameRow = rows.find((r) => r.key === 'name')
  assert.equal(nameRow.defined, true)
  assert.equal(nameRow.value, '数据分析师')
  const out = rowsToYaml([{ key: 'name', defined: true, value: '数据分析师' },
    { key: 'description', defined: true, value: '分析' }])
  assert.equal(out.name, '数据分析师')
  const listed = [{ name: 'analyst', display_name: '数据分析师', description: '分析', status: 'ok' }]
  assert.deepEqual(filterAgentRows(listed, '数据').map((r) => r.name), ['analyst'])
})

test('rowsToYaml: only checked rows are written; empty lists stay, empty strings do not', () => {
  const rows = keyRows({ description: 'x' }, { description: '', model: {}, max_steps: 9 }, '对话设置')
  const model = rows.find((r) => r.key === 'model')
  model.defined = true
  model.value = { pin: 'p/m' }
  const skills = rows.find((r) => r.key === 'skills')
  skills.defined = true
  skills.value = []
  const steps = rows.find((r) => r.key === 'max_steps')
  steps.defined = true
  steps.value = '12'
  const out = rowsToYaml(rows)
  assert.deepEqual(out, { description: 'x', model: { pin: 'p/m' }, skills: [], max_steps: 12 })
})

test('rowsToYaml: prompt_file is gone, an unchecked prompt is not written; no checked rows gives an empty definition', () => {
  const rows = keyRows({ description: 'x' }, { prompt: '系统模板前段' }, '对话设置')
  assert.equal(AGENT_KEYS.includes('prompt_file'), false)
  assert.equal(rows.find((r) => r.key === 'prompt').value, '系统模板前段')
  assert.equal(rowsToYaml(rows).prompt, undefined)
  assert.equal(rowsToYaml(keyRows({}, {}, '对话设置')).description, undefined)
})

test('systemValues flattens slots, numbers and lists for unchecked rows', () => {
  const values = systemValues({ switches: { memory: false }, model: { sort: 'high' }, timeout_s: 0, mcp: null })
  assert.equal(values.memory, false)
  assert.deepEqual(values.model, { sort: 'high' })
  assert.equal(values.timeout_s, 0)
  assert.equal(values.mcp, null)
})

test('displayValue handles lists, models, booleans and null', () => {
  assert.equal(displayValue(['a', 'b']), 'a、b')
  assert.equal(displayValue([]), '（空列表）')
  assert.equal(displayValue({ auto: 'random' }), 'auto: random')
  assert.equal(displayValue({ pin: 'p/m' }), 'pin: p/m')
  assert.equal(displayValue(true), 'true')
  assert.equal(displayValue(null), '')
})

test('catalogOptions and filterCatalog: disabled items stay visible, query matches name and description', () => {
  const options = catalogOptions([
    { source: 'system', dir: '/data/skills', items: [{ name: 'ci-run', description: 'CI 流水线', chars: 12 }] },
    { source: 'project', dir: '/repo', items: [{ name: 'old', description: '已停用', off: true }] },
  ])
  assert.equal(options[0].source, 'system')
  assert.equal(options[1].disabled, true)
  assert.deepEqual(filterCatalog(options, 'CI').map((o) => o.name), ['ci-run'])
  assert.deepEqual(filterCatalog(options, '停用').map((o) => o.name), ['old'])
  assert.equal(filterCatalog(options, ' ').length, 2)
})

test('selectedItems marks names missing from the catalog and sums their chars', () => {
  const options = catalogOptions([{ source: 'system', items: [{ name: 'a', chars: 100 }] }])
  const selected = selectedItems(['a', 'outside'], options)
  assert.equal(selected[0].source, 'system')
  assert.equal(selected[1].unseen, true)
  assert.equal(selectedChars(selected), 100)
})

test('moveItem reorders a skill list without mutating it; edges are a no-op', () => {
  const list = ['a', 'b', 'c']
  assert.deepEqual(moveItem(list, 1, -1), ['b', 'a', 'c'])
  assert.deepEqual(moveItem(list, 0, -1), list)
  assert.deepEqual(moveItem(list, 2, 1), list)
  assert.deepEqual(list, ['a', 'b', 'c'])
})

test('toggleSelected refuses disabled entries, adds manual names and removes on a second call', () => {
  assert.deepEqual(toggleSelected(['a'], 'b', false), ['a'])
  assert.deepEqual(toggleSelected(['a'], 'b'), ['a', 'b'])
  assert.deepEqual(toggleSelected(['a', 'b'], 'a'), ['b'])
})

test('clampByKey indexes the scenario clamps by key; an empty table is an empty map', () => {
  const limits = clampByKey([
    { key: 'schedules', scenarios: ['task', 'assistant'], reason: '任务与值守场景没有定时任务工具' },
    { key: 'subagents', scenarios: ['task'], reason: '任务场景不支持子智能体' },
  ])
  assert.deepEqual(limits.subagents.scenarios, ['task'])
  assert.equal(limits.schedules.reason, '任务与值守场景没有定时任务工具')
  assert.equal(limits.vision, undefined)
  assert.deepEqual(clampByKey(null), {})
  // 行本身不再按场景置灰：钳制只来自后端给的表
  assert.equal(keyRows({ schedules: true }, {}, '子智能体设置').find((r) => r.key === 'schedules').inactive, undefined)
})

test('foldConfigRows keeps defined rows, counts the system ones and their tool groups', () => {
  const rows = [
    { key: 'model', source: 'agent' },
    { key: 'skills', source: 'system' },
    { key: 'mcp', source: 'system' },
  ]
  const config = { page: '对话设置', switches: { modify_exec: true, bash_bg: false, tasks: true } }
  const folded = foldConfigRows(rows, config)
  assert.deepEqual(folded.rows.map((r) => r.key), ['model'])
  assert.equal(folded.rest.count, 2)
  assert.equal(folded.rest.page, '对话设置')
  assert.equal(folded.rest.tools, 2)
  assert.deepEqual(folded.rest.rows.map((r) => r.key), ['skills', 'mcp'])
  assert.deepEqual(foldConfigRows([{ key: 'model', source: 'agent' }], config).rest, null)
  assert.equal(configToolCount({ tools: ['a', 'b', 'c'] }), 3)
  assert.equal(configToolCount({ tool_names: ['a'] }), 1)
  assert.equal(configToolCount({}), null)
})

test('agentStatus and usedSummary: the list row status and its usage text', () => {
  assert.equal(agentStatus({ ok: false, path: '' }), 'missing')
  assert.equal(agentStatus({ ok: false, path: '/x' }), 'error')
  assert.equal(agentStatus({ ok: true, notes: ['n'] }), 'warn')
  assert.equal(agentStatus({ ok: true }), 'ok')
  assert.equal(usedSummary({ integration: true, sessions: 2, running_tasks: 1 }),
    'integration · 2 sessions · 1 running')
  assert.equal(usedSummary({}), '')
})

test('rowSource: project rows, system rows and system rows shadowed by a project agent', () => {
  assert.equal(rowSource({ source: 'project' }), 'project')
  assert.equal(rowSource({ source: 'system' }), 'system')
  assert.equal(rowSource({ source: 'system', shadowed: true }), 'shadowed')
  assert.equal(rowSource(null), 'system')
})

test('filterAgentRows: case-insensitive search on name and description, plus the status filter', () => {
  const rows = [
    { name: 'code-reviewer', description: 'Read-only review', ok: true },
    { name: 'build-fixer', description: '跑构建', ok: true, notes: ['n'] },
    { name: 'broken', description: '', ok: false, path: '/x' },
  ]
  assert.deepEqual(filterAgentRows(rows, 'REVIEW').map((r) => r.name), ['code-reviewer'])
  assert.deepEqual(filterAgentRows(rows, '构建').map((r) => r.name), ['build-fixer'])
  assert.equal(filterAgentRows(rows, '  ').length, 3)
  assert.deepEqual(filterAgentRows(rows, '', 'warn').map((r) => r.name), ['build-fixer'])
  assert.deepEqual(filterAgentRows(rows, '', 'error').map((r) => r.name), ['broken'])
  assert.equal(filterAgentRows(rows, '', 'all').length, 3)
  assert.deepEqual(filterAgentRows(rows, 'review', 'error'), [])
})

test('usedParts: only the holders are listed, with their counts', () => {
  assert.deepEqual(usedParts({ integration: true, sessions: 2, running_tasks: 0 }), [
    { key: 'integration', n: 0 }, { key: 'sessions', n: 2 },
  ])
  assert.deepEqual(usedParts({ assistant: true, running_tasks: 1 }), [
    { key: 'assistant', n: 0 }, { key: 'running_tasks', n: 1 },
  ])
  assert.deepEqual(usedParts({}), [])
  assert.deepEqual(usedParts(null), [])
})

test('modelText: a defined model reads as pin or auto order, an undefined one is empty', () => {
  const labels = { random: 'random', autoOrder: (mode) => 'auto:' + mode }
  assert.equal(modelText({ pin: 'cpa/deepseek-chat' }, labels), 'cpa/deepseek-chat')
  assert.equal(modelText({ auto: 'random' }, labels), 'random')
  assert.equal(modelText({ auto: 'low' }, labels), 'auto:low')
  assert.equal(modelText(null, labels), '')
  assert.equal(modelText({ auto: 'low' }), 'low')
})

test('detailKeyRows: every key the position assembled, with source, note and the inactive mark', () => {
  const rows = detailKeyRows({ keys: {
    description: { value: 'x', source: 'agent' },
    model: { value: { pin: 'p/m' }, source: 'agent' },
    skills: { value: null, source: 'system', note: '走系统配置：对话设置' },
    schedules: { value: true, source: 'agent', active: false },
  } }, { keyLabel: (key) => 'L:' + key })
  const by = Object.fromEntries(rows.map((r) => [r.key, r]))
  assert.deepEqual(Object.keys(by), ['description', 'model', 'schedules', 'skills'])
  assert.equal(by.description.label, 'L:description')
  assert.equal(by.model.value, 'pin: p/m')
  assert.equal(by.model.source, 'agent')
  assert.equal(by.skills.source, 'system')
  assert.equal(by.skills.note, '走系统配置：对话设置')
  assert.equal(by.schedules.active, false)
  assert.deepEqual(detailKeyRows(null), [])
  // 走系统配置的项收进折叠行，定义的项留在上面
  const folded = foldConfigRows(rows, { page: '对话设置' })
  assert.deepEqual(folded.rows.map((r) => r.key), ['description', 'model', 'schedules'])
  assert.deepEqual(folded.rest.rows.map((r) => r.key), ['skills'])
})

test('computer: key row, systemValues and empty-string omission', () => {
  assert.ok(AGENT_KEYS.includes('computer'))
  const rows = keyRows({ description: 'x', computer: 'office-pc' }, { description: '', computer: '' }, '对话设置')
  const row = rows.find((r) => r.key === 'computer')
  assert.equal(row.defined, true)
  assert.equal(row.value, 'office-pc')
  const sys = rows.find((r) => r.key === 'computer')
  assert.ok(sys)
  assert.equal(systemValues({ computer: '' }).computer, '')
  assert.equal(systemValues({}).computer, '')
  const out = rowsToYaml([{ key: 'computer', defined: true, value: 'office-pc' },
    { key: 'computer', defined: true, value: '' }])
  assert.equal(out.computer, 'office-pc')
  assert.equal(rowsToYaml([{ key: 'computer', defined: true, value: '' }]).computer, undefined)
})
