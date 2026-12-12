<script setup>
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'
import { t } from '../i18n'
import UiIcon from './UiIcon.vue'

const emit = defineEmits(['pick', 'close'])
const current = ref({ path: '', parent: null, dirs: [] })
const typed = ref('')
const recent = ref([])
const error = ref('')

// 中间省略：超长时显示首尾内容，中间用 6 个点（……）代替
const modalEl = ref(null)
const maxChars = ref(72)
function middleTruncate(s) {
  if (s.length <= maxChars.value) return s
  const keep = maxChars.value - 2
  const head = Math.ceil(keep / 2)
  return s.slice(0, head) + '……' + s.slice(head - keep)
}
// 用隐藏探针量出真实字宽，按弹窗内容区实际宽度算可容纳的字符数
function updateMax() {
  const el = modalEl.value
  if (!el) return
  const probe = document.createElement('span')
  probe.className = 'mono small'
  probe.style.cssText = 'position:absolute;visibility:hidden;white-space:pre;left:-9999px'
  probe.textContent = 'M'.repeat(20)
  el.appendChild(probe)
  const charW = probe.getBoundingClientRect().width / 20 || 7.5
  probe.remove()
  const avail = el.clientWidth - 40 // 减去弹窗左右 padding
  maxChars.value = Math.max(16, Math.floor((avail - 6) / charW))
}
watch(recent, () => nextTick(updateMax))
onMounted(() => {
  updateMax()
  window.addEventListener('resize', updateMax)
})
onUnmounted(() => window.removeEventListener('resize', updateMax))

async function go(path) {
  try {
    current.value = await api.get('/fs/dirs?path=' + encodeURIComponent(path))
    typed.value = current.value.path === '/' ? '' : current.value.path
    error.value = ''
  } catch (e) {
    error.value = e.message
  }
}
onMounted(async () => {
  recent.value = await api.get('/fs/recent').catch(() => [])
  go(recent.value[0] || '')
})
</script>

<template>
  <div class="modal-mask" @click.self="emit('close')">
    <div ref="modalEl" class="modal" style="max-width: 640px">
      <h2>{{ t('chat.pickDir') }}</h2>
      <form class="row" style="flex-wrap: nowrap" @submit.prevent="go(typed)">
        <input v-model="typed" class="mono" :placeholder="t('chat.pathPlaceholder')" spellcheck="false" />
        <button type="submit" class="ghost">{{ t('chat.go') }}</button>
      </form>
      <p v-if="error" class="error-text small">{{ error }}</p>
      <div v-if="recent.length" class="small" style="margin-top: 10px">
        <span class="muted">{{ t('chat.recent') }}</span>
        <div v-for="r in recent" :key="r"><button class="link mono recent-path" :title="r" @click="go(r)">{{ middleTruncate(r) }}</button></div>
      </div>
      <div class="dirlist">
        <button v-if="current.parent" class="diritem" @click="go(current.parent)">↑ ..</button>
        <button v-for="d in current.dirs" :key="d.path" class="diritem" @click="go(d.path)"><UiIcon name="folder" :size="14" /><span class="ellipsis">{{ d.name }}</span></button>
        <p v-if="!current.dirs.length" class="muted small" style="padding: 8px">{{ t('chat.noSubdirs') }}</p>
      </div>
      <div class="row">
        <span class="mono small muted" style="flex: 1; min-width: 0; word-break: break-all">{{ current.path === '/' ? '' : current.path }}</span>
        <button class="ghost" @click="emit('close')">{{ t('common.cancel') }}</button>
        <button :disabled="!current.path || current.path === '/'" @click="emit('pick', current.path)">{{ t('chat.useDir') }}</button>
      </div>
    </div>
  </div>
</template>
