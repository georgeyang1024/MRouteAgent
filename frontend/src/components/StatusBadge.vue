<script setup>
import { computed } from 'vue'
import { t } from '../i18n'

// A task status as a pill. "running" shows a working indicator instead of a word;
// `still` freezes it where the status is a label or history, not something live.
const props = defineProps({ status: { type: String, required: true }, still: Boolean })
const label = computed(() => t('status.' + props.status))
</script>

<template>
  <span v-if="status === 'running'" class="badge running working" :class="{ still }" role="img" :title="label" :aria-label="label">
    <i></i><i></i><i></i>
  </span>
  <span v-else class="badge" :class="status">{{ label }}</span>
</template>
