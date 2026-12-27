<script setup lang="ts">
/** Who can sing: your own voices and the demo voices, side by side. Hear one,
 *  give it the song, or make a new one. */
import { computed, onMounted, ref, nextTick } from 'vue'
import { useI18n } from 'vue-i18n'
import { Check, Ellipsis, Mic, PackageOpen, ScanFace, Trash2, Wand2 } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import type { Track, VoiceProfile } from '../api/types'
import BaseDialog from '../components/BaseDialog.vue'
import ContextMenu from '../components/ContextMenu.vue'
import FaceIdPanel from '../components/FaceIdPanel.vue'
import PlayButton from '../components/PlayButton.vue'
import SingerCard from '../components/SingerCard.vue'
import VoiceWizard from '../components/VoiceWizard.vue'
import { confirmAction } from '../composables/confirm'
import { useMenu } from '../composables/menu'
import { post, usePreview } from '../composables/preview'
import { useSinger } from '../composables/singer'
import { currentLocale } from '../i18n'
import { clock, recordingName, type Recording } from '../lib/recordings'
import { useStudioStore } from '../stores/studio'

const { t } = useI18n()
const { menu, openMenu } = useMenu()
const { status: singer } = useSinger()
const { loading, failed } = usePreview()
const studio = useStudioStore()

const profiles = ref<VoiceProfile[]>([])
const recordings = ref<Recording[]>([])
const loaded = ref(false)
const error = ref('')
const message = ref('')
const why = (e: unknown) => e instanceof ApiError && typeof e.detail === 'string' ? e.detail
  : e instanceof Error ? e.message : String(e)

async function load() {
  try {
    [profiles.value, recordings.value] = await Promise.all([
      api.get<VoiceProfile[]>('/voice/profiles'), api.get<Recording[]>('/voice/recordings')])
    loaded.value = true
  } catch (e) { error.value = why(e) }
}
onMounted(() => { void load(); void loadFaceStatus() })

const loose = computed(() => recordings.value.filter((r) => !r.used_by.length))
const nameOf = (r: Recording) => recordingName(r, currentLocale())
const of = (p: VoiceProfile) => recordings.value.filter((r) => p.source_recording_ids.includes(r.id))

// --- hear them ---
/** One line, sung by the engine that sings the songs, in the user's language. */
const sing = (p: VoiceProfile) => () =>
  post(`/api/voice/profiles/${p.id}/test`, { language: currentLocale() })

// --- give a voice the song: only when it is clear which track sings ---
const lead = computed(() => {
  const singing = studio.project?.tracks.filter((x) => x.track_type === 'lead_vocal') ?? []
  return singing.length === 1 ? singing[0] : null
})
const sings = (v: string) => !!lead.value && (v.startsWith('demo:')
  ? !lead.value.voice_profile_id && lead.value.demo_voice === v.slice(5) : lead.value.voice_profile_id === v)
async function give(v: string) {
  const track = lead.value
  if (!track) return
  track.voice_profile_id = v.startsWith('demo:') ? null : v
  track.demo_voice = (v.startsWith('demo:') ? v.slice(5) : '') as Track['demo_voice']
  try { await studio.saveProject() } catch (e) { error.value = why(e) }
}

