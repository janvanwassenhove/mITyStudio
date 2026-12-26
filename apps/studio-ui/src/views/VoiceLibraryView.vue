<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Ellipsis, Mic, PackageOpen, Play, ScanFace, Wand2 } from 'lucide-vue-next'
import { api } from '../api/client'
import type { Asset, VoiceProfile } from '../api/types'
import SingerCard from '../components/SingerCard.vue'
import VoiceWizard from '../components/VoiceWizard.vue'
import FaceIdPanel from '../components/FaceIdPanel.vue'
import ContextMenu from '../components/ContextMenu.vue'
import { confirmAction } from '../composables/confirm'
import { runCountdown } from '../composables/countdown'
import { useMenu } from '../composables/menu'
import { useSinger } from '../composables/singer'
import { currentLocale } from '../i18n'

const { t } = useI18n()
const { menu, openMenu } = useMenu()
const { status: singer } = useSinger()

function profileMenu(e: MouseEvent, p: VoiceProfile) {
  openMenu(e, [
    { label: t('voices.showRecordings'), action: () => toggleProfile(p.id) },
    { label: t('voices.exportVoice'), action: () => exportVoice(p) },
    { label: t('voices.deleteTip'), danger: true, action: () => void deleteProfile(p) },
  ])
}

const recordings = ref<Asset[]>([])
const profiles = ref<VoiceProfile[]>([])

// --- face identification (local, consent-gated per profile) ----------------
interface FaceStatus { available: boolean; models_installed: boolean
                       runtime_available: boolean }
const faceStatus = ref<FaceStatus | null>(null)
const faceInstalling = ref(false)
const identifying = ref(false)
const identifyMsg = ref('')
const anyEnrolled = computed(() => profiles.value.some((p) => p.face_enrolled))

async function loadFaceStatus() {
  try { faceStatus.value = await api.get<FaceStatus>('/voice/face/status') }
  catch { faceStatus.value = null }
}

async function installFaceModels() {
  faceInstalling.value = true
  try {
    await api.post('/voice/face/install-models', {})
    await loadFaceStatus()
  } catch (e) {
    identifyMsg.value = String(e)
  } finally { faceInstalling.value = false }
}

function onProfileChanged(updated: VoiceProfile) {
  const i = profiles.value.findIndex((x) => x.id === updated.id)
  if (i >= 0) profiles.value[i] = { ...profiles.value[i], ...updated }
}

/** Grab one webcam frame and ask the backend who it is. An unconfident
 *  match returns no profile — we say so rather than guess a person. */
async function identifyMe() {
  identifying.value = true
  identifyMsg.value = ''
  let stream: MediaStream | null = null
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: true })
    const v = document.createElement('video')
    v.srcObject = stream; v.muted = true; v.playsInline = true
    await v.play()
    await new Promise((r) => setTimeout(r, 400))    // let exposure settle
    const c = document.createElement('canvas')
    c.width = v.videoWidth; c.height = v.videoHeight
    c.getContext('2d')?.drawImage(v, 0, 0)
    const blob: Blob | null = await new Promise((res) =>
      c.toBlob((b) => res(b), 'image/jpeg', 0.92))
    if (!blob) throw new Error('no frame')
    const fd = new FormData()
    fd.append('file', blob, 'frame.jpg')
    const r = await fetch('/api/voice/identify', { method: 'POST', body: fd })
    const body = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(body.detail ?? r.statusText)
    identifyMsg.value = body.profile_id
      ? t('voices.face.identified', { name: body.name })
      : t('voices.face.notRecognised')
  } catch (e) {
    identifyMsg.value = String(e instanceof Error ? e.message : e)
  } finally {
    stream?.getTracks().forEach((tr) => tr.stop())
    identifying.value = false
  }
}
const error = ref('')
const showWizard = ref(false)

// Per-profile expansion: show which recordings belong to each voice.
const expandedProfiles = ref<Set<string>>(new Set())
function toggleProfile(id: string) {
  const s = new Set(expandedProfiles.value)
  s.has(id) ? s.delete(id) : s.add(id)
  expandedProfiles.value = s
}
function profileRecordings(p: VoiceProfile): Asset[] {
  const byId = new Map(recordings.value.map((r) => [r.id, r]))
  return p.source_recording_ids.map((id) => byId.get(id)).filter(Boolean) as Asset[]
}
function missingCount(p: VoiceProfile): number {
  return p.source_recording_ids.length - profileRecordings(p).length
}

async function wizardClosed(created: boolean) {
  showWizard.value = false
  if (created) {
    await load()
  }
}

