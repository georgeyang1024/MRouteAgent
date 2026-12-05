// 文件说明：node --test 测自研 Markdown 渲染器（md.js）的转义：列表项里出现的
// 尖括号必须当文字显示，不能变成真实的 HTML 元素（否则元素零高度、看不见也选不中复制）。
// 时间：2026-11-27
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderMarkdown } from '../src/md.js'

test('angle brackets in a list item stay text', () => {
  assert.equal(renderMarkdown('- 前端加 <video>、清扫策略'), '<ul><li>前端加 &lt;video&gt;、清扫策略</li></ul>')
  assert.equal(renderMarkdown('- 前端加 `<video>`、清扫策略'), '<ul><li>前端加 <code>&lt;video&gt;</code>、清扫策略</li></ul>')
})

test('raw HTML in a list item is inert, at any depth', () => {
  const html = renderMarkdown('- a <script>alert(1)</script>\n  - b <img src=x onerror=1>')
  assert.ok(!/<script|<img/.test(html), html)
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'), html)
  assert.ok(html.includes('&lt;img src=x onerror=1&gt;'), html)
})

test('an indented continuation line of a list item is escaped too', () => {
  assert.equal(renderMarkdown('- a\n  <b>c</b>'), '<ul><li>a<br>&lt;b&gt;c&lt;/b&gt;</li></ul>')
})

test('markdown inside a list item still works', () => {
  assert.equal(
    renderMarkdown('- **粗** [链接](https://example.com) `code`'),
    '<ul><li><strong>粗</strong> <a href="https://example.com" target="_blank" rel="noopener noreferrer">链接</a> <code>code</code></li></ul>',
  )
})

test('an ampersand in a list item is escaped once', () => {
  assert.equal(renderMarkdown('- AT&T'), '<ul><li>AT&amp;T</li></ul>')
})

// 空行分隔的列表（loose list）：空行不该吞掉紧跟其后的那一条
test('a blank line between list items keeps both items', () => {
  assert.equal(renderMarkdown('- a\n\n- b'), '<ul><li>a</li><li>b</li></ul>')
  assert.equal(renderMarkdown('- a\n\n- b\n- c'), '<ul><li>a</li><li>b</li><li>c</li></ul>')
  assert.equal(renderMarkdown('1. a\n\n2. b'), '<ol><li>a</li><li>b</li></ol>')
})

test('a blank line before an indented continuation keeps it', () => {
  assert.equal(renderMarkdown('- a\n\n  more'), '<ul><li>a<br>more</li></ul>')
  assert.equal(renderMarkdown('- a\n  first\n\n- b'), '<ul><li>a<br>first</li><li>b</li></ul>')
})

test('a blank line followed by a non-list block still ends the list', () => {
  assert.equal(renderMarkdown('- a\n\nplain'), '<ul><li>a</li></ul><p>plain</p>')
  assert.equal(renderMarkdown('- a\n\n# h'), '<ul><li>a</li></ul><h1>h</h1>')
  assert.equal(renderMarkdown('- a\n\n\n'), '<ul><li>a</li></ul>')
})