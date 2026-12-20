// node --test: the trace subscription without a browser (ADR 0048).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { followTrace, singleFlight } from '../src/traceStream.js'

// A fake EventSource: every instance is recorded, the test drives it.
function harness(opts = {}) {
  const sources = []
  class FakeES {
    constructor(url) { this.url = url; this.closed = false; sources.push(this) }
    close() { this.closed = true }
    emit(ev) { this.onmessage?.({ data: JSON.stringify(ev) }) }
    fail() { this.onerror?.(new Error('dropped')) }
  }
  const timers = []
  const setTimer = (fn, ms) => { const t = { fn, ms, done: false }; timers.push(t); return t }
  const clearTimer = (t) => { t.done = true }
  const fire = (ms) => { // run the pending timers that were set for `ms`
    for (const t of timers.filter((x) => !x.done && x.ms === ms)) { t.done = true; t.fn() }
  }
  const got = { events: [], caught: [], down: [] }
  const sub = followTrace({
    path: '/sessions/s1/stream', limit: 3,
    onEvent: (ev) => got.events.push(ev),
    onCaughtUp: (x) => got.caught.push(x.initial),
    onDown: (d) => got.down.push(d),
    EventSourceImpl: FakeES, setTimer, clearTimer, ...opts,
  })
  const open = () => sources.filter((s) => !s.closed)
  return { sources, open, timers, fire, got, sub }
}
const stored = (id, type = 'llm_call') => ({ id, task_id: 't1', type, data: {} })
const CAUGHT = { type: 'caught_up' }

test('a short backlog is reported once, then live events follow', () => {
  const h = harness()
  assert.equal(h.sources[0].url, '/api/sessions/s1/stream?after=0&limit=3')
  h.sources[0].emit(stored(1))
  h.sources[0].emit(stored(2))
  h.sources[0].emit(CAUGHT)
  h.sources[0].emit({ id: null, task_id: 't1', type: 'delta', data: { kind: 'content', text: 'hi' } })
  h.sources[0].emit(stored(3))
  assert.deepEqual(h.got.events.map((e) => e.id), [1, 2, null, 3])
  assert.deepEqual(h.got.caught, [true])
  assert.equal(h.sources.length, 1)
})

test('a full batch closes its connection and pages on; only the last batch reports caught_up', () => {
  const h = harness()
  for (const id of [1, 2, 3]) h.sources[0].emit(stored(id))
  h.sources[0].emit(CAUGHT)
  assert.equal(h.sources[0].closed, true, 'the full batch is closed (ADR 0019)')
  assert.equal(h.sources[1].url, '/api/sessions/s1/stream?after=3&limit=3')
  assert.deepEqual(h.got.caught, [])
  h.sources[1].emit(stored(4))
  h.sources[1].emit(CAUGHT)
  assert.deepEqual(h.got.caught, [true])
  assert.equal(h.open().length, 1)
})

test('a dropped connection is reopened after the backoff from the last stored id, without replay', () => {
  const h = harness()
  h.sources[0].emit(stored(1))
  h.sources[0].emit(stored(2))
  h.sources[0].emit(CAUGHT)
  h.sources[0].fail()
  assert.equal(h.sources[0].closed, true, 'the browser does not reconnect it on its own')
  assert.equal(h.sources.length, 1, 'nothing reopens before the backoff')
  h.fire(1000)
  assert.equal(h.sources[1].url, '/api/sessions/s1/stream?after=2&limit=3')
  h.sources[1].emit(stored(3))
  h.sources[1].emit(CAUGHT)
  assert.deepEqual(h.got.events.map((e) => e.id), [1, 2, 3])
  assert.deepEqual(h.got.caught, [true, false], 'the catch-up after a reconnect is not the initial one')
})

test('a stored event already seen is dropped, whoever sends it again', () => {
  const h = harness()
  h.sources[0].emit(stored(5))
  h.sources[0].emit(stored(5))
  h.sources[0].emit(stored(4))
  h.sources[0].emit(stored(6))
  assert.deepEqual(h.got.events.map((e) => e.id), [5, 6])
})

