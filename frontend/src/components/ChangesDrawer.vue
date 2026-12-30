<script setup>
// 改动抽屉（spec 0113 / ADR 0113）：会话框右侧悬浮、可收起；顶部「会话改动 /
// 仓库改动」两个 tab，左侧改动文件列表，右侧统一 diff 流（多条记录逐块、逐条
// 可撤回），「编辑全文」切换单栏编辑器，底部撤回/应用按钮。收起交互镜像左侧
// 会话列表（chat.changesFolded）。跟随左侧选中的会话，切换会话即重建。
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { askConfirm } from '../confirm'
import { diffHtml, fmtTime } from '../util'
import { fileFlags, fileParts, gitDiffBlocks, gitFlags, recordLines } from '../changes'

const props = defineProps({
  sessionId: { type: String, default: '' },
  // 会话中途每出现一次文件改动就加一（Chat.vue 数）：收起状态的展开按钮闪 3 下提醒，展开时 2 秒合并刷新。
  flash: { type: Number, default: 0 },
  // 历史回放是否完成：回放期间不请求，完成后再取一次（ADR 0147）。
  ready: { type: Boolean, default: true },
})

// 默认收起（2026-12-09 调整）：首次使用不自动弹出挡住会话框；用户展开过（存了 '0'）则保持展开。
const folded = ref((() => {
  try { return localStorage.getItem('chat.changesFolded') !== '0' } catch { return true }
})())

// 闪动：按钮按 flash 重新挂载，动画从头跑 3 下；抽屉开着时没有按钮，也就不闪。
const flashing = ref(false)
watch(() => props.flash, () => { if (folded.value) flashing.value = true })

// 本次抽屉打开期间的动作，收起时合并记一条汇总（ADR 0113；状态本身在每步
// 撤回/应用时已立即入库，这条只是人可读的汇总）。
const turn = reactive({ reverts: [], applies: [] })

// 宽度：左边缘可拖。下限是抽屉原来的宽度（min(1010px, 100vw - 170px)），上限是左边留 150px；
// 拖出来的宽度记住（chat.changesWidth），窗口变窄时夹回范围内。
const RIGHT_GAP = 22
const winW = ref(window.innerWidth)
const storedW = ref((() => {
  try { return Number(localStorage.getItem('chat.changesWidth')) || 0 } catch { return 0 }
})())
// 抽屉宽度：至少 620、约 55% 屏宽、最多 980、且不超出会话区（ADR 0147 修订）。
const minW = computed(() => Math.min(620, winW.value))
const maxW = computed(() => Math.max(minW.value, Math.min(980, winW.value - 150 - RIGHT_GAP)))
const drawerWidth = computed(() => Math.max(minW.value, Math.min(maxW.value, storedW.value || Math.round(winW.value * 0.55))))
function startResize(e) {
  e.preventDefault()
  const move = (ev) => { storedW.value = window.innerWidth - ev.clientX - RIGHT_GAP }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    try { localStorage.setItem('chat.changesWidth', String(drawerWidth.value)) } catch {}
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}
const onWinResize = () => { winW.value = window.innerWidth }
onMounted(() => window.addEventListener('resize', onWinResize))
onUnmounted(() => window.removeEventListener('resize', onWinResize))

const tab = ref('sess')            // 'sess' | 'repo'
const sess = ref({ files: [], shell_files: [] })  // GET /changes/session 的响应
const git = ref(null)              // 仓库改动（GET /changes/repository 的响应）
const sel = ref('')                // 当前选中的文件路径
const mode = ref('diff')           // 'diff' 审阅 | 'edit' 编辑全文
const draft = ref('')              // 编辑全文的内容
const base = ref(null)             // 进入编辑时看到的磁盘内容（外部修改检测）
const error = ref('')
const loading = ref(false)
const loaded = ref(false)
const stale = ref(true)            // 折叠或回放期间标记数据已过期，展开时再取
const diffLoading = ref(false)

