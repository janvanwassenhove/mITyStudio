<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronLeft, Loader, Mic, Pause, Play, Redo2, Share, SlidersHorizontal, Square, Undo2 } from 'lucide-vue-next'
import { api } from '../api/client'
import { runCountdown } from '../composables/countdown'
import type { Asset, SongProject } from '../api/types'
import { useGenerationStore } from '../stores/generation'
import { useStudioStore } from '../stores/studio'
import { usePlaybackStore } from '../stores/playback'

const emit = defineEmits<{ export: [] }>()
const { t } = useI18n()
const studio = useStudioStore()
const generation = useGenerationStore()
const playback = usePlaybackStore()

const timeDisplay = computed(() => {
  const t = playback.playhead
  const m = Math.floor(t / 60)
  const s = (t % 60).toFixed(1).padStart(4, '0')
  return `${m}:${s}`
})

const barBeat = computed(() => {
  const man = studio.manifest
  if (!man || man.bpm <= 0) return '1.1'
  const beats = (playback.playhead * man.bpm) / 60
  const bar = Math.floor(beats / man.beats_per_bar) + 1
  const beat = Math.floor(beats % man.beats_per_bar) + 1
  return `${bar}.${beat}`
})

// --- record a vocal take from the transport -------------------------------
const recording = ref(false)
const recSeconds = ref(0)
const recStatus = ref('')
let mediaRecorder: MediaRecorder | null = null
let chunks: Blob[] = []
let recTimer: ReturnType<typeof setInterval> | null = null
let takeStart = 0
let takeSaved: Promise<void> = Promise.resolve()

function vocalTrack() {
  const p = studio.project
  if (!p) return null
  const sel = p.tracks.find((t) => t.id === studio.selectedTrackId)
  if (sel && ['lead_vocal', 'backing_vocal'].includes(sel.track_type)) return sel
  return p.tracks.find((t) => t.track_type === 'lead_vocal') ?? null
}

async function toggleRecord() {
  if (recording.value) { stopRecord(); return }
  const p = studio.project
  if (!p) return
  let track = vocalTrack()
  if (!track) {
    // create an empty vocal track to record onto
    await api.post(`/projects/${p.id}/tracks/quick-add`,
      { track_type: 'lead_vocal', generate: false })
    await studio.reloadCurrent()
    track = vocalTrack()
    if (!track) { recStatus.value = t('transport.noVocalTrack'); return }
  }
  studio.selectedTrackId = track.id
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    await runCountdown()   // GarageBand-style count-in before we capture
    chunks = []
    takeStart = playback.playhead
    mediaRecorder = new MediaRecorder(stream)
    mediaRecorder.ondataavailable = (e) => chunks.push(e.data)
    mediaRecorder.onstop = () => { takeSaved = keepTake() }
    const keepTake = async () => {
      stream.getTracks().forEach((s) => s.stop())
      const blob = new Blob(chunks, { type: mediaRecorder?.mimeType || 'audio/webm' })
      const ext = (mediaRecorder?.mimeType || '').includes('ogg') ? 'ogg' : 'webm'
      try {
        const asset = await api.upload<Asset>('/voice/recordings/upload', blob,
          `take-${Date.now()}.${ext}`, { source: 'live_recording' })
        const proj = studio.project as SongProject
        const tr = proj.tracks.find((t) => t.id === track!.id)
        if (tr) {
          tr.clips.push({
            id: crypto.randomUUID().replace(/-/g, ''),
            section_id: '', clip_type: 'sample',
            start_beat: (takeStart * proj.bpm) / 60,
            duration_beats: Math.max((recSeconds.value * proj.bpm) / 60, 1),
            note_events: [], source_asset_id: asset.id, gain_db: 0, loop: false,
            fade_in_seconds: 0, fade_out_seconds: 0, source_offset_seconds: 0,
          })
          await studio.saveProject()
          recStatus.value = t('transport.takeSaved', { name: tr.name })
          setTimeout(() => { recStatus.value = '' }, 4000)
        }
      } catch (e) { recStatus.value = String(e) }
    }
    mediaRecorder.start()
    recording.value = true
    recSeconds.value = 0
    recTimer = setInterval(() => recSeconds.value++, 1000)
    void playback.play()   // sing along with the song
  } catch (e) {
    recStatus.value = t('transport.micUnavailable') + String(e)
  }
}

function stopRecord() {
  mediaRecorder?.stop()
  recording.value = false
  if (recTimer) clearInterval(recTimer)
  playback.pause()
}

onUnmounted(() => { if (recording.value) stopRecord() })

/** Back to the songs; a take you are recording goes into the song first. */
async function toSongs() {
  if (recording.value) {
    const stopped = new Promise((r) => mediaRecorder!.addEventListener('stop', r, { once: true }))
    stopRecord()
    await stopped
  }
  await takeSaved
  await studio.closeProject()
}

