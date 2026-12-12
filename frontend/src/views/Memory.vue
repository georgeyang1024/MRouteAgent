<script setup>
// The memory page (ADR 0054): the memory entries, searched the way the
// model's memory_search does it, created/edited/deleted here; and since
// ADR 0110 the operation guidance, injected into the prompt.
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { fmtTime } from '../util'
import UiSelect from '../components/UiSelect.vue'
import { askConfirm } from '../confirm'
import Pager from '../components/Pager.vue'
import SessionViewer from '../components/SessionViewer.vue'

const props = defineProps({ sub: { type: String, default: '' } })
const onGuidance = computed(() => props.sub === 'guidance')

// The limits the service holds an entry to (ADR 0054), checked here first so a
// bad form never leaves the page. Lengths count characters (code
// points), as the service does.
const CONTENT_MAX = 2000
const KEYWORDS_MAX = 200
const SIZES = [20, 50, 100, 200]
const chars = (s) => [...(s || '')].length

function storedSize(key) {
  try {
    const n = Number(localStorage.getItem(key))
    return SIZES.includes(n) ? n : SIZES[0]
  } catch {
    return SIZES[0]
  }
}
function remember(key, value) {
  try {
    localStorage.setItem(key, String(value))
  } catch {}
}
// A page-size change keeps the first row of the current page in view, as on
// the task list; a page change loads at once.
function paging(page, size, key, schedule) {
  let prev = size.value
  watch(page, () => schedule(0))
  watch(size, (n) => {
    remember(key, n)
    const target = Math.floor((page.value * prev) / n)
    prev = n
    if (target === page.value) schedule(0)
    else page.value = target
  })
}
function debounced(load) {
  let timer
  const schedule = (delay = 250) => {
    clearTimeout(timer)
    timer = setTimeout(load, delay)
  }
  schedule.cancel = () => clearTimeout(timer)
  return schedule
}

// -- the two files ------------------------------------------------------------
const info = ref(null)
async function loadInfo() {
  try {
    info.value = await api.get('/memory/info')
  } catch {
    info.value = null
  }
}
function fmtBytes(n) {
  if (n == null) return '—'
  if (n < 1024) return n + ' B'
  const units = ['KB', 'MB', 'GB', 'TB']
  let v = n / 1024
  let i = 0
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return (v < 10 ? v.toFixed(1) : Math.round(v)) + ' ' + units[i]
}

// -- memory entries -----------------------------------------------------------
const ENTRY_SIZE_KEY = 'mrouteagent-memory-page-size'
const eq = ref('')
const efolder = ref('')
const epage = ref(0)
const esize = ref(storedSize(ENTRY_SIZE_KEY))
const entries = ref({ total: 0, items: [], folder_names: [] })
const eerror = ref('')
const picked = ref([]) // ids ticked for deletion, on the page shown

async function loadEntries() {
  try {
    const params = new URLSearchParams({ q: eq.value.trim(), folder_name: efolder.value, limit: esize.value, offset: epage.value * esize.value })
    entries.value = await api.get('/memory/entries?' + params)
    eerror.value = ''
    picked.value = []
    // The list shrank under this page (a search, deletions): fall back to the last one.
    const pages = Math.max(1, Math.ceil(entries.value.total / esize.value))
    if (epage.value > 0 && epage.value >= pages) epage.value = pages - 1
  } catch (e) {
    eerror.value = e.message
  }
}
const soonEntries = debounced(loadEntries)
watch([eq, efolder], () => {
  epage.value = 0
  soonEntries()
})
paging(epage, esize, ENTRY_SIZE_KEY, soonEntries)

const allPicked = computed(() => entries.value.items.length > 0 && picked.value.length === entries.value.items.length)
function toggleAll(e) {
  picked.value = e.target.checked ? entries.value.items.map((x) => x.id) : []
}

// The session stays on this page: opening it in the chat or task page makes the
// memory list slow to return, especially for a long session.
const viewing = ref(null)
const viewed = ref(null)
function openSession(x) {
  viewed.value = null
  viewing.value = x
}
function closeSession() {
  viewing.value = null
  viewed.value = null
}

