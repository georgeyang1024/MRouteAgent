// node --test: 任务界面的纯函数（ADR 0120、ADR 0130），不依赖浏览器。
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { taskCreateBody, taskFilterQuery } from '../src/taskAgent.js'

test('taskFilterQuery: four params, no agent, q trimmed', () => {
  const q = new URLSearchParams(taskFilterQuery({ status: 'running', q: '  review  ', limit: 20, offset: 40 }))
  assert.equal(q.get('status'), 'running')
  assert.equal(q.get('q'), 'review')
  assert.equal(q.get('agent'), null)
  assert.equal(q.get('limit'), '20')
  assert.equal(q.get('offset'), '40')
})

test('taskCreateBody: follow (default) sends none of the four one-off fields (spec 0118)', () => {
  // 跟随默认勾上：模型、步数、压缩阈值、时限全跟系统任务设置，一个字段都不发
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', model_id: 3, steps: '5', pct: 60 }),
    { instruction: 'go', cwd: '/repo' },
  )
})

test('taskCreateBody: legacy agent argument is ignored; minutes become seconds', () => {
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', agent: 'reviewer' }),
    { instruction: 'go', cwd: '/repo' },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '10', follow: false }),
    { instruction: 'go', cwd: '/repo', timeout_s: 600 },
  )
  assert.deepEqual(
    taskCreateBody({ instruction: 'go', cwd: '/repo', minutes: '' }),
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
