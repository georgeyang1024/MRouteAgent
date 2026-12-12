<script setup>
// The one confirmation dialog (ADR 0089): the recycle bin's purge dialog shape —
// a narrow card, a ⚠ heading, 取消 left of the action — in two tones. Red
// (danger) is for what cannot be undone, yellow (warn) for a reminder whose cost
// is small or can be taken back. App.vue mounts it once for the whole panel.
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { t } from '../i18n'
import { confirmState, settleConfirm } from '../confirm'
import UiIcon from './UiIcon.vue'

const cancelBtn = ref(null)

// Esc answers no, and the page behind never sees it: the capture phase stops it
// from reaching handlers that would close a dialog of their own (Chat's context
// menu, for one) while this one is still up.
function onKey(e) {
  if (e.key !== 'Escape') return
  e.stopPropagation()
  settleConfirm(false)
}
watch(() => confirmState.open, async (open) => {
  if (!open) return document.removeEventListener('keydown', onKey, true)
  document.addEventListener('keydown', onKey, true)
  await nextTick()
  cancelBtn.value?.focus() // the safe answer holds the focus, so Enter cannot confirm
})
onUnmounted(() => document.removeEventListener('keydown', onKey, true))

const danger = computed(() => confirmState.tone === 'danger')
const title = computed(() => confirmState.title || t(danger.value ? 'common.confirmDeleteTitle' : 'common.confirmTitle'))
</script>

<template>
  <div v-if="confirmState.open" class="modal-mask fit confirm-mask" @click.self="settleConfirm(false)">
    <div class="modal confirm-modal" role="dialog" aria-modal="true">
      <h2 class="confirm-title" :class="danger ? 'danger' : 'warn'"><UiIcon name="alert" :size="16" /> {{ title }}</h2>
      <p v-if="confirmState.message" class="confirm-text">{{ confirmState.message }}</p>
      <div class="row" style="justify-content: flex-end">
        <button ref="cancelBtn" type="button" class="ghost" @click="settleConfirm(false)">{{ t('common.cancel') }}</button>
        <button type="button" :class="danger ? 'danger' : 'warn'" @click="settleConfirm(true)">{{ confirmState.confirmText || t('common.confirm') }}</button>
      </div>
    </div>
  </div>
</template>