// --- upload ---
const fileInput = ref<HTMLInputElement | null>(null)
async function uploadFile() {
  const f = fileInput.value?.files?.[0]
  if (!f) return
  error.value = ''
  try {
    await api.upload('/voice/recordings/upload', f, f.name)
    if (fileInput.value) fileInput.value.value = ''
    await load()
  } catch (e) {
    error.value = String(e)
  }
}

// --- live recording ---
const recording = ref(false)
const recordSeconds = ref(0)
let mediaRecorder: MediaRecorder | null = null
let chunks: Blob[] = []
let timer: ReturnType<typeof setInterval> | null = null

async function startRecording() {
  error.value = ''
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    await runCountdown()
    chunks = []
    mediaRecorder = new MediaRecorder(stream)
    mediaRecorder.ondataavailable = (e) => chunks.push(e.data)
    mediaRecorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop())
      const blob = new Blob(chunks, { type: mediaRecorder?.mimeType || 'audio/webm' })
      const ext = (mediaRecorder?.mimeType || '').includes('ogg') ? 'ogg' : 'webm'
      try {
        await api.upload('/voice/recordings/upload', blob,
          `live-recording-${Date.now()}.${ext}`, { source: 'live_recording' })
        await load()
      } catch (e) {
        error.value = String(e)
      }
    }
    mediaRecorder.start()
    recording.value = true
    recordSeconds.value = 0
    timer = setInterval(() => recordSeconds.value++, 1000)
  } catch (e) {
    error.value = t('transport.micUnavailable') + String(e)
  }
}

function stopRecording() {
  mediaRecorder?.stop()
  recording.value = false
  if (timer) clearInterval(timer)
}

onUnmounted(() => { if (recording.value) stopRecording() })

// --- profile creation (consent-gated) ---
const showProfileForm = ref(false)
const showRecordings = ref(false)
const profileName = ref('')
const performerAlias = ref('')
const selectedRecordings = ref<string[]>([])
const consentConfirmed = ref(false)
const consentNotes = ref('')
const usageRestrictions = ref('')

function startProfileFrom(r: Asset) {
  showProfileForm.value = true
  showRecordings.value = true
  selectedRecordings.value = [r.id]
  profileName.value = r.filename.replace(/\.[^.]+$/, '') + ' voice'
  consentNotes.value = ''
  consentConfirmed.value = false
}

const canCreateProfile = computed(() =>
  profileName.value.trim() !== '' && selectedRecordings.value.length > 0 && consentConfirmed.value)

async function createProfile() {
  error.value = ''
  try {
    await api.post('/voice/profiles', {
      name: profileName.value.trim(),
      source_recording_ids: selectedRecordings.value,
      consent_confirmed: consentConfirmed.value,
      consent_notes: consentNotes.value,
      performer_alias: performerAlias.value,
      usage_restrictions: usageRestrictions.value,
    })
    showProfileForm.value = false
    profileName.value = ''
    selectedRecordings.value = []
    consentConfirmed.value = false
    consentNotes.value = ''
    await load()
  } catch (e) {
    error.value = String(e)
  }
}

async function load() {
  recordings.value = await api.get<Asset[]>('/assets/voice-recordings')
  profiles.value = await api.get<VoiceProfile[]>('/voice/profiles')
  void loadFaceStatus()
}

const testingId = ref('')
const testUrls = ref<Record<string, string>>({})
const importMsg = ref('')

// --- portable voice bundles ---------------------------------------------------
function exportVoice(p: VoiceProfile) {
  window.open(`/api/voice/profiles/${p.id}/export`, '_blank')
}

const voiceImportInput = ref<HTMLInputElement | null>(null)
async function importVoice() {
  const f = voiceImportInput.value?.files?.[0]
  if (!f) return
  error.value = ''
  importMsg.value = t('voices.importing')
  try {
    const r = await api.upload<{ profile_id: string; name: string; warnings: string[] }>(
      '/voice/profiles/import', f, f.name)
    importMsg.value = r.warnings.length ? r.warnings.join('; ')
      : t('voices.imported', { name: r.name })
    await load()
  } catch (e) {
    error.value = String(e)
    importMsg.value = ''
  } finally {
    if (voiceImportInput.value) voiceImportInput.value.value = ''
  }
}

/** One line, sung by the engine that sings the songs, in the user's language. */
async function testVoice(p: VoiceProfile) {
  testingId.value = p.id
  error.value = ''
  try {
    const res = await fetch(`/api/voice/profiles/${p.id}/test`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ language: currentLocale() }),
    })
    if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
    if (testUrls.value[p.id]) URL.revokeObjectURL(testUrls.value[p.id])
    testUrls.value[p.id] = URL.createObjectURL(await res.blob())
  } catch (e) {
    error.value = String(e instanceof Error ? e.message : e)
  } finally {
    testingId.value = ''
  }
}

