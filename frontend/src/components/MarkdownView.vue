<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../md'

const props = defineProps({
  text: { type: String, default: '' },
  // 群里 @ 点名的渲染表（mentionLookup）：@id 画成「@显示名(id)」的可点击链接
  mentions: { type: Object, default: null },
  // 共享文件链接（票 11）：相对路径 → /shared 地址的映射表；命中处画成
  // sf-inline-link 链接，点击由外层拦下开预览层。空表（share_id 为空）不改文字。
  sharedLinks: { type: Object, default: null },
})
const html = computed(() =>
  renderMarkdown(props.text, {
    ...(props.mentions ? { mentions: props.mentions } : {}),
    ...(props.sharedLinks ? { sharedLinks: props.sharedLinks } : {}),
  }))
</script>

<template>
  <!-- renderMarkdown escapes everything first, so v-html here is safe -->
  <div class="md" v-html="html"></div>
</template>