// --- manage one voice ---
const renaming = ref('')
const draft = ref('')
function startRename(p: VoiceProfile) {
  renaming.value = p.id
  draft.value = p.name
  void nextTick(() => (document.getElementById('voice-name') as HTMLInputElement | null)?.select())
}
async function commitRename(p: VoiceProfile) {
  if (renaming.value !== p.id) return         // Escape already cancelled it
  renaming.value = ''
  const name = draft.value.trim()
  if (!name || name === p.name) return
  try { changed(await api.patch<VoiceProfile>(`/voice/profiles/${p.id}`, { name })) } catch (e) { error.value = why(e) }
}
function changed(p: VoiceProfile) {
  const i = profiles.value.findIndex((x) => x.id === p.id)
  if (i >= 0) profiles.value[i] = { ...profiles.value[i], ...p }
}
async function remove(p: VoiceProfile) {
  if (!await confirmAction({ title: t('voices.deleteTitle', { name: p.name }),
                             body: t('voices.deleteBody'), action: t('common.delete') })) return
  try { await api.del(`/voice/profiles/${p.id}`); await load() } catch (e) { error.value = why(e) }
}
const heard = ref<VoiceProfile | null>(null)          // whose recordings are open
const faceOf = ref('')
const faceVoice = computed(() => profiles.value.find((p) => p.id === faceOf.value))
function voiceMenu(e: MouseEvent, p: VoiceProfile) {
  openMenu(e, [
    { label: t('ctx.rename'), action: () => startRename(p) },
    { label: t('voices.showRecordings'), action: () => { heard.value = p } },
    { label: t('voices.face.title'), action: () => { faceOf.value = p.id } },
    { label: t('voices.exportVoice'), action: () => { window.open(`/api/voice/profiles/${p.id}/export`, '_blank') } },
    { label: t('voices.deleteTip'), danger: true, action: () => void remove(p) },
  ])
}

// --- make or bring one ---
const wizard = ref(false)
const from = ref<Recording | undefined>()
function makeFrom(r?: Recording) { from.value = r; wizard.value = true }
async function wizardClosed(made: boolean) {
  wizard.value = false
  if (made) message.value = ''
  await load()
}
const bundle = ref<HTMLInputElement | null>(null)
async function importVoice(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  error.value = ''
  message.value = t('voices.importing')
  try {
    const r = await api.upload<{ name: string; warnings: string[] }>('/voice/profiles/import', f, f.name)
    message.value = r.warnings.length ? r.warnings.join('; ') : t('voices.imported', { name: r.name })
    await load()
  } catch (err) { error.value = why(err); message.value = '' }
}

// --- recordings no voice is made of ---
async function erase(rs: Recording[]) {
  const one = rs.length === 1
  if (!await confirmAction({
    title: one ? t('voices.eraseTitle', { name: nameOf(rs[0]) }) : t('voices.eraseAllTitle', { n: rs.length }),
    body: t('voices.eraseBody'), action: t('common.delete') })) return
  try { for (const r of rs) await api.del(`/voice/recordings/${r.id}`) } catch (e) { error.value = why(e) }
  await load()
}

// --- recognising who is in front of the camera (local, separate consent) ---
interface FaceStatus { available: boolean; models_installed: boolean; runtime_available: boolean }
const face = ref<FaceStatus | null>(null)
const installingFace = ref(false)
const looking = ref(false)
async function loadFaceStatus() {
  try { face.value = await api.get<FaceStatus>('/voice/face/status') } catch { face.value = null }
}
async function installFace() {
  installingFace.value = true
  try { await api.post('/voice/face/install-models', {}); await loadFaceStatus() } catch (e) { error.value = why(e) }
  installingFace.value = false
}
/** One webcam frame. An uncertain match gives no name: we say so instead of guessing. */
async function whoAmI() {
  looking.value = true
  message.value = error.value = ''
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
    const blob = await new Promise<Blob | null>((res) => c.toBlob(res, 'image/jpeg', 0.92))
    if (!blob) throw new Error('no frame')
    const r = await api.upload<{ profile_id: string | null; name: string }>('/voice/identify', blob, 'frame.jpg')
    message.value = r.profile_id ? t('voices.face.identified', { name: r.name }) : t('voices.face.notRecognised')
  } catch (e) { error.value = why(e) } finally {
    stream?.getTracks().forEach((x) => x.stop())
    looking.value = false
  }
}
</script>

