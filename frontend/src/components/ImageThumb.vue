<script setup>
// One image as a thumbnail (ADR 0053): in a user bubble, under a tool's output,
// in the composer. A click enlarges it. An image whose file is gone — reported
// missing, or failing to load — is a blank grey box of the same size, never a
// broken-image icon.
import { computed, ref, watch } from 'vue'
import { t } from '../i18n'
import { thumbBox } from '../images'
import { showImage } from '../lightbox'

const props = defineProps({
  id: { type: String, default: '' },
  src: { type: String, default: '' }, // a local preview (object URL) instead of the stored file
  width: { type: Number, default: 0 },
  height: { type: Number, default: 0 },
  missing: { type: Boolean, default: false },
  size: { type: Number, default: 72 },
})
const emit = defineEmits(['broken'])

const broken = ref(false)
const url = computed(() => props.src || (props.id ? '/api/attachments/' + encodeURIComponent(props.id) : ''))
watch(url, () => (broken.value = false))
const gone = computed(() => props.missing || broken.value || !url.value)
const box = computed(() => {
  const b = thumbBox(props.width, props.height, props.size)
  return { width: b.width + 'px', height: b.height + 'px' }
})
const label = computed(() => {
  const name = props.id ? '#' + props.id : '' // as the model's placeholder names it
  const size = props.width && props.height ? `${props.width}×${props.height}` : ''
  return [name, size].filter(Boolean).join(' ')
})
function onError() {
  broken.value = true
  emit('broken')
}
</script>

<template>
  <span v-if="gone" class="thumb gone" :style="box" :title="t('chat.imageGone')"></span>
  <button v-else type="button" class="thumb" :style="box" :title="label" @click.stop="showImage(url, label)">
    <img :src="url" alt="" loading="lazy" decoding="async" draggable="false" @error="onError" />
  </button>
</template>
