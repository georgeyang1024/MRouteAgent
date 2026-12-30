// 行为级只读断言（票 10 / P1）：用真实的 A2aSessions + SessionViewer 组件渲染一遍，
// 把 api 模块换成记录器，断言打开只读查看器后只发生读请求（get/listen），没有任何写方法。
// 无 DOM 依赖：SFC 用 @vue/compiler-sfc 现场编译，Vue 用 createRenderer 在内存宿主里挂载。
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
import { fileURLToPath } from 'node:url'
import { parse, compileScript } from '@vue/compiler-sfc'
import { createRenderer, nextTick } from 'vue'

const calls = (globalThis.__a2aViewerCalls = [])
const row = {
  id: 's1', agent: 'writer', title: 'Test conversation', context_id: 'ctx-1',
  token_name: 'tok', turns: 1, updated_at: 1798640000, status: 'done',
}
const agents = [
  { name: 'main', main: true, a2a: true, display_name: '通用 Agent', icon: '🤖', status: 'ok', problems: [], card_url: 'https://x.example/.well-known/agent-card.json' },
  { name: 'writer', main: false, a2a: true, display_name: 'Writer', icon: '🖊', status: 'ok', problems: [], card_url: 'https://x.example/a2a/agents/writer/.well-known/agent-card.json' },
]
function respond(path) {
  if (path === '/a2a/sessions') return { items: [row] }
  if (path === '/a2a/agents') return agents
  if (path.startsWith('/sessions/s1/turns')) return { items: [], remaining: 0, last_event_id: 0, session: { id: 's1', title: 'Test conversation' } }
  if (path === '/tasks/t1/events') return []
  return {}
}

const mockApiSource = `
const calls = globalThis.__a2aViewerCalls
const respond = globalThis.__a2aViewerRespond
const record = (method) => async (path) => { calls.push([method, path]); return respond(path) }
export const api = { get: record('get'), post: record('post'), put: record('put'), del: record('del') }
export function listen(path) { calls.push(['listen', path]); return () => {} }
export const permissions = { value: { admin: true, terminal: false } }
export const auth = { value: 'in' }
export const getToken = () => ''
export const uploadImage = async () => ({})
export const uploadFile = async () => ({})
`
globalThis.__a2aViewerRespond = respond

registerHooks({
  resolve(specifier, context, nextResolve) {
    // Vite 源码里相对导入省略 .js/.vue；Node 原生 ESM 需要补全扩展名
    if (specifier.startsWith('.') && !/\.[A-Za-z0-9]+$/.test(specifier)) {
      for (const ext of ['.js', '.vue']) {
        try { return nextResolve(specifier + ext, context) } catch { /* try next */ }
      }
    }
    return nextResolve(specifier, context)
  },
  load(url, context, nextLoad) {
    if (url.endsWith('/src/api.js')) {
      return { format: 'module', source: mockApiSource, shortCircuit: true }
    }
    if (url.endsWith('.vue')) {
      const filename = fileURLToPath(url)
      const source = readFileSync(filename, 'utf8')
      const { descriptor } = parse(source, { filename })
      const out = compileScript(descriptor, { id: 'a2a-viewer-test', inlineTemplate: true })
      return { format: 'module', source: out.content, shortCircuit: true }
    }
    return nextLoad(url, context)
  },
})

function makeHost() {
  const nodes = []
  const node = (tag, text = '') => {
    const n = { tag, text, props: {}, children: [], parent: null }
    return n
  }
  const removeFromParent = (el) => {
    const p = el.parent
    if (!p) return
    const i = p.children.indexOf(el)
    if (i >= 0) p.children.splice(i, 1)
    el.parent = null
  }
  const root = node('#root')
  const body = node('body')
  const host = {
    patchProp(el, key, prev, next) { el.props[key] = next },
    insert(el, parent, anchor) {
      removeFromParent(el)
      el.parent = parent
      if (anchor) {
        const i = parent.children.indexOf(anchor)
        if (i >= 0) parent.children.splice(i, 0, el)
        else parent.children.push(el)
      } else {
        parent.children.push(el)
      }
    },
    remove(el) { removeFromParent(el) },
    createElement(tag) { return node(tag) },
    createText(text) { return node('#text', text) },
    createComment(text) { return node('#comment', text) },
    setText(el, text) { el.text = text },
    setElementText(el, text) { el.children = text ? [Object.assign(node('#text', text), { parent: el })] : [] },
    parentNode(el) { return el.parent },
    nextSibling(el) {
      const p = el.parent
      if (!p) return null
      const i = p.children.indexOf(el)
      return p.children[i + 1] || null
    },
    querySelector(sel) { return sel === 'body' ? body : null },
    setScopeId(el, id) { el.props[id] = '' },
    cloneNode(el) { const c = node(el.tag, el.text); c.props = { ...el.props }; return c },
    insertStaticContent() { return [node('#static'), node('#static')] },
  }
  const { createApp } = createRenderer(host)
  return { createApp, root, body }
}

function walk(n, fn) {
  fn(n)
  for (const c of n.children || []) walk(c, fn)
}
const flush = async () => {
  for (let i = 0; i < 12; i++) { await Promise.resolve(); await nextTick() }
}

test('rendering the A2A conversation read-only viewer issues no write API calls', async () => {
  globalThis.EventSource = class {
    constructor(url) { this.url = url; globalThis.__a2aViewerSources.push(url) }
    close() {}
  }
  globalThis.__a2aViewerSources = []
  const { createApp, root, body } = makeHost()
  const { default: A2aSessions } = await import('../src/views/A2aSessions.vue')
  const app = createApp(A2aSessions)
  app.mount(root)
  await flush()

  // 列表加载完成：只发生了读请求
  assert.ok(calls.some(([m, p]) => m === 'get' && p === '/a2a/sessions'))
  assert.ok(calls.some(([m, p]) => m === 'get' && p === '/a2a/agents'))
  assert.deepEqual(calls.filter(([m]) => ['post', 'put', 'del'].includes(m)), [])

  // 点开只读查看器（列表行 tr.clickable 的 onClick）→ SessionViewer 挂载并加载这一会话
  let opened = false
  walk(root, (n) => {
    if (!opened && n.tag === 'tr' && typeof n.props.onClick === 'function') {
      n.props.onClick({})
      opened = true
    }
  })
  assert.equal(opened, true, 'list row click handler exists')
  await flush()

  assert.ok(calls.some(([m, p]) => m === 'get' && p.startsWith('/sessions/s1/turns')),
    'opening the viewer loads the session turns read-only')
  assert.ok(globalThis.__a2aViewerSources.some((u) => u.includes('/api/sessions/s1/stream')),
    'the read-only viewer opens the session stream')
  const writes = calls.filter(([m]) => ['post', 'put', 'del'].includes(m))
  assert.deepEqual(writes, [], 'no write request after rendering the read-only viewer')
  assert.ok(calls.some(([m]) => m === 'listen'), 'panel stream subscription stays read-only')
  app.unmount()
})
