<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { X } from 'lucide-vue-next'
import { api } from '../api/client'
import type { Effect, Track, VoiceProfile } from '../api/types'
import { useStudioStore } from '../stores/studio'
import { confirmAction } from '../composables/confirm'
import { useSinger } from '../composables/singer'
import { useVocalOptions } from '../composables/vocalOptions'
import { usePlaybackStore } from '../stores/playback'
import SampleList from './SampleList.vue'
import InstrumentList from './InstrumentList.vue'

const { t, te } = useI18n()
const studio = useStudioStore()
const playback = usePlaybackStore()
const { status: singer } = useSinger()

const track = computed(() =>
  studio.project?.tracks.find((t) => t.id === studio.selectedTrackId) ?? null)

const profiles = ref<VoiceProfile[]>([])

const isVocal = computed(() => track.value != null &&
  ['lead_vocal', 'backing_vocal'].includes(track.value.track_type))
const isInstrument = computed(() => track.value != null &&
  !['sample', 'lead_vocal', 'backing_vocal', 'band'].includes(track.value.track_type))
const isBand = computed(() => track.value?.track_type === 'band')

async function loadLibraries() {
  void api.get<Spec>('/settings/effect-params').then((x) => { spec.value = x })
  profiles.value = await api.get<VoiceProfile[]>('/voice/profiles')
  librariesLoaded.value = true
}

// who sings: one of the user's voices, a demo voice, or whatever is there
const voiceValue = computed(() => {
  const t = track.value
  if (!t) return ''
  if (t.voice_profile_id) return 'profile:' + t.voice_profile_id
  return t.demo_voice ? 'demo:' + t.demo_voice : ''
})
const librariesLoaded = ref(false)
const lostVoice = computed(() => librariesLoaded.value && voiceValue.value.startsWith('profile:')
  && !profiles.value.some((p) => 'profile:' + p.id === voiceValue.value))
function setVoice(v: string) {
  const t = track.value
  if (!t) return
  t.voice_profile_id = v.startsWith('profile:') ? v.slice(8) : null
  t.demo_voice = v.startsWith('demo:') ? v.slice(5) as Track['demo_voice'] : ''
  save()
}

const save = () => studio.queueSave()

/** Another performance of the same parts. */
async function playAgain() {
  const tr = track.value
  if (!tr) return
  tr.band_take = (tr.band_take ?? 0) + 1
  await studio.saveProject()
  playback.singNow()
}

// --- how the voice sings and sounds ----------------------------------------
const vocalOptions = useVocalOptions()
const genre = computed(() => track.value?.vocal_genre
  || (track.value?.vocal_style === 'rap' ? 'rap' : ''))
function setGenre(g: string) {
  const tr = track.value
  if (!tr) return
  const rapped = tr.vocal_style === 'rap'
  tr.vocal_genre = g
  // rap has another rhythm: that takes a new melody
  if ((g === 'rap') !== rapped) {
    tr.vocal_style = g === 'rap' ? 'rap' : 'sing'
    resingMsg.value = t('vocal.rapHint')
  }
  if (!tr.vocal_sound && ownSound.value) putOn('')
  save()
}

/** A ready-made chain takes the place of the studio's last one; effects the
 *  user added stay. */
const ownSound = computed(() => track.value?.effects.effects.some((e) => e.params.auto_mix) ?? false)
function putOn(sound: string) {
  const tr = track.value
  const o = vocalOptions.value
  if (!tr || !o) return
  if (sound === 'autotune') tr.vocal_tune = 1
  else if (tr.vocal_sound === 'autotune' && tr.vocal_tune === 1) tr.vocal_tune = 0
  tr.vocal_sound = sound
  const chain = o.sounds[sound || o.sound_for_style[tr.vocal_genre ?? ''] || 'pop']
  tr.effects.effects = [
    ...chain.map((e) => ({ ...e, params: { ...e.params }, id: crypto.randomUUID().replace(/-/g, '') })),
    ...tr.effects.effects.filter((e) => !e.params.auto_mix),
  ]
  save()
}
const tuneWord = computed(() => {
  const v = track.value?.vocal_tune ?? 0
  return t('vocal.tune.' + (v === 0 ? 'off' : v <= 0.5 ? 'natural' : v < 0.9 ? 'clear' : 'hard'))
})

/** Twice, left and right: wide by itself, so the pan goes to the middle. */
function setDouble(on: boolean) {
  if (!track.value) return
  track.value.double = on
  if (on) track.value.pan = 0
  save()
}

// --- singing pace: applies when melodies are (re)generated ---------------
const resinging = ref(false)
const resingMsg = ref('')

