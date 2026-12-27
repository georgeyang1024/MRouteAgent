// 文件说明：接入会话查看器的分页、补拉、展开与事件合并逻辑（turnBriefs.js）的 node 测试（ADR 0069）
// 时间：2026-11-22
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  applyFrom, briefLine, createBriefViewer, keepScroll, mergeEvents, refreshAnchor,
} from '../src/turnBriefs.js'

// 一轮的概要：默认已成功，字段按接口返回的样子
const brief = (id, more = {}) => ({
  id, mode: 'chat', status: 'succeeded', instruction: 'msg ' + id, attachments: [],
  created_at: 100, started_at: 100, finished_at: 112.5, models: ['m'], rounds: 1, tool_calls: 0,
  result: 'reply ' + id, error: null, switches: 0, compactions: 0, ...more,
})
const ev = (id, task, type = 'llm_call', data = {}) => ({ id, task_id: task, type, data })

// 假的取数函数：按路径返回脚本里的结果，记下每次调用；`hold` 让某个路径挂起，由测试手动放行
function fakeApi(routes) {
  const calls = []
  const held = new Map()
  async function get(path) {
    calls.push(path)
    if (held.has(path)) await held.get(path).promise
    const answer = routes(path, calls)
    if (answer instanceof Error) throw answer
    return structuredClone(answer)
  }
  function hold(path) {
    let release
    const promise = new Promise((r) => (release = r))
    held.set(path, { promise })
    return () => { held.delete(path); release() }
  }
  return { get, calls, hold }
}
const tick = () => new Promise((r) => setTimeout(r, 0))

test('open fetches the latest page, the cursor of the stream and the session', async () => {
  const api = fakeApi(() => ({
    items: [brief('t2'), brief('t3')], remaining: 7, last_event_id: 99,
    session: { id: 's1', title: 'group', cwd: '/w' },
  }))
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  assert.deepEqual(api.calls, ['/sessions/s1/turns?limit=50'])
  assert.deepEqual(v.state.items.map((t) => t.id), ['t2', 't3'])
  assert.equal(v.state.remaining, 7)
  assert.equal(v.state.lastEventId, 99)
  assert.equal(v.state.session.cwd, '/w')
})

test('a failed open is reported, not thrown', async () => {
  const api = fakeApi(() => new Error('session not found'))
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  assert.equal(v.state.error, 'session not found')
})

test('older pages go in front, once at a time, until nothing remains', async () => {
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t3')], remaining: 2, last_event_id: 1, session: {} }
    if (path === '/sessions/s1/turns?before=t3&limit=50') return { items: [brief('t1'), brief('t2')], remaining: 0, last_event_id: 1, session: {} }
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  const release = api.hold('/sessions/s1/turns?before=t3&limit=50')
  const first = v.loadOlder()
  const second = v.loadOlder() // 在途期间再触发：不重复请求
  release()
  await Promise.all([first, second])
  assert.deepEqual(v.state.items.map((t) => t.id), ['t1', 't2', 't3'])
  assert.equal(v.state.remaining, 0)
  await v.loadOlder() // 没有更早的了
  assert.equal(api.calls.filter((p) => p.includes('before=')).length, 1)
})

test('refreshing replaces the turns from the anchor on and appends new ones', () => {
  const items = [brief('t1'), brief('t2', { status: 'running' }), brief('t3', { status: 'queued' })]
  const fresh = [brief('t2'), brief('t3', { status: 'running' }), brief('t4', { status: 'queued' })]
  const out = applyFrom(items, 't2', fresh)
  assert.deepEqual(out.map((t) => [t.id, t.status]), [['t1', 'succeeded'], ['t2', 'succeeded'], ['t3', 'running'], ['t4', 'queued']])
  assert.equal(out[0], items[0]) // 锚点之前的对象原样保留
  // 锚点已经不在列表里（极少见）：整体换成新的
  assert.deepEqual(applyFrom(items, 'gone', fresh).map((t) => t.id), ['t2', 't3', 't4'])
})

test('the refresh anchor is the earliest unfinished turn, else the last one', () => {
  assert.equal(refreshAnchor([brief('t1'), brief('t2', { status: 'running' }), brief('t3', { status: 'queued' })]), 't2')
  assert.equal(refreshAnchor([brief('t1'), brief('t2')]), 't2')
  assert.equal(refreshAnchor([]), '')
})

