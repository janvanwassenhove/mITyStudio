<script lang="ts">
import { ref as sharedRef } from 'vue'
import type { CatalogCategory } from '../lib/instruments'

// one catalog for every list: it can hold a thousand sounds
const catalog = sharedRef<CatalogCategory[]>([])
</script>

<script setup lang="ts">
/** The one place to find an instrument sound: search everything, browse by
 *  kind, hear it. On a track it changes that track; in the library it can
 *  start a new one. */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Ellipsis, Plus, Search } from 'lucide-vue-next'
import { api } from '../api/client'
import type { Track } from '../api/types'
import { useMenu } from '../composables/menu'
import { auditionInstrument, usePreview } from '../composables/preview'
import { catColor, catIcon } from '../lib/instrumentIcons'
import { applyPreset, catKey, isActivePreset, trackTypeFor, type CatalogPreset } from '../lib/instruments'
import { useStudioStore } from '../stores/studio'
import AssetDetails from './AssetDetails.vue'
import ContextMenu from './ContextMenu.vue'
import PlayButton from './PlayButton.vue'

const props = defineProps<{ track?: Track; autofocus?: boolean; reload?: number }>()
const emit = defineEmits<{ picked: [] }>()
const { t } = useI18n()
const studio = useStudioStore()
const { failed } = usePreview()
const query = ref('')
const category = ref('')
const loading = ref(false)
const searchEl = ref<HTMLInputElement | null>(null)
const STEP = 80
const shown = ref(STEP)

interface Item extends CatalogPreset { category: string }
const all = computed<Item[]>(() => catalog.value.flatMap((c) =>
  c.presets.map((p) => ({ ...p, category: c.category }))))
const current = computed(() => props.track ? all.value.find((p) => isActivePreset(props.track!, p)) : undefined)
const lost = computed(() => !loading.value && !!props.track?.instrument_config.soundfont_asset_id)
const found = computed(() => {
  const words = query.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return all.value.filter((p) => {
    const text = `${p.label} ${p.category} ${t(catKey(p.category))} ${p.soundfont}`.toLowerCase()
    return words.every((w) => text.includes(w))
  })
})
const counts = computed(() => {
  const n: Record<string, number> = {}
  for (const p of found.value) n[p.category] = (n[p.category] ?? 0) + 1
  return n
})
const matches = computed(() => category.value ? found.value.filter((p) => p.category === category.value) : found.value)
const list = ref<HTMLElement | null>(null)
watch([query, category], () => {
  shown.value = STEP
  if (list.value) list.value.scrollTop = 0
})
function onScroll() {
  const el = list.value
  if (el && el.scrollTop + el.clientHeight > el.scrollHeight - 400) shown.value += STEP
}

const id = (p: Item) => `inst:${p.asset_id}:${p.bank}:${p.program}`
const isKit = (p: Item) => p.bank === 128 || p.synth_patch === 'drum_kit'
const adding = ref('')
const message = ref('')
const error = ref('')
async function use(p: Item) {
  if (props.track) {
    applyPreset(props.track, p)
    emit('picked')
    return
  }
  const song = studio.project
  if (!song || adding.value) return
  adding.value = id(p)
  error.value = message.value = ''
  try {
    const { type, write } = trackTypeFor(p.category)
    const r = await api.post<{ track_name: string; errors: string[] }>(`/projects/${song.id}/tracks/quick-add`, {
      track_type: type, name: p.label, generate: write, soundfont_asset_id: p.asset_id, bank: p.bank,
      program: p.program, preset: p.label, synth_patch: p.synth_patch ?? '' })
    await studio.reloadCurrent()
    if (r.errors.length) error.value = r.errors.join('; ')
    else message.value = t(write ? 'assets.trackWritten' : 'assets.trackEmpty', { name: r.track_name })
  } catch (e) { error.value = String(e) } finally { adding.value = '' }
}

const details = ref('')
const { menu, openMenu } = useMenu()
const more = (e: MouseEvent, p: Item) => openMenu(e, [
  { label: t('assets.aboutFile', { name: p.soundfont }), action: () => { details.value = p.asset_id } }])

async function load() {
  loading.value = !catalog.value.length
  try { catalog.value = await api.get<CatalogCategory[]>('/assets/instruments') } finally { loading.value = false }
}
watch(() => props.reload, load)
onMounted(async () => {
  if (props.autofocus) void nextTick(() => searchEl.value?.focus())
  await load()      // every time: SoundFonts may have been added
  if (current.value) category.value = current.value.category
})
</script>

