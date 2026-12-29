<script setup lang="ts">
/** Something that takes minutes: what it is doing, how far it is and how long
 *  it still takes. Sits under the menu, so it is in sight on every screen. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const props = defineProps<{
  name: string
  text: string
  label: string              // of the bar, for screen readers
  status?: 'running' | 'done' | 'error'
  share?: number             // 0-1
  seconds?: number           // since the start
  left?: number              // seconds to go, when that is known
}>()
const { t } = useI18n()
const pct = computed(() => Math.round((props.share ?? 0) * 100))
const clock = computed(() => {
  const s = props.seconds ?? 0
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
})
const togo = computed(() => props.left === undefined ? clock.value
  : props.left < 50 ? t('task.soon') : t('task.left', { n: Math.max(1, Math.round(props.left / 60)) }))
</script>

<template>
  <div class="bar" :class="status">
    <span class="icon" aria-hidden="true"><slot name="icon" /></span>
    <span class="grow"><strong v-if="name">{{ name }}</strong>
      <span :role="status === 'error' ? 'alert' : 'status'">{{ text }}</span></span>
    <template v-if="(status ?? 'running') === 'running'">
      <progress max="100" :value="pct" :aria-label="label" />
      <span class="note num" :title="clock">{{ pct }}% · {{ togo }}</span>
    </template>
    <slot />
  </div>
</template>

<style scoped>
.bar { flex: none; display: flex; align-items: center; gap: 12px; padding: 8px 16px; min-height: 48px; background: var(--bg-elevated); border-bottom: 2px solid var(--accent); }
.bar.done { border-color: var(--ok); }
.bar.error { border-color: var(--err); }
.icon { color: var(--accent); flex: none; display: flex; }
.grow { flex: 1; min-width: 0; display: flex; flex-wrap: wrap; column-gap: 10px; overflow-wrap: anywhere; }
progress { width: 260px; max-width: 26vw; height: 12px; accent-color: var(--accent-fill); }
.num { min-width: 150px; font-variant-numeric: tabular-nums; }
@media (max-width: 640px) { .bar { flex-wrap: wrap; } progress { max-width: none; flex: 1; } .grow { flex-basis: 70%; } }
</style>
