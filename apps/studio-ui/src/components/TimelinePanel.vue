<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { Copy, Ellipsis, Mic, Piano, Plus, Scissors, SlidersHorizontal,
         Sparkles, Trash2 } from 'lucide-vue-next'
import { confirmAction } from '../composables/confirm'
import { useMenu } from '../composables/menu'
import { useGenerationStore } from '../stores/generation'
import TrackIcon from './TrackIcon.vue'
import { TRACK_COLORS } from '../lib/trackColors'
import { useStudioStore } from '../stores/studio'
import { usePlaybackStore } from '../stores/playback'
import AddTrackDialog from './AddTrackDialog.vue'
import GenerateSongDialog from './GenerateSongDialog.vue'
import ContextMenu from './ContextMenu.vue'
import type { Clip, Track } from '../api/types'

const { t } = useI18n()
const studio = useStudioStore()
const generation = useGenerationStore()
const playback = usePlaybackStore()

const pxPerBeat = ref(14)
const TRACK_H = 68
const LABEL_W = 264   // wide enough for the full control row — never overflow
                      // onto the clip lane

const manifest = computed(() => studio.manifest)

const totalBeats = computed(() => {
  const m = manifest.value
  if (!m) return 0
  return Math.max(m.total_bars * m.beats_per_bar, m.beats_per_bar * 8)
})
const contentWidth = computed(() => totalBeats.value * pxPerBeat.value)

const bars = computed(() => {
  const m = manifest.value
  if (!m) return []
  const out: { label: string; x: number }[] = []
  if (studio.timeMode === 'seconds') {
    const pxPerSec = (m.bpm / 60) * pxPerBeat.value
    const step = pxPerSec < 26 ? 5 : 1
    const totalSec = (totalBeats.value * 60) / m.bpm
    for (let s = 0; s <= totalSec; s += step) out.push({ label: `${s}s`, x: s * pxPerSec })
  } else {
    const count = Math.ceil(totalBeats.value / m.beats_per_bar)
    for (let i = 0; i <= count; i++) out.push({ label: String(i + 1), x: i * m.beats_per_bar * pxPerBeat.value })
  }
  return out
})

// project-side track lookup for live mixer controls on the lane headers
function projTrack(trackId: string): Track | null {
  return studio.project?.tracks.find((t) => t.id === trackId) ?? null
}
function toggleMute(trackId: string) {
  const t = projTrack(trackId)
  if (t) { t.mute = !t.mute; void save() }
}
function toggleSolo(trackId: string) {
  const t = projTrack(trackId)
  if (t) { t.solo = !t.solo; void save() }
}
function setVolume(trackId: string, v: number) {
  const t = projTrack(trackId)
  if (t) { t.volume = v; void save() }
}

// --- right-click context menus ----------------------------------------------
const { menu: ctxMenu, openMenu } = useMenu()

function trackMenu(e: MouseEvent, trackId: string) {
  const track = projTrack(trackId)
  if (!track) return
  studio.selectedTrackId = trackId
  openMenu(e, [
      { label: t('ctx.rename'), action: () => void renameTrack(track) },
      { label: t('ctx.duplicate'), action: () => void duplicateTrack(track) },
      { label: t('timeline.instrumentFx'), action: () => studio.openTrackInspector(trackId) },
      { label: t('inspector.removeTrack'), danger: true,
        action: () => void removeTrack(trackId) },
  ])
}

// inline track rename (Electron has no window.prompt())
const renamingTrackId = ref('')
const trackRenameDraft = ref('')
const trackRenameInput = ref<HTMLInputElement | null>(null)

function renameTrack(track: Track) {
  renamingTrackId.value = track.id
  trackRenameDraft.value = track.name
  void nextTick(() => {
    const el = trackRenameInput.value
    ;(Array.isArray(el) ? el[0] : el)?.focus()
  })
}

async function commitTrackRename(trackId: string) {
  const name = trackRenameDraft.value.trim()
  renamingTrackId.value = ''
  const track = studio.project?.tracks.find((x) => x.id === trackId)
  if (!track || !name || name === track.name) return
  track.name = name
  await save()
}

async function duplicateTrack(track: Track) {
  const p = studio.project
  if (!p) return
  const copy: Track = JSON.parse(JSON.stringify(track))
  copy.id = uid()
  copy.name = `${track.name} copy`
  copy.clips = copy.clips.map((c) => ({
    ...c, id: uid(),
    note_events: c.note_events.map((n) => ({ ...n, id: uid() })),
  }))
  p.tracks.splice(p.tracks.findIndex((x) => x.id === track.id) + 1, 0, copy)
  await save()
}

function clipMenu(e: MouseEvent, trackId: string, clipId: string) {
  studio.selectedTrackId = trackId
  selectedClip.value = { trackId, clipId }
  openMenu(e, [
      { label: t('studio.editor'), action: () => studio.openClipEditor(trackId, clipId) },
      { label: t('timeline.split'), action: () => void splitClip() },
      { label: t('timeline.duplicate'), action: () => void duplicateClip() },
      { label: t('timeline.deleteTip'), danger: true, action: () => void deleteClip() },
  ])
}

