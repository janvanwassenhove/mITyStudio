<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { api } from '../api/client'
import type { VoiceProfile } from '../api/types'
import { Play } from 'lucide-vue-next'
import { useStudioStore } from '../stores/studio'
import { useSinger } from '../composables/singer'
import { useVocalOptions } from '../composables/vocalOptions'
import BaseDialog from './BaseDialog.vue'
import TrackIcon from './TrackIcon.vue'

const emit = defineEmits<{ close: [] }>()
const { t } = useI18n()
const studio = useStudioStore()

interface InstrumentCard {
  type: string
}

// labels/blurbs live in the locale files under addTrack.inst.<type>
const ALL: InstrumentCard[] = [
  { type: 'band' },
  { type: 'drums' }, { type: 'bass' }, { type: 'guitar' }, { type: 'keys' },
  { type: 'synth' }, { type: 'strings' }, { type: 'brass' },
  { type: 'lead_vocal' }, { type: 'sample' },
]
// one band per song, and it plays with the same model that sings
const { status: singer } = useSinger()
const INSTRUMENTS = computed(() => ALL.filter((c) => c.type !== 'band' || (singer.value?.installed
  && !studio.project?.tracks.some((tr) => tr.track_type === 'band'))))

const label = (c: InstrumentCard) => t(`addTrack.inst.${c.type}.label`)

const picked = ref<InstrumentCard | null>(null)
const generate = ref(true)

// ---- sound variant: real presets from the SoundFont catalog ---------------
interface CatalogPreset { label: string; asset_id: string; soundfont: string; bank: number; program: number; synth_patch?: string }
const TYPE_CATEGORIES: Record<string, string[]> = {
  drums: ['Drum Kits'], bass: ['Bass'], guitar: ['Guitar'],
  keys: ['Piano & Keys', 'Organ'], synth: ['Synth Lead', 'Synth Pad'],
  strings: ['Strings'], brass: ['Brass', 'Sax & Winds'],
}
const catalog = ref<{ category: string; presets: CatalogPreset[] }[]>([])
const presetChoice = ref<CatalogPreset | null>(null)   // null = auto-match
const presetOptions = computed<CatalogPreset[]>(() => {
  const cats = TYPE_CATEGORIES[picked.value?.type ?? ''] ?? []
  return catalog.value.filter((c) => cats.includes(c.category))
    .flatMap((c) => c.presets)
})
watch(picked, () => { presetChoice.value = null })

const auditioning = ref(false)
let auditionAudio: HTMLAudioElement | null = null
async function auditionPreset() {
  const pc = presetChoice.value
  const p = studio.project
  if (!pc || !p || auditioning.value) return
  auditioning.value = true
  try {
    const isKit = picked.value?.type === 'drums'
    const notes = isKit
      ? [36, 42, 38, 42, 36, 42, 38, 46].map((m, i) => (
          { midi_note: m, start_beat: i * 0.5, duration_beats: 0.2, velocity: i % 2 ? 85 : 110 }))
      : [60, 64, 67, 72].map((m, i) => (
          { midi_note: m, start_beat: i * 0.5, duration_beats: i === 3 ? 1.5 : 0.45, velocity: 96 }))
    const res = await fetch('/api/projects/preview/instrument', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ soundfont_asset_id: pc.asset_id, bank: pc.bank,
                             program: pc.program, synth_patch: pc.synth_patch ?? '',
                             is_drum_kit: isKit, bpm: 110, notes }),
    })
    if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
    auditionAudio?.pause()
    auditionAudio = new Audio(URL.createObjectURL(await res.blob()))
    await auditionAudio.play()
  } catch (e) {
    error.value = String(e)
  } finally {
    auditioning.value = false
  }
}
const lyricsText = ref('')
const voice = ref('demo:female')   // a profile's id, or demo:<gender>
const vocalGenre = ref('')   // '' = the one that fits the song
const vocalOptions = useVocalOptions()

