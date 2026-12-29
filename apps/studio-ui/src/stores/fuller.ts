import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, ApiError } from '../api/client'
import { usePlaybackStore } from './playback'
import { useStudioStore } from './studio'

/** One thing the studio did to the sound; `what` is a text key. */
export interface SoundStep { what: string; track?: string; tracks?: string; sound?: string }

const VERSION = 1           // of services/fuller.py
const NO = 'mity.fuller.no'
const PLAYS = ['drums', 'bass', 'guitar', 'keys', 'synth', 'strings', 'brass']

/** Make the open song sound fuller, in one step that can be taken back. */
export const useFullerStore = defineStore('fuller', () => {
  const studio = useStudioStore()
  const playback = usePlaybackStore()
  const busy = ref('')                                    // project id
  const failed = ref('')
  const report = ref<{ id: string; steps: SoundStep[] } | null>(null)
  const declined = ref<string[]>(read())

  function read(): string[] {
    try { return JSON.parse(localStorage.getItem(NO) ?? '[]') } catch { return [] }
  }

  /** An older song that never had this. A band that plays is one recording. */
  const offered = computed(() => {
    const p = studio.project
    if (!p || (p.mix_settings.fuller ?? 0) >= VERSION || declined.value.includes(p.id)) return false
    if (p.tracks.some((t) => t.track_type === 'band' && !t.mute)) return false
    return p.tracks.filter((t) => PLAYS.includes(t.track_type)
      && t.clips.some((c) => c.note_events?.length)).length >= 2
  })
  const steps = computed(() => report.value?.id === studio.project?.id ? report.value?.steps ?? null : null)

  function decline() {
    if (!studio.project) return
    declined.value = [...declined.value, studio.project.id].slice(-500)
    localStorage.setItem(NO, JSON.stringify(declined.value))
  }

  async function make() {
    const id = studio.project?.id
    if (!id || busy.value) return
    busy.value = id
    failed.value = ''
    report.value = null
    try {
      await studio.flushSave()
      const r = await api.post<{ done: SoundStep[] }>(`/projects/${id}/fuller`)
      if (studio.project?.id !== id) return
      await studio.reloadCurrent()
      // make the new sound now; if that fails, playing says why
      await playback.refresh().catch(() => {})
      report.value = { id, steps: r.done }
    } catch (e) {
      failed.value = e instanceof ApiError ? String(e.detail) : String(e)
    } finally { busy.value = '' }
  }

  async function takeBack() {
    report.value = null
    decline()                             // do not offer again what was just refused
    await studio.undo()
    await playback.refresh().catch(() => {})
  }
  const dismiss = () => { report.value = null; failed.value = '' }
  return { busy, failed, offered, steps, make, decline, takeBack, dismiss }
})
