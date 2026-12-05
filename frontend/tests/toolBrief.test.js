// 文件说明：node --test 测工具调用折叠行的参数摘要（ADR 0017「折叠行的路径显示」）：
// 哪些摘要算路径（从前面省略），哪些照旧在末尾省略。不需要浏览器。
// 时间：2026-11-20
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { toolBrief } from '../src/toolBrief.js'

const args = (obj) => JSON.stringify(obj)

test('a path argument is a path brief, whatever the tool', () => {
  const long = '/home/me/projects/mrouteagent/frontend/src/views/Chat.vue'
  // read / write / edit
  assert.deepEqual(toolBrief(args({ path: long, offset: 10 })), { text: long, path: true })
  assert.deepEqual(toolBrief(args({ path: 'a.txt', content: 'x'.repeat(1000) })), { text: 'a.txt', path: true })
  assert.deepEqual(toolBrief(args({ path: long, edits: [{ oldText: 'a', newText: 'b' }] })), { text: long, path: true })
  // view_image、execute_sql、glob：一样按 path 参数
  assert.deepEqual(toolBrief(args({ path: 'shot.png' })), { text: 'shot.png', path: true })
  assert.deepEqual(toolBrief(args({ path: 'data/app.db', sql: 'select 1' })), { text: 'data/app.db', path: true })
  assert.deepEqual(toolBrief(args({ pattern: '**/*.vue', path: 'frontend' })), { text: 'frontend', path: true })
  // 中文路径原样保留
  assert.deepEqual(toolBrief(args({ path: 'docs/adr/0060-语音输入.md' })), { text: 'docs/adr/0060-语音输入.md', path: true })
})

test('commands, queries, URLs and other briefs are not paths', () => {
  assert.deepEqual(toolBrief(args({ command: 'ls -la', path: '/tmp' })), { text: 'ls -la', path: false })
  assert.deepEqual(toolBrief(args({ query: 'mrouteagent adr' })), { text: 'mrouteagent adr', path: false })
  assert.deepEqual(toolBrief(args({ url: 'https://example.com/a/b' })), { text: 'https://example.com/a/b', path: false })
  // glob 不带 path 时摘要是 pattern
  assert.deepEqual(toolBrief(args({ pattern: '**/*.vue' })), { text: '**/*.vue', path: false })
  // 第一个参数不是字符串时按 JSON 显示
  assert.deepEqual(toolBrief(args({ tasks: [{ prompt: 'x' }] })), { text: '[{"prompt":"x"}]', path: false })
})

test('empty or unusual arguments fall back like before', () => {
  assert.deepEqual(toolBrief(args({ path: '' })), { text: '', path: false })
  assert.deepEqual(toolBrief(args({})), { text: '', path: false })
  assert.deepEqual(toolBrief('not json'), { text: 'not json', path: false })
  assert.deepEqual(toolBrief('null'), { text: 'null', path: false })
  assert.deepEqual(toolBrief(undefined), { text: '', path: false })
})