// --- editable project title --------------------------------------------------
const editingTitle = ref(false)
const titleDraft = ref('')

function startTitleEdit() {
  if (!studio.project) return
  titleDraft.value = studio.project.title
  editingTitle.value = true
}
async function commitTitle() {
  editingTitle.value = false
  const p = studio.project
  const v = titleDraft.value.trim()
  if (!p || !v || v === p.title) return
  p.title = v
  await studio.saveProject()
  await studio.refreshProjects()
}

// --- BPM control: whole-song tempo (stems re-render at the new tempo). ------
// Steppers, type-to-edit, drag-to-scrub and tap-tempo — a proper DAW widget.
const MIN_BPM = 30
const MAX_BPM = 300
const editingBpm = ref(false)
const bpmDraft = ref(120)

function startBpmEdit() {
  if (!studio.project) return
  bpmDraft.value = studio.project.bpm
  editingBpm.value = true
}
async function commitBpm() {
  editingBpm.value = false
  const v = Math.round(Number(bpmDraft.value))
  if (!Number.isFinite(v)) return
  await applyBpm(v)
}

async function applyBpm(v: number) {
  const p = studio.project
  v = Math.round(Math.min(Math.max(v, MIN_BPM), MAX_BPM))
  if (!p || v === p.bpm) return
  p.bpm = v
  await studio.saveProject()   // fingerprints change → re-render on next ▶
}

// step ±1, or ±5 with Shift held
function nudgeBpm(dir: number, e?: MouseEvent) {
  if (!studio.project) return
  void applyBpm(studio.project.bpm + dir * (e?.shiftKey ? 5 : 1))
}

// drag the value up/down (or left/right) to scrub the tempo, DAW-style
function startBpmDrag(e: PointerEvent) {
  if (!studio.project || editingBpm.value) return
  const startY = e.clientY
  const startX = e.clientX
  const start = studio.project.bpm
  let moved = false
  const move = (ev: PointerEvent) => {
    const d = Math.round(((startY - ev.clientY) + (ev.clientX - startX)) / 4)
    if (d !== 0) moved = true
    const v = Math.min(Math.max(start + d, MIN_BPM), MAX_BPM)
    if (studio.project && v !== studio.project.bpm) studio.project.bpm = v
  }
  const up = () => {
    window.removeEventListener('pointermove', move)
    if (moved && studio.project) void studio.saveProject()   // the value is already set
    else startBpmEdit()          // a plain click opens type-to-edit
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up, { once: true })
}

// tap tempo: average the interval of the last few taps
let tapTimes: number[] = []
let tapReset: ReturnType<typeof setTimeout> | null = null
function tapTempo() {
  const now = performance.now()
  if (tapReset) clearTimeout(tapReset)
  tapReset = setTimeout(() => { tapTimes = [] }, 2000)
  tapTimes.push(now)
  if (tapTimes.length > 6) tapTimes.shift()
  if (tapTimes.length < 2) return
  const gaps = tapTimes.slice(1).map((t, i) => t - tapTimes[i])
  const avg = gaps.reduce((a, b) => a + b, 0) / gaps.length
  if (avg > 0) void applyBpm(60000 / avg)
}

// --- editable key + time signature (click the chips next to the BPM) -------
const KEY_OPTIONS = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']
  .flatMap((r) => [`${r} major`, `${r} minor`])
const TIME_SIG_OPTIONS = ['4/4', '3/4', '2/4', '6/8', '12/8']

// less-used timing settings sit behind one button; the browser's popover
// closes on Escape and on a click outside
const morePop = ref<HTMLElement | null>(null)
const moreBtn = ref<HTMLElement | null>(null)
function placeMore() {
  const r = moreBtn.value!.getBoundingClientRect()
  Object.assign(morePop.value!.style, {
    top: r.bottom + 6 + 'px', right: Math.max(8, window.innerWidth - r.right) + 'px',
  })
}

async function setKey(k: string) {
  const p = studio.project
  if (!p || !k || k === p.key) return
  p.key = k
  await studio.saveProject()
}
async function setTimeSig(ts: string) {
  const p = studio.project
  if (!p || !ts || ts === p.time_signature) return
  p.time_signature = ts
  await studio.saveProject()
}

const busyWith = computed(() => playback.singStage === 'band' ? 'transport.bandPlays' : 'transport.singing')

// For screen readers: always in the page, so that changes are spoken, and in
// steps of a quarter instead of every percent.
const spoken = computed(() => recStatus.value
  || (playback.preparing ? t('transport.preparing')
    : playback.singing ? t(busyWith.value, { pct: Math.floor(playback.singProgress * 4) * 25 })
      : playback.renderWarnings.join('. ')))
</script>

