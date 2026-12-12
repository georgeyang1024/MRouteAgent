<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import { askConfirm } from '../confirm'
import UiSelect from '../components/UiSelect.vue'

// The system skills: imported into this service's own skills directory and
// offered in every project. Three ways in: a git repository URL, a zip file
// (a local path or a URL), or a local directory. Each skill also carries a global switch: a
// switched-off one is not offered to any conversation until it is switched
// back on here, on top of whatever each session switches. The page only
// manages this directory; the skills of a working folder are the project's,
// managed by whoever owns the files.
const skills = ref([])
const source = ref('dir')
const value = ref('')
const error = ref('')
const notice = ref('')
const busy = ref(false)

async function load() {
  try {
    skills.value = await api.get('/system-skills')
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}
onMounted(load)

async function importSkill() {
  if (!value.value.trim() || busy.value) return
  busy.value = true
  notice.value = ''
  error.value = ''
  try {
    const r = await api.post('/system-skills/import', { source: source.value, value: value.value.trim() })
    notice.value = t('syskills.imported', { names: r.installed.join(', ') })
    value.value = ''
    load()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function toggle(s) {
  try {
    await api.put('/system-skills/' + encodeURIComponent(s.name) + '/enabled', { enabled: !s.enabled })
    load()
  } catch (e) {
    error.value = e.message
  }
}

async function remove(s) {
  if (!(await askConfirm({ tone: 'danger', message: t('common.confirmDelete', { name: s.name }) }))) return
  try {
    await api.del('/system-skills/' + encodeURIComponent(s.name))
    load()
  } catch (e) {
    error.value = e.message
  }
}

const sources = ['dir', 'git', 'zip']
</script>

<template>
  <p class="hint" style="margin: 0 0 12px">{{ t('syskills.hint') }}</p>
  <p v-if="error" class="error-text">{{ error }}</p>

  <div class="card">
    <h2 style="margin: 0">{{ t('syskills.importTitle') }}</h2>
    <p class="hint" style="margin-bottom: 8px">{{ t('syskills.importHint') }}</p>
    <div class="row" style="flex-wrap: nowrap; margin-bottom: 8px">
      <!-- width: auto: the global input/select rule sets width: 100%, which as a
           no-shrink flex item lets the select fill the whole row and squeeze
           the path/URL input next to it down to nothing. -->
      <UiSelect
        v-model="source"
        style="flex: 0 0 auto; width: auto; min-width: 120px"
        :options="sources.map((s) => ({ value: s, label: t('syskills.sources.' + s) }))"
      />
      <input v-model="value" type="text" class="mono" spellcheck="false" style="flex: 1"
             :placeholder="t('syskills.placeholder.' + source)"
             @keydown.enter="importSkill" />
    </div>
    <div class="row" style="margin-top: 2px">
      <button :disabled="!value.trim() || busy" @click="importSkill">{{ t('syskills.import') }}</button>
      <span v-if="notice" class="ok-text">{{ notice }}</span>
    </div>
  </div>

  <div class="card">
    <p v-if="!skills.length" class="muted">{{ t('common.none') }}</p>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{{ t('common.name') }}</th>
            <th>{{ t('syskills.description') }}</th>
            <th class="shrink">{{ t('common.actions') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="s in skills" :key="s.name" :class="{ off: !s.enabled }">
            <td><strong class="mono">{{ s.name }}</strong></td>
            <td style="min-width: 200px">
              <div>{{ s.description || '—' }}</div>
              <div class="mono small muted ellipsis" :title="s.path">{{ s.path }}</div>
            </td>
            <td class="nowrap shrink">
              <div class="row" style="flex-wrap: nowrap">
                <button class="ghost" @click="toggle(s)">{{ s.enabled ? t('common.disable') : t('common.enable') }}</button>
                <button class="danger" @click="remove(s)">{{ t('common.delete') }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>
