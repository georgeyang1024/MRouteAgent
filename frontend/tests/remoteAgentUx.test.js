// ux-review 补充走查 R1–R6（票 15 收口）：远程 Agent 新建对话不误报、测试连接/结果/令牌/协议、
// 胶囊徽标 title、通用 Agent 术语间距。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('R1: a remote agent in the new-conversation dialog is never reported as broken', () => {
  const src = read('../src/views/Chat.vue')
  assert.match(src, /const agentPreviewRemote = computed\(\(\) => !!agentPreview\.value && isRemoteAgent\(agentPreview\.value\)\)/)
  assert.match(src, /<template v-if="agentPreviewRemote">[\s\S]*?remoteAgent\.noYaml/)
  assert.match(src, /<label v-if="useDialogAgent && agentPreviewRemote"[\s\S]*?chat\.remoteModelHint/)
  // 本地 brief 错误只在其非远程分支
  const start = src.indexOf('<template v-if="useDialogAgent">')
  const remote = src.indexOf('<template v-if="agentPreviewRemote">', start)
  const brief = src.indexOf("brief?.status !== 'ok'", start)
  const localBranch = src.lastIndexOf('<template v-else>', brief)
  assert.ok(remote > start && localBranch > remote && brief > localBranch)
})

test('R2/R3/R4: remote agent editor probes with url+protocol, single result line with version, fresh results and clear-token', () => {
  const src = read('../src/components/RemoteAgentEditor.vue')
  assert.match(src, /import \{[\s\S]*probeSummary[\s\S]*remoteProbeOk/)
  assert.match(src, /const probeOk = computed\(\(\) => remoteProbeOk\(form\)\)/)
  assert.match(src, /if \(!remoteProbeOk\(form\)\) return/)
  assert.match(src, /probe\.value = out\?\.ok[\s\S]*probeSummary\(out\.card\)/)
  assert.match(src, /:disabled="probing \|\| !probeOk"/)
  assert.match(src, /aria-live="polite"/)
  const tpl = src.slice(src.indexOf('<template>'))
  assert.equal(tpl.split("t('remoteAgent.probeOk')").length - 1, 1) // 模板里不再重复「已连上。名片：」
  assert.match(src, /watch\(\(\) => \[form\.url, form\.protocol, form\.token, clearToken\.value\], \(\) => \{ probe\.value = null \}\)/)
  assert.match(src, /watch\(clearToken, \(on\) => \{ if \(on\) form\.token = '' \}\)/)
  assert.match(src, /:disabled="clearToken"/)
  assert.match(src, /remoteAgent\.protocolHint/)
})

test('R5: the A2A capsule badge carries the remote service URL as its title', () => {
  const src = read('../src/views/Chat.vue')
  const hits = src.split("t('remoteAgent.badgeTitle', { url: sessionRemoteUrl })").length - 1
  assert.equal(hits, 2)
  assert.match(src, /const sessionRemoteUrl = computed\(\(\) => \{[\s\S]*?remote\?\.url \|\| info\.url/)
})

test('R6: no "通用Agent" without the space left in interface strings or the completion fallback', () => {
  for (const file of ['../src/i18n.js', '../src/agentComplete.js']) {
    const text = read(file)
    assert.doesNotMatch(text, /通用Agent/, `${file} keeps the space in 通用 Agent`)
  }
  const i18n = read('../src/i18n.js')
  assert.match(i18n, /通用 Agent/)
})

test('RemoteAgentEditor.vue compiles as an SFC', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  const filename = fileURLToPath(new URL('../src/components/RemoteAgentEditor.vue', import.meta.url))
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  assert.deepEqual(errors, [])
  compileScript(descriptor, { id: 'remote-editor-test' })
  const out = compileTemplate({ source: descriptor.template.content, filename, id: 'remote-editor-test' })
  assert.deepEqual(out.errors, [])
})
