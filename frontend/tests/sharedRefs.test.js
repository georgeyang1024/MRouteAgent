// 文件说明：票 11 的共享文件纯逻辑（sharedRefs.js）与 Markdown 链接渲染（md.js 的
// sharedLinks 选项）。识别/替换用例与后端 test_shared_files.py 共用
// tests/shared_refs.json（ADR 0143 第 4 节「前后端共用这组用例」）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'
import {
  encodePath, sharedUrl, copyBase, sharedLinkMap, pathFromHref,
  previewKind, iframeKinds, fmtBytes, baseName, dirName, sfSendBlock, sfPaths, routeUpload,
} from '../src/sharedRefs.js'
import { renderMarkdown } from '../src/md.js'

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..')
const { share, cases } = JSON.parse(readFileSync(join(root, 'tests', 'shared_refs.json'), 'utf8'))

// -- 用例表：两边的口径一致 -----------------------------------------------------

test('shared_refs.json 的链接集合按首次出现去重排序，且每条至少出现一次或不替换', () => {
  for (const c of cases) {
    assert.ok(Array.isArray(c.files) && Array.isArray(c.linked) && Array.isArray(c.retargeted), c.name)
    assert.deepEqual([...new Set(c.linked)], c.linked, c.name)
    for (const p of c.linked) {
      assert.ok(c.files.includes(p), `${c.name}: ${p} 应在 files 里`)
      assert.ok(c.text.includes(p), `${c.name}: ${p} 应出现在正文里`)
    }
  }
})

/** 正文里被换成链接的路径集合（从 HTML 锚点取回）。 */
function linkedPaths(text, files) {
  const map = sharedLinkMap(files, share)
  const html = renderMarkdown(text, { sharedLinks: map })
  const paths = []
  for (const m of html.matchAll(/<a class="sf-inline-link" href="([^"]*)">/g)) {
    const p = pathFromHref(m[1])
    if (p && !paths.includes(p)) paths.push(p)
  }
  return { html, paths }
}

for (const c of cases) {
  test(`shared_refs: ${c.name}`, () => {
    const { html, paths } = linkedPaths(c.text, c.files)
    assert.deepEqual(paths, c.linked, html)
    // 已有链接的换目标：目标成了 /shared 地址、标签原样保留
    for (const p of c.retargeted) {
      const m = /<a href="(\/shared\/[^"#]*)(#[^"]*)?"/.exec(html)
      assert.ok(m, `${c.name}: ${html}`)
      assert.equal(pathFromHref(m[1]), p, html)
    }
    if (!c.retargeted.length) {
      const plain = /<a href="(?!https?:|mailto:)[^"]*"/.exec(html)
      const ok = !plain || c.linked.length
      assert.ok(ok, `${c.name}: 不该有换目标的锚点 ${html}`)
    }
  })
}

// -- 地址与路径 ----------------------------------------------------------------

test('encodePath 逐段转义、保留 /', () => {
  assert.equal(encodePath('sub dir/报告 v1.html'), 'sub%20dir/%E6%8A%A5%E5%91%8A%20v1.html')
  assert.equal(encodePath('a&b.html'), 'a%26b.html')
})

test('sharedUrl 与 pathFromHref 互逆', () => {
  const url = sharedUrl('SID', 'sub dir/报告.html')
  assert.equal(url, '/shared/SID/sub%20dir/%E6%8A%A5%E5%91%8A.html')
  assert.equal(pathFromHref(url), 'sub dir/报告.html')
  assert.equal(pathFromHref('/shared/SID/'), '')
  assert.equal(pathFromHref('/api/x'), '')
})

test('copyBase 用 public_url，去尾部 /；空则用当前地址', () => {
  assert.equal(copyBase('http://x.example:8730/', 'http://lan:8731'), 'http://x.example:8730')
  assert.equal(copyBase('', 'http://lan:8731'), 'http://lan:8731')
  assert.equal(sharedUrl('SID', 'a.txt', copyBase('', 'http://lan:8731')), 'http://lan:8731/shared/SID/a.txt')
})

test('sharedLinkMap：share_id 空串时不给映射（回复保持纯文字）', () => {
  assert.deepEqual(sharedLinkMap(['a.txt'], ''), {})
  const map = sharedLinkMap(['a.txt', 'a.txt', ''], 'SID')
  assert.deepEqual(map, { 'a.txt': '/shared/SID/a.txt' })
})

// -- 预览层分类 ----------------------------------------------------------------

