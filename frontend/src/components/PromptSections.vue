<script setup>
// What a turn is given, as sections that fold (ADR 0033): the system prompt,
// the user message, the tool definitions. Text is shown as it is, unrendered;
// `variables` are the pieces coloured red (values only known when a task is
// created). Every section starts folded (the text is long); which ones are
// unfolded lasts while the component lives.
import { reactive } from 'vue'
import { t } from '../i18n'

const props = defineProps({
  sections: { type: Array, required: true }, // [{ key, title, blocks: [{ text, note? }] }]
  variables: { type: Array, default: () => [] },
})
const unfolded = reactive({})
const isOpen = (s) => !!unfolded[s.key]
const toggle = (s) => (unfolded[s.key] = !isOpen(s))
const size = (s) => s.blocks.reduce((sum, b) => sum + b.text.length, 0)

// The text cut at its variables: [{ text, variable }], for colouring.
function pieces(text) {
  const names = props.variables
  if (!names.length) return [{ text, variable: false }]
  const escaped = names.map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  return text.split(new RegExp('(' + escaped.join('|') + ')')).filter(Boolean).map((part) => ({ text: part, variable: names.includes(part) }))
}
</script>

<template>
  <div class="preview-body">
    <section v-for="s in sections" :key="s.key">
      <button type="button" class="preview-fold" :class="{ active: isOpen(s) }" :aria-expanded="isOpen(s)" @click="toggle(s)">
        <span class="caret">{{ isOpen(s) ? '▾' : '▸' }}</span>
        <span>{{ s.title }}</span>
        <span class="muted small">{{ t('tasks.previewChars', { n: size(s).toLocaleString() }) }}</span>
      </button>
      <template v-if="isOpen(s)">
        <template v-for="(b, n) in s.blocks" :key="n">
          <p v-if="b.note" class="hint">{{ b.note }}</p>
          <pre><template v-for="(part, i) in pieces(b.text)" :key="i"><span v-if="part.variable" class="prompt-var">{{ part.text }}</span><template v-else>{{ part.text }}</template></template></pre>
        </template>
      </template>
    </section>
  </div>
</template>
