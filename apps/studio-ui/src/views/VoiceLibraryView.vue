<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Download, Dumbbell, Ellipsis, Mic, PackageOpen, Play, ScanFace, Wand2 } from 'lucide-vue-next'
import { api, getHealth } from '../api/client'
import type { Asset, VoiceProfile } from '../api/types'
import VoiceWizard from '../components/VoiceWizard.vue'
import FaceIdPanel from '../components/FaceIdPanel.vue'
import ContextMenu from '../components/ContextMenu.vue'
import { confirmAction } from '../composables/confirm'
import { runCountdown } from '../composables/countdown'
import { useMenu } from '../composables/menu'

const { t } = useI18n()
const { menu, openMenu } = useMenu()
const canSing = computed(() => !!svs.value?.banks.length)

/** Without a voicebank a voice can still be heard speaking. */
const listenMode = computed(() => (canSing.value ? 'sing' : 'speak'))

function profileMenu(e: MouseEvent, p: VoiceProfile) {
  openMenu(e, [
    ...(canSing.value && cloneAvailable.value
      ? [{ label: t('voices.testVoice'), action: () => void testVoice(p, 'speak') }] : []),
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

// Whether the heavyweight AI voice-cloning engine (XTTS/torch) is present.
// The desktop bundle omits it by default, so we explain rather than hard-fail.
const cloneAvailable = ref(true)
async function loadHealth() {
  try {
    const h = await getHealth()
    cloneAvailable.value = h.capabilities.voice_clone !== false
  } catch { /* keep optimistic; the test call will surface any real error */ }
}

// --- on-demand voice-engine install (installs torch + XTTS into the backend
//     venv, matched to the GPU) --------------------------------------------
interface EngineStatus {
  installed: boolean; installing: boolean; returncode: number | null; log: string[]
}
const engineInstalling = ref(false)
const engineLog = ref<string[]>([])
const engineMsg = ref('')
let engineTimer: ReturnType<typeof setInterval> | null = null

async function pollEngine() {
  try {
    const s = await api.get<EngineStatus>('/voice/engine/status?log_lines=80')
    engineLog.value = s.log
    engineInstalling.value = s.installing
    if (!s.installing && engineTimer) {
      clearInterval(engineTimer); engineTimer = null
      if (s.installed) {
        cloneAvailable.value = true
        engineMsg.value = t('voices.engineInstalled')
      } else if (s.returncode) {
        engineMsg.value = t('voices.engineInstallFailed')
      }
    }
  } catch { /* backend busy during heavy install — keep polling */ }
}

async function installEngine() {
  engineMsg.value = ''
  try {
    const r = await api.post<{ started: boolean; reason?: string }>('/voice/engine/install')
    if (r.started || r.reason === 'already_installing') {
      engineInstalling.value = true
      if (!engineTimer) engineTimer = setInterval(pollEngine, 3000)
      void pollEngine()
    } else if (r.reason === 'already_installed') {
      cloneAvailable.value = true
    }
  } catch (e) {
    engineMsg.value = String(e)
  }
}

// --- SVS (DiffSinger) singing engine: banks the user dropped in voices/svs/
interface SvsStatus {
  runtime_available: boolean
  vocoder_installed: boolean
  banks: { name: string; dir: string; phonemes: number; words: number;
           languages?: string[] }[]
  bank_dirs: string[]
  problems?: Record<string, string>
  svs_dir: string
}
const svs = ref<SvsStatus | null>(null)
const vocoderBusy = ref(false)
const svsMsg = ref('')
const svsTestBusy = ref('')
const svsTestUrl = ref('')

async function testBank(dir: string) {
  svsTestBusy.value = dir
  try {
    const res = await fetch(`/api/voice/svs/preview/${encodeURIComponent(dir)}`)
    if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
    if (svsTestUrl.value) URL.revokeObjectURL(svsTestUrl.value)
    svsTestUrl.value = URL.createObjectURL(await res.blob())
  } catch (e) {
    svsMsg.value = String(e)
  } finally {
    svsTestBusy.value = ''
  }
}

async function loadSvs() {
  try {
    svs.value = await api.get<SvsStatus>('/voice/svs/status')
  } catch { /* endpoint absent on old backends */ }
}

async function installSvsVocoder() {
  vocoderBusy.value = true
  svsMsg.value = ''
  try {
    const r = await api.post<{ installed: boolean }>('/voice/svs/install-vocoder')
    svsMsg.value = r.installed ? '✓ ' + t('voices.svsVocoderDone')
      : t('voices.svsVocoderFailed')
    await loadSvs()
  } catch (e) {
    svsMsg.value = String(e)
  } finally {
    vocoderBusy.value = false
  }
}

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
    await loadRvcStatus()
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
const testResults = ref<Record<string, { url: string; rvc: boolean }>>({})

// --- live RVC training status (async training runs in the background) ---
interface RvcModel {
  profile_id: string
  stage: string | null
  current_epoch: number
  total_epochs: number
  training_active: boolean
  ready: boolean
}
const rvcModels = ref<Record<string, RvcModel>>({})
let rvcTimer: ReturnType<typeof setInterval> | null = null

async function loadRvcStatus() {
  try {
    const r = await api.get<{ models: RvcModel[] }>('/voice/rvc-status')
    rvcModels.value = Object.fromEntries(r.models.map((m) => [m.profile_id, m]))
  } catch { /* backend without rvc — badges just hide */ }
}

function rvcBadge(p: VoiceProfile): { text: string; cls: string; canTrain?: boolean } | null {
  const m = rvcModels.value[p.id]
  if (!m) return null
  if (m.stage === 'complete' || (m.ready && !m.training_active)) {
    return { text: t('voices.modelReady'), cls: 'ok' }
  }
  if (m.stage === 'failed') return { text: t('voices.trainingFailed'), cls: 'err', canTrain: true }
  if (m.training_active || ['preprocess', 'extract', 'train', 'index', 'preparing'].includes(m.stage ?? '')) {
    const detail = m.stage === 'train' || m.current_epoch > 0
      ? t('voices.epoch', { n: m.current_epoch, total: m.total_epochs })
      : m.stage
    return { text: `${t('voices.training')} ${detail}${m.ready ? ' ' + t('voices.checkpointInUse') : ''}`, cls: 'busy' }
  }
  return { text: t('voices.notTrained'), cls: 'dim', canTrain: true }
}

const anyTraining = computed(() =>
  Object.values(rvcModels.value).some((m) => m.training_active))
const trainMsg = ref('')

async function startTraining(p: VoiceProfile) {
  trainMsg.value = ''
  try {
    const r = await api.post<{ started: boolean; message: string }>(
      `/voice/profiles/${p.id}/train`)
    trainMsg.value = r.message
    setTimeout(loadRvcStatus, 3000)
  } catch (e) {
    trainMsg.value = String(e)
  }
}

// --- training log, on demand (no console window anymore) --------------------
const logLines = ref<string[]>([])
let logTimer: ReturnType<typeof setInterval> | null = null

async function refreshLog() {
  const r = await api.get<{ lines: string[] }>('/voice/training-log?lines=120')
  logLines.value = r.lines
}
function toggleLog(e: Event) {
  if (logTimer) { clearInterval(logTimer); logTimer = null }
  if (!(e.target as HTMLDetailsElement).open) return
  void refreshLog()
  logTimer = setInterval(refreshLog, 5000)
}
onUnmounted(() => { if (logTimer) clearInterval(logTimer) })

// --- portable voice bundles ---------------------------------------------------
function exportVoice(p: VoiceProfile) {
  window.open(`/api/voice/profiles/${p.id}/export`, '_blank')
}

const voiceImportInput = ref<HTMLInputElement | null>(null)
async function importVoice() {
  const f = voiceImportInput.value?.files?.[0]
  if (!f) return
  error.value = ''
  trainMsg.value = t('voices.importing')
  try {
    const r = await api.upload<{ profile_id: string; name: string; warnings: string[] }>(
      '/voice/profiles/import', f, f.name)
    trainMsg.value = r.warnings.length ? r.warnings.join('; ')
      : t('voices.imported', { name: r.name })
    await load()
    await loadRvcStatus()
  } catch (e) {
    error.value = String(e)
    trainMsg.value = ''
  } finally {
    if (voiceImportInput.value) voiceImportInput.value.value = ''
  }
}

onMounted(() => {
  void loadHealth()
  void loadRvcStatus()
  void loadSvs()
  rvcTimer = setInterval(loadRvcStatus, 30000)
})
onUnmounted(() => {
  if (rvcTimer) clearInterval(rvcTimer)
  if (engineTimer) clearInterval(engineTimer)
})

async function testVoice(p: VoiceProfile, mode: 'speak' | 'sing' = 'speak') {
  testingId.value = p.id + mode
  error.value = ''
  try {
    const res = await fetch(`/api/voice/profiles/${p.id}/test`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    })
    if (!res.ok) throw new Error((await res.json()).detail ?? res.statusText)
    const rvc = res.headers.get('X-RVC-Applied') === 'True'
    const blob = await res.blob()
    testResults.value[p.id] = { url: URL.createObjectURL(blob), rvc }
  } catch (e) {
    error.value = String(e)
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
    <p v-if="trainMsg" class="note" role="status">{{ trainMsg }}</p>

    <div v-if="!cloneAvailable" class="warn-box engine">
      <strong>{{ t('voices.engineMissingTitle') }}</strong>
      <span class="note">{{ t('voices.engineMissingBody') }}</span>
      <button :disabled="engineInstalling" @click="installEngine">
        <Download class="icon" :size="15" aria-hidden="true" />
        {{ engineInstalling ? t('voices.engineInstalling') : t('voices.engineInstall') }}</button>
      <pre v-if="engineInstalling && engineLog.length" class="log">{{ engineLog.join('\n') }}</pre>
    </div>
    <p v-if="engineMsg" class="note" role="status">{{ engineMsg }}</p>

    <section v-for="p in profiles" :key="p.id" class="panel voice">
      <div class="line">
        <div class="who">
          <h2>{{ p.name }}</h2>
          <span v-if="rvcBadge(p)" class="badge" :class="rvcBadge(p)!.cls">{{ rvcBadge(p)!.text }}</span>
        </div>
        <button :disabled="testingId.startsWith(p.id) || (!canSing && !cloneAvailable)" @click="testVoice(p, listenMode)">
          <Play class="icon" :size="15" aria-hidden="true" />
          {{ testingId.startsWith(p.id) ? t('voices.synthesizing') : t('voices.listen') }}</button>
        <button v-if="rvcBadge(p)?.canTrain" class="primary" :disabled="anyTraining"
                :title="anyTraining ? t('voices.oneAtATime') : t('voices.trainTip')" @click="startTraining(p)">
          <Dumbbell class="icon" :size="15" aria-hidden="true" /> {{ t('voices.startTraining') }}</button>
        <button class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: p.name })"
                :title="t('ctx.more', { name: p.name })" @click="profileMenu($event, p)">
          <Ellipsis :size="18" aria-hidden="true" /></button>
      </div>
      <p v-if="rvcBadge(p)?.canTrain" class="note">{{ t('voices.trainWhy') }}</p>
      <div v-if="testResults[p.id]">
        <audio controls autoplay :src="testResults[p.id].url" />
        <p class="note">{{ testResults[p.id].rvc ? t('voices.rvcApplied') : t('voices.zeroShot') }}</p>
      </div>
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

    <details v-if="svs" class="panel">
      <summary>{{ t('voices.svsTitle') }} ({{ svs.banks.length }})</summary>
      <p class="note">{{ t('voices.svsBlurb') }}</p>
      <ol v-if="!canSing || !svs.vocoder_installed" class="note">
        <li>{{ t('voices.svsStep1') }} <code>voices/svs/</code></li>
        <li>{{ t('voices.svsStep2') }}
          <button :disabled="vocoderBusy || svs.vocoder_installed" @click="installSvsVocoder">
            {{ svs.vocoder_installed ? t('voices.svsVocoderOk') : vocoderBusy ? t('voices.importing') : t('voices.svsVocoderInstall') }}</button></li>
      </ol>
      <audio v-if="svsTestUrl" :src="svsTestUrl" controls autoplay />
      <ul v-if="canSing" class="banks">
        <li v-for="b in svs.banks" :key="b.dir">
          <button class="icon-btn" :disabled="!!svsTestBusy" :aria-label="t('voices.listenTo', { name: b.name })"
                  :title="t('voices.listenTo', { name: b.name })" @click="testBank(b.dir)"><Play :size="15" aria-hidden="true" /></button>
          {{ b.name }} <span class="dim small">{{ svsTestBusy === b.dir ? t('voices.synthesizing') : b.languages?.join(', ') }}</span>
        </li>
      </ul>
      <p v-if="canSing" class="note">{{ t('voices.svsPickHint') }}</p>
      <p v-for="(reason, dir) in svs.problems" :key="dir" class="warn-box">{{ t('voices.svsProblem', { dir, reason }) }}</p>
      <p v-if="svsMsg" class="note" role="status">{{ svsMsg }}</p>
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

    <details class="panel" @toggle="toggleLog">
      <summary>{{ t('voices.trainingLog') }}</summary>
      <pre class="log">{{ logLines.join('\n') || t('voices.noLog') }}</pre>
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
.badge { font-size: var(--font-xs); padding: 2px 10px; border-radius: 12px; border: 1px solid currentColor; }
.badge.ok { color: var(--ok); } .badge.busy { color: var(--warn); } .badge.err, .err-text { color: var(--err); } .badge.dim { color: var(--text-dim); }
details.panel { padding: 8px 18px; }
details.panel[open] { padding-bottom: 16px; }
details.panel > summary { font-size: var(--font-md); color: var(--text); }
details.panel > *:not(summary) { margin: 8px 0; }
.engine { display: flex; flex-direction: column; gap: 8px; align-items: flex-start; }
.recs, .profile-form { display: flex; flex-direction: column; gap: 10px; padding: 12px; background: var(--bg); border-radius: var(--radius-md); }
.rec-item { padding: 8px 0; border-top: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px; }
.consent { display: flex; gap: 8px; align-items: flex-start; font-size: var(--font-sm); }
.banks { list-style: none; padding: 0; max-height: 280px; overflow-y: auto; }
.banks li { display: flex; gap: 8px; align-items: center; }
.log { font-size: var(--font-xs); background: var(--bg); border-radius: var(--radius-md); padding: 10px; max-height: 220px; overflow: auto; white-space: pre-wrap; width: 100%; }
.rec { background: var(--err-fill); border-color: var(--err); color: #fff; }
</style>
