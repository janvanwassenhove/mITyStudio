<script setup lang="ts">
/** Offers a fuller sound for songs from before, and tells what was done. */
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { AudioLines, Loader, Play, Undo2, X } from 'lucide-vue-next'
import { useFullerStore } from '../stores/fuller'
import { usePlaybackStore } from '../stores/playback'
import { useStudioStore } from '../stores/studio'
import SoundSteps from './SoundSteps.vue'

const { t } = useI18n()
const fuller = useFullerStore()
const playback = usePlaybackStore()
const studio = useStudioStore()
// once something else changed, undo would take back that instead
const version = ref('')
const state = () => JSON.stringify([studio.project?.id, studio.project?.tracks, studio.project?.mix_settings])
watch(() => fuller.steps, (s) => { version.value = s ? state() : '' })
const undoable = () => version.value === state()
</script>

<template>
  <div v-if="fuller.busy && fuller.busy === studio.project?.id" class="fuller panel">
    <Loader class="icon spin" :size="18" aria-hidden="true" />
    <span class="grow" role="status">{{ t('fuller.busy') }}</span>
  </div>
  <div v-else-if="fuller.failed" class="fuller panel err">
    <span class="grow" role="alert">{{ t('fuller.failed') }} {{ fuller.failed }}</span>
    <button class="icon-btn" :aria-label="t('common.close')" @click="fuller.dismiss()"><X :size="16" aria-hidden="true" /></button>
  </div>
  <div v-else-if="fuller.steps" class="fuller panel done">
    <div class="grow">
      <strong role="status">{{ t('fuller.done') }}</strong>
      <SoundSteps :steps="fuller.steps" />
    </div>
    <button v-if="!playback.playing" class="primary" @click="playback.play()">
      <Play class="icon" :size="14" aria-hidden="true" /> {{ t('genSong.listen') }}</button>
    <button v-if="undoable()" @click="fuller.takeBack()">
      <Undo2 class="icon" :size="14" aria-hidden="true" /> {{ t('fuller.takeBack') }}</button>
    <button class="icon-btn" :aria-label="t('common.close')" @click="fuller.dismiss()"><X :size="16" aria-hidden="true" /></button>
  </div>
  <div v-else-if="fuller.offered" class="fuller panel">
    <AudioLines class="icon" :size="18" aria-hidden="true" />
    <span class="grow"><strong>{{ t('fuller.offer') }}</strong> <span class="note">{{ t('fuller.offerNote') }}</span></span>
    <button class="primary" @click="fuller.make()">{{ t('fuller.make') }}</button>
    <button @click="fuller.decline()">{{ t('fuller.no') }}</button>
  </div>
</template>

<style scoped>
.fuller { display: flex; align-items: center; gap: 12px; padding: 10px 14px; font-size: var(--font-md); flex: none; border-color: var(--accent); }
.fuller.done { border-color: var(--ok); align-items: flex-start; }
.fuller.err { border-color: var(--err); }
.grow { flex: 1; min-width: 0; overflow-wrap: anywhere; }
button { flex: none; }
</style>
