<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { askConfirm } from '../confirm'

const servers = ref([])
const jsonText = ref('')
const error = ref('')
const notice = ref('')
// The server being edited: its id, name and config as JSON text; null when the dialog is closed.
const form = ref(null)
const formError = ref('')
const example = `{
  "mcpServers": {
    "docs": { "type": "http", "url": "http://127.0.0.1:9000/mcp" },
    "search": { "command": "npx", "args": ["-y", "some-mcp-server"], "env": { "API_KEY": "..." } }
  }
}`

async function load() {
  try {
    servers.value = await api.get('/downstream')
  } catch (e) {
    error.value = e.message
  }
}
let timer
onMounted(() => {
  load()
  timer = setInterval(load, 3000) // connection state changes on its own
})
onUnmounted(() => clearInterval(timer))

async function importServers() {
  notice.value = ''
  try {
    const r = await api.post('/downstream/import', { json_text: jsonText.value })
    notice.value = t('downstream.imported', { names: r.imported.join(', ') })
    jsonText.value = ''
    error.value = ''
    load()
  } catch (e) {
    error.value = e.message
  }
}
async function toggle(s) {
  await api.put(`/downstream/${s.id}/enabled`, { enabled: !s.enabled })
  load()
}
async function reconnect(s) {
  await api.post(`/downstream/${s.id}/reconnect`)
  load()
}
async function remove(s) {
  if (!(await askConfirm({ tone: 'danger', message: t('common.confirmDelete', { name: s.name }) }))) return
  await api.del('/downstream/' + s.id)
  load()
}
function edit(s) {
  formError.value = ''
  form.value = { id: s.id, name: s.name, json: JSON.stringify(s.config, null, 2) }
}
async function save() {
  const f = form.value
  let config
  try {
    config = JSON.parse(f.json)
  } catch (e) {
    formError.value = t('downstream.badJson', { msg: e.message })
    return
  }
  if (!config || typeof config !== 'object' || Array.isArray(config)) {
    formError.value = t('downstream.notObject')
    return
  }
  try {
    await api.put('/downstream/' + f.id, { name: f.name, config })
    form.value = null
    load()
  } catch (e) {
    formError.value = e.message
  }
}
// What the server said about itself in the handshake (serverInfo and instructions).
const hasAbout = (s) => !!(s.instructions || s.info?.description || s.info?.title || s.info?.version)
const target = (s) => (s.config.type === 'http' ? s.config.url : [s.config.command, ...(s.config.args || [])].join(' '))
</script>

<template>
  <p class="hint" style="margin: 0 0 12px">{{ t('downstream.hint') }}</p>
  <p v-if="error" class="error-text">{{ error }}</p>

  <div class="card">
    <p v-if="!servers.length" class="muted">{{ t('common.none') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('common.name') }}</th>
            <th>{{ t('downstream.state') }}</th>
            <th>{{ t('downstream.tools') }}</th>
            <th class="shrink">{{ t('common.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in servers" :key="s.id">
            <td>
              <strong>{{ s.name }}</strong>
              <div class="mono small muted" style="max-width: 420px; word-break: break-all">{{ s.config.type }} · {{ target(s) }}</div>
            </td>
            <td>
              <span class="badge" :class="s.state">{{ t('downstream.states.' + s.state) }}</span>
              <div v-if="s.error" class="small error-text" style="max-width: 380px">{{ s.error }}</div>
            </td>
            <td style="min-width: 120px">
              <details v-if="s.tools.length || hasAbout(s)" class="fold">
                <summary>{{ t('downstream.toolCount', { n: s.tools.length }) }}</summary>
                <div v-if="hasAbout(s)" class="small server-about">
                  <div class="muted">
                    {{ t('downstream.about') }}<template v-if="s.info.title || s.info.version"> · {{ [s.info.title, s.info.version].filter(Boolean).join(' ') }}</template>
                  </div>
                  <div v-if="s.info.description">{{ s.info.description }}</div>
                  <div v-if="s.instructions" class="server-instructions">{{ s.instructions }}</div>
                </div>
                <div v-for="tool in s.tools" :key="tool.name" class="small" style="margin-top: 4px">
                  <span class="mono">mcp__{{ s.name }}__{{ tool.name }}</span>
                  <div class="muted">{{ tool.description.slice(0, 200) }}</div>
                </div>
              </details>
              <span v-else class="muted">—</span>
            </td>
            <td class="nowrap shrink">
              <div class="row" style="flex-wrap: nowrap">
                <button class="ghost" @click="edit(s)">{{ t('common.edit') }}</button>
                <button class="ghost" @click="toggle(s)">{{ s.enabled ? t('common.disable') : t('common.enable') }}</button>
                <button v-if="s.enabled" class="ghost" @click="reconnect(s)">{{ t('downstream.reconnect') }}</button>
                <button class="danger" @click="remove(s)">{{ t('common.delete') }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2 style="margin: 0">{{ t('downstream.importTitle') }}</h2>
    <p class="hint" style="margin-bottom: 8px">{{ t('downstream.importHint') }}</p>
    <textarea v-model="jsonText" rows="9" spellcheck="false" :placeholder="example"></textarea>
    <div class="row" style="margin-top: 10px">
      <button :disabled="!jsonText.trim()" @click="importServers">{{ t('downstream.import') }}</button>
      <span v-if="notice" class="ok-text">{{ notice }}</span>
    </div>
  </div>

  <!-- Closes with Cancel or Save only: a click outside must not throw away what was typed. -->
  <div v-if="form" class="modal-mask">
    <form class="modal" @submit.prevent="save">
      <h2>{{ t('common.edit') }}</h2>
      <label class="field"><span>{{ t('common.name') }}</span><input v-model="form.name" required /></label>
      <label class="field">
        <span>{{ t('downstream.config') }}</span>
        <textarea v-model="form.json" rows="14" spellcheck="false"></textarea>
        <p class="hint">{{ t('downstream.editHint') }}</p>
      </label>
      <p v-if="formError" class="error-text">{{ formError }}</p>
      <div class="row">
        <span class="spacer"></span>
        <button type="button" class="ghost" @click="form = null">{{ t('common.cancel') }}</button>
        <button type="submit">{{ t('common.save') }}</button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.server-about { margin: 4px 0 8px; padding-bottom: 8px; border-bottom: 1px solid var(--border); max-width: 560px; }
.server-instructions { white-space: pre-wrap; max-height: 240px; overflow: auto; margin-top: 4px; }
</style>
