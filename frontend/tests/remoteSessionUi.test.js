// 票 15 / ui-spec §12.5：远程 A2A Agent 会话的输入区收口（+ 菜单上传项、缓存命中率、旧文件引用）。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('remote A2A sessions: upload menu item is first and disabled with the remote hint', () => {
  const src = read('../src/views/Chat.vue')
  const menu = src.slice(src.indexOf("v-if=\"menu === 'main'\""), src.indexOf("v-else-if=\"menu === 'skills'\""))
  const upload = menu.indexOf('@click="pickImages"')
  const voice = menu.indexOf('@click="showVoiceHelp"')
  assert.ok(upload > 0 && voice > upload, 'upload item comes before voice input')
  assert.match(menu, /:disabled="sessionRemote \|\| !uploadAllowed"/)
  assert.match(menu, /sessionRemote \? t\('chat\.remoteNoAttach'\)/)
})

test('remote A2A sessions: session settings hide the agent config card and model hint', () => {
  const src = read('../src/views/Chat.vue')
  const start = src.indexOf('<template v-if="sessionIsAgent">')
  const block = src.slice(start, src.indexOf('<template v-else>', start))
  assert.match(block, /<template v-if="!sessionRemote">/)
  assert.match(block, /<AgentConfigCard[\s\S]*?agentModelSwapHint/)
})

test('remote A2A sessions: cache hit rate and context block are hidden', () => {
  const src = read('../src/views/Chat.vue')
  assert.match(src, /<div v-if="context && !sessionRemote" class="ctx"/)
  assert.match(src, /<span v-if="!sessionRemote" class="cache-hit small muted"/)
})

test('remote A2A sessions: draft [file path] chips turn red and block sending', () => {
  const src = read('../src/views/Chat.vue')
  const css = read('../src/style.css')
  assert.match(src, /class="ref-chip" :class="\{ bad: sessionRemote \}"/)
  assert.match(src, /sessionRemote \? t\('chat\.remoteRefBlocked'\) : r\.path/)
  assert.match(src, /if \(sessionRemote\.value && fileRefs\.value\.length\) \{[\s\S]*?composerNote\.value = \{ text: t\('chat\.remoteRefBlocked'\) \}[\s\S]*?return/)
  assert.match(css, /\.ref-chip\.bad \{[^}]*border-color: var\(--err\)[^}]*color: var\(--err\)/)
  const i18n = read('../src/i18n.js')
  assert.equal(i18n.split('remoteRefBlocked:').length - 1, 2)
})