// Closes with Cancel or Save only: a click outside must not throw away the text.
const entryForm = ref(null) // { id (null for a new one), content, keywords, folder_name }
const entryError = ref('')
function newEntry() {
  entryForm.value = { id: null, content: '', keywords: '', folder_name: efolder.value || '' }
  entryError.value = ''
}
function editEntry(x) {
  entryForm.value = { id: x.id, content: x.content || '', keywords: x.keywords || '', folder_name: x.folder_name || '' }
  entryError.value = ''
}
function entryProblem(f) {
  if (!f.content.trim()) return t('memory.contentRequired')
  if (chars(f.content) > CONTENT_MAX) return t('memory.contentTooLong', { n: CONTENT_MAX })
  if (!f.keywords.trim()) return t('memory.keywordsRequired')
  if (chars(f.keywords) > KEYWORDS_MAX) return t('memory.keywordsTooLong', { n: KEYWORDS_MAX })
  return ''
}
async function saveEntry() {
  const f = entryForm.value
  const problem = entryProblem(f)
  if (problem) {
    entryError.value = problem
    return
  }
  const body = { content: f.content, keywords: f.keywords, folder_name: f.folder_name.trim() }
  try {
    if (f.id == null) await api.post('/memory/entries', body)
    else await api.put('/memory/entries/' + f.id, body)
    entryForm.value = null
    await loadEntries()
    loadInfo()
  } catch (e) {
    entryError.value = e.message
  }
}
async function deleteEntries(ids) {
  if (!ids.length) return
  const text = ids.length === 1 ? t('memory.confirmDeleteEntry', { id: ids[0] }) : t('memory.confirmDeleteEntries', { n: ids.length })
  if (!(await askConfirm({ tone: 'danger', message: text }))) return
  try {
    await api.post('/memory/entries/delete', { ids })
    await loadEntries()
    loadInfo()
  } catch (e) {
    eerror.value = e.message
  }
}

// -- operation guidance (ADR 0110) ----------------------------------------------
// The service keeps the latest max_entries entries of max_chars characters
// each: an add to a full list deletes the entry with the smallest id, so no
// add is refused; only the character cap is checked here, so a bad form never
// leaves the page.
const glimit = ref({ max_entries: 20, max_chars: 100 })
const gentries = ref([])
const gupdated = ref(null)
const gerror = ref('')
const gnote = ref('')
const gpicked = ref([])
async function loadGuidance() {
  try {
    const r = await api.get('/memory/guidance')
    gentries.value = r.items
    gupdated.value = r.updated_at
    glimit.value = { max_entries: r.max_entries, max_chars: r.max_chars }
    gerror.value = ''
    gpicked.value = []
  } catch (e) {
    gerror.value = e.message
  }
}
const gAllPicked = computed(() => gentries.value.length > 0 && gpicked.value.length === gentries.value.length)
function toggleAllGuidance(e) {
  gpicked.value = e.target.checked ? gentries.value.map((x) => x.id) : []
}

const gform = ref(null) // { id (null for a new one), text }
const gformError = ref('')
function newGuidance() {
  gnote.value = ''
  gform.value = { id: null, text: '' }
  gformError.value = ''
}
function editGuidance(x) {
  gnote.value = ''
  gform.value = { id: x.id, text: x.text }
  gformError.value = ''
}
async function saveGuidance() {
  const f = gform.value
  if (!f.text.trim()) {
    gformError.value = t('memory.guidanceRequired')
    return
  }
  if (chars(f.text) > glimit.value.max_chars) {
    gformError.value = t('memory.guidanceTooLong', { n: glimit.value.max_chars })
    return
  }
  try {
    const r = f.id == null ? await api.post('/memory/guidance', { text: f.text })
      : await api.put('/memory/guidance/' + f.id, { text: f.text })
    gnote.value = r.evicted != null ? t('memory.guidanceEvicted', { id: r.evicted, mid: r.archived }) : ''
    gform.value = null
    await loadGuidance()
  } catch (e) {
    gformError.value = e.message
  }
}
async function deleteGuidance(ids) {
  if (!ids.length) return
  const text = ids.length === 1 ? t('memory.confirmDeleteGuidance', { id: ids[0] }) : t('memory.confirmDeleteGuidances', { n: ids.length })
  if (!(await askConfirm({ tone: 'danger', message: text }))) return
  try {
    await api.post('/memory/guidance/delete', { ids })
    await loadGuidance()
  } catch (e) {
    gerror.value = e.message
  }
}

// -- loading ------------------------------------------------------------------
onMounted(() => {
  loadInfo()
  soonEntries(0)
  loadGuidance()
})
onUnmounted(() => {
  soonEntries.cancel()
})
</script>