test('stored events refresh the briefs single-flight; tool results do not', async () => {
  let version = 0
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1')], remaining: 0, last_event_id: 5, session: {} }
    if (path === '/sessions/s1/turns?from=t1') {
      version++
      return { items: [brief('t1'), brief('t2', { status: 'queued' })], remaining: null, last_event_id: 5, session: {} }
    }
    // 第一次补拉后 t2 排着队：第二次从最早未结束的 t2 补拉
    if (path === '/sessions/s1/turns?from=t2') {
      version++
      return { items: [brief('t2', { status: 'queued' })], remaining: null, last_event_id: 5, session: {} }
    }
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  v.handleEvent(ev(6, 't1', 'tool_result'))
  await tick()
  assert.equal(api.calls.length, 1)
  const release = api.hold('/sessions/s1/turns?from=t1')
  v.handleEvent(ev(7, 't2', 'status', { status: 'queued' }))
  v.handleEvent(ev(8, 't2', 'status', { status: 'queued' }))
  v.handleEvent(ev(9, 't2', 'status', { status: 'queued' }))
  release()
  await tick(); await tick(); await tick()
  // 一阵事件最多两次补拉：在途的一次，加上返回后补的一次
  assert.equal(api.calls.filter((p) => p.includes('from=')).length, 2)
  assert.equal(version, 2)
  assert.deepEqual(v.state.items.map((t) => t.id), ['t1', 't2'])
})

test('the running turn shows its details by itself and folds when it ends', async () => {
  let status = 'running'
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1'), brief('t2', { status })], remaining: 0, last_event_id: 20, session: {} }
    if (path === '/sessions/s1/turns?from=t2') return { items: [brief('t2', { status })], remaining: null, last_event_id: 20, session: {} }
    if (path === '/tasks/t2/events') return [ev(11, 't2'), ev(12, 't2', 'tool_result')]
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  const release = api.hold('/tasks/t2/events')
  await v.open()
  const running = v.state.items[1]
  assert.equal(v.isOpen(running), true)
  assert.equal(v.canToggle(running), false) // 运行中的那一轮没有展开 / 收起按钮
  assert.equal(v.detail('t2').status, 'loading')
  // 取事件还在途时，流里先到的事件不丢，和取回的结果合并去重
  v.handleEvent(ev(12, 't2', 'tool_result'))
  v.handleEvent(ev(21, 't2'))
  release()
  await tick(); await tick()
  assert.deepEqual(v.detail('t2').events.map((e) => e.id), [11, 12, 21])
  assert.equal(v.detail('t2').status, 'ready')
  // 结束：自动收起，之后可以手动展开，事件已缓存，不再请求
  status = 'succeeded'
  v.handleEvent(ev(22, 't2', 'status', { status: 'succeeded' }))
  await tick(); await tick()
  const done = v.state.items[1]
  assert.equal(done.status, 'succeeded')
  assert.equal(v.isOpen(done), false)
  assert.equal(v.canToggle(done), true)
  await v.toggle('t2')
  assert.equal(v.isOpen(v.state.items[1]), true)
  assert.equal(api.calls.filter((p) => p === '/tasks/t2/events').length, 1)
})

test('a turn that starts while the dialog is open loads its details', async () => {
  let t2 = 'queued'
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1', { status: 'running' }), brief('t2', { status: 'queued' })], remaining: 0, last_event_id: 1, session: {} }
    if (path === '/sessions/s1/turns?from=t1') return { items: [brief('t1'), brief('t2', { status: t2 })], remaining: null, last_event_id: 1, session: {} }
    if (path.startsWith('/tasks/')) return []
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  assert.equal(v.isOpen(v.state.items[1]), false) // 排队中：不显示进展详情
  assert.equal(v.canToggle(v.state.items[1]), false)
  t2 = 'running'
  v.handleEvent(ev(2, 't1', 'status', { status: 'succeeded' }))
  await tick(); await tick()
  assert.equal(v.isOpen(v.state.items[1]), true)
  assert.ok(api.calls.includes('/tasks/t2/events'))
})

test('expanding a finished turn fetches once, folds back and can be retried after a failure', async () => {
  let fail = true
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1'), brief('t2')], remaining: 0, last_event_id: 1, session: {} }
    if (path === '/tasks/t1/events') return fail ? new Error('boom') : [ev(1, 't1')]
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  assert.equal(v.isOpen(v.state.items[0]), false) // 默认收起
  await v.toggle('t1')
  assert.equal(v.isOpen(v.state.items[0]), true)
  assert.equal(v.detail('t1').status, 'error')
  assert.equal(v.detail('t1').error, 'boom')
  fail = false
  await v.retry('t1')
  assert.equal(v.detail('t1').status, 'ready')
  await v.toggle('t1') // 收起
  assert.equal(v.isOpen(v.state.items[0]), false)
  await v.toggle('t1') // 再展开：用缓存
  assert.equal(api.calls.filter((p) => p === '/tasks/t1/events').length, 2)
  // 流里来的新事件追加进已展开的那一轮
  v.handleEvent(ev(5, 't1', 'compaction'))
  assert.deepEqual(v.detail('t1').events.map((e) => e.id), [1, 5])
})

