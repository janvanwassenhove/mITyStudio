<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Sparkles } from 'lucide-vue-next'
import { ApiError } from '../api/client'
import { useAiStore } from '../stores/ai'
import { useGenerationStore } from '../stores/generation'
import { useStudioStore } from '../stores/studio'
import AiBadge from './AiBadge.vue'
import BaseDialog from './BaseDialog.vue'

const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const studio = useStudioStore()
const generation = useGenerationStore()
const ai = useAiStore()

const prompt = ref('')
const force = ref(false)
const busy = ref(false)
const error = ref('')

const needsForce = computed(() =>
  (studio.project?.tracks ?? []).some((tr) => tr.clips.length > 0))
const ready = computed(() => !!prompt.value.trim() && !busy.value
  && !ai.blocked && (!needsForce.value || force.value))

async function start() {
  const p = studio.project
  if (!p || !ready.value) return
  busy.value = true
  error.value = ''
  try {
    await generation.start(p.id, prompt.value.trim(), force.value)
    emit('close')                 // progress shows above the timeline
  } catch (e) {
    error.value = e instanceof ApiError && typeof e.detail === 'string' ? e.detail : String(e)
  } finally { busy.value = false }
}
</script>

<template>
  <BaseDialog :title="t('genSong.title')" :width="520" @close="emit('close')">
    <template #icon><Sparkles :size="18" aria-hidden="true" /></template>
    <label class="field">
      {{ t('genSong.promptLabel') }}
      <textarea v-model="prompt" rows="3" autofocus :placeholder="t('genSong.placeholder')" />
    </label>
    <AiBadge />
    <label v-if="needsForce" class="force">
      <input v-model="force" type="checkbox" />
      <span><strong>{{ t('genSong.force') }}</strong>
        <span class="note">{{ t('genSong.forceHint') }}</span></span>
    </label>
    <div v-if="error" class="err-box" role="alert">{{ error }}</div>
    <button class="primary" :disabled="!ready" @click="start">{{ t('start.make') }}</button>
  </BaseDialog>
</template>

<style scoped>
textarea { resize: vertical; }
.force { display: flex; gap: 10px; align-items: flex-start; }
.force span { display: flex; flex-direction: column; gap: 2px; }
button { align-self: flex-end; }
</style>
