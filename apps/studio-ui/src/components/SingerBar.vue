<script setup lang="ts">
/** The singing voice or the band at work, for whichever song or voice. */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Guitar, Mic } from 'lucide-vue-next'
import { api } from '../api/client'
import { usePlaybackStore } from '../stores/playback'
import { useStudioStore } from '../stores/studio'
import TaskBar from './TaskBar.vue'

interface Progress { active: boolean; stage: string; kind?: string; name?: string; share?: number; elapsed?: number; left?: number }

const { t, te } = useI18n()
const playback = usePlaybackStore()
const studio = useStudioStore()
const now = ref<Progress>({ active: false, stage: '' })
let timer = 0
let gone = false

async function look() {
  window.clearTimeout(timer)
  try { now.value = await api.get<Progress>('/voice/singer/progress') } catch { /* the backend is away: next time */ }
  window.clearTimeout(timer)
  if (!gone) timer = window.setTimeout(look, now.value.active || playback.singing ? 1500 : 5000)
}
onMounted(look)
onUnmounted(() => { gone = true; window.clearTimeout(timer) })
watch(() => playback.singing, look)          // asked for: do not wait to say so

const busy = computed(() => now.value.active || playback.singing)
const text = computed(() => {
  const key = 'singer.stage.' + now.value.stage
  return now.value.active && te(key) ? t(key) : t('singer.stage.prepare')
})
const name = computed(() => now.value.active ? now.value.name ?? '' : studio.project?.title ?? '')
async function stop() {
  if (playback.singing) await playback.stopSinging()
  else await api.post('/voice/singer/stop').catch(() => {})
  void look()
}
</script>

<template>
  <TaskBar v-if="busy" :name="name" :text="`${text} ${t('singer.keepWorking')}`"
           :share="now.active ? now.share : 0" :seconds="now.elapsed" :left="now.active ? now.left : undefined"
           :label="t('singer.progress')">
    <template #icon><component :is="now.kind === 'band' ? Guitar : Mic" :size="18" /></template>
    <button class="small" :title="t('transport.stopSingingTip')" :disabled="playback.singingStopped && playback.singing"
            @click="stop">{{ t('transport.stopSinging') }}</button>
  </TaskBar>
</template>
