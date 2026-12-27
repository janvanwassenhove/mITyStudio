<script lang="ts">
import { ref as sharedRef } from 'vue'
import type { Sample } from '../lib/samples'

// thousands of samples: one list, shared by every place that shows them
const samples = sharedRef<Sample[]>([])
const loaded = sharedRef(false)
</script>

<script setup lang="ts">
/** The one place to find a sample: by kind, by what suits the song, by name.
 *  In the library, in the studio's Samples panel and on a sample track. */
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Ellipsis, Plus, Search } from 'lucide-vue-next'
import { api } from '../api/client'
import type { Track } from '../api/types'
import { useMenu } from '../composables/menu'
import { usePreview } from '../composables/preview'
import { fit, followTempo, KINDS, placeSample } from '../lib/samples'
import { usePlaybackStore } from '../stores/playback'
import { useStudioStore } from '../stores/studio'
import AssetDetails from './AssetDetails.vue'
import ContextMenu from './ContextMenu.vue'
import PlayButton from './PlayButton.vue'

/** With a track, choosing replaces the sample that track plays. `forSong`:
 *  inside the studio you look for what goes with the song, so start there. */
const props = defineProps<{ track?: Track; forSong?: boolean; reload?: number }>()
const emit = defineEmits<{ picked: []; empty: [boolean] }>()
const { t } = useI18n()
const studio = useStudioStore()
const playback = usePlaybackStore()
const { failed } = usePreview()

const query = ref('')
const kind = ref('')
const length = ref<'' | 'loop' | 'shot'>('')
const suits = ref(!!props.forSong)
const STEP = 80
const shown = ref(STEP)

async function load() {
  samples.value = await api.get<Sample[]>('/assets/samples/browse')
  loaded.value = true
  emit('empty', !samples.value.length)
}
onMounted(load)
watch(() => props.reload, load)

const song = computed(() => studio.project)
const isOn = (x: Sample) => !!props.track?.clips.some((c) => c.source_asset_id === x.id)
const words = computed(() => query.value.trim().toLowerCase().split(/\s+/).filter(Boolean))
// everything but the kind, so the counts on the kinds are what a click gives
const pool = computed(() => {
  const s = suits.value ? song.value : null
  const hits = samples.value.filter((x) => {
    if (isOn(x)) return true              // what the track plays now is always there
    if (length.value && x.loop !== (length.value === 'loop')) return false
    if (s && fit(x, s) === null) return false
    const text = `${x.filename} ${t('samples.kind.' + x.kind)} ${x.tags.join(' ')} ${x.note}`.toLowerCase()
    return words.value.every((w) => text.includes(w))
  })
  if (!s && !props.track) return hits
  return hits.map((x) => ({ x, f: isOn(x) ? -1 : s ? fit(x, s)! : 0 })).sort((a, b) => a.f - b.f).map((h) => h.x)
})
const counts = computed(() => {
  const n: Record<string, number> = {}
  for (const x of pool.value) n[x.kind] = (n[x.kind] ?? 0) + 1
  return n
})
const hits = computed(() => kind.value ? pool.value.filter((x) => x.kind === kind.value) : pool.value)
const list = ref<HTMLElement | null>(null)
watch([query, kind, length, suits], () => {
  shown.value = STEP
  if (list.value) list.value.scrollTop = 0
})
function onScroll() {
  const el = list.value
  if (el && el.scrollTop + el.clientHeight > el.scrollHeight - 400) shown.value += STEP
}

const message = ref('')
async function use(x: Sample, loop = x.loop) {
  const p = song.value
  if (!p) return
  if (props.track) {
    for (const c of props.track.clips) {
      if (c.clip_type === 'sample') Object.assign(c, { source_asset_id: x.id }, followTempo(x, p, !!c.loop))
    }
    emit('picked')
    return
  }
  const beat = Math.max(0, Math.round((playback.playhead * p.bpm) / 60 * 4) / 4)
  const track = placeSample(p, x, loop, beat, studio.manifest?.beats_per_bar ?? 4, studio.selectedTrackId)
  studio.selectedTrackId = track.id
  await studio.saveProject()
  message.value = t(loop ? 'samples.addedLoop' : 'samples.addedOnce', { name: x.title, track: track.name })
}

const details = ref('')
const { menu, openMenu } = useMenu()
function more(e: MouseEvent, x: Sample) {
  openMenu(e, [
    ...(song.value && !props.track ? [
      { label: t('samples.once'), action: () => void use(x, false) },
      { label: t('samples.repeat'), action: () => void use(x, true) }] : []),
    { label: t('assets.details'), action: () => { details.value = x.id } },
  ])
}
const time = (s: number) => s < 10 ? s.toFixed(1) + ' s' : Math.round(s) + ' s'
const showKey = (k: string) => k.replace(' major', '').replace(' minor', 'm')
</script>