/** Clips with the keyboard: arrows move, Enter opens. Delete is global. */
function clipKey(e: KeyboardEvent, trackId: string, clipId: string) {
  const clip = projTrack(trackId)?.clips.find((c) => c.id === clipId)
  if (!clip) return
  if (e.key === 'Enter') { e.preventDefault(); studio.openClipEditor(trackId, clipId) }
  const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
  if (!d) return
  e.preventDefault()
  clip.start_beat = Math.max(0, clip.start_beat + d * (e.shiftKey ? manifest.value?.beats_per_bar ?? 4 : 1))
  clip.section_id = ''
  const shown = manifest.value?.clips.find((c) => c.clip_id === clipId)
  if (shown) {                                      // moves at once, saves when you stop
    shown.start_beat = clip.start_beat
    shown.end_beat = clip.start_beat + clip.duration_beats
  }
  studio.queueSave()
}
function clipLabel(tl: TrackLayout, c: ClipLayout): string {
  const bar = Math.floor(c.x / pxPerBeat.value / (manifest.value?.beats_per_bar ?? 4)) + 1
  return t('timeline.clipLabel', { track: tl.track.name, bar })
}

// --- remove track (same confirm as the inspector) ---------------------------
async function removeTrack(trackId: string) {
  const p = studio.project
  const track = projTrack(trackId)
  if (!p || !track) return
  if (!await confirmAction({ title: t('inspector.removeConfirm', { name: track.name }),
                             body: t('inspector.removeBody'), action: t('common.delete') })) return
  p.tracks = p.tracks.filter((x) => x.id !== trackId)
  if (studio.selectedTrackId === trackId) studio.selectedTrackId = null
  if (studio.selectedClip?.trackId === trackId) studio.selectedClip = null
  await save()
}

const color = (t: string) => TRACK_COLORS[t] ?? TRACK_COLORS.fx

const mtrackLaneTip = (type: string) =>
  type === 'band' ? t('band.laneTip') : type === 'sample' ? '' : t('timeline.laneTip')

// ------- precomputed layout (rebuilt only when manifest/zoom change) -------
interface NoteRect { x: number; y: number; w: number; o: number }
interface ClipLayout {
  clipId: string; type: string; x: number; w: number
  notes: NoteRect[]; wavePath: string | null
}
interface TrackLayout { track: { track_id: string; name: string; track_type: string }; clips: ClipLayout[]; recorded: boolean; wave: string | null }

function wavePathFor(peaks: number[], w: number, h: number): string {
  const mid = h / 2
  const n = peaks.length - 1 || 1
  let top = '', bottom = ''
  for (let i = 0; i < peaks.length; i++) {
    const x = ((i / n) * w).toFixed(1)
    top += ` L ${x} ${(mid - peaks[i] * mid * 0.9).toFixed(1)}`
    bottom = ` L ${x} ${(mid + peaks[i] * mid * 0.9).toFixed(1)}` + bottom
  }
  return `M 0 ${mid}${top}${bottom} Z`
}

const layout = computed<TrackLayout[]>(() => {
  const m = manifest.value
  if (!m) return []
  const ppb = pxPerBeat.value
  const noteH = TRACK_H - 6
  const notesByClip = new Map<string, typeof m.midi_note_metadata>()
  for (const n of m.midi_note_metadata) {
    const arr = notesByClip.get(n.clip_id)
    if (arr) arr.push(n)
    else notesByClip.set(n.clip_id, [n])
  }
  const waveByTrack = new Map(m.waveform_metadata.map((w) =>
    [w.track_id, { peaks: w.peaks, duration: w.duration_seconds }]))
  return m.tracks.map((t) => {
    const vocal = ['lead_vocal', 'backing_vocal'].includes(t.track_type)
    const clips: ClipLayout[] = m.clips
      .filter((c) => c.track_id === t.track_id)
      .map((c) => {
        const w = Math.max((c.end_beat - c.start_beat) * ppb, 4)
        const notes: NoteRect[] = []
        let wavePath: string | null = null
        const clipNotes = notesByClip.get(c.clip_id) ?? []
        // vocal lanes show the RENDERED VOICE's waveform, sliced to the clip
        // span — the actual singing signal instead of note rectangles
        if (vocal) {
          const wf = waveByTrack.get(t.track_id)
          if (wf && wf.duration > 0) {
            const n = wf.peaks.length
            const i0 = Math.max(0, Math.floor((c.start_beat * 60 / m.bpm) / wf.duration * n))
            const i1 = Math.min(n, Math.ceil((c.end_beat * 60 / m.bpm) / wf.duration * n))
            const slice = wf.peaks.slice(i0, Math.max(i1, i0 + 2))
            if (slice.length >= 2 && slice.some((p) => p > 0.01)) {
              wavePath = wavePathFor(slice, 200, noteH)
            }
          }
        }
        if (!wavePath && clipNotes.length) {
          let lo = 127, hi = 0
          for (const n of clipNotes) { lo = Math.min(lo, n.midi_note); hi = Math.max(hi, n.midi_note) }
          lo = Math.max(0, lo - 1); hi = Math.min(127, hi + 1)
          const range = hi - lo || 1
          for (const n of clipNotes) {
            notes.push({
              x: (n.start_beat - c.start_beat) * ppb,
              y: noteH * (1 - (n.midi_note - lo) / range) - 2,
              w: Math.max((n.end_beat - n.start_beat) * ppb - 0.5, 1),
              o: 0.4 + (n.velocity / 127) * 0.6,
            })
          }
        } else if (!wavePath && c.clip_type === 'sample') {
          const wf = waveByTrack.get(t.track_id)
          if (wf) wavePath = wavePathFor(wf.peaks, 200, noteH)
        }
        return { clipId: c.clip_id, type: c.clip_type, x: c.start_beat * ppb, w, notes, wavePath }
      })
    // a band recording has no clips: it runs along with the whole song
    const recorded = t.track_type === 'band' && m.stems.some((s) => s.track_id === t.track_id)
    const whole = recorded ? waveByTrack.get(t.track_id) : null
    return { track: t, clips, recorded, wave: whole ? wavePathFor(whole.peaks, 200, noteH) : null }
  })
})

