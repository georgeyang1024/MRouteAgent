// 前端监听迟到的 shared_files 事件（decision-log §11 ③）：更新对应轮次的文件列表。
import test from 'node:test'
import assert from 'node:assert/strict'
import { applySharedFilesToTasks } from '../src/sharedEvents.js'

test('applySharedFilesToTasks updates only the matching task and returns a new list', () => {
  const tasks = [
    { id: 't1', shared_files: [] },
    { id: 't2', shared_files: ['a.txt'] },
  ]
  const out = applySharedFilesToTasks(tasks, 't1', ['report.html'])
  assert.notEqual(out, tasks)
  assert.deepEqual(out[0].shared_files, ['report.html'])
  assert.equal(out[1], tasks[1])
  assert.deepEqual(tasks[0].shared_files, []) // original untouched
})

test('applySharedFilesToTasks is a no-op when nothing changes or inputs are empty', () => {
  const tasks = [{ id: 't1', shared_files: ['report.html'] }]
  assert.equal(applySharedFilesToTasks(tasks, 't1', ['report.html']), tasks)
  assert.equal(applySharedFilesToTasks(tasks, 'nope', ['x']), tasks)
  assert.equal(applySharedFilesToTasks(tasks, '', ['x']), tasks)
  const out = applySharedFilesToTasks(tasks, 't1', ['a', 'b'])
  assert.deepEqual(out[0].shared_files, ['a', 'b'])
})