test('a deletion marker with no transport id reaches onEvent after the same row id was consumed', () => {
  const h = harness()
  h.sources[0].emit({ id: 4, task_id: 't1', type: 'team_message', data: { id: 4, kind: 'user' } })
  h.sources[0].emit(CAUGHT)
  // 服务端删除标记的传输层 id 为 null（ADR 0129）：data.id 是已见过的行 id，
  // 若事件本身也带 id=4 会被 after 游标去重丢掉，导致撤回的行留在时间线上。
  h.sources[0].emit({ id: null, type: 'team_message', data: { id: 4, deleted: true } })
  assert.deepEqual(h.got.events.map((e) => [e.id, e.data?.id, e.data?.deleted]),
    [[4, 4, undefined], [null, 4, true]])
  assert.equal(h.sub.after, 4)
})

test('the backoff grows to 10 seconds while the service stays away, and resets after a catch-up', () => {
  const h = harness()
  const waits = []
  for (let i = 0; i < 6; i++) {
    h.sources.at(-1).fail()
    const t = h.timers.filter((x) => !x.done && x.ms !== 3000).at(-1)
    waits.push(t.ms)
    h.fire(t.ms)
  }
  assert.deepEqual(waits, [1000, 2000, 4000, 8000, 10000, 10000])
  h.sources.at(-1).emit(CAUGHT)
  h.sources.at(-1).fail()
  assert.equal(h.timers.filter((x) => !x.done && x.ms !== 3000).at(-1).ms, 1000)
})

test('the down notice shows only after 3 seconds and goes away when the stream is back', () => {
  const h = harness()
  h.sources[0].emit(CAUGHT)
  h.sources[0].fail()
  h.fire(1000) // reconnecting, not up yet
  assert.deepEqual(h.got.down, [])
  h.fire(3000)
  assert.deepEqual(h.got.down, [true])
  h.sources[1].emit(CAUGHT)
  assert.deepEqual(h.got.down, [true, false])
})

test('a short drop raises no notice', () => {
  const h = harness()
  h.sources[0].emit(CAUGHT)
  h.sources[0].fail()
  h.fire(1000)
  h.sources[1].emit(CAUGHT)
  h.fire(3000)
  assert.deepEqual(h.got.down, [])
})

test('stop closes the connection, cancels a pending reconnect and silences late messages', () => {
  const h = harness()
  const first = h.sources[0]
  first.emit(CAUGHT)
  first.fail()
  h.sub.stop()
  h.fire(1000)
  h.fire(3000)
  assert.equal(h.sources.length, 1, 'no reconnect after stop')
  first.emit(stored(9))
  assert.deepEqual(h.got.events, [])
  assert.deepEqual(h.got.down, [])
})

test('an endpoint without paging gets no limit and never pages', () => {
  const h = harness({ limit: null, path: '/tasks/t1/stream' })
  assert.equal(h.sources[0].url, '/api/tasks/t1/stream?after=0')
  for (const id of [1, 2, 3, 4, 5]) h.sources[0].emit(stored(id))
  h.sources[0].emit(CAUGHT)
  assert.equal(h.sources.length, 1)
  assert.deepEqual(h.got.caught, [true])
})

test('singleFlight runs at most one call at a time and one more after a burst', async () => {
  let calls = 0
  let release
  const fn = () => { calls++; return new Promise((r) => (release = r)) }
  const run = singleFlight(fn)
  const first = run()
  run(); run(); run() // a burst while the first is in flight
  assert.equal(calls, 1)
  release(); await new Promise((r) => setImmediate(r))
  assert.equal(calls, 2, 'one follow-up run for the whole burst')
  release(); await first
  assert.equal(calls, 2)
  run()
  assert.equal(calls, 3, 'idle again: the next call runs at once')
  release()
})

test('singleFlight keeps going after a failed refresh', async () => {
  let calls = 0
  const run = singleFlight(async () => { calls++; if (calls === 1) throw new Error('boom') })
  await run()
  await run()
  assert.equal(calls, 2)
})