<template>
  <div class="voices">
    <header>
      <div><h1>{{ t('voices.profiles') }}</h1><p class="note">{{ t('voices.intro') }}</p></div>
      <div class="acts">
        <button v-if="face?.available && profiles.some((p) => p.face_enrolled)" :disabled="looking" @click="whoAmI">
          <ScanFace class="icon" :size="15" aria-hidden="true" /> {{ looking ? t('voices.face.identifying') : t('voices.face.whoAmI') }}</button>
        <input ref="bundle" type="file" accept=".zip" hidden @change="importVoice" />
        <button :title="t('voices.importTip')" @click="bundle?.click()">
          <PackageOpen class="icon" :size="15" aria-hidden="true" /> {{ t('voices.importVoice') }}</button>
        <button class="primary" @click="makeFrom()">
          <Wand2 class="icon" :size="15" aria-hidden="true" /> {{ t('voices.newVoice') }}</button>
      </div>
    </header>
    <p v-if="error || failed" class="err-box" role="alert">{{ error || failed }}</p>
    <p v-if="message" class="note" role="status">{{ message }}</p>
    <SingerCard />

    <section :aria-label="t('voices.profiles')">
      <ul class="cards">
        <li v-for="p in profiles" :key="p.id" class="panel card" @contextmenu="voiceMenu($event, p)">
          <img v-if="p.photo_path" class="face" :src="`/api/voice/profiles/${p.id}/photo`" alt="" />
          <span v-else class="face" aria-hidden="true">{{ p.name.trim().charAt(0).toUpperCase() }}</span>
          <div class="who">
            <input v-if="renaming === p.id" id="voice-name" v-model="draft" maxlength="80" :aria-label="t('voices.profileName')"
                   @keyup.enter="($event.target as HTMLInputElement).blur()" @keyup.esc="renaming = ''" @blur="commitRename(p)" />
            <h2 v-else :title="p.name">{{ p.name }}</h2>
            <span class="note">{{ loading === 'voice:' + p.id ? t('voices.testWait')
              : of(p).length ? t('voices.madeOf', { n: of(p).length }, of(p).length) : t('voices.noSource') }}</span>
            <span v-if="p.usage_restrictions" class="note">{{ t('voices.restrictions') }}: {{ p.usage_restrictions }}</span>
          </div>
          <PlayButton v-if="singer?.installed && of(p).length" :id="'voice:' + p.id" :name="p.name" :source="sing(p)" />
          <span v-if="sings(p.id)" class="sings"><Check class="icon" :size="14" aria-hidden="true" /> {{ t('voices.singsHere') }}</span>
          <button v-else-if="lead" @click="give(p.id)">{{ t('voices.giveSong') }}</button>
          <button class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: p.name })"
                  :title="t('ctx.more', { name: p.name })" @click="voiceMenu($event, p)"><Ellipsis :size="18" aria-hidden="true" /></button>
        </li>
        <li v-if="loaded && !profiles.length">
          <button class="card make" @click="makeFrom()"><span class="face"><Mic :size="20" aria-hidden="true" /></span>
            <span class="who"><strong>{{ t('voices.firstTitle') }}</strong><span class="note">{{ t('voices.empty') }}</span></span></button></li>
        <li v-for="g in ['female', 'male']" :key="g" class="panel card">
          <span class="face demo" aria-hidden="true"><Mic :size="20" /></span>
          <div class="who"><h2>{{ t(`voices.demo.${g}`) }}</h2><span class="note">{{ t('voices.demoAbout') }}</span></div>
          <PlayButton v-if="singer?.installed" :id="'demo:' + g" :name="t(`voices.demo.${g}`)" :source="`/api/voice/singer/demo/${g}`" />
          <span v-if="sings('demo:' + g)" class="sings"><Check class="icon" :size="14" aria-hidden="true" /> {{ t('voices.singsHere') }}</span>
          <button v-else-if="lead" @click="give('demo:' + g)">{{ t('voices.giveSong') }}</button>
          <span class="nomenu" />
        </li>
      </ul>
      <p v-if="lead" class="note song">{{ t('voices.songNow', { name: studio.project!.title }) }}</p>
    </section>

    <details v-if="loose.length" class="panel loose">
      <summary>{{ t('voices.loose', { n: loose.length }) }}</summary>
      <div class="top"><p class="note">{{ t('voices.looseAbout') }}</p>
        <button v-if="loose.length > 1" class="danger" @click="erase(loose)">{{ t('voices.eraseAll') }}</button></div>
      <ul>
        <li v-for="r in loose" :key="r.id">
          <PlayButton :id="r.id" :name="nameOf(r)" :source="`/api/assets/${r.id}/file`" />
          <span class="who" :title="r.filename">{{ nameOf(r) }}</span>
          <span class="note">{{ r.seconds ? clock(r.seconds) : '' }}</span>
          <button @click="makeFrom(r)">{{ t('voices.makeVoice') }}</button>
          <button class="icon-btn" :aria-label="t('voices.eraseName', { name: nameOf(r) })" :title="t('common.delete')" @click="erase([r])">
            <Trash2 :size="16" aria-hidden="true" /></button>
        </li>
      </ul>
    </details>

    <BaseDialog v-if="heard" :title="t('voices.recordingsOf', { name: heard.name })" @close="heard = null">
      <ul class="plain">
        <li v-for="r in of(heard)" :key="r.id"><PlayButton :id="'src:' + r.id" :name="nameOf(r)" :source="`/api/assets/${r.id}/file`" />
          <span class="who">{{ nameOf(r) }}</span><span class="note">{{ r.seconds ? clock(r.seconds) : '' }}</span></li>
      </ul>
      <p v-if="!of(heard).length" class="note">{{ t('voices.noSource') }}</p>
    </BaseDialog>
    <BaseDialog v-if="faceVoice" :title="`${t('voices.face.title')}: ${faceVoice.name}`" :width="560" @close="faceOf = ''">
      <FaceIdPanel :profile="faceVoice" :models-ready="!!face?.available" @changed="changed" />
      <p v-if="faceVoice.face_consent && face && !face.available" class="note">
        <template v-if="!face.runtime_available">{{ t('checks.face.fix') }}</template>
        <button v-else :disabled="installingFace" @click="installFace"><ScanFace class="icon" :size="15" aria-hidden="true" />
          {{ installingFace ? t('voices.face.installing') : t('voices.face.install') }}</button></p>
    </BaseDialog>
    <ContextMenu v-if="menu" v-bind="menu" @close="menu = null" />
    <VoiceWizard v-if="wizard" :from="from" :recordings="loose" @close="wizardClosed" />
  </div>
