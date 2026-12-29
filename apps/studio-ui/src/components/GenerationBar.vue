<script setup lang="ts">
/** Progress and result of making a full song, above the timeline. */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { Loader, Play, X } from 'lucide-vue-next'
import { useAiStore } from '../stores/ai'
import { useGenerationStore } from '../stores/generation'
import { usePlaybackStore } from '../stores/playback'
import SoundSteps from './SoundSteps.vue'

const { t, te } = useI18n()
const generation = useGenerationStore()
const playback = usePlaybackStore()
const ai = useAiStore()

const job = computed(() => generation.current)
const pct = computed(() => Math.round((job.value?.progress ?? 0) * 100))
const stage = computed(() => {
  const s = job.value?.stage ?? ''
  return te('genSong.stage.' + s) ? t('genSong.stage.' + s) : s
})
const reason = computed(() => {
  const k = job.value?.error_kind
  return k && te('chat.err.' + k) ? t('chat.err.' + k, { name: ai.chat?.name ?? '' }) : ''
})
function listen() {
  generation.dismiss()
  void playback.play()
}
</script>

<template>
  <div v-if="job" class="gen panel" :class="job.status">
    <template v-if="job.status === 'running'">
      <Loader class="icon spin" :size="18" aria-hidden="true" />
      <span class="grow"><span role="status">{{ stage }}</span> <span class="note">{{ t('genSong.locked') }}</span></span>
      <progress max="100" :value="pct" :aria-label="t('genSong.title')" />
      <span class="note pct">{{ pct }}%</span>
    </template>
    <template v-else-if="job.status === 'done'">
      <span class="grow" role="status">
        <strong>{{ t('genSong.done') }}</strong>
        <span v-if="job.llm_failed" class="partial">
          {{ t('genSong.partial', { n: job.llm_failed, total: job.llm_calls }) }} {{ reason }}</span>
        <details v-if="job.fuller?.length" class="note"><summary>{{ t('fuller.whatWasDone') }}</summary>
          <SoundSteps :steps="job.fuller" /></details>
      </span>
      <button class="primary" @click="listen"><Play class="icon" :size="14" aria-hidden="true" /> {{ t('genSong.listen') }}</button>
      <button class="icon-btn" :aria-label="t('common.close')" @click="generation.dismiss()"><X :size="16" aria-hidden="true" /></button>
    </template>
    <template v-else>
      <span class="grow" role="alert">
        <strong>{{ t('genSong.failed') }}</strong> {{ reason || job.error }}
        <details v-if="reason && job.error"><summary>{{ t('common.details') }}</summary>{{ job.error }}</details>
      </span>
      <RouterLink to="/settings#ai">{{ t('ai.fix') }}</RouterLink>
      <button class="icon-btn" :aria-label="t('common.close')" @click="generation.dismiss()"><X :size="16" aria-hidden="true" /></button>
    </template>
  </div>
</template>

<style scoped>
.gen { display: flex; align-items: center; gap: 12px; padding: 10px 14px; font-size: var(--font-md); flex: none; }
.grow { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.gen.running { border-color: var(--accent); }
.gen.done { border-color: var(--ok); }
.gen.error { border-color: var(--err); }
.partial { display: block; color: var(--warn); font-size: var(--font-sm); }
progress { width: 220px; max-width: 30vw; accent-color: var(--accent-fill); }
.pct { width: 40px; text-align: right; }
</style>
