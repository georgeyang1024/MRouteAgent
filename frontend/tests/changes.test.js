// node --test: the pure helpers of the changes drawer (spec 0113), without a browser.
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { fileFlags, fileParts, gitDiffBlocks, gitFlags, recordLines } from '../src/changes.js'

test('fileParts splits name and dir; a bare name has no dir', () => {
  assert.deepEqual(fileParts('/a/b/c.py'), { name: 'c.py', dir: '/a/b' })
  assert.deepEqual(fileParts('README'), { name: 'README', dir: '' })
})

test('recordLines: an edit record is a line diff of oldText → newText', () => {
  const lines = recordLines({ tool: 'edit', oldText: 'one\ntwo\n', newText: 'one\n2\n' })
  assert.deepEqual(lines.map((l) => l.sign + l.text), [' one', '-two', '+2'])
})

test('recordLines: a write record shows every line as an addition; empty content gives one empty + line', () => {
  assert.deepEqual(recordLines({ tool: 'write', content: 'a\nb\n' }).map((l) => l.sign), ['+', '+'])
  assert.deepEqual(recordLines({ tool: 'write', content: '' }).map((l) => l.sign + l.text), ['+'])
})

test('recordLines of a huge record falls back to whole-block in/out instead of an LCS blow-up', () => {
  const big = 'x\n'.repeat(600)
  const lines = recordLines({ tool: 'edit', oldText: big, newText: big })
  assert.ok(lines.length > 0)
})

test('gitDiffBlocks: per-hunk lines with old/new start numbers, headers dropped', () => {
  const text = [
    'diff --git a/a.txt b/a.txt', 'index 111..222 100644', '--- a/a.txt', '+++ b/a.txt',
    '@@ -1,2 +1,2 @@', ' one', '-two', '+2', '@@ -10 +10,2 @@', '+ten',
  ].join('\n')
  const blocks = gitDiffBlocks(text)
  assert.equal(blocks.length, 2)
  assert.deepEqual(blocks[0], { oldStart: 1, newStart: 1, lines: [
    { sign: ' ', text: 'one' }, { sign: '-', text: 'two' }, { sign: '+', text: '2' } ] })
  assert.deepEqual(blocks[1], { oldStart: 10, newStart: 10, lines: [{ sign: '+', text: 'ten' }] })
})

test('fileFlags of the backend file views', () => {
  assert.deepEqual(fileFlags({ isNew: true, status: 'ok', records: [{ reverted: false, oversized: false }] }), ['new'])
  assert.deepEqual(fileFlags({ isNew: false, status: 'conflict', records: [{ reverted: false, oversized: false }] }), ['conflict'])
  // 不可重建：有超大记录；全部撤回：另一个徽标
  assert.deepEqual(fileFlags({ isNew: false, status: 'ok', records: [{ reverted: false, oversized: true }] }), ['unrec'])
  assert.deepEqual(fileFlags({ isNew: false, status: 'ok', records: [{ reverted: true, oversized: false }] }), ['reverted'])
  assert.deepEqual(fileFlags({ isNew: false, status: 'gone', records: [] }), ['gone'])
})

test('gitFlags: staged/untracked/binary/oversized in order', () => {
  assert.deepEqual(gitFlags({ staged: true, untracked: false, binary: false, oversized: false }), ['staged'])
  assert.deepEqual(gitFlags({ staged: false, untracked: true, binary: false, oversized: false }), ['untracked'])
  assert.deepEqual(gitFlags({ staged: false, untracked: false, binary: true, oversized: true }), ['binary', 'oversized'])
  assert.deepEqual(gitFlags(null), [])
})
