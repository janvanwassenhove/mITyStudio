<script setup lang="ts">
/** Make a voice: consent, read one text aloud, done. The singing model needs
 *  about twelve clear seconds; exercises and training are no longer needed. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Mic, Play, Square, Wand2 } from 'lucide-vue-next'
import BaseDialog from './BaseDialog.vue'
import SingerCard from './SingerCard.vue'
import { api } from '../api/client'
import type { Asset } from '../api/types'
import { useSinger } from '../composables/singer'
import { currentLocale } from '../i18n'

const { t, te } = useI18n()
const emit = defineEmits<{ close: [created: boolean] }>()
const { status: singer } = useSinger()

type Step = 'consent' | 'speak' | 'ready'
const STEPS: Step[] = ['consent', 'speak', 'ready']
const step = ref<Step>('consent')
const error = ref('')

// about 20 seconds each, with every vowel and most consonants of the language
const TEXTS: Record<string, string> = {
  nl: 'Vandaag vertel ik rustig hoe mijn dag begon. Ik deed het raam open, hoorde de vogels fluiten en zette een kop koffie. Buiten scheen de zon over de natte straat. Een buurvrouw zwaaide, ik zwaaide terug, en plots kreeg ik zin om te zingen.',
  en: 'Today I will calmly tell you how my morning began. I opened the window, heard the birds outside and made a cup of coffee. The sun was shining on the wet street. A neighbour waved, I waved back, and suddenly I felt like singing.',
  fr: 'Aujourd’hui, je raconte calmement comment ma journée a commencé. J’ai ouvert la fenêtre, j’ai entendu les oiseaux et j’ai préparé un bon café. Le soleil brillait sur la rue mouillée. Une voisine m’a fait signe, et soudain j’ai eu envie de chanter.',
  de: 'Heute erzähle ich ganz ruhig, wie mein Morgen begann. Ich öffnete das Fenster, hörte die Vögel und kochte eine Tasse Kaffee. Die Sonne schien über die nasse Straße. Eine Nachbarin winkte, ich winkte zurück, und plötzlich bekam ich Lust zu singen.',
}
const MIN_SECONDS = 12

// ---------------- consent ----------------
const performer = ref('')
const consented = ref(false)
const consentText = computed(() =>
  t('wizard.consentStatement', { name: performer.value.trim() || '…' }))

// ---------------- recording ----------------
const language = ref(currentLocale())
const recording = ref(false)
const seconds = ref(0)
const level = ref(0)
const busy = ref(false)
interface Qa { verdict: 'pass' | 'warn' | 'fail'; issue_codes: string[]; duration?: number }
interface Take { id: string; url: string; qa: Qa }
const take = ref<Take | null>(null)

let recorder: MediaRecorder | null = null
let stream: MediaStream | null = null
let audioCtx: AudioContext | null = null
let raf = 0

async function start() {
  error.value = ''
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  } catch (e) {
    error.value = t('transport.micUnavailable') + String(e)
    return
  }
  const chunks: Blob[] = []
  recorder = new MediaRecorder(stream)
  recorder.ondataavailable = (e) => chunks.push(e.data)
  recorder.onstop = () => {
    const blob = new Blob(chunks, { type: recorder?.mimeType || 'audio/webm' })
    release()
    void check(blob)
  }
  recorder.start()
  recording.value = true
  const since = performance.now()
  audioCtx = new AudioContext()
  const analyser = audioCtx.createAnalyser()
  audioCtx.createMediaStreamSource(stream).connect(analyser)
  const buf = new Float32Array(analyser.fftSize)
  const meter = () => {
    seconds.value = Math.floor((performance.now() - since) / 1000)
    analyser.getFloatTimeDomainData(buf)
    level.value = Math.min(1, Math.sqrt(buf.reduce((s, v) => s + v * v, 0) / buf.length) * 6)
    raf = requestAnimationFrame(meter)
  }
  meter()
}

function release() {
  cancelAnimationFrame(raf)
  stream?.getTracks().forEach((x) => x.stop())
  void audioCtx?.close()
  stream = audioCtx = null
  recording.value = false
  level.value = 0
}
onBeforeUnmount(() => {
  if (recorder) recorder.onstop = null
  release()
  if (take.value) URL.revokeObjectURL(take.value.url)
})

async function check(blob: Blob) {
  busy.value = true
  try {
    const ext = blob.type.includes('ogg') ? 'ogg' : 'webm'
    const asset = await api.upload<Asset>('/voice/recordings/upload', blob,
      `wizard-reading-${Date.now()}.${ext}`, { source: 'live_recording', tags: 'wizard,reading' })
    const qa = await api.post<Qa>(`/voice/recordings/${asset.id}/qa`)
    // no duration: the recording could not be read, which says enough
    if (qa.duration !== undefined && qa.duration < MIN_SECONDS && !qa.issue_codes.includes('too_short')) {
      qa.issue_codes.push('too_short')
      if (qa.verdict === 'pass') qa.verdict = 'warn'
    }
    if (take.value) URL.revokeObjectURL(take.value.url)
    take.value = { id: asset.id, url: URL.createObjectURL(blob), qa }
  } catch (e) { error.value = String(e) }
  busy.value = false
}
const tip = (code: string) => (te(`wizard.qa.${code}`) ? t(`wizard.qa.${code}`) : code)

// ---------------- the voice ----------------
const created = ref('')
const voiceName = computed(() => performer.value.trim())

async function create() {
  if (!take.value) return
  busy.value = true
  error.value = ''
  try {
    const p = await api.post<{ id: string }>('/voice/profiles', {
      name: voiceName.value,
      performer_alias: performer.value.trim(),
      source_recording_ids: [take.value.id],
      consent_confirmed: consented.value,
      consent_notes: consentText.value,
      language_notes: language.value,
    })
    created.value = p.id
    step.value = 'ready'
  } catch (e) { error.value = String(e) }
  busy.value = false
}

const songUrl = ref('')
const singing = ref(false)
async function listen() {
  singing.value = true
  error.value = ''
  try {
    const res = await fetch(`/api/voice/profiles/${created.value}/test`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ language: language.value }),
    })
    if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
    songUrl.value = URL.createObjectURL(await res.blob())
  } catch (e) { error.value = String(e instanceof Error ? e.message : e) }
  singing.value = false
}
onMounted(() => { if (!TEXTS[language.value]) language.value = 'en' })
</script>

<template>
  <BaseDialog :title="t('wizard.title')" :width="620" persistent @close="emit('close', !!created)">
    <template #icon><Wand2 :size="18" aria-hidden="true" /></template>
    <div class="body">
      <p class="note">{{ t('wizard.stepOf', { n: STEPS.indexOf(step) + 1 }) }}</p>

      <template v-if="step === 'consent'">
        <label class="field">{{ t('wizard.performerName') }}
          <input v-model="performer" :placeholder="t('wizard.performerPh')" /></label>
        <blockquote>{{ consentText }}</blockquote>
        <label class="checkline"><input v-model="consented" type="checkbox" />
          <span>{{ t('wizard.consentCheck') }}</span></label>
        <div class="nav"><span />
          <button class="primary" :disabled="!consented || !performer.trim()" @click="step = 'speak'">
            {{ t('common.continue') }}</button></div>
      </template>

      <template v-else-if="step === 'speak'">
        <div class="row">
          <p class="lead">{{ t('wizard.readThis') }}</p>
          <select v-model="language" :aria-label="t('wizard.language')" :disabled="recording">
            <option value="nl">Nederlands</option><option value="en">English</option>
            <option value="fr">Français</option><option value="de">Deutsch</option>
          </select>
        </div>
        <p class="read" :lang="language">{{ TEXTS[language] }}</p>
        <p class="note">{{ t('wizard.langNote') }}</p>
        <div class="row">
          <button v-if="!recording" :class="{ primary: !take }" :disabled="busy" @click="start">
            <Mic class="icon" :size="16" aria-hidden="true" /> {{ t(take ? 'wizard.again' : 'wizard.record') }}</button>
          <button v-else class="rec" @click="recorder?.stop()">
            <Square class="icon" :size="14" aria-hidden="true" /> {{ t('common.stop') }} ({{ seconds }}s)</button>
          <div v-if="recording" class="level" aria-hidden="true"><div :style="{ width: level * 100 + '%' }" /></div>
          <span v-if="busy" class="note" role="status">{{ t('wizard.analysing') }}</span>
        </div>
        <template v-if="take && !recording">
          <audio controls :src="take.url" :aria-label="t('wizard.yourTake')" />
          <p :class="take.qa.verdict === 'pass' ? 'good' : take.qa.verdict === 'warn' ? 'warn-box' : 'err-box'" role="status">
            {{ t(`wizard.verdict.${take.qa.verdict}`) }} {{ take.qa.issue_codes.map(tip).join(' ') }}</p>
        </template>
        <div class="nav">
          <button :disabled="recording" @click="step = 'consent'">{{ t('common.back') }}</button>
          <button class="primary" :disabled="!take || take.qa.verdict === 'fail' || recording || busy" @click="create">
            {{ t('wizard.createProfile') }}</button></div>
      </template>

      <template v-else>
        <h2>{{ t('wizard.ready', { name: voiceName }) }}</h2>
        <p class="note">{{ t('wizard.readyHow') }}</p>
        <SingerCard />
        <template v-if="singer?.installed">
          <button :disabled="singing" @click="listen"><Play class="icon" :size="15" aria-hidden="true" />
            {{ singing ? t('voices.synthesizing') : t('wizard.hearSinging') }}</button>
          <p v-if="singing" class="note" role="status">{{ t('voices.testWait') }}</p>
          <audio v-if="songUrl" controls autoplay :src="songUrl" />
        </template>
        <div class="nav"><span />
          <button class="primary" @click="emit('close', true)">{{ t('common.done') }}</button></div>
      </template>

      <p v-if="error" class="err-box" role="alert">{{ error }}</p>
    </div>
  </BaseDialog>
</template>

<style scoped>
.body { display: flex; flex-direction: column; gap: 14px; align-items: stretch; }
.body > button { align-self: flex-start; }
p, h2 { margin: 0; }
h2 { font-size: var(--font-lg); }
blockquote { border-left: 3px solid var(--accent); margin: 0; padding: 8px 14px; background: var(--bg-elevated); }
.checkline { display: flex; gap: 10px; align-items: flex-start; }
.row { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; }
.lead { flex: 1; min-width: 220px; }
.read { font-size: var(--font-lg); line-height: 1.6; padding: 14px 16px; background: var(--bg-elevated); border-radius: var(--radius-md); }
.rec { background: var(--err-fill); border-color: var(--err); color: #fff; }
.level { flex: 1; min-width: 120px; height: 10px; border-radius: 5px; background: var(--bg-elevated); overflow: hidden; }
.level div { height: 100%; background: var(--ok); }
.good { color: var(--ok); }
audio { width: 100%; height: 36px; }
.nav { display: flex; justify-content: space-between; gap: 10px; margin-top: 4px; }
</style>
