<script setup>
// The enlarged image over the whole panel: a click anywhere or Esc closes it.
import { onMounted, onUnmounted } from 'vue'
import { t } from '../i18n'
import { closeImage, lightbox } from '../lightbox'

function onKey(e) {
  if (e.key === 'Escape' && lightbox.value) {
    e.stopPropagation()
    closeImage()
  }
}
// Capture phase: Esc closes the image before a dialog under it sees the key.
onMounted(() => document.addEventListener('keydown', onKey, true))
onUnmounted(() => document.removeEventListener('keydown', onKey, true))
</script>

<template>
  <div v-if="lightbox" class="lightbox" role="dialog" :title="t('chat.imageClose')" @click="closeImage">
    <img :src="lightbox.src" :alt="lightbox.title" />
    <div v-if="lightbox.title" class="lightbox-cap mono small">{{ lightbox.title }}</div>
  </div>
</template>