// 会话文件列表：重放出的记录文件 + 命令产物（不可重建，只展示禁操作）。
const sessionFiles = computed(() => [
  ...(sess.value.files || []),
  ...(sess.value.shell_files || []).map((p) => ({ path: p, status: 'unrec', isNew: false, records: [] })),
])
const repoFiles = computed(() => git.value?.files || [])
const showRepoTab = computed(() => !!(git.value?.is_git || git.value?.git_error)) // Git 报错原话仍显示页签
const currentFiles = computed(() => (tab.value === 'sess' ? sessionFiles.value : repoFiles.value))
const selected = computed(() => currentFiles.value.find((f) => f.path === sel.value) || null)

function track(fn) {
  // 会话/页签切换时丢弃过期响应：捕获失效的 AbortError，也忽略已作废的请求
  return Promise.resolve(fn()).catch((e) => {
    if (e?.name === 'AbortError' || e?.code === 20) return
    throw e
  })
}

// 请求调度（ADR 0147）：每种请求同一时刻最多一个在途 + 一个待发；切换会话/折叠时中止在途。
let generation = 0
const controllers = { session: null, repo: null, diff: null }
const inFlight = { session: false, repo: false }
const pendingAgain = { session: false, repo: false }
let refreshTimer = null

function abortRequests() {
  for (const key of Object.keys(controllers)) {
    controllers[key]?.abort?.()
    controllers[key] = null
  }
  inFlight.session = false
  inFlight.repo = false
  pendingAgain.session = false
  pendingAgain.repo = false
  clearTimeout(refreshTimer)
  refreshTimer = null
}

async function fetchSessionList(force = false) {
  if (!props.sessionId || folded.value || !props.ready) { stale.value = true; return }
  if (inFlight.session) { pendingAgain.session = true; return }
  inFlight.session = true
  const gen = generation
  const ctrl = new AbortController()
  controllers.session = ctrl
  try {
    const sOut = await track(() => api.get(`/sessions/${props.sessionId}/changes/session`, { signal: ctrl.signal }))
    if (gen !== generation) return
    sess.value = sOut
    if (sel.value && !sessionFiles.value.some((f) => f.path === sel.value)
        && !repoFiles.value.some((f) => f.path === sel.value)) sel.value = ''
  } catch (e) {
    if (gen !== generation) return
    error.value = e.message
  } finally {
    if (gen === generation) {
      inFlight.session = false
      if (pendingAgain.session) { pendingAgain.session = false; fetchSessionList(true) }
    }
  }
}

async function fetchRepoList(force = false) {
  if (!props.sessionId || folded.value || !props.ready) { stale.value = true; return }
  if (inFlight.repo) { pendingAgain.repo = true; return }
  inFlight.repo = true
  const gen = generation
  const ctrl = new AbortController()
  controllers.repo = ctrl
  try {
    const query = force ? '?refresh=1' : ''
    const r = await track(() => api.get(`/sessions/${props.sessionId}/changes/repository${query}`, { signal: ctrl.signal }))
    if (gen !== generation) return
    git.value = r
    if (!r.is_git && !r.git_error && tab.value === 'repo') tab.value = 'sess'
    if (sel.value && !sessionFiles.value.some((f) => f.path === sel.value)
        && !repoFiles.value.some((f) => f.path === sel.value)) sel.value = ''
    else if (sel.value && tab.value === 'repo') loadRepoDiff()
  } catch (e) {
    if (gen !== generation) return
    error.value = e.message
  } finally {
    if (gen === generation) {
      inFlight.repo = false
      if (pendingAgain.repo) { pendingAgain.repo = false; fetchRepoList(true) }
    }
  }
}

async function load(force = false) {
  if (!props.sessionId || folded.value || !props.ready) { stale.value = true; return }
  error.value = ''
  stale.value = false
  loading.value = true
  try {
    await Promise.all([fetchSessionList(force), fetchRepoList(force)])
    loaded.value = true
  } finally {
    loading.value = false
  }
}