<template>
  <div class="transport panel" role="toolbar" :aria-label="t('transport.label')">
    <button class="back" @click="toSongs">
      <ChevronLeft class="icon" :size="16" aria-hidden="true" /> {{ t('transport.songs') }}</button>
    <template v-if="studio.project">
      <input v-if="editingTitle" v-model="titleDraft" class="title-input" autofocus
             :aria-label="t('transport.renameTip')"
             @blur="commitTitle" @keyup.enter="($event.target as HTMLInputElement).blur()" />
      <button v-else class="title-btn" :disabled="generation.busy" :title="t('transport.renameTip')" @click="startTitleEdit">
        <span class="title">{{ studio.project.title }}</span></button>
    </template>
    <span class="sep" aria-hidden="true" />
    <button class="primary play" :title="playback.playing ? t('transport.pause') : t('transport.play')"
            :aria-label="playback.playing ? t('transport.pause') : t('transport.play')"
            :disabled="!studio.manifest || playback.preparing"
            @click="playback.playing ? playback.pause() : playback.play()">
      <Loader v-if="playback.preparing" class="icon spin" :size="18" aria-hidden="true" />
      <Pause v-else-if="playback.playing" class="icon" :size="18" aria-hidden="true" />
      <Play v-else class="icon" :size="18" aria-hidden="true" />
    </button>
    <button class="icon-btn" :title="t('transport.stop')" :aria-label="t('transport.stop')"
            @click="playback.stop()"><Square :size="16" aria-hidden="true" /></button>
    <button class="icon-btn" :class="{ 'rec-on': recording }" :disabled="!studio.project || generation.busy"
            :title="recording ? t('transport.stopRecording') : t('transport.recordTip')"
            :aria-label="recording ? t('transport.stopRecording') : t('transport.recordTip')"
            @click="toggleRecord">
      <template v-if="recording">■ {{ recSeconds }}s</template>
      <Mic v-else :size="16" aria-hidden="true" />
    </button>
    <span class="time" :title="timeDisplay">{{ studio.timeMode === 'bars' ? t('transport.bar') + ' ' + barBeat : timeDisplay }}</span>
    <button class="icon-btn" :disabled="!studio.canUndo || generation.busy" :title="t('transport.undo')" :aria-label="t('transport.undo')"
            @click="studio.undo()"><Undo2 :size="16" aria-hidden="true" /></button>
    <button class="icon-btn" :disabled="!studio.canRedo || generation.busy" :title="t('transport.redo')" :aria-label="t('transport.redo')"
            @click="studio.redo()"><Redo2 :size="16" aria-hidden="true" /></button>
    <span class="sr-only" role="status">{{ spoken }}</span>
    <span v-if="playback.preparing" class="preparing" aria-hidden="true">{{ t('transport.preparing') }}</span>
    <span v-else-if="playback.singing" class="preparing" aria-hidden="true" :title="t('transport.singingTip')">{{
      t(busyWith, { pct: Math.round(playback.singProgress * 100) }) }}</span>
    <span v-else-if="playback.renderWarnings.length" class="preparing" aria-hidden="true"
          :title="playback.renderWarnings.join('\n')">{{ playback.renderWarnings[0] }}</span>
    <button v-if="playback.singing && !playback.singingStopped && !playback.preparing" class="small"
            :title="t('transport.stopSingingTip')" @click="playback.stopSinging()">{{ t('transport.stopSinging') }}</button>
    <button v-else-if="playback.singingStopped && !playback.singing" class="small"
            :title="t('transport.singNowTip')" @click="playback.singNow()">{{ t('transport.singNow') }}</button>
    <span v-if="recStatus" class="dim small" aria-hidden="true">{{ recStatus }}</span>
    <span class="spacer" />
    <div v-if="studio.project" class="song-tools" :inert="generation.busy">
      <div class="bpm" role="group" :aria-label="t('transport.tempo')" :title="t('transport.bpmTip')">
        <button class="bpm-step" :disabled="studio.project.bpm <= MIN_BPM"
                :aria-label="t('transport.bpmDown')"
                @click="nudgeBpm(-1, $event)">−</button>
        <input v-if="editingBpm" v-model.number="bpmDraft" type="number"
               :min="MIN_BPM" :max="MAX_BPM" class="bpm-input" autofocus :aria-label="t('transport.tempo')"
               @blur="commitBpm" @keyup.enter="($event.target as HTMLInputElement).blur()" />
        <button v-else class="bpm-val" @pointerdown="startBpmDrag"
                @click="$event.detail === 0 && startBpmEdit()">
          <span class="bpm-num">{{ studio.project.bpm }}</span>
          <span class="bpm-unit">BPM</span>
        </button>
        <button class="bpm-step" :disabled="studio.project.bpm >= MAX_BPM"
                :aria-label="t('transport.bpmUp')"
                @click="nudgeBpm(1, $event)">+</button>
      </div>
      <select class="meta-select" :value="studio.project.key"
              :title="t('transport.keyTip')" :aria-label="t('transport.keyTip')"
              @change="setKey(($event.target as HTMLSelectElement).value)">
        <option v-for="k in KEY_OPTIONS" :key="k" :value="k">{{ k }}</option>
        <option v-if="!KEY_OPTIONS.includes(studio.project.key)"
                :value="studio.project.key">{{ studio.project.key }}</option>
      </select>
      <button ref="moreBtn" class="icon-btn" popovertarget="timing" :title="t('transport.more')"
              :aria-label="t('transport.more')"><SlidersHorizontal :size="16" aria-hidden="true" /></button>
      <div id="timing" ref="morePop" popover class="more panel" @beforetoggle="placeMore">
        <label class="line"><span>{{ t('transport.timeSig') }}</span>
          <select :value="studio.project.time_signature"
                  @change="setTimeSig(($event.target as HTMLSelectElement).value)">
            <option v-for="ts in TIME_SIG_OPTIONS" :key="ts" :value="ts">{{ ts }}</option>
            <option v-if="!TIME_SIG_OPTIONS.includes(studio.project.time_signature)"
                    :value="studio.project.time_signature">{{ studio.project.time_signature }}</option>
          </select></label>
        <label class="line"><span>{{ t('transport.ruler') }}</span>
          <select v-model="studio.timeMode">
            <option value="bars">{{ t('transport.rulerBars') }}</option>
            <option value="seconds">{{ t('transport.rulerSeconds') }}</option>
          </select></label>
        <label class="line"><span>{{ t('transport.metronome') }}</span>
          <input v-model="playback.metronome" type="checkbox" /></label>
        <button @click="tapTempo">{{ t('transport.bpmTap') }}</button>
      </div>
      <button class="primary" @click="emit('export')">
        <Share class="icon" :size="15" aria-hidden="true" /> {{ t('studio.export') }}</button>
    </div>
  </div>
