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

// 2026-12-27：群里 @ 点名的显示——文本里存 @id（agent 文件名），渲染成
// 「@显示名(id)」的可点击链接（像 a 标签），点进该成员的对话。
const MENTIONS = {
  qa: { agent: 'qa', name: '测试工程师', href: '#/chat/s3' },
  main: { agent: 'main', name: '通用 agent', href: '#/chat/g0' },
  writer: { agent: 'writer', name: 'writer', href: '#/chat/s4' },
  '数据分析师': { agent: 'data-analyst', name: '数据分析师', href: '#/chat/s2' },
}

test('mentions render as clickable @id(display) anchors', () => {
  assert.equal(
    renderMarkdown('@qa 请测试', { mentions: MENTIONS }),
    '<p><a class="mention" href="#/chat/s3">@测试工程师(qa)</a> 请测试</p>',
  )
  // 句首、空白后、中文后都算点名；没有不同显示名时只写 @id；邮箱样子的 @ 不算
  assert.equal(
    renderMarkdown('请@main 看，@writer 写，x@qa.com 不算', { mentions: MENTIONS }),
    '<p>请<a class="mention" href="#/chat/g0">@通用 agent(main)</a> 看，<a class="mention" href="#/chat/s4">@writer</a> 写，x@qa.com 不算</p>',
  )
  // 旧消息里的显示名也识别，统一显示成 @显示名(id)
  assert.equal(
    renderMarkdown('交给你 @数据分析师 了', { mentions: MENTIONS }),
    '<p>交给你 <a class="mention" href="#/chat/s2">@数据分析师(data-analyst)</a> 了</p>',
  )
  // 行内代码、代码块、链接里与普通链接里的 @ 不替换
  assert.equal(renderMarkdown('`@qa`', { mentions: MENTIONS }), '<p><code>@qa</code></p>')
  assert.equal(renderMarkdown('```\n@qa\n```', { mentions: MENTIONS }), '<pre data-lang=""><code>@qa</code></pre>')
  assert.equal(renderMarkdown('[x](https://e.com/@qa)', { mentions: MENTIONS }),
    '<p><a href="https://e.com/@qa" target="_blank" rel="noopener noreferrer">x</a></p>')
  // 不在成员表里的 @ 原样保留；没有 mentions 表时什么都不改
  assert.equal(renderMarkdown('@nobody hi', { mentions: MENTIONS }), '<p>@nobody hi</p>')
  assert.equal(renderMarkdown('@qa hi'), '<p>@qa hi</p>')
  // 列表、表格、标题里同样渲染
  assert.equal(renderMarkdown('- @qa 测', { mentions: MENTIONS }),
    '<ul><li><a class="mention" href="#/chat/s3">@测试工程师(qa)</a> 测</li></ul>')
  assert.equal(renderMarkdown('# @qa 测'), '<h1>@qa 测</h1>')
  assert.equal(renderMarkdown('# @qa 测', { mentions: MENTIONS }),
    '<h1><a class="mention" href="#/chat/s3">@测试工程师(qa)</a> 测</h1>')
  assert.equal(renderMarkdown('| a |\n| - |\n| @qa |', { mentions: MENTIONS }),
    '<table><thead><tr><th>a</th></tr></thead><tbody><tr><td><a class="mention" href="#/chat/s3">@测试工程师(qa)</a></td></tr></tbody></table>')
})