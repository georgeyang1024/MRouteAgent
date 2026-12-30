// node --test: the image rules of the composer (ADR 0053), without a browser.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { MAX_SIDE, PNG_LIMIT, classifyFile, classifyPath, fitSize, packDraft, pickFormat, routeFile, taskImages, thumbBox, unpackDraft } from '../src/images.js'

test('an image within the limit keeps its size: never scaled up', () => {
  assert.deepEqual(fitSize(800, 600), { width: 800, height: 600 })
  assert.deepEqual(fitSize(1200, 1200), { width: 1200, height: 1200 })
  assert.deepEqual(fitSize(10, 1), { width: 10, height: 1 })
})

test('the longest side is brought down to 1200, the aspect ratio kept', () => {
  assert.equal(MAX_SIDE, 1200)
  assert.deepEqual(fitSize(4000, 3000), { width: 1200, height: 900 })
  assert.deepEqual(fitSize(3000, 4000), { width: 900, height: 1200 })
  assert.deepEqual(fitSize(2400, 2400), { width: 1200, height: 1200 })
  // a long screenshot: the height is the longest side
  assert.deepEqual(fitSize(1080, 8000), { width: 162, height: 1200 })
})

test('a very thin image keeps at least one pixel on its short side', () => {
  assert.deepEqual(fitSize(100000, 10), { width: 1200, height: 1 })
  assert.deepEqual(fitSize(10, 100000), { width: 1, height: 1200 })
})

test('PNG up to 1 MB stays PNG, above it becomes JPEG', () => {
  assert.equal(pickFormat(1000), 'image/png')
  assert.equal(pickFormat(PNG_LIMIT), 'image/png')
  assert.equal(pickFormat(PNG_LIMIT + 1), 'image/jpeg')
})

test('HEIC and SVG are refused, other images accepted, anything else is not an image', () => {
  assert.equal(classifyFile({ type: 'image/png', name: 'a.png' }), 'image')
  assert.equal(classifyFile({ type: 'image/gif', name: 'a.gif' }), 'image')
  assert.equal(classifyFile({ type: 'image/bmp', name: 'a.bmp' }), 'image')
  assert.equal(classifyFile({ type: 'image/heic', name: 'IMG_1.HEIC' }), 'heic')
  assert.equal(classifyFile({ type: 'image/heif', name: 'x' }), 'heic')
  assert.equal(classifyFile({ type: '', name: 'IMG_2.heic' }), 'heic')
  assert.equal(classifyFile({ type: 'image/svg+xml', name: 'logo.svg' }), 'svg')
  assert.equal(classifyFile({ type: '', name: 'logo.SVG' }), 'svg')
  assert.equal(classifyFile({ type: '', name: 'shot.jpeg' }), 'image') // no type from the drop: the extension decides
  assert.equal(classifyFile({ type: 'application/pdf', name: 'a.pdf' }), 'other')
  assert.equal(classifyFile({ type: '', name: 'notes.txt' }), 'other')
})

test('with the image switch on every kind routes as it did (spec 0103)', () => {
  assert.deepEqual(routeFile('image', true), { route: 'image', asFile: false })
  assert.deepEqual(routeFile('other', true), { route: 'file', asFile: false })
  assert.deepEqual(routeFile('heic', true), { route: 'refused', asFile: false })
  assert.deepEqual(routeFile('svg', true), { route: 'refused', asFile: false })
  assert.deepEqual(routeFile('dir', true), { route: 'dir', asFile: false })
})

test('with the switch off an image becomes a file reference, and is marked (spec 0103)', () => {
  assert.deepEqual(routeFile('image', false), { route: 'file', asFile: true })
  assert.deepEqual(routeFile('other', false), { route: 'file', asFile: false })
  // HEIC/SVG stay refused in either position: they are images, not references
  assert.deepEqual(routeFile('heic', false), { route: 'refused', asFile: false })
  assert.deepEqual(routeFile('svg', false), { route: 'refused', asFile: false })
  assert.deepEqual(routeFile('dir', false), { route: 'dir', asFile: false })
})