<template>
  <div class="instruments" :class="{ compact: track }">
    <p v-if="track" class="now">{{ current?.label ?? t(lost ? 'inspector.lostSound' : 'inspector.autoMatch') }}</p>
    <div class="bar">
      <label class="find"><Search :size="15" aria-hidden="true" />
        <input ref="searchEl" v-model="query" type="search" :placeholder="t('timeline.searchInstruments')"
               :aria-label="t('timeline.searchInstruments')" /></label>
      <select v-if="track" v-model="category" :aria-label="t('inspector.kind')">
        <option value="">{{ t('inspector.allKinds') }}</option>
        <option v-for="c in catalog" :key="c.category" :value="c.category">{{ t(catKey(c.category)) }}</option>
      </select>
    </div>
    <div v-if="!track && (category || found.length)" class="kinds" role="group" :aria-label="t('inspector.kind')">
      <template v-for="c in catalog" :key="c.category">
        <button v-if="counts[c.category] || category === c.category" class="chip" :aria-pressed="category === c.category"
                @click="category = category === c.category ? '' : c.category">
          <component :is="catIcon(c.category)" :size="14" :style="{ color: catColor(c.category) }" aria-hidden="true" />
          {{ t(catKey(c.category)) }} <span class="dim">{{ counts[c.category] ?? 0 }}</span></button>
      </template>
    </div>
    <p v-if="message" class="said" role="status">{{ message }}</p>
    <p v-if="error || failed" class="err-box" role="alert">{{ error || failed }}</p>

    <ul ref="list" class="rows" @scroll.passive="onScroll">
      <li v-for="p in matches.slice(0, shown)" :key="id(p)" :class="{ on: track && isActivePreset(track, p) }">
        <PlayButton :id="id(p)" :name="p.label" :source="() => auditionInstrument(p, isKit(p))" />
        <component :is="track ? 'button' : 'span'" class="what" :aria-pressed="track ? isActivePreset(track, p) : undefined"
                   @click="track && use(p)">
          <component :is="catIcon(p.category)" class="kind" :size="16" :style="{ color: catColor(p.category) }" aria-hidden="true" />
          <span class="name">{{ p.label }}</span>
          <span class="src">{{ p.synth_patch ? t('addTrack.builtIn') : p.soundfont }}</span>
          <Check v-if="track && isActivePreset(track, p)" :size="15" aria-hidden="true" />
        </component>
        <template v-if="!track">
          <button v-if="studio.project" class="add" :disabled="!!adding" :aria-label="t('samples.addName', { name: p.label })" @click="use(p)">
            <Plus class="icon" :size="14" aria-hidden="true" /> {{ adding === id(p) ? '…' : t('common.add') }}</button>
          <button v-if="!p.synth_patch" class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: p.label })"
                  :title="t('ctx.more', { name: p.label })" @click="more($event, p)"><Ellipsis :size="16" aria-hidden="true" /></button>
          <span v-else class="gap" />
        </template>
      </li>
      <li v-if="loading" class="none" role="status">{{ t('timeline.loadingInstruments') }}</li>
      <li v-else-if="!matches.length" class="none" role="status">{{ t('timeline.noMatches') }}</li>
    </ul>
    <ContextMenu v-if="menu" v-bind="menu" @close="menu = null" />
    <AssetDetails v-if="details" :id="details" @close="details = ''" />
  </div>
</template>

<style scoped>
.instruments { display: flex; flex-direction: column; min-height: 0; height: 100%; }
.compact { height: auto; gap: 6px; }
.now { margin: 0; font-weight: 600; font-size: var(--font-sm); }
.bar { display: flex; gap: 8px; align-items: center; padding: 10px 12px 0; flex: none; }
.compact .bar { padding: 0; }
.compact select { max-width: 45%; }
.find { flex: 1; min-width: 0; position: relative; display: flex; align-items: center; }
.find svg { position: absolute; left: 10px; color: var(--text-dim); }
.find input { width: 100%; padding-left: 32px; }
.kinds { display: flex; flex-wrap: wrap; gap: 6px; padding: 10px 12px; border-bottom: 1px solid var(--border); flex: none; }
.chip { display: inline-flex; align-items: center; gap: 6px; border-radius: 16px; padding: 4px 11px; font-size: var(--font-sm); }
.chip[aria-pressed='true'] { border-color: var(--accent); background: var(--accent-fill); color: #fff; }
.chip[aria-pressed='true'] * { color: #fff !important; }
.said { margin: 0; padding: 8px 12px; font-size: var(--font-sm); color: var(--ok); }
.err-box { margin: 8px 12px 0; }
.rows { list-style: none; margin: 0; padding: 4px 0; overflow-y: auto; flex: 1; min-height: 0; }
.compact .rows { max-height: 240px; border: 1px solid var(--border); border-radius: var(--radius-md); padding: 2px; }
li { display: flex; align-items: center; gap: 12px; padding: 5px 12px; }
.compact li { padding: 2px 4px; gap: 6px; border-radius: var(--radius-sm); }
li:hover { background: var(--bg-elevated); }
li.on { background: var(--bg-elevated); box-shadow: inset 3px 0 var(--accent); }
.what { flex: 1; min-width: 0; display: flex; align-items: center; gap: 12px; text-align: left; font-size: var(--font-md); }
button.what { border-color: transparent; background: transparent; padding: 5px 6px; font-size: var(--font-sm); gap: 8px; }
.kind { flex: none; }
.name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.src { max-width: 40%; color: var(--text-dim); font-size: var(--font-xs); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.add { flex: none; min-width: 108px; font-size: var(--font-sm); }
.gap { width: 30px; flex: none; }
.none { color: var(--text-dim); padding: 20px 12px; font-size: var(--font-sm); }
.none:hover { background: none; }
</style>