async function deleteProfile(p: VoiceProfile) {
  if (!await confirmAction({ title: t('voices.deleteTitle', { name: p.name }),
                             body: t('voices.deleteBody'), action: t('common.delete') })) return
  try {
    await api.del(`/voice/profiles/${p.id}`)
    await load()
  } catch (e) {
    error.value = String(e)
  }
}

onMounted(load)
</script>

<template>
  <div class="voices">
    <header>
      <div><h1>{{ t('voices.profiles') }}</h1><p class="note">{{ t('voices.intro') }}</p></div>
      <button class="primary big" @click="showWizard = true">
        <Wand2 class="icon" :size="17" aria-hidden="true" /> {{ t('voices.newVoice') }}</button>
    </header>
    <p v-if="error" class="err-box" role="alert">{{ error }}</p>
    <p v-if="importMsg" class="note" role="status">{{ importMsg }}</p>

    <SingerCard />

    <section v-for="p in profiles" :key="p.id" class="panel voice">
      <div class="line">
        <div class="who">
          <h2>{{ p.name }}</h2>
        </div>
        <button v-if="singer?.installed" :disabled="!!testingId" @click="testVoice(p)">
          <Play class="icon" :size="15" aria-hidden="true" />
          {{ testingId === p.id ? t('voices.synthesizing') : t('voices.listen') }}</button>
        <button class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: p.name })"
                :title="t('ctx.more', { name: p.name })" @click="profileMenu($event, p)">
          <Ellipsis :size="18" aria-hidden="true" /></button>
      </div>
      <p v-if="testingId === p.id" class="note" role="status">{{ t('voices.testWait') }}</p>
      <audio v-if="testUrls[p.id]" controls autoplay :src="testUrls[p.id]" />
      <p v-if="p.usage_restrictions" class="note">{{ t('voices.restrictions') }}: {{ p.usage_restrictions }}</p>
      <div v-if="expandedProfiles.has(p.id)" class="recs">
        <div v-for="r in profileRecordings(p)" :key="r.id">
          <span class="small">{{ r.filename }}</span>
          <audio v-if="!r.is_missing" controls preload="none" :aria-label="r.filename" :src="`/api/assets/${r.id}/file`" />
          <span v-else class="err-text small">({{ t('assets.missing') }})</span>
        </div>
        <p v-if="!profileRecordings(p).length" class="note">{{ t('voices.noRecordings') }}</p>
        <p v-if="missingCount(p)" class="note">{{ t('voices.recordingsUnavailable', { n: missingCount(p) }) }}</p>
      </div>
      <details>
        <summary>{{ t('voices.face.title') }}</summary>
        <FaceIdPanel :profile="p" :models-ready="!!faceStatus?.available" @changed="onProfileChanged" />
      </details>
    </section>
    <p v-if="!profiles.length" class="panel empty note">{{ t('voices.empty') }}</p>

    <section v-if="singer?.installed" class="panel voice">
      <h2>{{ t('voices.demoTitle') }}</h2>
      <p class="note">{{ t('voices.demoAbout') }}</p>
      <div v-for="g in ['female', 'male']" :key="g" class="line">
        <span class="demo">{{ t(`voices.demo.${g}`) }}</span>
        <audio controls preload="none" :aria-label="t(`voices.demo.${g}`)" :src="`/api/voice/singer/demo/${g}`" />
      </div>
    </section>

    <h2 class="more">{{ t('voices.more') }}</h2>
    <details class="panel" :open="showRecordings" @toggle="showRecordings = ($event.target as HTMLDetailsElement).open">
      <summary>{{ t('voices.recordings') }} ({{ recordings.length }})</summary>
      <p class="note">{{ t('voices.recordingsBlurb') }}</p>
      <div class="line">
        <input ref="fileInput" type="file" accept="audio/*" :aria-label="t('voices.uploadRecording')" @change="uploadFile" />
        <button v-if="!recording" @click="startRecording"><Mic class="icon" :size="15" aria-hidden="true" /> {{ t('voices.recordLive') }}</button>
        <button v-else class="rec" @click="stopRecording">■ {{ t('common.stop') }} ({{ recordSeconds }}s)</button>
      </div>
      <form v-if="showProfileForm" class="profile-form" @submit.prevent="createProfile">
        <strong>{{ t('voices.fromExisting') }}</strong>
        <p class="note">{{ t('voices.selectSources', { n: selectedRecordings.length }) }}</p>
        <label class="field">{{ t('voices.profileName') }} <input v-model="profileName" /></label>
        <label class="field">{{ t('voices.performerAlias') }} <input v-model="performerAlias" /></label>
        <label class="field">{{ t('voices.usageRestrictions') }} <input v-model="usageRestrictions" :placeholder="t('voices.restrictionsPh')" /></label>
        <label class="consent"><input v-model="consentConfirmed" type="checkbox" /><span>{{ t('voices.consentCheck') }}</span></label>
        <label class="field">{{ t('voices.consentNotes') }} <textarea v-model="consentNotes" rows="2" :placeholder="t('voices.consentNotesPh')" /></label>
        <div class="line">
          <button class="primary" type="submit" :disabled="!canCreateProfile">{{ t('voices.createProfile') }}</button>
          <button type="button" @click="showProfileForm = false">{{ t('common.cancel') }}</button>
        </div>
      </form>
      <div v-for="r in recordings" :key="r.id" class="rec-item">
        <label v-if="showProfileForm" class="consent"><input v-model="selectedRecordings" type="checkbox" :value="r.id" /> {{ r.filename }}</label>
        <span v-else>{{ r.filename }} <span v-if="r.is_missing" class="err-text">({{ t('assets.missing') }})</span></span>
        <div v-if="!r.is_missing" class="line">
          <audio controls preload="none" :aria-label="r.filename" :src="`/api/assets/${r.id}/file`" />
          <button v-if="!showProfileForm" :title="t('voices.makeVoiceTip')" @click="startProfileFrom(r)">{{ t('voices.makeVoice') }}</button>
        </div>
      </div>
      <p v-if="!recordings.length" class="note">{{ t('voices.noRecordings') }}</p>
    </details>

    <details class="panel">
      <summary>{{ t('voices.face.title') }}</summary>
      <p class="note">{{ t('voices.face.about') }}</p>
      <p v-if="faceStatus && !faceStatus.runtime_available" class="warn-box">{{ t('checks.face.fix') }}</p>
      <div class="line">
        <button v-if="faceStatus && !faceStatus.models_installed" :disabled="faceInstalling"
                :title="t('voices.face.installTip')" @click="installFaceModels">
          <ScanFace class="icon" :size="15" aria-hidden="true" /> {{ faceInstalling ? t('voices.face.installing') : t('voices.face.install') }}</button>
        <button v-if="faceStatus?.available && anyEnrolled" :disabled="identifying" @click="identifyMe">
          <ScanFace class="icon" :size="15" aria-hidden="true" /> {{ identifying ? t('voices.face.identifying') : t('voices.face.whoAmI') }}</button>
        <span v-if="identifyMsg" class="note" role="status">{{ identifyMsg }}</span>
      </div>
    </details>

    <div>
      <input ref="voiceImportInput" type="file" accept=".zip" hidden @change="importVoice" />
      <button :title="t('voices.importTip')" @click="voiceImportInput?.click()">
        <PackageOpen class="icon" :size="15" aria-hidden="true" /> {{ t('voices.importVoice') }}</button>
    </div>
    <ContextMenu v-if="menu" v-bind="menu" @close="menu = null" />
    <VoiceWizard v-if="showWizard" @close="wizardClosed" />
  </div>