<template>
  <div class="samples">
    <div class="bar">
      <label class="find"><Search :size="15" aria-hidden="true" />
        <input v-model="query" type="search" :placeholder="t('samples.searchPh')" :aria-label="t('samples.searchPh')" /></label>
      <select v-model="length" :aria-label="t('samples.length')">
        <option value="">{{ t('samples.all') }}</option>
        <option value="loop">{{ t('samples.loops') }}</option>
        <option value="shot">{{ t('samples.shots') }}</option>
      </select>
      <button v-if="song" class="toggle" :aria-pressed="suits" :title="t('samples.suitsTip')" @click="suits = !suits">
        <Check v-if="suits" class="icon" :size="14" aria-hidden="true" />
        {{ t('samples.suits', { bpm: Math.round(song.bpm), key: song.key }) }}</button>
    </div>
    <div v-if="kind || pool.length" class="kinds" role="group" :aria-label="t('samples.kinds')">
      <template v-for="(k, name) in KINDS" :key="name">
        <button v-if="counts[name] || kind === name" class="chip" :aria-pressed="kind === name"
                @click="kind = kind === name ? '' : String(name)">
          <component :is="k.icon" :size="14" :style="{ color: k.color }" aria-hidden="true" />
          {{ t(`samples.kind.${name}`) }} <span class="dim">{{ counts[name] ?? 0 }}</span></button>
      </template>
    </div>
    <p v-if="message || failed" :class="failed ? 'err-box' : 'said'" role="status">{{ failed || message }}</p>

    <ul ref="list" class="rows" @scroll.passive="onScroll">
      <li v-for="x in hits.slice(0, shown)" :key="x.id" :class="{ on: isOn(x) }">
        <PlayButton :id="x.id" :name="x.title" :source="`/api/assets/${x.id}/file`" />
        <component :is="KINDS[x.kind].icon" class="kind" :size="16" :style="{ color: KINDS[x.kind].color }" aria-hidden="true" />
        <span class="name" :title="x.filename">{{ x.title }}</span>
        <span class="fact">{{ x.bpm ? Math.round(x.bpm) + ' BPM' : '' }}</span>
        <span class="fact key">{{ x.key ? showKey(x.key) : '' }}</span>
        <span class="fact">{{ x.seconds ? time(x.seconds) : '' }}</span>
        <button v-if="song" class="add" :aria-label="t(track ? 'samples.useName' : 'samples.addName', { name: x.title })"
                :title="track ? '' : t(x.loop ? 'samples.repeat' : 'samples.once')" @click="use(x)">
          <Check v-if="isOn(x)" class="icon" :size="14" aria-hidden="true" />
          <Plus v-else-if="!track" class="icon" :size="14" aria-hidden="true" />
          {{ isOn(x) ? t('samples.inUse') : t(track ? 'samples.use' : 'common.add') }}</button>
        <button v-if="!track" class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: x.title })"
                :title="t('ctx.more', { name: x.title })" @click="more($event, x)"><Ellipsis :size="16" aria-hidden="true" /></button>
      </li>
      <li v-if="loaded && !samples.length" class="none">
        <span>{{ t('samples.empty') }} <RouterLink to="/assets">{{ t('samples.toLibrary') }}</RouterLink></span></li>
      <li v-else-if="loaded && !hits.length" class="none">
        {{ t(suits ? 'samples.noneSuit' : 'samples.noResults') }}</li>
    </ul>
    <ContextMenu v-if="menu" v-bind="menu" @close="menu = null" />
    <AssetDetails v-if="details" :id="details" @close="details = ''" @saved="load" />
  </div>
</template>

<style scoped>
.samples { display: flex; flex-direction: column; min-height: 0; height: 100%; container-type: size; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; padding: 10px 12px 0; flex: none; }
.find { flex: 1 1 220px; position: relative; display: flex; align-items: center; }
.find svg { position: absolute; left: 10px; color: var(--text-dim); }
.find input { width: 100%; padding-left: 32px; }
.toggle[aria-pressed='true'] { border-color: var(--accent); color: var(--accent); }
.kinds { display: flex; flex-wrap: wrap; gap: 6px; padding: 10px 12px; border-bottom: 1px solid var(--border); flex: none; }
.chip { display: inline-flex; align-items: center; gap: 6px; border-radius: 16px; padding: 4px 11px; font-size: var(--font-sm); }
.chip[aria-pressed='true'] { border-color: var(--accent); background: var(--accent-fill); color: #fff; }
.chip[aria-pressed='true'] * { color: #fff !important; }
.said { margin: 0; padding: 8px 12px; font-size: var(--font-sm); color: var(--ok); }
.err-box { margin: 8px 12px 0; }
.rows { list-style: none; margin: 0; padding: 4px 0; overflow-y: auto; flex: 1; min-height: 0; }
li { display: flex; align-items: center; gap: 12px; padding: 5px 12px; font-size: var(--font-md); }
li:hover { background: var(--bg-elevated); }
li.on { background: var(--bg-elevated); box-shadow: inset 3px 0 var(--accent); }
.name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kind { flex: none; }
.fact { width: 62px; flex: none; text-align: right; color: var(--text-dim); font-size: var(--font-sm); font-variant-numeric: tabular-nums; }
.fact.key { width: 42px; }
.add { flex: none; min-width: 108px; font-size: var(--font-sm); }
.none { color: var(--text-dim); padding: 20px 12px; }
.none:hover { background: none; }
@container (max-width: 640px) { .fact { display: none; } .add { min-width: 0; } }
/* little height, in the studio: one row of kinds leaves room for the samples */
@container (max-height: 430px) { .kinds { flex-wrap: nowrap; overflow-x: auto; padding: 8px 12px; } .chip { flex: none; } }
</style>
