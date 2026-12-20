// node --test: 任务界面 agent 的纯函数（ADR 0116 票 05），不依赖浏览器。
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { agentOptions, MAIN_AGENT, taskAgentView, taskCreateBody, taskFilterQuery } from '../src/taskAgent.js'

test('taskFilterQuery: all five params, agent trimmed, q trimmed', () => {
  const q = new URLSearchParams(taskFilterQuery({ status: 'running', q: '  review  ', agent: ' code-reviewer ', limit: 20, offset: 40 }))
  assert.equal(q.get('status'), 'running')
  assert.equal(q.get('q'), 'review')
  assert.equal(q.get('agent'), 'code-reviewer')
  assert.equal(q.get('limit'), '20')
  assert.equal(q.get('offset'), '40')
})

test('taskFilterQuery: empty agent sends an empty filter (all tasks), main sentinel kept', () => {
  const all = new URLSearchParams(taskFilterQuery({ agent: '', limit: 20, offset: 0 }))
  assert.equal(all.get('agent'), '')
  const main = new URLSearchParams(taskFilterQuery({ agent: MAIN_AGENT, limit: 20, offset: 0 }))
  assert.equal(main.get('agent'), 'main')
})

test('agentOptions: all + main first, then agents with icon and source', () => {
  const opts = agentOptions([
    { name: 'reviewer', icon: '🔍', source: 'system', status: 'ok', description: 'read-only' },
    { name: 'tester', icon: '🧪', source: 'project', status: 'ok', description: 'smoke tests' },
  ], { all: 'All agents', main: '🤖 General agent', project: 'Project', system: 'System' })
  assert.deepEqual(opts.slice(0, 2).map((o) => o.value), ['', 'main'])
  assert.equal(opts[0].label, 'All agents')
  assert.equal(opts[1].label, '🤖 General agent')
  assert.equal(opts[2].label, '🔍 reviewer')
  assert.match(opts[2].title, /read-only.*System/)
  assert.equal(opts[3].label, '🧪 tester')
  assert.match(opts[3].title, /Project/)
})

test('agentOptions: missing or invalid agents are marked, not shown as normal', () => {
  const opts = agentOptions([
    { name: 'broken', source: 'system', status: 'error', errors: ['model type wrong'] },
    { name: 'gone', source: 'system', ok: false, status: 'missing' },
  ], { broken: '⚠' })
  assert.equal(opts[2].label, '⚠ broken')
  assert.equal(opts[2].title, 'model type wrong')
  assert.equal(opts[3].label, '⚠ gone')
})

test('taskAgentView: main agent is explicit and muted, never mixed with broken', () => {
  const main = taskAgentView({ agent: '' }, { main: '🤖 General agent', mainHint: 'no agent' })
  assert.deepEqual(main, { text: '🤖 General agent', cls: 'muted', title: 'no agent' })
  const ok = taskAgentView({ agent: 'reviewer', agent_brief: { status: 'ok', icon: '🔍', description: 'read-only' } })
  assert.deepEqual(ok, { text: '🔍 reviewer', cls: '', title: 'read-only' })
})

test('taskAgentView: missing or invalid agent shows red ⚠ name', () => {
  const missing = taskAgentView({ agent: 'gone', agent_brief: { status: 'missing', error: 'not found' } }, { broken: '⚠ {name}' })
  assert.deepEqual(missing, { text: '⚠ gone', cls: 'error-text', title: 'not found' })
  const invalid = taskAgentView({ agent: 'bad', agent_brief: { status: 'error', error: 'bad yaml' } }, { broken: '⚠ {name}' })
  assert.equal(invalid.text, '⚠ bad')
  assert.equal(invalid.cls, 'error-text')
})

test('agentOptions / taskAgentView use the YAML display_name while the value stays the agent key', () => {
  const opts = agentOptions([
    { name: 'analyst', display_name: '数据分析师', icon: '📊', source: 'system', status: 'ok', description: '分析' },
    { name: 'broken', display_name: '坏掉的', source: 'system', status: 'error', errors: ['bad'] },
  ], { broken: '⚠' })
  assert.equal(opts[2].value, 'analyst')
  assert.equal(opts[2].label, '📊 数据分析师')
  assert.equal(opts[3].value, 'broken')
  assert.equal(opts[3].label, '⚠ 坏掉的')
  const view = taskAgentView({ agent: 'analyst',
    agent_brief: { status: 'ok', display_name: '数据分析师', icon: '📊', description: '分析' } })
  assert.deepEqual(view, { text: '📊 数据分析师', cls: '', title: '分析' })
})

test('taskCreateBody: follow (default) sends none of the four one-off fields (spec 0118)', () => {
  // 跟随默认勾上：模型、步数、压缩阈值、时限全跟系统任务设置，一个字段都不发
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60 }),
    { instruction: 'go', cwd: '/repo' },
  )
})

test('taskCreateBody: with agent, timeout_s is not sent; without it, minutes become seconds', () => {
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', agent: 'reviewer' }),
    { instruction: 'go', cwd: '/repo', agent: 'reviewer' },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', agent: '', follow: false }),
    { instruction: 'go', cwd: '/repo', timeout_s: 600 },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '', agent: MAIN_AGENT, follow: false }),
    { instruction: 'go', cwd: '/repo' },
  )
})

test('taskCreateBody: unfollowed, the changed fields go out and pct becomes a fraction', () => {
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', follow: false, minutes: '10', model_id: 3, steps: '5', pct: 60 }),
    { instruction: 'go', cwd: '/repo', model_id: 3, max_steps: 5, compaction_threshold: 0.6, timeout_s: 600 },
  )
  // 自动模型（留空）、留空的步数/时限与未改的默认阈值都不发
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', follow: false }),
    { instruction: 'go', cwd: '/repo' },
  )
  // 0 允许（解除上限）
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', follow: false, steps: '0' }),
    { instruction: 'go', cwd: '/repo', max_steps: 0 },
  )
})

test('taskCreateBody: each field follows default on its own — only edited ones are sent', () => {
  // 字段一直可编辑：动了模型才钉模型，动了步数才发步数，未动的仍不传
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60,
                     modelFollow: false, stepsFollow: true, timeoutFollow: true, pctFollow: true }),
    { instruction: 'go', cwd: '/repo', model_id: 3 },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60,
                     modelFollow: true, stepsFollow: false, timeoutFollow: true, pctFollow: true }),
    { instruction: 'go', cwd: '/repo', max_steps: 5 },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60,
                     modelFollow: true, stepsFollow: true, timeoutFollow: false, pctFollow: true }),
    { instruction: 'go', cwd: '/repo', timeout_s: 600 },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60,
                     modelFollow: true, stepsFollow: true, timeoutFollow: true, pctFollow: false }),
    { instruction: 'go', cwd: '/repo', compaction_threshold: 0.6 },
  )
  // 四项全跟默认：什么也不发（初次打开弹窗的状态）
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60,
                     modelFollow: true, stepsFollow: true, timeoutFollow: true, pctFollow: true }),
    { instruction: 'go', cwd: '/repo' },
  )
})

test('taskCreateBody: a selected agent owns the four fields, none of them is sent', () => {
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', follow: false, minutes: '10', model_id: 3, steps: '5', pct: 60, agent: 'reviewer' }),
    { instruction: 'go', cwd: '/repo', agent: 'reviewer' },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', follow: false, model_id: 3, agent: MAIN_AGENT }),
    { instruction: 'go', cwd: '/repo', model_id: 3 },
  )
})