// 仓库文件 diff：只在选中文件时取（ADR 0147）；切换选择/会话时中止在途请求。
const gitBlocks = ref([])
let diffSeq = 0
async function loadRepoDiff() {
  const seq = ++diffSeq
  controllers.diff?.abort?.()
  controllers.diff = null
  gitBlocks.value = []
  if (!props.sessionId || !sel.value || tab.value !== 'repo') { diffLoading.value = false; return }
  const ctrl = new AbortController()
  controllers.diff = ctrl
  diffLoading.value = true
  try {
    const r = await track(() => api.get(`/sessions/${props.sessionId}/changes/repository/diff`,
      { params: { path: sel.value }, signal: ctrl.signal }))
    if (seq !== diffSeq) return
    const f = (git.value?.files || []).find((x) => x.path === sel.value)
    if (f) Object.assign(f, { diff: r.diff || '', current: r.current, binary: r.binary, oversized: r.oversized, staged: r.staged, untracked: r.untracked })
    gitBlocks.value = gitDiffBlocks(r.diff || '')
  } catch (e) {
    if (seq !== diffSeq) return
    error.value = e.message
  } finally {
    if (seq === diffSeq) diffLoading.value = false
  }
}
watch([sel, tab], () => { loadRepoDiff() })

function flags(f) {
  return tab.value === 'sess' ? fileFlags(f) : gitFlags(f)
}
function parts(path) {
  return fileParts(path)
}
function recordHtml(rec) {
  // rec.line 是工具结果报告的起始行号（write 从 1 起）；老会话没有结果时没有，不展示行号
  return diffHtml(recordLines(rec), rec.line)
}
function recMeta(rec) {
  const head = tab.value === 'sess' ? `#${rec.index + 1} · ${t('chat.changesTool_' + rec.tool)} · ${fmtTime(rec.ts)}` : ''
  if (rec.reverted) return t('chat.changesRecordReverted')
  if (rec.absorbed) return t('chat.changesRecordAbsorbed')
  if (rec.oversized) return t('chat.changesOversized')
  return head
}

function resetForSession() {
  abortRequests()
  generation++
  diffSeq++
  sess.value = { files: [], shell_files: [] }
  git.value = null
  gitBlocks.value = []
  diffLoading.value = false
  sel.value = ''
  mode.value = 'diff'
  draft.value = ''
  base.value = null
  error.value = ''
  loaded.value = false
  stale.value = true
  turn.reverts = []
  turn.applies = []
}

watch(() => props.sessionId, () => {
  resetForSession()
  if (!folded.value && props.ready) load()
})
watch(() => props.ready, (ready) => {
  if (ready && !folded.value && !loaded.value) load()
})
watch(() => props.flash, () => {
  if (folded.value) { flashing.value = true; stale.value = true; return }
  if (!props.ready) { stale.value = true; return }
  // 运行中收到可能改文件的工具结果：等 2 秒合并成一次刷新（ADR 0147）
  clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    if (!folded.value && props.ready) load(true)
    else stale.value = true
  }, 2000)
})
watch(folded, (f) => {
  if (!f) {
    if (stale.value || !loaded.value) load()
    return
  }
  stale.value = true
  if (turn.reverts.length || turn.applies.length) {
    // 收起抽屉：本次动作合并记一条汇总（规格 0113）。状态已即时入库，失败不阻塞。
    api.post(`/sessions/${props.sessionId}/changes/close`, turn).catch(() => {})
    turn.reverts = []
    turn.applies = []
  }
})
watch(tab, () => { mode.value = 'diff' })
onMounted(() => { if (!folded.value && props.ready) load() })

function toggleFold() {
  folded.value = !folded.value
  try { localStorage.setItem('chat.changesFolded', folded.value ? '1' : '0') } catch {}
}

function pick(path) {
  sel.value = path
  mode.value = 'diff'
  error.value = ''
}