// ------- playhead: zero Vue re-renders, direct DOM transform -------
const playheadEl = ref<HTMLElement | null>(null)
const scrollEl = ref<HTMLElement | null>(null)
let followScroll = true

const stopWatch = watch(
  () => playback.playhead,
  (seconds) => {
    const m = manifest.value
    const el = playheadEl.value
    if (!m || !el) return
    const x = LABEL_W + ((seconds * m.bpm) / 60) * pxPerBeat.value
    el.style.transform = `translateX(${x}px)`
    const sc = scrollEl.value
    if (sc && followScroll && playback.playing) {
      const view = sc.clientWidth
      if (x < sc.scrollLeft + LABEL_W || x > sc.scrollLeft + view - 80) {
        sc.scrollLeft = Math.max(0, x - LABEL_W - view * 0.25)
      }
    }
  },
  { flush: 'sync' },
)
watch([pxPerBeat, manifest], () => {
  // reposition after zoom/manifest changes
  const m = manifest.value
  const el = playheadEl.value
  if (m && el) {
    el.style.transform = `translateX(${LABEL_W + ((playback.playhead * m.bpm) / 60) * pxPerBeat.value}px)`
  }
})
onBeforeUnmount(stopWatch)

// ------- playhead scrubbing (drag anywhere on the ruler/sections lane) -----
let scrubbing = false
let scrubWasPlaying = false
let scrubLane: HTMLElement | null = null

function laneSeconds(e: PointerEvent): number {
  const m = manifest.value
  if (!m || !scrubLane) return 0
  const x = e.clientX - scrubLane.getBoundingClientRect().left
  return Math.max(0, ((x / pxPerBeat.value) * 60) / m.bpm)
}

function scrubStart(e: PointerEvent) {
  if (!manifest.value) return
  scrubbing = true
  scrubLane = e.currentTarget as HTMLElement
  scrubWasPlaying = playback.playing
  if (scrubWasPlaying) playback.pause()
  playback.playhead = laneSeconds(e)
  window.addEventListener('pointermove', scrubMove)
  window.addEventListener('pointerup', scrubEnd, { once: true })
}
function scrubMove(e: PointerEvent) {
  if (scrubbing) playback.playhead = laneSeconds(e)
}
function scrubEnd(e: PointerEvent) {
  scrubbing = false
  window.removeEventListener('pointermove', scrubMove)
  const t = laneSeconds(e)
  if (scrubWasPlaying) { playback.playhead = t; void playback.play() }
  else playback.seek(t)
  scrubLane = null
}

function rulerKey(e: KeyboardEvent) {
  const m = manifest.value
  const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
  if (!m || (!d && e.key !== 'Home')) return
  e.preventDefault()
  const bar = (m.beats_per_bar * 60) / m.bpm
  playback.seek(d ? Math.min(m.duration_seconds, Math.max(0, playback.playhead + d * bar)) : 0)
}

// ------- clip dragging (direct DOM transform while dragging) ---------------
interface ClipDrag {
  trackId: string; clipId: string; el: HTMLElement
  startX: number; deltaBeats: number; moved: boolean
}
let clipDrag: ClipDrag | null = null

function clipPointerDown(e: PointerEvent, trackId: string, clipId: string) {
  if (e.button !== 0) return
  studio.selectedTrackId = trackId
  selectedClip.value = { trackId, clipId }
  clipDrag = { trackId, clipId, el: e.currentTarget as HTMLElement,
               startX: e.clientX, deltaBeats: 0, moved: false }
  window.addEventListener('pointermove', clipDragMove)
  window.addEventListener('pointerup', clipDragEnd, { once: true })
}
function clipDragMove(e: PointerEvent) {
  if (!clipDrag) return
  const dx = e.clientX - clipDrag.startX
  if (Math.abs(dx) > 3) clipDrag.moved = true
  if (!clipDrag.moved) return
  const snap = 0.25
  clipDrag.deltaBeats = Math.round(dx / pxPerBeat.value / snap) * snap
  clipDrag.el.style.transform = `translateX(${clipDrag.deltaBeats * pxPerBeat.value}px)`
  clipDrag.el.style.zIndex = '3'
}
async function clipDragEnd() {
  window.removeEventListener('pointermove', clipDragMove)
  const d = clipDrag
  clipDrag = null
  if (!d) return
  d.el.style.transform = ''
  d.el.style.zIndex = ''
  if (!d.moved || d.deltaBeats === 0) return
  const p = studio.project
  const track = p?.tracks.find((t) => t.id === d.trackId)
  const clip = track?.clips.find((c) => c.id === d.clipId)
  if (!p || !clip) return
  clip.start_beat = Math.max(0, clip.start_beat + d.deltaBeats)
  clip.section_id = ''   // manual placement detaches from section regeneration
  await save()
}