test('previewKind 按扩展名分类', () => {
  assert.equal(previewKind('a.png'), 'image')
  assert.equal(previewKind('图标.svg'), 'image')
  assert.equal(previewKind('demo.mp3'), 'audio')
  assert.equal(previewKind('demo.mov'), 'video')
  assert.equal(previewKind('手册.pdf'), 'pdf')
  assert.equal(previewKind('page.htm'), 'html')
  assert.equal(previewKind('README.md'), 'markdown')
  assert.equal(previewKind('main.py'), 'text')
  assert.equal(previewKind('result.json'), 'text')
  assert.equal(previewKind('打包.zip'), 'other')
  assert.equal(previewKind('noext'), 'other')
})

test('iframeKinds 覆盖走服务端包装页的类型', () => {
  for (const k of ['html', 'markdown', 'text']) assert.ok(iframeKinds().includes(k))
})

// -- 大小与目录 ----------------------------------------------------------------

test('fmtBytes', () => {
  assert.equal(fmtBytes(0), '0 B')
  assert.equal(fmtBytes(999), '999 B')
  assert.equal(fmtBytes(1024), '1 KB')
  assert.equal(fmtBytes(1536), '1.5 KB')
  assert.equal(fmtBytes(5 * 1024 * 1024), '5 MB')
  assert.equal(fmtBytes(3.2 * 1024 ** 3), '3.2 GB')
})

test('baseName 与 dirName', () => {
  assert.equal(baseName('sub/报告.html'), '报告.html')
  assert.equal(baseName('a\\b.txt'), 'b.txt')
  assert.equal(dirName('sub/报告.html'), 'sub')
  assert.equal(dirName('a.txt'), '')
})

// -- 发送闸门（ux-review H2）---------------------------------------------------

test('sfSendBlock：上传中拦发送', () => {
  assert.equal(sfSendBlock([{ status: 'uploading' }], true), 'uploading')
  assert.equal(sfSendBlock([{ status: 'done' }], true), '')
  assert.equal(sfSendBlock([{ status: 'error' }, { status: 'error' }, { status: 'done' }], true), 2)
  assert.equal(sfSendBlock([{ status: 'done' }], false), 'needText')
  assert.equal(sfSendBlock([{ status: 'done' }], true, true), 'compact')
  assert.equal(sfSendBlock([], false), '')
})

test('sfPaths 只取完成项、按胶囊顺序', () => {
  const sfs = [
    { status: 'done', path: 'a.txt' },
    { status: 'error', path: 'b.txt' },
    { status: 'uploading', path: '' },
    { status: 'done', path: 'c d.md' },
  ]
  assert.deepEqual(sfPaths(sfs), ['a.txt', 'c d.md'])
})

// -- 上传分流 ------------------------------------------------------------------

test('routeUpload：图片走附件，SVG/HEIC 拒绝，其它都是共享文件', () => {
  assert.equal(routeUpload({ type: 'image/png', name: 'a.png' }), 'image')
  assert.equal(routeUpload({ type: '', name: 'a.jpg' }), 'image')
  assert.equal(routeUpload({ type: '', name: 'a.heic' }), 'heic')
  assert.equal(routeUpload({ type: 'image/svg+xml', name: 'a.svg' }), 'svg')
  assert.equal(routeUpload({ type: 'application/pdf', name: '手册.pdf' }), 'shared')
  assert.equal(routeUpload({ type: '', name: '数据.csv' }), 'shared')
  assert.equal(routeUpload({ isDirectory: true, name: 'x' }), 'dir')
})

// -- md.js：锚点与沙箱之外的行为 -----------------------------------------------

test('行内代码里的路径渲染成可点代码样式，不带 allow-same-origin 之类的东西', () => {
  const html = renderMarkdown('见 `report.html`。', { sharedLinks: sharedLinkMap(['report.html'], 'SID') })
  assert.equal(html, '<p>见 <code class="sf-inline-link"><a class="sf-inline-link" href="/shared/SID/report.html">report.html</a></code>。</p>')
})

test('已有链接只换目标、保留标签与片段', () => {
  const html = renderMarkdown('[报告](report.html#sec-2)。', { sharedLinks: sharedLinkMap(['report.html'], 'SID') })
  assert.equal(html, '<p><a href="/shared/SID/report.html#sec-2" target="_blank" rel="noopener noreferrer">报告</a>。</p>')
})

test('围栏代码块与 JSON 段落不换', () => {
  const html = renderMarkdown('```\nreport.html\n```', { sharedLinks: sharedLinkMap(['report.html'], 'SID') })
  assert.ok(!html.includes('sf-inline-link'), html)
  const json = renderMarkdown('{"result": "report.html"}', { sharedLinks: sharedLinkMap(['report.html'], 'SID') })
  assert.ok(!json.includes('sf-inline-link'), json)
})

test('不传 sharedLinks 时渲染结果与从前一致', () => {
  assert.equal(renderMarkdown('report.html'), '<p>report.html</p>')
})
