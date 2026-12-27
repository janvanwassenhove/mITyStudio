import { ref } from 'vue'

/** One sound at a time, whichever list it is in: starting another stops the
 *  first. `source` may be a function for sounds that still have to be made. */
const playing = ref('')
const loading = ref('')
const progress = ref(0)
const failed = ref('')
const audio = typeof Audio === 'undefined' ? null : new Audio()
let made = ''        // object URL to release

audio?.addEventListener('timeupdate', () => {
  progress.value = audio.duration ? audio.currentTime / audio.duration : 0
})
audio?.addEventListener('ended', () => stopPreview())

export function stopPreview() {
  audio?.pause()
  playing.value = loading.value = ''
  progress.value = 0
}

export async function togglePreview(id: string, source: string | (() => Promise<Blob>)) {
  if (!audio) return
  const same = playing.value === id || loading.value === id
  stopPreview()
  failed.value = ''
  if (same) return
  loading.value = id
  try {
    let url = source as string
    if (typeof source !== 'string') {
      const blob = await source()
      if (loading.value !== id) return       // something else was clicked meanwhile
      if (made) URL.revokeObjectURL(made)
      url = made = URL.createObjectURL(blob)
    }
    audio.src = url
    await audio.play()
    if (loading.value === id) playing.value = id
  } catch (e) {
    if (loading.value === id) failed.value = e instanceof Error ? e.message : String(e)
  } finally {
    if (loading.value === id) loading.value = ''
  }
}

export function usePreview() {
  return { playing, loading, progress, failed }
}

/** A few notes on an instrument, as the studio itself will play them. */
export async function auditionInstrument(p: { asset_id: string; bank: number; program: number; synth_patch?: string },
                                         kit: boolean): Promise<Blob> {
  const notes = kit
    ? [36, 42, 38, 42, 36, 42, 38, 46].map((m, i) => (
        { midi_note: m, start_beat: i * 0.5, duration_beats: 0.2, velocity: i % 2 ? 85 : 110 }))
    : [60, 64, 67, 72].map((m, i) => (
        { midi_note: m, start_beat: i * 0.5, duration_beats: i === 3 ? 1.5 : 0.45, velocity: 96 }))
  return post('/api/projects/preview/instrument', {
    soundfont_asset_id: p.asset_id, bank: p.bank, program: p.program,
    synth_patch: p.synth_patch ?? '', is_drum_kit: kit, bpm: 110, notes })
}

export async function post(url: string, body: unknown): Promise<Blob> {
  const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                 body: JSON.stringify(body) })
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? res.statusText)
  return res.blob()
}