test('a draft without images is stored as plain text, as before', () => {
  assert.equal(packDraft('hello', []), 'hello')
  assert.equal(packDraft('', []), '')
  assert.equal(packDraft('', undefined), '')
})

test('a draft with images keeps their ids and sizes and comes back the same', () => {
  const packed = packDraft('look', [{ id: 'ab.png', width: 10, height: 20, url: 'blob:x', status: 'done' }])
  assert.deepEqual(packed, { text: 'look', images: [{ id: 'ab.png', width: 10, height: 20 }] })
  // 票 11：草稿多带一份共享文件胶囊（空时不写键），解包回统一的形状
  assert.deepEqual(unpackDraft(JSON.parse(JSON.stringify(packed))), { ...packed, shared: [] })
  // images alone are a draft too
  assert.deepEqual(packDraft('', [{ id: 'c.jpg', width: 1, height: 1 }]), { text: '', images: [{ id: 'c.jpg', width: 1, height: 1 }] })
})

test('a draft with shared files keeps their paths and sizes (票 11)', () => {
  const packed = packDraft('看看', [], [{ status: 'done', path: 'sub/report.html', size: 2048, name: 'report.html' }])
  assert.deepEqual(packed, { text: '看看', images: [], shared: [{ path: 'sub/report.html', size: 2048, name: 'report.html' }] })
  assert.deepEqual(unpackDraft(JSON.parse(JSON.stringify(packed))), packed)
  // 没完成的（error/uploading）不进草稿
  const mixed = packDraft('x', [], [
    { status: 'uploading', path: '', name: 'a.txt' },
    { status: 'error', path: '', name: 'b.txt' },
    { status: 'done', path: 'ok.md', size: 3, name: 'ok.md' },
  ])
  assert.deepEqual(mixed, { text: 'x', images: [], shared: [{ path: 'ok.md', size: 3, name: 'ok.md' }] })
})

test('a stored draft of an older panel or a broken one unpacks safely', () => {
  assert.deepEqual(unpackDraft('just text'), { text: 'just text', images: [], shared: [] })
  assert.deepEqual(unpackDraft(undefined), { text: '', images: [], shared: [] })
  assert.deepEqual(unpackDraft({ text: 5, images: [null, { id: 3 }, { id: 'ok.png' }] }),
    { text: '', images: [{ id: 'ok.png', width: 0, height: 0 }], shared: [] })
})

test('a task row lists its images, sized or not', () => {
  assert.deepEqual(taskImages({ attachments: [{ id: 'a.png', mime: 'image/png', width: 3, height: 4, missing: true }] }),
    [{ id: 'a.png', width: 3, height: 4, missing: true }])
  assert.deepEqual(taskImages({ attachments: '["b.jpg"]' }), [{ id: 'b.jpg', width: 0, height: 0, missing: false }])
  assert.deepEqual(taskImages({ attachments: 'not json' }), [])
  assert.deepEqual(taskImages({}), [])
})

test('a thumbnail is as wide as its aspect ratio, within bounds; square when unknown', () => {
  assert.deepEqual(thumbBox(1200, 900, 72), { width: 96, height: 72 })
  assert.deepEqual(thumbBox(0, 0, 72), { width: 72, height: 72 })
  assert.deepEqual(thumbBox(10000, 10, 72), { width: 180, height: 72 })
  assert.deepEqual(thumbBox(10, 10000, 72), { width: 36, height: 72 })
})

test('classifyPath sorts a dragged path by its extension, like classifyFile sorts a File', () => {
  assert.equal(classifyPath('/home/x/report.pdf'), 'other')
  assert.equal(classifyPath('/home/x/a.png'), 'image')
  assert.equal(classifyPath('C:\\r\\a.jpeg'), 'image')
  assert.equal(classifyPath('/x/a.heic'), 'heic')
  assert.equal(classifyPath('/x/a.svgz'), 'svg')
  assert.equal(classifyPath('/x/no-ext'), 'other')
  assert.equal(classifyPath(''), 'other')
})
