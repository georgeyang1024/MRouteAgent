// 票 11 返工（ADR 0143 定稿）：图片开关开→附件；关→非 SVG/HEIC 走共享文件+提示；SVG/HEIC 不支持。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('Chat routes images by the vision switch: on = attachment, off = shared file with the note', () => {
  const src = read('../src/views/Chat.vue')
  // addFiles (browser pick/drop/paste) and addRefPaths (desktop drop) both gate image on visionOn
  assert.equal(src.split("route === 'image' && visionOn.value").length - 1, 1)
  assert.equal(src.split("kind === 'image' && visionOn.value").length - 1, 1)
  // vision-off image falls through to startShared and shows chat.imageAsFile
  assert.match(src, /if \(route === 'image'\) notes\.push\(t\('chat\.imageAsFile'\)\)\s*startShared\(file\)/)
  assert.match(src, /if \(kind === 'image'\) notes\.push\(t\('chat\.imageAsFile'\)\)\s*startShared\(file\)/)
  // SVG/HEIC refused before routing in both paths
  assert.match(src, /route === 'heic' \|\| route === 'svg'/)
  assert.match(src, /kind === 'heic'/)
})

test('i18n carries the new shared-file wording in both languages', () => {
  const i18n = read('../src/i18n.js')
  assert.match(i18n, /imageAsFile: 'The image switch is off; sending this image as a shared file/)
  assert.match(i18n, /imageAsFile: '图片开关关着，按共享文件发送（模型可用路径读取）'/)
})
