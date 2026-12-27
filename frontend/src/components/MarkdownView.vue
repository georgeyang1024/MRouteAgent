<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../md'

const props = defineProps({
  text: { type: String, default: '' },
  // 群里 @ 点名的渲染表（mentionLookup）：@id 画成「@显示名(id)」的可点击链接
  mentions: { type: Object, default: null },
})
const html = computed(() => renderMarkdown(props.text, props.mentions ? { mentions: props.mentions } : null))
</script>

<template>
  <!-- renderMarkdown escapes everything first, so v-html here is safe -->
  <div class="md" v-html="html"></div>
</template>