function startEdit() {
  draft.value = selected.value.current ?? ''
  base.value = selected.value.current ?? null
  mode.value = 'edit'
}
const dirty = computed(() => mode.value === 'edit' && selected.value && draft.value !== (base.value ?? ''))
// 编辑全文的行号栏：行数随内容变化；空内容也至少 1 行（textarea 总有一行）。
const editLines = computed(() => draft.value.split('\n').length)
const editorEl = ref(null)   // 同步行号栏滚动用
const gutterEl = ref(null)
function syncGutter() {
  if (gutterEl.value && editorEl.value) gutterEl.value.scrollTop = editorEl.value.scrollTop
}

async function revertRecord(rec) {
  if (!(await askConfirm({
    tone: 'danger', title: t('chat.changesRevertRecordTitle'),
    message: t('chat.changesRevertRecordText', { n: rec.index + 1 }), confirmText: t('chat.changesRevert'),
  }))) return
  try {
    await api.post(`/sessions/${props.sessionId}/changes/revert-record`, { path: sel.value, index: rec.index })
    turn.reverts.push({ path: sel.value, index: rec.index })
    await load(true)
  } catch (e) { error.value = e.message }
}

async function revertFile() {
  const f = selected.value
  const title = f.isNew ? t('chat.changesRevertDeleteTitle') : t('chat.changesRevertFileTitle')
  const message = f.isNew ? t('chat.changesRevertDeleteText', { path: f.path }) : t('chat.changesRevertFileText', { path: f.path })
  if (!(await askConfirm({ tone: 'danger', title, message, confirmText: t('chat.changesRevert') }))) return
  try {
    await api.post(`/sessions/${props.sessionId}/changes/revert-file`, { path: sel.value })
    for (const rec of f.records) if (!rec.reverted) turn.reverts.push({ path: sel.value, index: rec.index })
    mode.value = 'diff'
    await load(true)
  } catch (e) { error.value = e.message }
}

async function applyEdit() {
  const isRepo = tab.value === 'repo'
  if (!(await askConfirm({
    tone: 'warn', title: t('chat.changesApplyTitle'),
    message: t('chat.changesApplyText', { path: sel.value }), confirmText: t('chat.changesApply'),
  }))) return
  try {
    const body = { path: sel.value, content: draft.value, base: base.value }
    // 仓库 tab 的写回路由是 /git-changes/apply，不带 changes/ 前缀（先前拼成 /changes/git-changes/apply 一直 404）
    const url = isRepo ? `/sessions/${props.sessionId}/git-changes/apply` : `/sessions/${props.sessionId}/changes/apply`
    await api.post(url, body)
    turn.applies.push({ path: sel.value })
    mode.value = 'diff'
    await load(true)
  } catch (e) { error.value = e.message }
}

async function discardFile(f) {
  if (!(await askConfirm({
    tone: 'danger', title: t('chat.changesDiscardTitle'),
    message: t('chat.changesDiscardText', { path: f.path }), confirmText: t('chat.changesDiscard'),
  }))) return
  try {
    await api.post(`/sessions/${props.sessionId}/git-changes/discard`, { path: f.path })
    if (sel.value === f.path) { sel.value = ''; mode.value = 'diff' }
    await load(true)
  } catch (e) { error.value = e.message }
}

// 丢弃某一个 hunk：序号、@@ 头与这一块的逐行内容都交给服务端重新核对，对不上就拒绝（不会撤错块）
async function discardHunk(f, index, block) {
  if (!(await askConfirm({
    tone: 'danger', title: t('chat.changesDiscardHunkTitle'),
    message: t('chat.changesDiscardHunkText', { path: f.path, hunk: block.header || `#${index + 1}` }),
    confirmText: t('chat.changesDiscardHunk'),
  }))) return
  try {
    await api.post(`/sessions/${props.sessionId}/git-changes/discard-hunk`,
      { path: f.path, index, header: block.header || null, body: block.lines.map((l) => l.sign + l.text) })
    await load(true)
  } catch (e) { error.value = e.message }
}