</template>

<style scoped>
.voices { max-width: 900px; margin: 0 auto; padding: 28px 24px 48px; display: flex; flex-direction: column; gap: 16px; }
header { display: flex; gap: 20px; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; }
header > div:first-child { flex: 1; min-width: 260px; }
.acts { display: flex; gap: 8px; flex-wrap: wrap; }
h1 { margin: 0 0 6px; font-size: var(--font-xl); }
h2 { margin: 0; font-size: var(--font-lg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
ul { list-style: none; margin: 0; padding: 0; }
.cards { display: flex; flex-direction: column; gap: 10px; }
.card { display: flex; align-items: center; gap: 14px; padding: 12px 16px; }
.make { width: 100%; text-align: left; border: 1px dashed var(--field-border); background: transparent; }
.face { width: 44px; height: 44px; border-radius: 50%; flex: none; object-fit: cover; display: flex; align-items: center; justify-content: center;
  background: var(--accent-fill); color: #fff; font-weight: 600; font-size: 18px; }
.face.demo, .make .face { background: var(--bg-elevated); color: var(--text-dim); }
.who { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.sings { color: var(--ok); font-size: var(--font-sm); font-weight: 600; }
.nomenu { width: 30px; flex: none; }
.song { margin-top: 10px; }
.loose { padding: 6px 18px; }
.loose[open] { padding-bottom: 14px; }
.loose summary { font-size: var(--font-md); color: var(--text); }
.top { display: flex; gap: 16px; align-items: center; justify-content: space-between; margin-bottom: 6px; }
.top button { flex: none; font-size: var(--font-sm); }
.loose li, .plain li { display: flex; align-items: center; gap: 12px; padding: 6px 0; border-top: 1px solid var(--border); font-size: var(--font-md); }
.loose li button:not(.icon-btn):not(.play) { font-size: var(--font-sm); }
</style>
