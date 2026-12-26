<script setup lang="ts">
/** Tabs with the expected keyboard behaviour: arrows move, Home/End jump.
 *  Collapsible: the open tab closes itself, and nothing is open at ''. */
import { ref } from 'vue'

export interface Tab { id: string; label: string; context?: string }
const props = defineProps<{ tabs: Tab[]; modelValue: string; label: string; collapsible?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [string] }>()
const bar = ref<HTMLElement | null>(null)

function onKey(e: KeyboardEvent) {
  // nothing open: the first tab is the one with the focus
  const i = Math.max(0, props.tabs.findIndex((x) => x.id === props.modelValue))
  const n = props.tabs.length
  const to = { ArrowRight: (i + 1) % n, ArrowLeft: (i - 1 + n) % n, Home: 0, End: n - 1 }[e.key]
  if (to === undefined) return
  e.preventDefault()
  emit('update:modelValue', props.tabs[to].id)
  ;(bar.value?.children[to] as HTMLElement | undefined)?.focus()
}
</script>

<template>
  <div ref="bar" class="tabbar" role="tablist" :aria-label="label" @keydown="onKey">
    <button v-for="x in tabs" :key="x.id" role="tab" :aria-expanded="collapsible ? x.id === modelValue : undefined" :aria-selected="x.id === modelValue"
            :tabindex="x.id === (modelValue || tabs[0].id) ? 0 : -1" :class="{ active: x.id === modelValue }"
            @click="emit('update:modelValue', collapsible && x.id === modelValue ? '' : x.id)">
      {{ x.label }}<span v-if="x.context" class="ctx"> · {{ x.context }}</span>
    </button>
  </div>
</template>

<style scoped>
.tabbar { display: flex; gap: 4px; flex-wrap: wrap; }
.tabbar button { border-color: transparent; background: transparent; color: var(--text-dim); font-size: var(--font-sm); padding: 5px 10px; }
.tabbar button:hover { color: var(--text); }
.tabbar button.active { color: var(--text); background: var(--bg-elevated); font-weight: 600; }
.ctx { color: var(--accent); }
</style>
