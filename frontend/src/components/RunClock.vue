<script setup>
// How long a running task has been at it, ticking once a second on its own
// (ADR 0048): the turn around it does not re-render with the clock.
import { computed } from 'vue'
import { clock, taskDuration } from '../util'

const props = defineProps({ task: Object })
const text = computed(() => taskDuration(props.task, clock.value))
</script>

<template>{{ text }}</template>
