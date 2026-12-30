// node --test: the file-reference rules of the composer (spec 0103), without a browser.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { classifyFile, packDraft, routeFile, unpackDraft } from '../src/images.js'
import { MAX_FILE_REFS, countFileRefs, insertFileRef, makeFileRefToken, parseFileRefs, refLabel, removeFileRef } from '../src/fileRefs.js'

test('a dropped folder is told apart from images and ordinary files', () => {
  // directories arrive as webkitGetAsEntry results: a name, no type, isDirectory set
  assert.equal(classifyFile({ isDirectory: true, name: 'photos' }), 'dir')
  assert.equal(classifyFile({ isDirectory: false, type: '', name: 'x' }), 'other')
  // the image branches are unchanged
  assert.equal(classifyFile({ type: 'image/png', name: 'a.png' }), 'image')
  assert.equal(classifyFile({ type: 'image/heic', name: 'IMG_1.HEIC' }), 'heic')
  assert.equal(classifyFile({ type: '', name: 'logo.svg' }), 'svg')
  // any other file — pdf, script, no extension — is a reference candidate, never refused
  assert.equal(classifyFile({ type: 'application/pdf', name: 'a.pdf' }), 'other')
  assert.equal(classifyFile({ type: '', name: 'notes.py' }), 'other')
  assert.equal(classifyFile({ type: '', name: 'README' }), 'other')
})

test('a reference goes in as [文件 path]; a path with ] is plain text', () => {
  assert.equal(makeFileRefToken('/data/files/ab12cd34.pdf'), '[文件 /data/files/ab12cd34.pdf]')
  // the token ends at the first ], so such a path must not be wrapped (spec 0103)
  assert.equal(makeFileRefToken('/tmp/we]ird.txt'), '/tmp/we]ird.txt')
})

test('parsing finds every token in order, with its positions', () => {
  const text = 'look:\n[文件 /a/one.py]\nand\n[文件 /b/two.pdf]\ntail'
  const refs = parseFileRefs(text)
  assert.deepEqual(refs.map((r) => r.path), ['/a/one.py', '/b/two.pdf'])
  for (const r of refs) assert.equal(text.slice(r.start, r.end), '[文件 ' + r.path + ']')
  // paths with spaces and CJK keep working; an empty token is not a reference
  assert.deepEqual(parseFileRefs('[文件 /a/my file.txt]')[0].path, '/a/my file.txt')
  assert.deepEqual(parseFileRefs('[文件 ]'), [])
  assert.deepEqual(parseFileRefs('no tokens here'), [])
  assert.deepEqual(parseFileRefs(null), [])
})

test('insert keeps each reference on a line of its own', () => {
  assert.equal(insertFileRef('', '/a.py'), '[文件 /a.py]')
  assert.equal(insertFileRef('hello', '/a.py'), 'hello\n[文件 /a.py]')
  assert.equal(insertFileRef('hello\n', '/a.py'), 'hello\n[文件 /a.py]')
})

test('removing the i-th reference takes its line, never joining two lines', () => {
  const tok = (p) => '[文件 ' + p + ']'
  // alone on its last line: the text is left as it was before the insert
  assert.equal(removeFileRef('hello\n' + tok('/a.py'), 0), 'hello')
  // between two lines of real text: exactly one newline survives, "ab" must not happen
  assert.equal(removeFileRef('a\n' + tok('/b') + '\nc', 0), 'a\nc')
  // first line of the text: removing it leaves no blank leading line
  assert.equal(removeFileRef(tok('/a.py') + '\nb', 0), 'b')
  // only the asked-for one goes, even when two references are the same path
  const both = insertFileRef(insertFileRef('x', '/same'), '/same')
  assert.equal(countFileRefs(both), 2)
  assert.equal(removeFileRef(both, 0), 'x\n' + tok('/same'))
  // an index past the end changes nothing; a token typed mid-line is removed as-is
  assert.equal(removeFileRef('a\nb', 3), 'a\nb')
  assert.equal(removeFileRef('see [文件 /m.py] inline', 0), 'see  inline')
})