</template>

<style scoped>
.voices { max-width: 860px; margin: 0 auto; padding: 28px 24px 48px; display: flex; flex-direction: column; gap: 14px; }
header { display: flex; gap: 20px; align-items: center; justify-content: space-between; flex-wrap: wrap; }
header > div { flex: 1; min-width: 260px; }
h1 { margin: 0 0 6px; font-size: var(--font-xl); }
h2 { margin: 0; font-size: var(--font-lg); }
.big { font-weight: 600; padding: 11px 20px; }
.more { margin-top: 14px; }
.voice { padding: 16px 18px; display: flex; flex-direction: column; gap: 10px; }
.empty { padding: 26px; text-align: center; }
.line { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.who { flex: 1; min-width: 200px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
audio { height: 34px; flex: 1; min-width: 240px; width: 100%; }
.demo { min-width: 160px; }
.err-text { color: var(--err); }
details.panel { padding: 8px 18px; }
details.panel[open] { padding-bottom: 16px; }
details.panel > summary { font-size: var(--font-md); color: var(--text); }
details.panel > *:not(summary) { margin: 8px 0; }
.recs, .profile-form { display: flex; flex-direction: column; gap: 10px; padding: 12px; background: var(--bg); border-radius: var(--radius-md); }
.rec-item { padding: 8px 0; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px; }
.consent { display: flex; gap: 8px; align-items: flex-start; font-size: var(--font-sm); }
.rec { background: var(--err-fill); border-color: var(--err); color: #fff; }
</style>