test('a manually expanded turn stays open when the briefs are read again', async () => {
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1'), brief('t2')], remaining: 0, last_event_id: 1, session: {} }
    if (path === '/sessions/s1/turns?from=t2') return { items: [brief('t2'), brief('t3')], remaining: null, last_event_id: 1, session: {} }
    if (path.startsWith('/tasks/')) return []
    throw new Error('unexpected ' + path)
  })
  const v = createBriefViewer({ sessionId: 's1', get: api.get })
  await v.open()
  await v.toggle('t2')
  v.handleEvent(ev(2, 't3', 'status', { status: 'succeeded' }))
  await tick(); await tick()
  assert.deepEqual(v.state.items.map((t) => t.id), ['t1', 't2', 't3'])
  assert.equal(v.isOpen(v.state.items[1]), true)
  assert.equal(v.isOpen(v.state.items[2]), false) // 新来的轮次默认收起
})

test('a turn view is reused while its brief and events stay the same', async () => {
  const api = fakeApi((path) => {
    if (path === '/sessions/s1/turns?limit=50') return { items: [brief('t1')], remaining: 0, last_event_id: 1, session: {} }
    if (path === '/sessions/s1/turns?from=t1') return { items: [brief('t1')], remaining: null, last_event_id: 1, session: {} }
    if (path === '/tasks/t1/events') return [ev(1, 't1')]
    throw new Error('unexpected ' + path)
  })
  let built = 0
  const v = createBriefViewer({ sessionId: 's1', get: api.get, buildRows: (evs) => { built++; return evs.map((e) => e.id) } })
  await v.open()
  await v.toggle('t1')
  const first = v.turnView(v.state.items[0])
  assert.deepEqual(first.rows, [1])
  // 补拉换来新的对象，但内容一样：复用
  v.handleEvent(ev(2, 'other', 'status'))
  await tick(); await tick()
  assert.notEqual(v.state.items[0], first.task)
  assert.equal(v.turnView(v.state.items[0]), first)
  assert.equal(built, 1)
  // 事件变了：重建
  v.handleEvent(ev(3, 't1', 'llm_call'))
  const second = v.turnView(v.state.items[0])
  assert.notEqual(second, first)
  assert.deepEqual(second.rows, [1, 3])
})

test('events merge by id, in order, without duplicates', () => {
  assert.deepEqual(mergeEvents([ev(1, 't'), ev(3, 't')], [ev(2, 't'), ev(3, 't'), ev(4, 't')]).map((e) => e.id), [1, 2, 3, 4])
  assert.deepEqual(mergeEvents([], []), [])
})

test('the model path shows start model, switch count and final model (2026-12-27)', () => {
  assert.equal(briefLine(brief('t0', { models: [] })).modelPath, null)
  assert.deepEqual(briefLine(brief('t1', { models: ['GLM-5'] })).modelPath,
    { start: 'GLM-5', end: 'GLM-5', switches: 0, all: 'GLM-5' })
  assert.deepEqual(briefLine(brief('t2', { models: ['GLM-5', 'Kimi-K2', 'Qwen3'] })).modelPath,
    { start: 'GLM-5', end: 'Qwen3', switches: 2, all: 'GLM-5 → Kimi-K2 → Qwen3' })
  // 有 trace 的 failover 次数时以它为准
  assert.equal(briefLine(brief('t3', { models: ['GLM-5', 'Qwen3'], switches: 3 })).modelPath.switches, 3)
})

test('the info line says what happened in one row', () => {
  const ok = briefLine(brief('t1', { models: ['GLM-5', 'Kimi-K2'], switches: 2, compactions: 1, tool_calls: 12 }))
  assert.equal(ok.kind, 'succeeded')
  assert.equal(ok.models, 'GLM-5 → Kimi-K2')
  assert.equal(ok.switches, 2)
  assert.equal(ok.compactions, 1)
  assert.equal(ok.tools, 12)
  assert.equal(ok.duration, 12.5)
  const failed = briefLine(brief('t2', { status: 'failed', result: null, error: 'all models failed\ntrace line' }))
  assert.equal(failed.kind, 'failed')
  assert.equal(failed.error, 'all models failed')
  assert.equal(failed.errorFull, 'all models failed\ntrace line')
  const compact = briefLine(brief('t3', { mode: 'compact', compaction: { before_tokens: 42000, after_tokens: 3000 } }))
  assert.equal(compact.kind, 'compact')
  assert.deepEqual(compact.tokens, { before: 42000, after: 3000 })
  assert.equal(compact.status, 'succeeded')
  const queued = briefLine(brief('t4', { status: 'queued', started_at: null, finished_at: null, queue_position: 2 }))
  assert.equal(queued.kind, 'queued')
  assert.equal(queued.duration, null)
  assert.equal(queued.queuePosition, 2)
})

test('the reading position is kept when older turns go in above', () => {
  assert.equal(keepScroll({ top: 10, height: 1000 }, 1800), 810)
})
