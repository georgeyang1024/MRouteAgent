<script setup>
// The pager of a list, the same controls as the task list's: first, previous,
// "page x of y", next, last, the range shown, and the page size. `page` is
// 0-based; both it and `size` are v-models.
import { computed } from 'vue'
import { t } from '../i18n'
import UiSelect from './UiSelect.vue'

const props = defineProps({
  page: { type: Number, required: true },
  size: { type: Number, required: true },
  total: { type: Number, required: true },
  sizes: { type: Array, default: () => [20, 50, 100, 200] },
})
const emit = defineEmits(['update:page', 'update:size'])
const pages = computed(() => Math.max(1, Math.ceil(props.total / props.size)))
function goto(n) {
  emit('update:page', Math.min(Math.max(0, n), pages.value - 1))
}
</script>

<template>
  <div v-if="total > 0" class="pager">
    <button class="ghost" :disabled="page === 0" :title="t('tasks.first')" @click="goto(0)">«</button>
    <button class="ghost" :disabled="page === 0" @click="goto(page - 1)">{{ t('tasks.prev') }}</button>
    <span class="small">{{ t('tasks.pageOf', { page: page + 1, pages }) }}</span>
    <button class="ghost" :disabled="page + 1 >= pages" @click="goto(page + 1)">{{ t('tasks.next') }}</button>
    <button class="ghost" :disabled="page + 1 >= pages" :title="t('tasks.last')" @click="goto(pages - 1)">»</button>
    <span class="muted small">{{ page * size + 1 }}–{{ Math.min((page + 1) * size, total) }} / {{ total }}</span>
    <label class="small muted pager-size">
      {{ t('tasks.perPage') }}
      <UiSelect
        :model-value="size"
        :options="sizes.map((n) => ({ value: n, label: String(n) }))"
        @update:model-value="emit('update:size', Number($event))"
      />
    </label>
  </div>
</template>
