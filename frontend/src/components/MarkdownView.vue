<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../md'

const props = defineProps({ text: { type: String, default: '' } })
const html = computed(() => renderMarkdown(props.text))
</script>

<template>
  <!-- renderMarkdown escapes everything first, so v-html here is safe -->
  <div class="md" v-html="html"></div>
</template>