<template>
  <nav class="subnav memory-subnav">
    <a href="#/memory/entries" :class="{ active: !onGuidance }">{{ t('memory.memoryDb') }}</a>
    <a href="#/memory/guidance" :class="{ active: onGuidance }">{{ t('memory.guidanceTab') }}</a>
    <span class="spacer"></span>
    <span v-if="!onGuidance && info" class="muted small nowrap">
      <span :title="info.memory_db?.path">{{ t('memory.memoryDb') }} {{ fmtBytes(info.memory_db?.bytes) }}</span>
    </span>
  </nav>

  <!-- the memory DB -->
  <template v-if="!onGuidance">
  <div class="card">
    <p class="hint" style="margin: 0 0 12px">{{ t('memory.entriesIntro') }}</p>
    <div class="row" style="margin-bottom: 12px">
      <input v-model="eq" :placeholder="t('memory.search')" style="max-width: 360px" />
      <UiSelect
        v-model="efolder"
        style="max-width: 220px"
        :title="t('memory.folderName')"
        :options="[{ value: '', label: t('memory.allFolders') }, ...entries.folder_names.map((p) => ({ value: p, label: p }))]"
      />
      <span class="spacer"></span>
      <button v-if="picked.length" class="danger" @click="deleteEntries([...picked])">{{ t('memory.deleteSelected', { n: picked.length }) }}</button>
      <button @click="newEntry">＋ {{ t('memory.newEntry') }}</button>
    </div>
    <p v-if="eerror && !entryForm" class="error-text">{{ eerror }}</p>
    <p v-if="!entries.items.length" class="muted">{{ eq.trim() || efolder ? t('memory.noMatch') : t('memory.emptyEntries') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="shrink"><input type="checkbox" :checked="allPicked" @change="toggleAll" /></th>
            <th class="shrink">ID</th>
            <th>{{ t('memory.content') }}</th>
            <th>{{ t('memory.keywords') }}</th>
            <th>{{ t('memory.folderName') }}</th>
            <th>{{ t('memory.session') }}</th>
            <th>{{ t('memory.updated') }}</th>
            <th class="shrink"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="x in entries.items" :key="x.id">
            <td class="shrink"><input type="checkbox" :value="x.id" v-model="picked" /></td>
            <td class="nowrap mono">{{ x.id }}</td>
            <td class="clip memory-text" :title="x.content">{{ x.content }}</td>
            <td class="clip memory-keywords" :title="x.keywords">{{ x.keywords }}</td>
            <td class="nowrap"><span v-if="x.folder_name">{{ x.folder_name }}</span><span v-else class="muted">{{ t('memory.general') }}</span></td>
            <td class="nowrap">
              <button v-if="x.session_exists" class="link" :title="x.session_id" @click="openSession(x)">{{ x.session_title || x.session_id }}</button>
              <span v-else-if="x.session_id" class="muted" :title="x.session_id">{{ t('memory.sessionDeleted') }}</span>
            </td>
            <td class="nowrap" :title="new Date(x.updated_at * 1000).toLocaleString()">{{ fmtTime(x.updated_at) }}</td>
            <td class="nowrap">
              <button class="link" @click="editEntry(x)">{{ t('common.edit') }}</button>
              <button class="link link-danger" @click="deleteEntries([x.id])">{{ t('common.delete') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <Pager v-model:page="epage" v-model:size="esize" :total="entries.total" :sizes="SIZES" />
  </div>

  <!-- the source session stays in a dialog, like the integration session viewer -->
  <div v-if="viewing" class="modal-mask fit" @click.self="closeSession">
    <div class="modal integration-viewer">
      <div class="row" style="flex-wrap: nowrap">
        <div style="min-width: 0">
          <strong>{{ t('memory.sessionDetail') }} · {{ viewing.session_title || viewing.session_id }}</strong>
          <div v-if="viewed" class="mono small muted ellipsis" :title="viewed.cwd">{{ viewed.cwd }}</div>
        </div>
        <span class="spacer"></span>
        <span class="small muted nowrap">{{ t('integrations.readOnly') }}</span>
        <button class="ghost" @click="closeSession">{{ t('common.close') }}</button>
      </div>
      <SessionViewer :key="viewing.session_id" :session-id="viewing.session_id" @loaded="(s) => (viewed = s)" />
    </div>
  </div>
  </template>

  <!-- the operation guidance (ADR 0110): standing instructions injected into the prompt -->
  <div v-else class="card">
    <p class="hint" style="margin: 0 0 12px">{{ t('memory.guidanceIntro', { n: glimit.max_entries, c: glimit.max_chars }) }}</p>
    <div class="row" style="margin-bottom: 12px">
      <span v-if="gupdated" class="muted small nowrap" :title="new Date(gupdated * 1000).toLocaleString()">{{ t('memory.guidanceLastChanged') }} {{ fmtTime(gupdated) }}</span>
      <span class="spacer"></span>
      <button v-if="gpicked.length" class="danger" @click="deleteGuidance([...gpicked])">{{ t('memory.deleteSelected', { n: gpicked.length }) }}</button>
      <button @click="newGuidance">＋ {{ t('memory.newGuidance') }}</button>
    </div>
    <p v-if="gerror && !gform" class="error-text">{{ gerror }}</p>
    <p v-if="gnote && !gform" class="hint">{{ gnote }}</p>
    <p v-if="!gentries.length" class="muted">{{ t('memory.emptyGuidance') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="shrink"><input type="checkbox" :checked="gAllPicked" @change="toggleAllGuidance" /></th>
            <th class="shrink">ID</th>
            <th>{{ t('memory.guidanceText') }}</th>
            <th>{{ t('memory.updated') }}</th>
            <th class="shrink"></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="x in gentries" :key="x.id">
            <td class="shrink"><input type="checkbox" :value="x.id" v-model="gpicked" /></td>
            <td class="nowrap mono">#{{ x.id }}</td>
            <td class="clip guidance-text" :title="x.text">{{ x.text }}</td>
            <td class="nowrap" :title="new Date(x.updated_at * 1000).toLocaleString()">{{ fmtTime(x.updated_at) }}</td>
            <td class="nowrap">
              <button class="link" @click="editGuidance(x)">{{ t('common.edit') }}</button>
              <button class="link link-danger" @click="deleteGuidance([x.id])">{{ t('common.delete') }}</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="gupdated" class="hint" style="margin: 12px 0 0">{{ t('memory.guidanceRefreshHint') }}</p>
  </div>

  <!-- an operation guidance entry: closes with Cancel or Save only -->
  <div v-if="gform && onGuidance" class="modal-mask">
    <form class="modal" style="max-width: 560px" @submit.prevent="saveGuidance">
      <h2>{{ gform.id == null ? t('memory.newGuidance') : t('memory.editGuidance', { id: gform.id }) }}</h2>
      <label class="field">
        <span>{{ t('memory.guidanceText') }} <span class="muted small" :class="{ 'error-text': chars(gform.text) > glimit.max_chars }">{{ chars(gform.text) }} / {{ glimit.max_chars }}</span></span>
        <textarea v-model="gform.text" rows="5" style="font-family: inherit; font-size: 14px" :placeholder="t('memory.guidanceTextHint')"></textarea>
        <p class="hint">{{ t('memory.guidanceTextHint') }}</p>
      </label>
      <p v-if="gformError" class="error-text">{{ gformError }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="gform = null">{{ t('common.cancel') }}</button>
        <button type="submit">{{ t('common.save') }}</button>
      </div>
    </form>
  </div>

  <!-- a memory entry: closes with Cancel or Save only -->
  <div v-if="entryForm && !onGuidance" class="modal-mask">
    <form class="modal" style="max-width: 640px" @submit.prevent="saveEntry">
      <h2>{{ entryForm.id == null ? t('memory.newEntry') : t('memory.editEntry', { id: entryForm.id }) }}</h2>
      <label class="field">
        <span>{{ t('memory.content') }} <span class="muted small" :class="{ 'error-text': chars(entryForm.content) > CONTENT_MAX }">{{ chars(entryForm.content) }} / {{ CONTENT_MAX }}</span></span>
        <textarea v-model="entryForm.content" rows="8" style="font-family: inherit; font-size: 14px" :placeholder="t('memory.contentHint')"></textarea>
      </label>
      <label class="field">
        <span>{{ t('memory.keywords') }} <span class="muted small" :class="{ 'error-text': chars(entryForm.keywords) > KEYWORDS_MAX }">{{ chars(entryForm.keywords) }} / {{ KEYWORDS_MAX }}</span></span>
        <input v-model="entryForm.keywords" :placeholder="t('memory.keywordsHint')" />
        <p class="hint">{{ t('memory.keywordsHint') }}</p>
      </label>
      <label class="field">
        <span>{{ t('memory.folderName') }}</span>
        <input v-model="entryForm.folder_name" :placeholder="t('memory.general')" spellcheck="false" />
        <p class="hint">{{ t('memory.folderNameHint') }}</p>
      </label>
      <p v-if="entryError" class="error-text">{{ entryError }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="entryForm = null">{{ t('common.cancel') }}</button>
        <button type="submit">{{ t('common.save') }}</button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.memory-subnav { align-items: center; }
td.memory-text { max-width: 480px; }
td.guidance-text { max-width: 640px; }
td.memory-keywords { max-width: 240px; }
button.link-danger { color: var(--err); margin-left: 8px; }
</style>