// ------- clip resizing (drag either edge to lengthen / shorten) ------------
const MIN_BEATS = 0.25
interface ClipResize {
  trackId: string; clipId: string; el: HTMLElement; side: 'l' | 'r'
  startX: number; startLeft: number; startW: number; deltaBeats: number
}
let clipResize: ClipResize | null = null

function clipResizeDown(e: PointerEvent, trackId: string, clipId: string, side: 'l' | 'r') {
  if (e.button !== 0) return
  e.stopPropagation()
  studio.selectedTrackId = trackId
  selectedClip.value = { trackId, clipId }
  const el = (e.currentTarget as HTMLElement).parentElement as HTMLElement
  clipResize = { trackId, clipId, el, side, startX: e.clientX,
                 startLeft: el.offsetLeft, startW: el.offsetWidth, deltaBeats: 0 }
  window.addEventListener('pointermove', clipResizeMove)
  window.addEventListener('pointerup', clipResizeEnd, { once: true })
}
function clipResizeMove(e: PointerEvent) {
  const r = clipResize
  if (!r) return
  const snap = 0.25
  let db = Math.round((e.clientX - r.startX) / pxPerBeat.value / snap) * snap
  const dpx = db * pxPerBeat.value
  r.el.style.zIndex = '3'
  if (r.side === 'r') {
    if (r.startW + dpx < MIN_BEATS * pxPerBeat.value) db = MIN_BEATS - r.startW / pxPerBeat.value
    r.el.style.width = Math.max(r.startW + db * pxPerBeat.value, MIN_BEATS * pxPerBeat.value) + 'px'
  } else {
    const maxDpx = r.startW - MIN_BEATS * pxPerBeat.value
    const minDpx = -r.startLeft
    const clamped = Math.max(Math.min(dpx, maxDpx), minDpx)
    db = clamped / pxPerBeat.value
    r.el.style.left = r.startLeft + clamped + 'px'
    r.el.style.width = r.startW - clamped + 'px'
  }
  r.deltaBeats = db
}
async function clipResizeEnd() {
  window.removeEventListener('pointermove', clipResizeMove)
  const r = clipResize
  clipResize = null
  if (!r) return
  r.el.style.zIndex = ''
  r.el.style.left = ''
  r.el.style.width = ''
  const m = manifest.value
  const p = studio.project
  const track = p?.tracks.find((t) => t.id === r.trackId)
  const clip = track?.clips.find((c) => c.id === r.clipId)
  if (!m || !p || !clip || Math.abs(r.deltaBeats) < 0.01) return
  if (r.side === 'r') {
    clip.duration_beats = Math.max(MIN_BEATS, clip.duration_beats + r.deltaBeats)
  } else {
    const db = Math.max(Math.min(r.deltaBeats, clip.duration_beats - MIN_BEATS),
                        -clip.start_beat)
    clip.start_beat = clip.start_beat + db
    clip.duration_beats = clip.duration_beats - db
    if (clip.clip_type === 'sample') {
      clip.source_offset_seconds = Math.max(0,
        (clip.source_offset_seconds ?? 0) + (db * 60) / m.bpm)
    } else {
      // keep notes at their absolute timeline position; drop trimmed-off ones
      clip.note_events = clip.note_events
        .map((n) => ({ ...n, start_beat: n.start_beat - db }))
        .filter((n) => n.start_beat >= -0.001 && n.start_beat < clip.duration_beats)
    }
  }
  clip.section_id = ''
  await save()
}

// ------- editing: add track, select clip, split / duplicate / delete -------
const showAddTrack = ref(false)
const showGenerateSong = ref(false)
const selectedClip = computed({
  get: () => studio.selectedClip,
  set: (v) => { studio.selectedClip = v },
})
const saving = ref(false)

const uid = () => crypto.randomUUID().replace(/-/g, '')

async function save() {
  saving.value = true
  try { await studio.saveProject() } finally { saving.value = false }
}