test('the cap counts the tokens in the text: ten per message', () => {
  assert.equal(MAX_FILE_REFS, 10)
  let text = ''
  for (let i = 0; i < 9; i++) text = insertFileRef(text, '/f/' + i)
  assert.equal(countFileRefs(text), 9) // room for one more, not two
  const full = insertFileRef(text, '/f/9')
  assert.equal(countFileRefs(full), MAX_FILE_REFS)
})

test('a draft round-trips its references: the text keeps them, no new stored form', () => {
  const draftText = insertFileRef(insertFileRef('read these', '/data/files/ab12.pdf'), '/tmp/x.py')
  // no images: the draft is stored as the plain string older panels used — tokens and all
  const packed = packDraft(draftText, [])
  assert.equal(packed, draftText)
  // what localStorage makes of it comes back with every token intact
  const back = unpackDraft(JSON.parse(JSON.stringify(packed)))
  assert.deepEqual(back, { text: draftText, images: [], shared: [] })
  // and in the object form (images alongside), the text still rides along unchanged
  const packedIm = packDraft(draftText, [{ id: 'im1', width: 4, height: 3 }])
  const backIm = unpackDraft(JSON.parse(JSON.stringify(packedIm)))
  assert.equal(backIm.text, draftText)
  assert.deepEqual(backIm.images, [{ id: 'im1', width: 4, height: 3 }])
  // after the round trip the chips still parse and delete from the restored text
  assert.equal(countFileRefs(back.text), 2)
  assert.equal(removeFileRef(back.text, 0).includes('/data/files/ab12.pdf'), false)
})

test('a chip shows the last segment of its path', () => {
  assert.equal(refLabel('/data/files/ab12cd34.pdf'), 'ab12cd34.pdf')
  assert.equal(refLabel('C:\\Users\\me\\report.docx'), 'report.docx')
  assert.equal(refLabel('/srv/data/'), 'data') // a trailing separator is not the name
  assert.equal(refLabel('plain.py'), 'plain.py')
})

// The addFiles loop of Chat.vue against classifyFile + routeFile, with the two
// uploads stubbed out: which bucket each dropped file lands in, and whether the
// pure "image as file path" note fires (spec 0103, ticket 03). addFiles itself is
// .vue setup code and, like the rest of the panel, has no DOM harness to run in.
function adopt(files, visionOn) {
  const out = { images: [], refs: [], refused: [], asFile: false }
  for (const file of files) {
    const { route, asFile } = routeFile(classifyFile(file), visionOn)
    if (route === 'image') out.images.push(file.name)
    else if (route === 'refused') out.refused.push(file.name)
    else if (route === 'file') {
      out.refs.push(file.name)
      if (asFile) out.asFile = true
    }
  }
  return out
}

const png = { type: 'image/png', name: 'shot.png' }
const pdf = { type: 'application/pdf', name: 'paper.pdf' }
const heic = { type: 'image/heic', name: 'IMG_1.HEIC' }
const svg = { type: '', name: 'logo.svg' }

test('switch off: a dropped image becomes a file reference and the note is marked', () => {
  assert.deepEqual(adopt([png], false), { images: [], refs: ['shot.png'], refused: [], asFile: true })
})

test('switch off: a mixed batch is not held back — image and file both become references', () => {
  assert.deepEqual(adopt([png, pdf], false), { images: [], refs: ['shot.png', 'paper.pdf'], refused: [], asFile: true })
  assert.deepEqual(adopt([pdf, png], false), { images: [], refs: ['paper.pdf', 'shot.png'], refused: [], asFile: true })
})

test('switch on: behaviour is unchanged — images are attachments, files references', () => {
  assert.deepEqual(adopt([png, pdf], true), { images: ['shot.png'], refs: ['paper.pdf'], refused: [], asFile: false })
})

test('HEIC and SVG stay refused whatever the switch, and fire no file note', () => {
  for (const visionOn of [true, false]) {
    const got = adopt([heic, svg, png], visionOn)
    assert.deepEqual(got.refused, ['IMG_1.HEIC', 'logo.svg'])
    assert.equal(got.asFile, !visionOn) // only the raster image turned file, never the refused pair
    assert.deepEqual(got.images, visionOn ? ['shot.png'] : [])
  }
})