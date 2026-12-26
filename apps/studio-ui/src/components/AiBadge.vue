<script setup lang="ts">
/** Always answers "which AI am I using, and does it cost extra?". */
import { computed, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { Settings } from 'lucide-vue-next'
import { useAiStore } from '../stores/ai'

defineProps<{ noLink?: boolean }>()
const { t } = useI18n()
const ai = useAiStore()
onMounted(() => void ai.refresh())

const title = computed(() => {
  const c = ai.chat
  if (!c) return ''
  return c.billing === 'none' ? t('ai.none') : t('ai.via.' + c.billing, { name: c.name })
})
const detail = computed(() => {
  const c = ai.chat
  if (!c) return ''
  if (!c.ready) return t('ai.problem.' + c.problem)
  return t('ai.cost.' + c.billing) + (c.model ? ` · ${c.model}` : '')
})
</script>

<template>
  <div v-if="ai.chat" class="badge" :class="[ai.chat.billing, { blocked: ai.blocked }]">
    <span class="dot" aria-hidden="true" />
    <span class="txt"><strong>{{ title }}</strong><span class="detail">{{ detail }}</span></span>
    <RouterLink v-if="!noLink" to="/settings#ai" class="change" :aria-label="t('ai.change')" :title="t('ai.change')">
      <Settings :size="16" aria-hidden="true" /></RouterLink>
  </div>
</template>

<style scoped>
.badge {
  display: flex; align-items: center; gap: 10px; padding: 8px 10px; flex: none;
  border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--bg-elevated);
}
.dot { width: 10px; height: 10px; border-radius: 50%; flex: none; background: var(--ok); }
.badge.api .dot { background: var(--warn); }
.badge.none .dot { background: transparent; border: 2px solid var(--text-dim); }
.badge.blocked { border-color: var(--err); }
.badge.blocked .dot { background: var(--err); }
.txt { display: flex; flex-direction: column; flex: 1; min-width: 0; font-size: var(--font-sm); text-align: left; }
.detail { font-size: var(--font-xs); color: var(--text-dim); }
.blocked .detail { color: var(--err); }
.change { display: flex; padding: 6px; border-radius: var(--radius-sm); color: var(--text-dim); }
.change:hover { color: var(--text); }
</style>