const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s) % 60).padStart(2, '0')}`
const hasTracks = computed(() => (manifest.value?.tracks.length ?? 0) > 0)

function findClip(): { track: Track; clip: Clip; index: number } | null {
  const p = studio.project
  if (!p || !selectedClip.value) return null
  const track = p.tracks.find((t) => t.id === selectedClip.value!.trackId)
  if (!track) return null
  const index = track.clips.findIndex((c) => c.id === selectedClip.value!.clipId)
  if (index < 0) return null
  return { track, clip: track.clips[index], index }
}

function playheadBeat(): number {
  const m = manifest.value
  return m ? (playback.playhead * m.bpm) / 60 : 0
}

async function splitClip() {
  const found = findClip()
  const m = manifest.value
  if (!found || !m) return
  const { track, clip, index } = found
  const at = playheadBeat()
  const rel = at - clip.start_beat
  if (rel <= 0.01 || rel >= clip.duration_beats - 0.01) return
  const second: Clip = JSON.parse(JSON.stringify(clip))
  second.id = uid()
  second.start_beat = clip.start_beat + rel
  second.duration_beats = clip.duration_beats - rel
  second.fade_in_seconds = 0
  clip.fade_out_seconds = 0
  if (clip.clip_type === 'sample') {
    second.source_offset_seconds = (clip.source_offset_seconds ?? 0) + (rel * 60) / m.bpm
    second.note_events = []
  } else {
    // notes before the cut stay in the first clip (truncated at the cut);
    // notes after move to the second with rebased start
    const first = []
    const moved = []
    for (const n of clip.note_events) {
      if (n.start_beat < rel) {
        n.duration_beats = Math.min(n.duration_beats, rel - n.start_beat)
        if (n.duration_beats > 0.01) first.push(n)
      } else {
        moved.push(n)
      }
    }
    clip.note_events = first
    second.note_events = moved.map((n) => ({ ...n, id: uid(), start_beat: n.start_beat - rel }))
  }
  clip.duration_beats = rel
  track.clips.splice(index + 1, 0, second)
  selectedClip.value = { trackId: track.id, clipId: second.id }
  await save()
}

async function duplicateClip() {
  const found = findClip()
  if (!found) return
  const { track, clip, index } = found
  const copy: Clip = JSON.parse(JSON.stringify(clip))
  copy.id = uid()
  copy.start_beat = clip.start_beat + clip.duration_beats
  copy.note_events = copy.note_events.map((n) => ({ ...n, id: uid() }))
  track.clips.splice(index + 1, 0, copy)
  selectedClip.value = { trackId: track.id, clipId: copy.id }
  await save()
}

async function deleteClip() {
  const found = findClip()
  if (!found) return
  found.track.clips.splice(found.index, 1)
  selectedClip.value = null
  await save()
}

// ------- create a clip on an empty lane spot (dblclick or right-click) -----
function laneBeat(e: MouseEvent, laneEl: HTMLElement): number {
  const m = manifest.value
  if (!m) return 0
  const rect = laneEl.getBoundingClientRect()
  const bpb = m.beats_per_bar
  return Math.max(0, Math.floor(((e.clientX - rect.left) / pxPerBeat.value) / bpb) * bpb)
}

async function createClipAt(trackId: string, beat: number) {
  const p = studio.project
  const m = manifest.value
  if (!p || !m) return
  const track = p.tracks.find((x) => x.id === trackId)
  if (!track || ['sample', 'band'].includes(track.track_type)) return   // samples come from the browser
  const clip: Clip = {
    id: uid(), section_id: '', clip_type: 'midi',
    start_beat: beat, duration_beats: m.beats_per_bar * 4, note_events: [],
    source_asset_id: null, gain_db: 0, loop: false,
    fade_in_seconds: 0, fade_out_seconds: 0, source_offset_seconds: 0,
  }
  track.clips.push(clip)
  studio.selectedTrackId = track.id
  selectedClip.value = { trackId: track.id, clipId: clip.id }
  await save()
  studio.openClipEditor(track.id, clip.id)   // straight into the editor
}

function laneDblClick(e: MouseEvent, mtrack: { track_id: string; track_type: string }) {
  if (['sample', 'band'].includes(mtrack.track_type)) return
  void createClipAt(mtrack.track_id, laneBeat(e, e.currentTarget as HTMLElement))
}

function laneMenu(e: MouseEvent, mtrack: { track_id: string; track_type: string }) {
  if ((e.target as HTMLElement).closest('.clip')) return   // clips have their own
  e.preventDefault()
  if (['sample', 'band'].includes(mtrack.track_type)) return
  const beat = laneBeat(e, e.currentTarget as HTMLElement)
  openMenu(e, [
      { label: t('ctx.addClipHere'),
        action: () => void createClipAt(mtrack.track_id, beat) },
      { label: t('timeline.addTrack'), action: () => { showAddTrack.value = true } },
  ])
}
</script>

<template>
  <div v-if="!manifest" class="empty dim">
    {{ $t('timeline.noProject') }}
  </div>
  <div v-else class="timeline-root">
    <div class="zoom-bar">
      <button class="tb primary" :disabled="saving" @click="showAddTrack = true"><Plus class="icon" :size="14" aria-hidden="true" /> {{ $t('timeline.addTrack') }}</button>
      <template v-if="selectedClip">
        <span class="sep" />
        <span class="note">{{ $t('timeline.chosenClip') }}</span>
        <button class="icon-btn" :disabled="saving" :title="$t('timeline.splitTip')" :aria-label="$t('timeline.splitTip')" @click="splitClip"><Scissors :size="16" aria-hidden="true" /></button>
        <button class="icon-btn" :disabled="saving" :title="$t('timeline.duplicateTip')" :aria-label="$t('timeline.duplicateTip')" @click="duplicateClip"><Copy :size="16" aria-hidden="true" /></button>
        <button class="icon-btn" :disabled="saving" :title="$t('timeline.deleteTip')" :aria-label="$t('timeline.deleteTip')" @click="deleteClip"><Trash2 :size="16" aria-hidden="true" /></button>
      </template>
      <span class="spacer" />
      <label class="zoom dim small">{{ $t('timeline.zoom') }}
        <input type="range" min="4" max="48" v-model.number="pxPerBeat" /></label>
      <span class="dim small">{{ $t('timeline.barsLength', { bars: manifest.total_bars, time: clock(manifest.duration_seconds) }) }}<template v-if="saving"> · {{ $t('common.saving') }}</template></span>
    </div>
    <p v-if="!hasTracks && generation.busy" class="starter dim">{{ $t('genSong.busy') }}</p>
    <div v-else-if="!hasTracks" class="starter">
      <p class="dim">{{ $t('timeline.emptySong') }}</p>
      <div class="starter-btns">
        <button class="starter-card" @click="showGenerateSong = true">
          <Sparkles class="starter-icon" :size="30" />
          <strong>{{ $t('genSong.button') }}</strong>
          <span class="dim small">{{ $t('genSong.placeholder') }}</span>
        </button>
        <button class="starter-card" @click="showAddTrack = true">
          <Piano class="starter-icon" :size="30" />
          <strong>{{ $t('timeline.addInstrument') }}</strong>
          <span class="dim small">{{ $t('timeline.addInstrumentBlurb') }}</span>
        </button>
        <button class="starter-card" @click="showAddTrack = true">
          <Mic class="starter-icon" :size="30" />
          <strong>{{ $t('timeline.addVocals') }}</strong>
          <span class="dim small">{{ $t('timeline.addVocalsBlurb') }}</span>
        </button>
      </div>
    </div>
    <div v-show="hasTracks" ref="scrollEl" class="scroll-area">
      <div class="grid" :style="{ width: LABEL_W + contentWidth + 'px' }">
        <div ref="playheadEl" class="playhead-overlay" />
        <!-- bars/time + sections stay pinned to the top while the track
             lanes scroll underneath -->
        <div class="lane-header">
          <!-- ruler -->
          <div class="row ruler-row">
            <div class="label small dim" :style="{ width: LABEL_W + 'px' }">{{ $t('timeline.bars') }}</div>
            <div class="lane ruler" role="slider" tabindex="0" :aria-label="$t('timeline.position')"
                 aria-valuemin="0" :aria-valuemax="Math.round(manifest.duration_seconds)"
                 :aria-valuenow="Math.round(playback.playhead)"
                 :aria-valuetext="$t('transport.bar') + ' ' + (Math.floor(playback.playhead * manifest.bpm / 60 / manifest.beats_per_bar) + 1)"
                 :style="{ width: contentWidth + 'px' }" @pointerdown="scrubStart" @keydown="rulerKey">
              <div v-for="b in bars" :key="b.label" class="bar-tick" :style="{ left: b.x + 'px' }">
                <span class="bar-num">{{ b.label }}</span>
              </div>
            </div>
          </div>
          <!-- section lane -->
          <div class="row section-row">
            <div class="label small dim" :style="{ width: LABEL_W + 'px' }">{{ $t('timeline.sections') }}</div>
            <div class="lane section-lane" :style="{ width: contentWidth + 'px' }" @pointerdown="scrubStart">
              <div
                v-for="s in manifest.sections" :key="s.section_id" class="section-block"
                :style="{ left: s.start_beat * pxPerBeat + 'px', width: (s.end_beat - s.start_beat) * pxPerBeat + 'px' }"
              >{{ s.name }}</div>
            </div>
          </div>
        </div>
        <!-- track lanes -->
        <div v-for="tl in layout" :key="tl.track.track_id" class="row track-row"
             :class="{ selected: studio.selectedTrackId === tl.track.track_id, played: playback.played.has(tl.track.track_id) }"
             @click="studio.selectedTrackId = tl.track.track_id">
          <div class="label track-label"
               :style="{ width: LABEL_W + 'px' }"
               :title="$t('timeline.dblClickInspector')"
               @dblclick="studio.openTrackInspector(tl.track.track_id)"
               @contextmenu="trackMenu($event, tl.track.track_id)">
            <div class="label-top">
              <TrackIcon class="type-icon" :type="tl.track.track_type" colored />
              <input v-if="renamingTrackId === tl.track.track_id"
                     ref="trackRenameInput" v-model="trackRenameDraft"
                     class="track-rename" @click.stop
                     @keyup.enter="($event.target as HTMLInputElement).blur()"
                     @keyup.esc="renamingTrackId = ''"
                     @blur="commitTrackRename(tl.track.track_id)" />
              <span v-else class="track-name" :title="tl.track.name">{{ tl.track.name }}</span>
            </div>
            <div class="label-controls" @dblclick.stop>
              <button class="mini" :class="{ mute: projTrack(tl.track.track_id)?.mute }"
                      :title="$t('timeline.muteTip')" :aria-label="$t('mixer.muteOf', { name: tl.track.name })"
                      :aria-pressed="!!projTrack(tl.track.track_id)?.mute"
                      @click.stop="toggleMute(tl.track.track_id)">M</button>
              <button class="mini" :class="{ solo: projTrack(tl.track.track_id)?.solo }"
                      :title="$t('timeline.soloTip')" :aria-label="$t('mixer.soloOf', { name: tl.track.name })"
                      :aria-pressed="!!projTrack(tl.track.track_id)?.solo"
                      @click.stop="toggleSolo(tl.track.track_id)">S</button>
              <input class="mini-vol" type="range" min="0" max="1.5" step="0.01" :title="$t('timeline.volume')"
                     :aria-label="$t('mixer.volumeOf', { name: tl.track.name })"
                     :aria-valuetext="Math.round((projTrack(tl.track.track_id)?.volume ?? 1) * 100) + '%'"
                     :value="projTrack(tl.track.track_id)?.volume ?? 1"
                     @click.stop
                     @input="setVolume(tl.track.track_id, Number(($event.target as HTMLInputElement).value))" />
              <button class="mini" :title="$t('timeline.instrumentFx')" :aria-label="$t('timeline.instrumentFx') + ', ' + tl.track.name"
                      @click.stop="studio.openTrackInspector(tl.track.track_id)"><SlidersHorizontal class="icon" :size="14" aria-hidden="true" /></button>
              <button class="mini" aria-haspopup="menu" :title="$t('ctx.more', { name: tl.track.name })"
                      :aria-label="$t('ctx.more', { name: tl.track.name })"
                      @click="trackMenu($event, tl.track.track_id)"><Ellipsis class="icon" :size="14" aria-hidden="true" /></button>
            </div>
          </div>
          <div class="lane track-lane" :style="{ width: contentWidth + 'px', height: TRACK_H + 'px' }"
               :title="mtrackLaneTip(tl.track.track_type)"
               @dblclick.self="laneDblClick($event, tl.track)"
               @contextmenu="laneMenu($event, tl.track)">
            <div v-if="tl.track.track_type === 'band'" class="band-wave"
                 :style="{ width: manifest.total_bars * manifest.beats_per_bar * pxPerBeat + 'px' }">
              <svg v-if="tl.wave" class="notes-svg" :viewBox="`0 0 200 ${TRACK_H - 6}`" preserveAspectRatio="none" aria-hidden="true">
                <path :d="tl.wave" :fill="color(tl.track.track_type)" opacity="0.55" />
              </svg>
              <span v-else-if="!tl.recorded" class="dim small">{{ $t('band.notYet') }}</span>
            </div>
            <div
              v-for="c in tl.clips" :key="c.clipId" class="clip" role="button" tabindex="0"
              :aria-label="clipLabel(tl, c)"
              :class="{ selected: selectedClip?.clipId === c.clipId }"
              :style="{ left: c.x + 'px', width: c.w + 'px', borderColor: color(tl.track.track_type) }"
              :title="$t('timeline.clipTip')"
              @pointerdown.stop="clipPointerDown($event, tl.track.track_id, c.clipId)"
              @dblclick.stop="studio.openClipEditor(tl.track.track_id, c.clipId)"
              @contextmenu="clipMenu($event, tl.track.track_id, c.clipId)"
              @focus="studio.selectedTrackId = tl.track.track_id; selectedClip = { trackId: tl.track.track_id, clipId: c.clipId }"
              @keydown.self="clipKey($event, tl.track.track_id, c.clipId)"
            >
              <svg v-if="c.wavePath" class="notes-svg"
                   :viewBox="`0 0 200 ${TRACK_H - 6}`" preserveAspectRatio="none">
                <path :d="c.wavePath" :fill="color(tl.track.track_type)" opacity="0.55" />
              </svg>
              <svg v-else-if="c.notes.length" class="notes-svg"
                   :viewBox="`0 0 ${c.w} ${TRACK_H - 6}`" preserveAspectRatio="none">
                <rect v-for="(n, i) in c.notes" :key="i"
                      :x="n.x" :y="n.y" :width="n.w" height="3" rx="1"
                      :fill="color(tl.track.track_type)" :opacity="n.o" />
              </svg>
              <div v-else class="wave-placeholder" :style="{ background: color(tl.track.track_type) }" />
              <div class="clip-grip l" :title="$t('timeline.resizeTip')"
                   @pointerdown="clipResizeDown($event, tl.track.track_id, c.clipId, 'l')" />
              <div class="clip-grip r" :title="$t('timeline.resizeTip')"
                   @pointerdown="clipResizeDown($event, tl.track.track_id, c.clipId, 'r')" />
            </div>
          </div>
        </div>
      </div>
    </div>
    <AddTrackDialog v-if="showAddTrack" @close="showAddTrack = false" />
    <GenerateSongDialog v-if="showGenerateSong" @close="showGenerateSong = false" />
    <ContextMenu v-if="ctxMenu" v-bind="ctxMenu" @close="ctxMenu = null" />
  </div>
</template>

<style scoped>
.empty { display: flex; align-items: center; justify-content: center; height: 100%; }
.timeline-root { display: flex; flex-direction: column; height: 100%; }
.zoom-bar { display: flex; align-items: center; gap: 6px; padding: 6px 10px; border-bottom: 1px solid var(--border); flex: none; flex-wrap: wrap; }
.spacer { flex: 1; }
.sep { width: 1px; height: 18px; background: var(--border); margin: 0 4px; }
.small { font-size: var(--font-xs); }
.starter { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px; }
.starter-btns { display: flex; gap: 14px; flex-wrap: wrap; justify-content: center; }
.starter-card { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 18px 20px; width: 200px; border-radius: 12px; }
.starter-card:hover:not(.static) { border-color: var(--accent); background: var(--bg-elevated); }
.starter-icon { color: var(--accent); }
.tb { padding: 5px 10px; font-size: var(--font-sm); }
.zoom { display: flex; align-items: center; gap: 6px; }
.zoom input { width: 90px; }
.scroll-area { flex: 1; overflow: auto; }
.grid { min-width: 100%; position: relative; }
/* the bars/time + sections header stays pinned to the top of the scroll
   area while the track lanes scroll under it. z-index sits above the track
   labels (5) and the playhead (4); an opaque background stops lanes bleeding
   through the header as they scroll past. */
.lane-header { position: sticky; top: 0; z-index: 8; background: var(--bg-panel); }
.playhead-overlay { position: absolute; top: 0; bottom: 0; left: 0; width: 1px; background: var(--err); z-index: 4; pointer-events: none; will-change: transform; }
.row { display: flex; border-bottom: 1px solid var(--border); }
.label { flex: none; padding: 4px 8px; display: flex; align-items: center; gap: 6px; position: sticky; left: 0; background: var(--bg-panel); z-index: 5; border-right: 1px solid var(--border); }
.ruler-row .label, .row .label.small { overflow: hidden; }
.track-name { font-size: var(--font-xs); font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.track-rename { font-size: var(--font-xs); padding: 1px 4px; width: 100%; min-width: 0; }
.track-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.type-icon { flex: none; }
.track-label { flex-direction: column; align-items: stretch !important; gap: 3px !important; justify-content: center; cursor: default; overflow: hidden; }
.label-top { display: flex; align-items: center; gap: 6px; min-width: 0; }
.label-controls { display: flex; align-items: center; gap: 3px; flex-wrap: nowrap; min-width: 0; }
.mini { padding: 0 6px; font-size: var(--font-xs); height: 26px; min-width: 26px; line-height: 1; display: inline-flex; align-items: center; justify-content: center; flex: none; }
.mini.mute { background: var(--warn); color: #000; border-color: var(--warn); }
.mini.solo { background: var(--ok); color: #000; border-color: var(--ok); }
.mini-vol { width: 48px; min-width: 28px; flex: 1 1 auto; height: 14px; }
.tiny { font-size: var(--font-xs); }
.small { font-size: var(--font-xs); }
.lane { position: relative; flex: none; }
.ruler { height: 24px; cursor: pointer; }
.bar-tick { position: absolute; top: 0; bottom: 0; border-left: 1px solid var(--border); pointer-events: none; }
.bar-num { font-size: var(--font-xs); color: var(--text-dim); padding-left: 2px; }
.section-lane { height: 26px; background: rgba(0,0,0,0.15); cursor: pointer; }
.section-block { position: absolute; top: 3px; bottom: 3px; background: var(--bg-elevated); border: 1px solid var(--accent-2); border-radius: 4px; font-size: var(--font-xs); padding: 1px 6px; overflow: hidden; white-space: nowrap; pointer-events: none; }
.track-row.selected .label { outline: 1px solid var(--accent); outline-offset: -1px; }
.track-lane { background: rgba(0,0,0,0.1); }
/* the band plays this part: still editable, but not what you hear */
.track-row.played .clip { opacity: 0.45; }
.band-wave { position: absolute; top: 3px; bottom: 3px; left: 0; display: flex; align-items: center; pointer-events: none; }
.band-wave .dim { padding-left: 10px; }
.clip { position: absolute; top: 3px; bottom: 3px; border: 1px solid; border-radius: 4px; background: rgba(255,255,255,0.05); overflow: hidden; cursor: grab; }
.clip.selected { outline: 2px solid var(--accent); outline-offset: -1px; background: rgba(79,156,249,0.12); }
.notes-svg { width: 100%; height: 100%; display: block; pointer-events: none; }
.wave-placeholder { position: absolute; left: 2px; right: 2px; top: 40%; bottom: 40%; opacity: 0.35; border-radius: 2px; pointer-events: none; }
.clip-grip { position: absolute; top: 0; bottom: 0; width: 7px; cursor: ew-resize; z-index: 2; }
.clip-grip.l { left: 0; }
.clip-grip.r { right: 0; }
.clip-grip::after { content: ''; position: absolute; top: 25%; bottom: 25%; width: 2px; background: var(--text); opacity: 0; border-radius: 1px; }
.clip-grip.l::after { left: 2px; }
.clip-grip.r::after { right: 2px; }
.clip:hover .clip-grip::after { opacity: 0.5; }
</style>
