<script setup lang="ts">
/** Hear something: click to play, click again to stop. */
import { computed, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { LoaderCircle, Play, Square } from 'lucide-vue-next'
import { stopPreview, togglePreview, usePreview } from '../composables/preview'

const props = defineProps<{ id: string; name: string; source: string | (() => Promise<Blob>) }>()
const { t } = useI18n()
const { playing, loading, progress } = usePreview()
const on = computed(() => playing.value === props.id)
const busy = computed(() => loading.value === props.id)
// what you can no longer see should not go on playing
onUnmounted(() => { if (on.value || busy.value) stopPreview() })
const label = computed(() => t(on.value || busy.value ? 'common.stopName' : 'common.playName', { name: props.name }))
</script>

<template>
  <button type="button" class="play" :class="{ on }" :aria-label="label" :title="label"
          :style="on ? { '--p': progress * 360 + 'deg' } : undefined" @click.stop="togglePreview(id, source)">
    <LoaderCircle v-if="busy" class="icon spin" :size="14" aria-hidden="true" />
    <Square v-else-if="on" :size="11" fill="currentColor" aria-hidden="true" />
    <Play v-else :size="14" fill="currentColor" aria-hidden="true" />
  </button>
</template>

<style scoped>
.play {
  width: 32px; height: 32px; padding: 0; flex: none; border-radius: 50%;
  display: inline-flex; align-items: center; justify-content: center; color: var(--accent);
}
.play.on {
  border-color: transparent;
  background: linear-gradient(var(--bg-elevated), var(--bg-elevated)) padding-box,
    conic-gradient(var(--accent) var(--p), var(--border) 0) border-box;
  border-width: 2px;
}
</style>
