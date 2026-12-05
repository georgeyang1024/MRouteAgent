<script setup>
// 文件说明：工具调用折叠行里工具名后面的参数摘要（ADR 0017「折叠行的路径显示」）。
// 摘要是 path 参数时从前面省略、文件名留在末尾，悬停显示完整路径；其它摘要在末尾省略。
// 时间：2026-11-20
import { computed } from 'vue'
import { toolBrief } from '../toolBrief'

// args：工具调用的参数，JSON 字符串（write 的 content 可能很大，所以用 computed 只在参数变化时解析一次）
const props = defineProps({ args: String })
const brief = computed(() => toolBrief(props.args))
</script>

<template>
  <!-- 路径：容器 rtl 让省略号落在左边，bdi 保住路径本身的字符顺序（ADR 0017） -->
  <span v-if="brief.path" class="brief path mono" :title="brief.text"><bdi>{{ brief.text }}</bdi></span>
  <span v-else class="brief mono">{{ brief.text }}</span>
</template>
