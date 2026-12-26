<script setup lang="ts">
/** Choose which sample a sample track plays; all its clips follow. */
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api/client'
import type { Track } from '../api/types'

interface Hit { id: string; filename: string }
const props = defineProps<{ track: Track }>()
const emit = defineEmits<{ picked: [] }>()
const { t } = useI18n()
const query = ref('')
const hits = ref<Hit[]>([])
const MAX = 30
let timer: ReturnType<typeof setTimeout> | null = null

async function search() {
  const params = new URLSearchParams({ asset_type: 'sample' })
  if (query.value.trim()) params.set('text', query.value.trim())
  hits.value = (await api.get<Hit[]>(`/assets/search?${params}`)).slice(0, MAX)
}
function queueSearch() {
  if (timer) clearTimeout(timer)
  timer = setTimeout(search, 300)
}
const isOn = (h: Hit) => props.track.clips.some((c) => c.source_asset_id === h.id)

function pick(h: Hit) {
  for (const c of props.track.clips) if (c.clip_type === 'sample') c.source_asset_id = h.id
  emit('picked')
}
onMounted(search)
</script>

<template>
  <div class="sp">
    <input v-model="query" type="search" :placeholder="t('samples.searchPh')"
           :aria-label="t('samples.searchPh')" @input="queueSearch" />
    <ul class="pick-list">
      <li v-for="h in hits" :key="h.id">
        <button :class="{ on: isOn(h) }" :aria-pressed="isOn(h)" @click="pick(h)">{{ h.filename }}</button></li>
    </ul>
    <p v-if="!hits.length" class="note" role="status">{{ t('timeline.noMatches') }}</p>
  </div>
</template>

<style scoped>
.sp { display: flex; flex-direction: column; gap: 6px; }
</style>