// duet support: which lyric sections does this voice sing?
const lyricSections = computed(() => {
  const p = studio.project
  if (!p) return []
  const withLyrics = new Set(p.lyrics.lines.map((l) => l.section_id))
  return p.sections.filter((s) => withLyrics.has(s.id))
})
const selectedSections = ref<string[]>([])
watch(lyricSections, (secs) => {
  selectedSections.value = secs.map((s) => s.id)
}, { immediate: true })
const profiles = ref<VoiceProfile[]>([])
const busy = ref(false)
const error = ref('')
const done = ref('')

const isVocal = computed(() => picked.value?.type === 'lead_vocal')

onMounted(async () => {
  profiles.value = await api.get<VoiceProfile[]>('/voice/profiles')
  if (profiles.value.length) voice.value = profiles.value[0].id
  catalog.value = await api.get<typeof catalog.value>('/assets/instruments')
})

async function add() {
  const p = studio.project
  if (!p || !picked.value) return
  busy.value = true
  error.value = ''
  try {
    const lines = lyricsText.value.split('\n').map((l) => l.trim()).filter(Boolean)
    const res = await api.post<{ track_name: string; applied: string[]; errors: string[] }>(
      `/projects/${p.id}/tracks/quick-add`, {
        track_type: picked.value.type,
        generate: ['sample', 'band'].includes(picked.value.type) ? false : generate.value,
        soundfont_asset_id: presetChoice.value?.asset_id ?? null,
        bank: presetChoice.value?.bank ?? null,
        program: presetChoice.value?.program ?? null,
        preset: presetChoice.value?.label ?? '',
        synth_patch: presetChoice.value?.synth_patch ?? '',
        voice_profile_id: isVocal.value && !voice.value.startsWith('demo:') && voice.value ? voice.value : null,
        demo_voice: isVocal.value && voice.value.startsWith('demo:') ? voice.value.slice(5) : '',
        lyrics: isVocal.value && lines.length ? lines : null,
        vocal_genre: vocalGenre.value,
        sections: isVocal.value && !lines.length && selectedSections.value.length < lyricSections.value.length
          ? selectedSections.value : null,
      })
    await studio.reloadCurrent()
    if (res.errors.length) {
      error.value = res.errors.join('; ')
    } else {
      done.value = t('addTrack.added', { name: res.track_name })
      setTimeout(() => emit('close'), 1600)
    }
  } catch (e) {
    error.value = String(e)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <BaseDialog :title="picked ? label(picked) : t('addTrack.title')" :width="580" @close="emit('close')">
    <template v-if="picked" #icon><TrackIcon :type="picked.type" :size="18" colored /></template>
    <div>
      <!-- step 1: pick instrument -->
      <div v-if="!picked" class="cards">
        <button v-for="c in INSTRUMENTS" :key="c.type" class="card" @click="picked = c">
          <TrackIcon :type="c.type" :size="28" colored />
          <span class="card-label">{{ label(c) }}</span>
          <span class="dim blurb">{{ t(`addTrack.inst.${c.type}.blurb`) }}</span>
        </button>
      </div>

      <!-- step 2: options -->
      <div v-else class="options">
        <p v-if="picked.type === 'band'" class="dim small">{{ t('band.explain') }}</p>
        <label v-else-if="picked.type !== 'sample'" class="opt-row">
          <input type="checkbox" v-model="generate" />
          <span>
            <strong>{{ t('addTrack.writeForMe') }}</strong>
            <span class="dim block">
              {{ isVocal ? t('addTrack.genVocalBlurb')
                         : t('addTrack.genInstBlurb', { name: label(picked).toLowerCase() }) }}
            </span>
          </span>
        </label>

        <div v-if="presetOptions.length" class="field">
          <span>{{ t('addTrack.sound') }}</span>
          <div class="sound-row">
            <select :value="presetChoice ? presetChoice.label + '|' + presetChoice.bank + '|' + presetChoice.program : ''"
                    style="flex: 1"
                    @change="presetChoice = presetOptions.find(o => o.label + '|' + o.bank + '|' + o.program === ($event.target as HTMLSelectElement).value) ?? null">
              <option value="">{{ t('addTrack.soundAuto') }}</option>
              <option v-for="(o, i) in presetOptions" :key="i" :value="o.label + '|' + o.bank + '|' + o.program">
                {{ o.label }}{{ o.synth_patch ? ` · ${t('addTrack.builtIn')}` : '' }}
              </option>
            </select>
            <button v-if="presetChoice" type="button" :disabled="auditioning"
                    :title="t('addTrack.audition')" @click="auditionPreset">
              <Play class="icon" :size="12" /> {{ auditioning ? '…' : t('addTrack.audition') }}
            </button>
          </div>
          <span class="dim block small">{{ t('addTrack.soundHint') }}</span>
        </div>

        <template v-if="isVocal">
          <label class="field">
            {{ t('inspector.vocalStyle') }}
            <select v-model="vocalGenre">
              <option value="">{{ t('vocal.fitsSong', {
                name: t('vocal.genre.' + (vocalOptions?.suggested_style || 'neutral')) }) }}</option>
              <option value="neutral">{{ t('vocal.genre.neutral') }}</option>
              <option v-for="s in vocalOptions?.styles ?? []" :key="s" :value="s">{{ t('vocal.genre.' + s) }}</option>
            </select>
          </label>
          <label class="field">
            {{ t('addTrack.singingVoice') }}
            <select v-model="voice">
              <option v-for="p in profiles" :key="p.id" :value="p.id">{{ p.name }}</option>
              <option value="demo:female">{{ t('voices.demo.female') }}</option>
              <option value="demo:male">{{ t('voices.demo.male') }}</option>
            </select>
            <span v-if="!profiles.length" class="dim block small">
              {{ t('addTrack.voiceHint') }}
            </span>
          </label>
          <div v-if="lyricSections.length && !lyricsText.trim()" class="field">
            <span>{{ t('addTrack.singsSections') }}</span>
            <div class="sec-checks">
              <label v-for="s in lyricSections" :key="s.id" class="sec-check">
                <input type="checkbox" :value="s.id" v-model="selectedSections" />
                {{ s.name }}
              </label>
            </div>
          </div>
          <label class="field">
            {{ lyricSections.length ? t('addTrack.orNewLyrics') : t('addTrack.lyricsOptional') }}
            <textarea v-model="lyricsText" rows="3" :placeholder="t('addTrack.lyricsPlaceholder')" />
          </label>
        </template>

        <div v-if="picked.type === 'sample'" class="dim small">
          {{ t('addTrack.sampleHint') }}
        </div>

        <div class="actions">
          <button @click="picked = null">{{ t('common.back') }}</button>
          <button class="primary" :disabled="busy" @click="add">
            {{ busy ? t('addTrack.adding') : t('addTrack.addName', { name: label(picked) }) }}
          </button>
        </div>
        <div v-if="done" class="ok-box" role="status">{{ done }}</div>
        <div v-if="error" class="err-box" role="alert">{{ error }}</div>
      </div>
    </div>
  </BaseDialog>
</template>

<style scoped>
.cards { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.card { display: flex; flex-direction: column; align-items: center; gap: 4px; padding: 14px 8px; border-radius: 10px; }
.card:hover { border-color: var(--accent); background: var(--bg-elevated); }
.card-label { font-weight: 600; font-size: var(--font-sm); }
.blurb { font-size: var(--font-xs); text-align: center; line-height: 1.3; }
.options { display: flex; flex-direction: column; gap: 14px; }
.opt-row { display: flex; gap: 10px; align-items: flex-start; font-size: var(--font-sm); }
.block { display: block; font-size: var(--font-xs); margin-top: 2px; }
.sound-row { display: flex; gap: 6px; align-items: center; }
.sec-checks { display: flex; flex-wrap: wrap; gap: 8px; }
.sec-check { display: flex; gap: 4px; align-items: center; font-size: var(--font-xs); color: var(--text); background: var(--bg-elevated); border-radius: 5px; padding: 3px 8px; }
.actions { display: flex; justify-content: space-between; }
</style>
