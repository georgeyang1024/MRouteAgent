// 2026-12-30：聊天界面不再单独显示电脑胶囊，电脑图标并在 agent 名字胶囊里
// （名字后、转圈/状态点前）；只读源码断言，防止回退成两颗胶囊。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const chat = readFileSync(new URL('../src/views/Chat.vue', import.meta.url), 'utf8')
const turn = readFileSync(new URL('../src/components/ChatTurn.vue', import.meta.url), 'utf8')
const css = readFileSync(new URL('../src/style.css', import.meta.url), 'utf8')

test('the computer is an icon inside the agent chip in chat, not a separate capsule', () => {
  assert.doesNotMatch(chat, /class="pc-chip"/)
  assert.doesNotMatch(turn, /class="pc-chip"/)
  assert.match(chat, /class="agent-chip"[^>]*>\s*<span class="nm">/)
  assert.match(chat, /class="pc-ico"/)
  assert.match(turn, /class="pc-ico"/)
  assert.match(css, /\.agent-chip \.pc-ico \{/)
  assert.match(css, /\.agent-chip \.pc-ico\.bad \{/)
})
