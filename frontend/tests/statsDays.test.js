import test from 'node:test'
import assert from 'node:assert/strict'
import { dateRows, todayString } from '../src/statsDays.js'

const rows = [
  { date: '2026-12-02', prompt_tokens: 50, completion_tokens: 50, total_tokens: 100, cost: 1 },
  { date: '2026-12-04', prompt_tokens: 100, completion_tokens: 100, total_tokens: 200, cost: null },
  { date: '2026-12-05', prompt_tokens: 25, completion_tokens: 25, total_tokens: 50, cost: 2 },
  { date: '2026-12-06', prompt_tokens: 10, completion_tokens: 10, total_tokens: 20, cost: null },
]

test('date rows default descending order puts newest date first', () => {
  assert.deepEqual(dateRows(rows, { key: 'date', dir: 'desc' }, '2026-12-04').map((r) => r.date), [
    '2026-12-06', '2026-12-05', '2026-12-04', '2026-12-02',
  ])
})

test('ascending order flips dates', () => {
  assert.deepEqual(dateRows(rows, { key: 'date', dir: 'asc' }, '').map((r) => r.date), [
    '2026-12-02', '2026-12-04', '2026-12-05', '2026-12-06',
  ])
})

test('missing cost sorts last in both directions', () => {
  assert.deepEqual(dateRows(rows, { key: 'cost', dir: 'asc' }, '').map((r) => r.date), [
    '2026-12-02', '2026-12-05', '2026-12-04', '2026-12-06',
  ])
  assert.deepEqual(dateRows(rows, { key: 'cost', dir: 'desc' }, '').map((r) => r.date), [
    '2026-12-05', '2026-12-02', '2026-12-04', '2026-12-06',
  ])
})

test('weekday is local ISO weekday and today is injectable', () => {
  const r = dateRows([{ ...rows[1] }], { key: 'date', dir: 'desc' }, '2026-12-04')[0]
  assert.equal(r.weekday, 5)
  assert.equal(r.isToday, true)
  assert.equal(todayString(new Date(2026, 11, 4)), '2026-12-04')
})

test('weekend flag marks Saturday and Sunday', () => {
  const result = dateRows(rows, { key: 'date', dir: 'asc' }, '')
  assert.equal(result.find((r) => r.date === '2026-12-05').weekend, true)
  assert.equal(result.find((r) => r.date === '2026-12-06').weekend, true)
})

test('token bars share the busiest-day scale and cost is null without cost', () => {
  const result = dateRows(rows, { key: 'date', dir: 'asc' }, '')
  const busiest = result.find((r) => r.date === '2026-12-04')
  const half = result.find((r) => r.date === '2026-12-02')
  assert.equal(busiest.inPct + busiest.cachePct + busiest.outPct, 100)
  assert.equal(half.inPct + half.cachePct + half.outPct, 50)
  assert.equal(busiest.costPct, null)
})

test('cached input splits the input share from prompt tokens', () => {
  const withCache = [
    { date: '2026-12-02', prompt_tokens: 100, cached_tokens: 60, completion_tokens: 100,
      total_tokens: 200, cost: null },
  ]
  const r = dateRows(withCache, { key: 'date', dir: 'asc' }, '')[0]
  assert.equal(r.cached_tokens, 60)
  assert.equal(r.uncached_tokens, 40)
  assert.equal(r.cachePct, 30)
  assert.equal(r.inPct, 20)
  assert.equal(r.outPct, 50)
  assert.equal(r.inPct + r.cachePct + r.outPct, 100)
})
