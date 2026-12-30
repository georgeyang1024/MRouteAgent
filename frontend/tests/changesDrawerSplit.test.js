// 票 06 前端：改动抽屉按需加载、折叠过期、2 秒合并刷新、中止在途、单文件 diff 与双栏布局。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const read = (rel) => readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf8')

test('changes drawer uses the three split read routes (no merged /changes, /git-changes GET)', () => {
  const src = read('../src/components/ChangesDrawer.vue')
  assert.match(src, /\/changes\/session/)
  assert.match(src, /\/changes\/repository\$\{query\}/)
  assert.match(src, /\/changes\/repository\/diff/)
  assert.doesNotMatch(src, /api\.get\(`\/sessions\/\$\{props\.sessionId\}\/changes`/)
  assert.doesNotMatch(src, /api\.get\(`\/sessions\/\$\{props\.sessionId\}\/git-changes`/)
  // 写接口路径不变
  assert.match(src, /\/changes\/revert-record/)
  assert.match(src, /\/git-changes\/discard-hunk/)
  assert.doesNotMatch(src, /import api from '\.\.\/api'/) // 只保留命名导入
})

test('changes drawer loads on demand: ready/folded gating, stale mark, 2s debounce, abort + one in-flight', () => {
  const src = read('../src/components/ChangesDrawer.vue')
  assert.match(src, /ready: \{ type: Boolean, default: true \}/)
  assert.match(src, /if \(!props\.sessionId \|\| folded\.value \|\| !props\.ready\) \{ stale\.value = true; return \}/)
  assert.match(src, /inFlight\.session\) \{ pendingAgain\.session = true; return \}/)
  assert.match(src, /AbortController/)
  assert.match(src, /if \(e\?\.name === 'AbortError'/)
  assert.match(src, /refreshTimer = setTimeout\(\(\) => \{[\s\S]*?\}, 2000\)/)
  assert.match(src, /watch\(\(\) => props\.ready/)
  assert.match(src, /watch\(folded, \(f\) => \{[\s\S]*?if \(!f\) \{[\s\S]*?load\(\)/)
})

test('changes drawer shows git_error and single-file diff loading; repo tab stays when Git is unreadable', () => {
  const src = read('../src/components/ChangesDrawer.vue')
  assert.match(src, /showRepoTab = computed\(\(\) => !!\(git\.value\?\.is_git \|\| git\.value\?\.git_error\)\)/)
  assert.match(src, /tab === 'repo' && git\?\.git_error/)
  assert.match(src, /diffLoading/)
  assert.match(src, /repository\/diff/)
})

test('changes drawer dual-column width and mobile full-screen rules are in the stylesheet', () => {
  const css = read('../src/style.css')
  const src = read('../src/components/ChangesDrawer.vue')
  assert.match(src, /Math\.min\(620, winW\.value\)/)
  assert.match(src, /Math\.min\(980, winW\.value/)
  assert.match(src, /winW\.value \* 0\.55/)
  assert.match(css, /\.changes-body \{[^}]*grid-template-columns: clamp\(200px, 30%, 300px\) minmax\(0, 1fr\)/)
  assert.match(css, /@media \(max-width: 640px\) \{[\s\S]*?\.changes-drawer \{[^}]*width: 100vw !important/)
  assert.match(css, /\.changes-body \{[^}]*grid-template-rows: minmax\(120px, 36%\)/)
})

test('ChangesDrawer.vue compiles as an SFC', async () => {
  const { parse, compileScript, compileTemplate } = await import('@vue/compiler-sfc')
  const filename = fileURLToPath(new URL('../src/components/ChangesDrawer.vue', import.meta.url))
  const source = readFileSync(filename, 'utf8')
  const { descriptor, errors } = parse(source, { filename })
  assert.deepEqual(errors, [])
  compileScript(descriptor, { id: 'changes-drawer-test' })
  const out = compileTemplate({ source: descriptor.template.content, filename, id: 'changes-drawer-test' })
  assert.deepEqual(out.errors, [])
})