const rightNote = computed(() => {
  const f = selected.value
  if (!f) return ''
  if (f.status === 'unrec') return t('chat.changesShellProduct')
  if (f.binary) return t('chat.changesBinary')
  if (f.oversized) return t('chat.changesOversized')
  if (tab.value === 'sess' && f.status === 'conflict') return t('chat.changesConflict')
  if (tab.value === 'sess' && f.status === 'applied') return t('chat.changesApplied')
  if (tab.value === 'sess' && f.status === 'gone') return t('chat.changesGone')
  return ''
})
// 撤回/应用是否可用：冲突、二进制、超大、已撤完一律禁用；服务端还会再验一遍。
const opsDisabled = computed(() => {
  const f = selected.value
  if (!f || f.binary || f.oversized || f.status === 'unrec') return true
  if (tab.value === 'sess') {
    if (f.status === 'conflict' || f.status === 'gone' || f.status === 'applied') return true
    return f.records.every((r) => r.reverted)
  }
  return false
})
const editDisabled = computed(() => !selected.value || selected.value.current == null)
</script>

<template>
  <button :key="flash" type="button" class="changes-toggle" :class="{ flash: flashing && folded, open: !folded }" :title="folded ? t('chat.changesOpen') : t('chat.changesClose')" @click="toggleFold" @animationend="flashing = false">
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6" /></svg>
  </button>
  <div class="changes-drawer" :class="{ folded }" :style="{ width: drawerWidth + 'px' }" :aria-hidden="folded">
    <div class="changes-resize" role="separator" aria-orientation="vertical" :aria-label="t('chat.changesResize')" :title="t('chat.changesResize')" @pointerdown="startResize"></div>
    <div class="changes-head">
      <b>{{ t('chat.changesTitle') }}</b>
      <button type="button" class="ghost changes-fold" :title="t('chat.changesClose')" @click="toggleFold">⟩</button>
    </div>

    <div class="changes-tabs">
      <button type="button" :class="{ on: tab === 'sess' }" @click="tab = 'sess'">
        {{ t('chat.changesTabSession') }}<span class="changes-cnt">{{ sessionFiles.length }}</span>
      </button>
      <button v-if="showRepoTab" type="button" :class="{ on: tab === 'repo' }" @click="tab = 'repo'">
        {{ t('chat.changesTabRepo') }}<span class="changes-cnt">{{ repoFiles.length }}</span>
      </button>
    </div>

    <div class="changes-body">
      <div class="changes-list">
        <button v-for="f in currentFiles" :key="f.path" type="button" class="changes-file" :class="{ on: f.path === sel }" @click="pick(f.path)">
          <span class="changes-file-path">
            <span class="nm" :title="f.path">{{ parts(f.path).name }}</span>
            <span class="dir" :title="f.path">{{ parts(f.path).dir }}</span>
          </span>
          <span class="changes-badges">
            <span v-for="k in flags(f)" :key="k" class="changes-badge" :class="'b-' + k">{{ t('chat.changesFlag_' + k) }}</span>
          </span>
        </button>
        <p v-if="!currentFiles.length && !loading" class="muted small" style="padding: 8px 10px">{{ t('chat.changesEmpty') }}</p>
      </div>

      <div class="changes-right">
        <div class="changes-tool">
          <span class="file" :title="sel">{{ selected ? parts(selected.path).name : '' }}</span>
          <span class="spacer"></span>
          <button type="button" class="ghost" :disabled="loading" :title="t('chat.changesRefresh')" @click="load(true)">⟳</button>
          <button v-if="selected" type="button" class="ghost" :disabled="editDisabled" @click="mode === 'edit' ? (mode = 'diff') : startEdit()">
            {{ mode === 'edit' ? t('chat.changesBackToDiff') : t('chat.changesEditFull') }}
          </button>
        </div>

        <p v-if="tab === 'repo' && git?.git_error" class="changes-note warn">{{ git.git_error }}</p>
        <p v-if="rightNote" class="changes-note" :class="{ warn: selected && (selected.status === 'conflict' || tab === 'sess' && selected.status === 'gone'), info: !(selected && selected.status === 'conflict') }">{{ rightNote }}</p>
        <p v-if="error" class="changes-note warn">{{ error }}</p>

        <template v-if="selected && mode === 'edit'">
          <div class="changes-editor-wrap">
            <div ref="gutterEl" class="changes-gutter" aria-hidden="true"><span v-for="n in editLines" :key="n">{{ n }}</span></div>
            <!-- wrap=off：长行不软换行，行号才始终对得上 -->
            <textarea ref="editorEl" class="changes-editor" v-model="draft" spellcheck="false" wrap="off" @scroll="syncGutter"></textarea>
          </div>
        </template>
        <div v-else-if="selected && tab === 'repo' && diffLoading && !gitBlocks.length" class="changes-flow">
          <p class="muted small" style="padding: 8px 12px">{{ t('common.loading') }}</p>
        </div>
        <div v-else-if="selected && tab === 'sess'" class="changes-flow">
          <div v-for="rec in selected.records" :key="rec.index" class="changes-block" :class="{ reverted: rec.reverted }">
            <div class="changes-block-head">
              <span class="tag">#{{ rec.index + 1 }} · {{ rec.tool }} · {{ fmtTime(rec.ts) }}</span>
              <span class="meta">{{ recMeta(rec) }}</span>
              <button type="button" class="danger" :disabled="rec.reverted || rec.absorbed || rec.oversized || selected.status === 'conflict' || selected.status === 'applied'"
                      @click="revertRecord(rec)">{{ t('chat.changesRevertOne') }}</button>
            </div>
            <div v-if="rec.oversized" class="changes-empty-hint">{{ t('chat.changesOversized') }}</div>
            <div v-else class="diff-lines changes-lines" v-html="recordHtml(rec)"></div>
          </div>
          <p v-if="!selected.records.length" class="muted small" style="padding: 8px 12px">{{ t('chat.changesNoRecords') }}</p>
        </div>
        <div v-else-if="selected" class="changes-flow changes-flow-hunks">
          <div class="changes-block">
            <div class="changes-block-head">
              <span class="meta">{{ t('chat.changesWorktree') }}</span>
              <button type="button" class="danger" @click="discardFile(selected)">{{ t('chat.changesDiscard') }}</button>
            </div>
            <div v-if="selected.binary || selected.oversized" class="changes-empty-hint">{{ selected.binary ? t('chat.changesBinary') : t('chat.changesOversized') }}</div>
            <div v-else-if="!gitBlocks.length" class="changes-empty-hint">{{ t('chat.changesNoDiff') }}</div>
          </div>
          <!-- 未跟踪文件整段都是新增，没有可单独丢弃的块：只留整文件丢弃 -->
          <div v-for="(b, i) in gitBlocks" :key="i" class="changes-block">
            <div class="changes-block-head">
              <span class="tag">{{ b.header || t('chat.changesWholeFile') }}</span>
              <span class="meta"></span>
              <button v-if="!selected.untracked" type="button" class="danger" :disabled="loading" @click="discardHunk(selected, i, b)">{{ t('chat.changesDiscardHunk') }}</button>
            </div>
            <div class="diff-lines changes-lines" v-html="diffHtml(b.lines, b.oldStart, b.newStart)"></div>
          </div>
        </div>
        <div v-else class="changes-empty-hint" style="flex: 1">{{ t('chat.changesPickFile') }}</div>
      </div>
    </div>

    <div class="changes-foot">
      <span class="note muted small">{{ selected && tab === 'sess' && selected.status === 'conflict' ? t('chat.changesConflict') : '' }}</span>
      <span class="spacer"></span>
      <button v-if="tab === 'sess'" type="button" class="danger" :disabled="opsDisabled" @click="revertFile">
        {{ selected?.isNew ? t('chat.changesRevertDelete') : t('chat.changesRevertFile') }}
      </button>
      <button type="button" :disabled="!dirty || editDisabled" @click="applyEdit">{{ t('chat.changesApply') }}</button>
    </div>
  </div>
</template>
