<script setup>
// The reply bubbles' right-click menu and the "copied" note that follows it
// (ADR 0056); its state is shared, see copyMenu.js.
import { computed, onMounted, onUnmounted } from 'vue'
import { t } from '../i18n'
import { copyText } from '../clipboard'
import { copyMenu, shownText } from '../copyMenu'
import UiIcon from './UiIcon.vue'

let tipTimer = 0

function close() {
  copyMenu.open = false
}
// what: 'text' (as shown) or 'md' (the Markdown source)
async function copy(what) {
  const ok = await copyText(what === 'text' ? shownText(copyMenu.el) : copyMenu.get ? copyMenu.get() : '')
  copyMenu.open = false
  copyMenu.tip = ok ? 'copied' : 'failed'
  clearTimeout(tipTimer)
  tipTimer = setTimeout(() => (copyMenu.tip = ''), 1200)
}
function onDown(e) {
  if (copyMenu.open && !e.target.closest('.copy-menu')) close()
}
function onKey(e) {
  if (e.key === 'Escape' && copyMenu.open) close()
}
onMounted(() => {
  document.addEventListener('mousedown', onDown, true)
  document.addEventListener('keydown', onKey)
  window.addEventListener('scroll', close, true)
  window.addEventListener('resize', close)
})
onUnmounted(() => {
  document.removeEventListener('mousedown', onDown, true)
  document.removeEventListener('keydown', onKey)
  window.removeEventListener('scroll', close, true)
  window.removeEventListener('resize', close)
  clearTimeout(tipTimer)
  copyMenu.open = false
})

// Kept inside the viewport, like the session menu.
const style = computed(() => ({
  left: Math.max(8, Math.min(copyMenu.x, window.innerWidth - 190)) + 'px',
  top: Math.max(8, Math.min(copyMenu.y, window.innerHeight - 96)) + 'px',
}))
</script>

<template>
  <div v-if="copyMenu.open" class="ctx-panel copy-menu" :style="style" role="menu">
    <button type="button" role="menuitem" class="ctx-item" @click="copy('text')">
      <span class="plus-icon"><UiIcon name="file-text" :size="14" /></span>
      <span>{{ t('chat.copyText') }}</span>
    </button>
    <button type="button" role="menuitem" class="ctx-item" @click="copy('md')">
      <span class="plus-icon"><UiIcon name="copy" :size="14" /></span>
      <span>{{ t('chat.copyMd') }}</span>
    </button>
  </div>
  <div v-else-if="copyMenu.tip" class="copy-tip" :class="{ bad: copyMenu.tip === 'failed' }" :style="style" role="status">
    {{ copyMenu.tip === 'failed' ? t('chat.copyFailed') : t('common.copied') }}
  </div>
</template>
