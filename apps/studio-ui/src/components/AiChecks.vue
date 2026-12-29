<script lang="ts">
export interface AiCheck { id: string; ok: boolean; count: number; names?: string[]; optional?: boolean; error?: string }
</script>

<script setup lang="ts">
/** Does everything work? What needs you comes first, with what helps; the
 *  rest is one line you can open. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Circle, TriangleAlert } from 'lucide-vue-next'
import { useScoreImportStore } from '../stores/scoreImport'
import { useAiStore } from '../stores/ai'
import SingerCard from './SingerCard.vue'

const props = defineProps<{ checks: AiCheck[] }>()
const { t } = useI18n()
const { photoNote } = useScoreImportStore()
const ai = useAiStore()

const bad = computed(() => props.checks.filter((c) => !c.ok && !c.optional))
const works = computed(() => props.checks.filter((c) => c.ok))
const extra = computed(() => props.checks.filter((c) => !c.ok && c.optional))
const text = (c: AiCheck) => c.error
  ?? t(`checks.${c.id}.${c.ok ? 'ok' : 'fix'}`, { n: c.count, names: (c.names ?? []).join(', ') })
</script>

<template>
  <template v-for="c in bad" :key="c.id">
    <SingerCard v-if="c.id === 'singing' && !c.error" />
    <div v-else class="line"><TriangleAlert :size="18" class="bad" aria-hidden="true" />
      <span><strong>{{ t(`checks.${c.id}.name`) }}</strong><span class="note">{{ text(c) }}</span></span></div>
  </template>
  <p v-if="checks.length && !bad.length" class="line all" role="status">
    <Check :size="20" class="ok" aria-hidden="true" /> <strong>{{ t('checks.allGood') }}</strong></p>

  <details v-if="checks.length">
    <summary>{{ t('checks.works', { n: works.length + (ai.photo?.ready ? 1 : 0) }) }}</summary>
    <ul>
      <li v-if="ai.photo?.ready" class="line"><Check :size="18" class="ok" aria-hidden="true" />
        <span><strong>{{ t('checks.photo.name') }}</strong><span class="note">{{ photoNote() }}</span></span></li>
      <li v-for="c in works" :key="c.id" class="line"><Check :size="18" class="ok" aria-hidden="true" />
        <span><strong>{{ t(`checks.${c.id}.name`) }}</strong><span class="note">{{ text(c) }}</span></span></li>
    </ul>
  </details>
  <details v-if="extra.length || (ai.photo && !ai.photo.ready)">
    <summary>{{ t('checks.extra') }}</summary>
    <ul>
      <li v-if="ai.photo && !ai.photo.ready" class="line"><Circle :size="18" class="off" aria-hidden="true" />
        <span><strong>{{ t('checks.photo.name') }}</strong><span class="note">{{ photoNote() }}</span></span></li>
      <li v-for="c in extra" :key="c.id" class="line"><Circle :size="18" class="off" aria-hidden="true" />
        <span><strong>{{ t(`checks.${c.id}.name`) }}</strong><span class="note">{{ text(c) }}</span></span></li>
    </ul>
  </details>
</template>

<style scoped>
ul { list-style: none; margin: 0; padding: 0; }
.line { display: flex; gap: 12px; align-items: flex-start; padding: 9px 0; margin: 0; }
li.line + li.line { border-top: 1px solid var(--border); }
.line > span { flex: 1; display: flex; flex-direction: column; gap: 2px; }
.all { align-items: center; }
svg { flex: none; }
.ok { color: var(--ok); } .bad { color: var(--warn); } .off { color: var(--text-dim); }
</style>
