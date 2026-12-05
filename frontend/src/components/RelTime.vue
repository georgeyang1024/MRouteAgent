<script setup>
// A relative time ("5 minutes ago") that keeps itself current. It reads the
// once-a-second clock, so only this small component re-renders with it, not
// the turn around it (ADR 0048). With `label`, the time goes into that i18n
// string as {time}.
import { computed } from 'vue'
import { t } from '../i18n'
import { fmtTime } from '../util'

const props = defineProps({ ts: Number, label: { type: String, default: '' } })
const text = computed(() => (props.label ? t(props.label, { time: fmtTime(props.ts) }) : fmtTime(props.ts)))
</script>

<template>{{ text }}</template>
