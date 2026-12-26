<script setup lang="ts">
/** Every AI-related part of the studio: does it work, and if not, what helps. */
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Circle, TriangleAlert } from 'lucide-vue-next'
import { api } from '../api/client'
import { useAiStore } from '../stores/ai'

interface AiCheck { id: string; ok: boolean; count: number; names?: string[]; optional?: boolean; error?: string }
const { t } = useI18n()
const ai = useAiStore()
const checks = ref<AiCheck[]>([])
const error = ref('')
const VOICES = ['singing', 'voice_clone', 'voice_training', 'face']

async function load() {
  error.value = ''
  try { checks.value = await api.get<AiCheck[]>('/settings/ai-checks') } catch (e) { error.value = String(e) }
}
onMounted(load)

const text = (c: AiCheck) => c.error
  ?? t(`checks.${c.id}.${c.ok ? 'ok' : 'fix'}`, { n: c.count, names: (c.names ?? []).join(', ') })
</script>

<template>
  <ul class="checks">
    <li v-if="ai.photo">
      <component :is="ai.photo.ready ? Check : Circle" :size="18" :class="ai.photo.ready ? 'ok' : 'off'" aria-hidden="true" />
      <span><strong>{{ t('checks.photo.name') }}</strong>
        <span class="note">{{ ai.photo.ready ? t('checks.photo.ok', { name: ai.photo.name }) : t('checks.photo.fix') }}</span></span>
    </li>
    <li v-for="c in checks" :key="c.id">
      <component :is="c.ok ? Check : c.optional ? Circle : TriangleAlert" :size="18"
                 :class="c.ok ? 'ok' : c.optional ? 'off' : 'bad'" aria-hidden="true" />
      <span><strong>{{ t(`checks.${c.id}.name`) }}</strong><span class="note">{{ text(c) }}</span></span>
      <RouterLink v-if="!c.ok && VOICES.includes(c.id)" to="/voices">{{ t('nav.voices') }}</RouterLink>
    </li>
  </ul>
  <p v-if="error" class="err-box" role="alert">{{ error }}</p>
</template>

<style scoped>
.checks { list-style: none; margin: 0; padding: 0; }
li { display: flex; gap: 12px; align-items: flex-start; padding: 9px 0; border-top: 1px solid var(--border); }
li:first-child { border-top: 0; }
li > span { flex: 1; display: flex; flex-direction: column; gap: 2px; }
svg { flex: none; margin-top: 2px; }
.ok { color: var(--ok); } .bad { color: var(--warn); } .off { color: var(--text-dim); }
</style>
