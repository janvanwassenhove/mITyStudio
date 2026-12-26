<script lang="ts">
import { ref as sharedRef } from 'vue'
import type { CatalogCategory } from '../lib/instruments'

// one catalog for every picker: it can hold thousands of presets
const catalog = sharedRef<CatalogCategory[]>([])
</script>

<script setup lang="ts">
/** The one place to choose a sound: search everything, or browse by kind. */
import { computed, nextTick, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api/client'
import type { Track } from '../api/types'
import { catColor, catIcon } from '../lib/instrumentIcons'
import { applyPreset, isActivePreset, type CatalogPreset } from '../lib/instruments'

const props = defineProps<{ track: Track; autofocus?: boolean }>()
const emit = defineEmits<{ picked: [] }>()
const { t } = useI18n()
const query = ref('')
const category = ref('')
const loading = ref(false)
const searchEl = ref<HTMLInputElement | null>(null)
const MAX = 100

const all = computed(() => catalog.value.flatMap((c) =>
  c.presets.map((p) => ({ ...p, category: c.category }))))
const current = computed(() => all.value.find((p) => isActivePreset(props.track, p)))
const lost = computed(() => !loading.value && !!props.track.instrument_config.soundfont_asset_id)
const matches = computed(() => {
  const words = query.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return all.value.filter((p) => (!category.value || p.category === category.value)
    && words.every((w) => `${p.label} ${p.category} ${p.soundfont}`.toLowerCase().includes(w)))
})

function pick(p: CatalogPreset) {
  applyPreset(props.track, p)
  emit('picked')
}

onMounted(async () => {
  if (props.autofocus) void nextTick(() => searchEl.value?.focus())
  // refetch every time: a rescan may have added SoundFonts
  loading.value = !catalog.value.length
  try { catalog.value = await api.get<CatalogCategory[]>('/assets/instruments') }
  finally { loading.value = false }
  if (current.value) category.value = current.value.category
})
</script>

<template>
  <div class="ip">
    <p class="note"><strong>{{ current?.label ?? t(lost ? 'inspector.lostSound' : 'inspector.autoMatch') }}</strong></p>
    <div class="row">
      <input ref="searchEl" v-model="query" type="search" :placeholder="t('timeline.searchInstruments')"
             :aria-label="t('timeline.searchInstruments')" />
      <select v-model="category" :aria-label="t('inspector.kind')">
        <option value="">{{ t('inspector.allKinds') }}</option>
        <option v-for="c in catalog" :key="c.category" :value="c.category">{{ c.category }}</option>
      </select>
    </div>
    <ul class="pick-list">
      <li v-for="(p, i) in matches.slice(0, MAX)" :key="i">
        <button :class="{ on: isActivePreset(track, p) }" :aria-pressed="isActivePreset(track, p)" @click="pick(p)">
          <component :is="catIcon(p.category)" :size="15" :style="{ color: catColor(p.category) }" aria-hidden="true" />
          <span class="name">{{ p.label }}</span>
          <span class="dim src">{{ p.synth_patch ? t('addTrack.builtIn') : p.soundfont }}</span>
        </button>
      </li>
    </ul>
    <p v-if="loading" class="note" role="status">{{ t('timeline.loadingInstruments') }}</p>
    <p v-else-if="!matches.length" class="note" role="status">{{ t('timeline.noMatches') }}</p>
    <p v-else-if="matches.length > MAX" class="note">{{ t('inspector.moreMatches', { n: matches.length - MAX }) }}</p>
  </div>
</template>

<style scoped>
.ip { display: flex; flex-direction: column; gap: 6px; }
.note strong { color: var(--text); }
.row { display: flex; gap: 6px; }
.row input { flex: 1; min-width: 0; }
.row select { max-width: 45%; }
.name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.src { font-size: var(--font-xs); max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
svg { flex: none; }
</style>