</template>

<style scoped>
.song-tools { display: flex; align-items: center; gap: inherit; }
.transport { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 12px; }
.time { font-family: 'Consolas', monospace; font-size: 15px; min-width: 84px; }
.small { font-size: var(--font-xs); }
.back { border-color: transparent; background: transparent; color: var(--text-dim); padding: 6px 8px; }
.back:hover { color: var(--text); }
.sep { width: 1px; height: 22px; background: var(--border); }
.title { font-weight: 600; display: block; max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.spacer { flex: 1; }
.preparing { font-size: var(--font-xs); color: var(--warn); max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
button.rec-on { background: var(--err-fill); border-color: var(--err); color: #fff; }
.title-btn { border: none; background: transparent; padding: 2px 4px; }
.title-btn:hover .title { color: var(--accent); }
.title-input { width: 180px; padding: 2px 6px; font-size: var(--font-sm); font-weight: 600; }
.bpm {
  display: inline-flex; align-items: stretch; gap: 0;
  border: 1px solid var(--border); border-radius: var(--radius-md);
  height: 32px;
}
.bpm-step {
  border: none; background: var(--bg-elevated); color: var(--text-dim);
  padding: 0 11px; font-size: 16px; line-height: 1; border-radius: 0;
}
.bpm-step:hover:not(:disabled) { color: var(--accent); background: var(--bg); }
.bpm-step:disabled { opacity: 0.35; }
.bpm-val {
  display: flex; align-items: center; gap: 4px; border: none;
  background: transparent; padding: 0 8px; cursor: ns-resize;
  border-left: 1px solid var(--border); border-right: 1px solid var(--border);
}
.bpm-val:hover { background: var(--bg-elevated); }
.bpm-num { font-size: var(--font-md); font-weight: 600; font-family: 'Consolas', monospace; color: var(--text); }
.bpm-unit { font-size: var(--font-xs); letter-spacing: 0.05em; color: var(--text-dim); }
.bpm-input {
  width: 52px; padding: 0 6px; font-size: var(--font-md); text-align: center;
  border: none; border-left: 1px solid var(--border);
  border-right: 1px solid var(--border); border-radius: 0;
  font-family: 'Consolas', monospace;
}
.meta-select {
  border: none; background: transparent; color: var(--text-dim);
  font-size: var(--font-sm); padding: 2px 2px; cursor: pointer;
}
.meta-select:hover { color: var(--accent); }
.play { padding: 7px 16px; }
.more { inset: auto; margin: 0; padding: 14px; width: 280px; color: var(--text); }
.more:popover-open { display: flex; flex-direction: column; gap: 10px; }
.line { display: flex; align-items: center; justify-content: space-between; gap: 12px; font-size: var(--font-sm); }
</style>