function setPace(pace: number) {
  if (!track.value) return
  track.value.vocal_pace = pace
  save()
  resingMsg.value = t('inspector.paceHint')
}

async function resing() {
  const tr = track.value
  const p = studio.project
  if (!tr || !p) return
  resinging.value = true
  resingMsg.value = ''
  try {
    await studio.saveProject()   // pace must be saved before regenerating
    const r = await api.post<{ sections_sung: number; errors: string[] }>(
      `/projects/${p.id}/vocals/sing-lyrics?track_id=${tr.id}`)
    resingMsg.value = r.errors.length ? r.errors.join('; ')
      : '✓ ' + t('inspector.resung', { n: r.sections_sung })
    await studio.reloadCurrent()
  } catch (e) {
    resingMsg.value = String(e)
  } finally {
    resinging.value = false
  }
}

// what each effect can be set to comes from the renderer: [default, min, max]
type Spec = Record<string, Record<string, [number, number, number]>>
const spec = ref<Spec>({})
const ADVANCED = new Set(['eq.low_freq', 'eq.mid_freq', 'eq.mid_q', 'eq.high_freq',
  'compressor.attack_seconds', 'compressor.release_seconds'])
const ROOTS = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
function knobs(fx: Effect, advanced: boolean) {
  return Object.entries(spec.value[fx.effect_type] ?? {})
    .filter(([k]) => ADVANCED.has(`${fx.effect_type}.${k}`) === advanced)
    .map(([key, [dflt, min, max]]) => ({ key, min, max, value: fx.params[key] ?? dflt }))
}
const show = (v: number) => String(Math.round(v * 100) / 100)
const fxName = (type: string) => (te('fx.name.' + type) ? t('fx.name.' + type) : type)
const paramName = (fx: string, k: string) => {
  const key = ['fx.param.' + fx + '_' + k, 'fx.param.' + k].find((x) => te(x))
  return key ? t(key) : k
}
const newEffectType = ref('reverb')

const KEY_ROOTS: Record<string, number> = { C: 0, 'C#': 1, Db: 1, D: 2, 'D#': 3,
  Eb: 3, E: 4, F: 5, 'F#': 6, Gb: 6, G: 7, 'G#': 8, Ab: 8, A: 9, 'A#': 10,
  Bb: 10, B: 11 }

function addEffect() {
  if (!track.value) return
  const params = Object.fromEntries(Object.entries(spec.value[newEffectType.value] ?? {})
    .filter(([k]) => !ADVANCED.has(`${newEffectType.value}.${k}`)).map(([k, [dflt]]) => [k, dflt]))
  if (newEffectType.value === 'autotune' && studio.project) {
    // voicetune snaps to the song's key automatically
    const m = studio.project.key.match(/^([A-G][#b]?)\s*(minor|min|m)?/i)
    if (m) {
      params.root = KEY_ROOTS[m[1][0].toUpperCase() + m[1].slice(1)] ?? 0
      params.minor = m[2] ? 1 : 0
    }
  }
  track.value.effects.effects.push({
    id: crypto.randomUUID().replace(/-/g, ''),
    effect_type: newEffectType.value,
    enabled: true,
    params,
  } as Effect)
  save()
}

function removeEffect(i: number) {
  track.value?.effects.effects.splice(i, 1)
  save()
}

async function removeTrack() {
  const tr = track.value
  if (!studio.project || !tr) return
  if (!await confirmAction({ title: t('inspector.removeConfirm', { name: tr.name }),
                             body: t('inspector.removeBody'), action: t('common.delete') })) return
  studio.project.tracks = studio.project.tracks.filter((x) => x.id !== tr.id)
  studio.selectedTrackId = null
  save()
}

loadLibraries()
</script>

<template>
  <div v-if="!track" class="dim empty">{{ t('inspector.selectTrack') }}</div>
  <div v-else class="inspector">
    <div class="col">
      <h3>{{ t(isVocal ? 'inspector.singing' : 'inspector.sound') }}</h3>
      <InstrumentList v-if="isInstrument" :key="track.id" :track="track" @picked="save" />

      <label v-if="isInstrument && !['drums', 'fx'].includes(track.track_type)" class="field double">
        <span><input type="checkbox" :checked="track.double" @change="setDouble(($event.target as HTMLInputElement).checked)" />
          {{ t('inspector.double') }}</span>
        <span class="dim small">{{ t('inspector.doubleHint') }}</span>
      </label>
      <SampleList v-if="track.track_type === 'sample'" :key="track.id" class="pick-sample" for-song :track="track" @picked="save" />

      <template v-if="isBand">
        <p class="dim small">{{ t('band.explain') }}</p>
        <p v-if="singer && !singer.installed" class="warn-box small">{{ t('band.notInstalled') }}
          <RouterLink to="/voices">{{ t('nav.voices') }}</RouterLink></p>
        <label class="field">{{ t('band.words') }}
          <input v-model.lazy="track.band_words" maxlength="160" :placeholder="t('band.wordsExample')" @change="save" />
          <span class="dim small">{{ t('band.wordsHint') }}</span>
        </label>
        <div class="field">
          <button :disabled="playback.singing" @click="playAgain">{{ t('band.again') }}</button>
          <span class="dim small">{{ t('band.againHint') }}</span>
        </div>
      </template>

      <template v-if="isVocal">
        <label class="field">{{ t('inspector.singingVoice') }}
          <select :value="voiceValue" @change="setVoice(($event.target as HTMLSelectElement).value)">
            <option value="">{{ t('inspector.noProfile') }}</option>
            <option v-if="lostVoice" :value="voiceValue">{{ t('inspector.lostVoice') }}</option>
            <optgroup v-if="profiles.length" :label="t('inspector.yourVoices')">
              <option v-for="p in profiles" :key="p.id" :value="'profile:' + p.id">
                {{ t('inspector.aiVoice', { name: p.name }) }}</option>
            </optgroup>
            <optgroup :label="t('inspector.demoVoices')">
              <option value="demo:female">{{ t('voices.demo.female') }}</option>
              <option value="demo:male">{{ t('voices.demo.male') }}</option>
            </optgroup>
          </select>
        </label>
        <p v-if="singer && !singer.installed" class="warn-box small">{{ t('inspector.notInstalled') }}
          <RouterLink to="/voices">{{ t('nav.voices') }}</RouterLink></p>
        <p v-else class="dim small">{{ t('inspector.voiceHint') }}</p>
        <label class="field">{{ t('inspector.vocalStyle') }}
          <select :value="genre" @change="setGenre(($event.target as HTMLSelectElement).value)">
            <option value="">{{ t('vocal.genre.neutral') }}</option>
            <option v-for="s in vocalOptions?.styles ?? []" :key="s" :value="s">{{
              s === vocalOptions?.suggested_style ? t('vocal.suggested', { name: t('vocal.genre.' + s) })
                                                  : t('vocal.genre.' + s) }}</option>
          </select>
        </label>
        <label v-if="track.vocal_style !== 'rap'" class="field">{{ t('vocal.delivery') }}
          <select :value="track.vocal_style ?? 'sing'"
                  @change="track.vocal_style = ($event.target as HTMLSelectElement).value as Track['vocal_style']; save()">
            <option value="sing">{{ vocalOptions?.loud_styles?.includes(genre)
              ? t('vocal.loudStyle', { name: t('vocal.genre.' + genre) }) : t('addTrack.styleSing') }}</option>
            <option value="soft">{{ t('addTrack.styleSoft') }}</option>
            <option v-if="!vocalOptions?.loud_styles?.includes(genre) || track.vocal_style === 'powerful'"
                    value="powerful">{{ t('addTrack.stylePowerful') }}</option>
          </select>
        </label>
        <label class="field">{{ t('vocal.autotune') }}
          <span class="tune">
            <input type="range" min="0" max="1" step="0.05" :value="track.vocal_tune ?? 0"
                   :aria-valuetext="tuneWord"
                   @change="track.vocal_tune = Number(($event.target as HTMLInputElement).value); save()" />
            <output>{{ tuneWord }}</output>
          </span>
        </label>
        <label class="field">{{ t('inspector.vocalPace') }}
          <select :value="String(track.vocal_pace ?? 1)"
                  @change="setPace(Number(($event.target as HTMLSelectElement).value))">
            <option value="1">{{ t('inspector.paceNormal') }}</option>
            <option value="1.4">{{ t('inspector.paceRelaxed') }}</option>
            <option value="1.8">{{ t('inspector.paceSlow') }}</option>
          </select>
        </label>
        <div class="field">
          <button :disabled="resinging" @click="resing">
            {{ resinging ? t('inspector.resinging') : t('inspector.resing') }}
          </button>
          <span v-if="resingMsg" class="dim small">{{ resingMsg }}</span>
        </div>
      </template>
    </div>

    <div class="col">
      <h3>{{ t('inspector.effects') }} <span v-if="studio.savePending" class="dim small">{{ t('common.saving') }}</span></h3>
      <label v-if="isVocal" class="field">{{ t('vocal.sound') }}
        <select :value="track.vocal_sound ?? ''" @change="putOn(($event.target as HTMLSelectElement).value)">
          <option value="">{{ t('vocal.fitsSong', {
            name: t('vocal.sounds.' + (vocalOptions?.sound_for_style[track.vocal_genre ?? ''] ?? 'pop')) }) }}</option>
          <option v-for="s in Object.keys(vocalOptions?.sounds ?? {})" :key="s" :value="s">{{ t('vocal.sounds.' + s) }}</option>
        </select>
      </label>
      <component :is="isVocal ? 'details' : 'div'" class="chain">
      <summary v-if="isVocal">{{ t('vocal.adjust', { n: track.effects.effects.length }) }}</summary>
      <div class="add-fx">
        <select v-model="newEffectType" :aria-label="t('inspector.effects')">
          <option v-for="ft in Object.keys(spec)" :key="ft" :value="ft">{{ fxName(ft) }}</option>
        </select>
        <button @click="addEffect">+ {{ t('common.add') }}</button>
      </div>
      <div v-for="(fx, i) in track.effects.effects" :key="fx.id" class="fx">
        <div class="fx-head">
          <label class="small">
            <input type="checkbox" v-model="fx.enabled" @change="save" /> {{ fxName(fx.effect_type) }}
          </label>
          <button class="icon-btn" :aria-label="t('inspector.removeEffect', { name: fxName(fx.effect_type) })"
                  :title="t('inspector.removeEffect', { name: fxName(fx.effect_type) })"
                  @click="removeEffect(i)"><X :size="15" aria-hidden="true" /></button>
        </div>
        <template v-for="adv in [false, true]" :key="String(adv)">
          <component :is="adv ? 'details' : 'div'" v-if="knobs(fx, adv).length">
            <summary v-if="adv">{{ t('settings.advanced') }}</summary>
            <label v-for="k in knobs(fx, adv)" :key="k.key" class="param">
              <span>{{ paramName(fx.effect_type, k.key) }}</span>
              <select v-if="k.key === 'root'" :value="k.value"
                      @change="fx.params[k.key] = Number(($event.target as HTMLSelectElement).value); save()">
                <option v-for="(r, n) in ROOTS" :key="r" :value="n">{{ r }}</option></select>
              <input v-else-if="k.key === 'minor'" type="checkbox" :checked="k.value >= 0.5"
                     @change="fx.params[k.key] = ($event.target as HTMLInputElement).checked ? 1 : 0; save()" />
              <template v-else>
                <input type="range" :min="k.min" :max="k.max" step="any" :value="k.value"
                       :aria-valuetext="show(k.value)"
                       @input="fx.params[k.key] = Number(show(Number(($event.target as HTMLInputElement).value))); save()" />
                <output>{{ show(k.value) }}</output>
              </template>
            </label>
          </component>
        </template>
      </div>
      <div v-if="!track.effects.effects.length" class="dim small">{{ t('inspector.noEffects') }}</div>
      </component>
      <button class="danger" @click="removeTrack">{{ t('inspector.removeTrack') }}</button>
    </div>
  </div>
</template>

<style scoped>
.empty { display: flex; align-items: center; justify-content: center; height: 100%; }
.inspector { display: flex; gap: 16px; padding: 12px; overflow-y: auto; height: 100%; }
.col { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 8px; }
h3 { margin: 0; font-size: var(--font-md); }
p { margin: 0; line-height: 1.45; }
.small { font-size: var(--font-xs); }
.add-fx { display: flex; gap: 6px; }
.chain { display: flex; flex-direction: column; gap: 8px; }
details.chain { display: block; }
details.chain > * + * { margin-top: 8px; }
.tune { display: grid; grid-template-columns: 1fr minmax(90px, auto); gap: 10px; align-items: center; }
.tune output { font-size: var(--font-sm); color: var(--text-dim); }
.fx { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; }
.fx-head { display: flex; justify-content: space-between; align-items: center; }
.param { display: grid; grid-template-columns: minmax(110px, 38%) 1fr 48px; align-items: center; gap: 10px; min-height: 28px; font-size: var(--font-sm); }
.param span { color: var(--text-dim); }
.param output { text-align: right; font-variant-numeric: tabular-nums; }
.param input[type='checkbox'], .param select { justify-self: start; }
.danger { margin-top: auto; align-self: flex-start; }
/* a list of its own height inside the narrow panel */
.pick-sample { height: 420px; border: 1px solid var(--border); border-radius: var(--radius-md); }
</style>
