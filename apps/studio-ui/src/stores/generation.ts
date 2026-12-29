import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { api } from '../api/client'
import { currentLocale } from '../i18n'
import type { SoundStep } from './fuller'
import { useStudioStore } from './studio'

export interface SongJob {
  status: 'running' | 'done' | 'error'
  stage: string
  progress: number
  summary?: string
  error?: string
  error_kind?: string
  llm_calls?: number
  llm_failed?: number
  fuller?: SoundStep[]     // what was done to the sound
}

/** Making a full song takes a while and continues whatever screen is open,
 *  so its progress lives here instead of in a dialog or in the chat. */
export const useGenerationStore = defineStore('generation', () => {
  const jobs = ref<Record<string, SongJob>>({})
  const studio = useStudioStore()
  const current = computed(() =>
    studio.project ? jobs.value[studio.project.id] ?? null : null)

  // the maker saves its own copy at every step: an edit in between would be lost
  const busy = computed(() => current.value?.status === 'running')

  function track(projectId: string, jobId: string) {
    jobs.value[projectId] = { status: 'running', stage: 'starting', progress: 0 }
    let misses = 0
    let over = false      // a slow earlier answer must not revive a finished job
    const timer = window.setInterval(async () => {
      let job: SongJob
      try {
        job = await api.get<SongJob>(`/projects/${projectId}/generate-song/${jobId}`)
        misses = 0
        if (over) return
      } catch (e) {
        // a restarted backend has forgotten the job: do not wait forever
        if (over || ++misses < 20) return
        job = { status: 'error', stage: '', progress: 0, error: String(e) }
      }
      if (job.status !== 'running') {
        window.clearInterval(timer)
        over = true
        // without a backend this fails; the studio must unlock all the same
        if (studio.project?.id === projectId) await studio.reloadCurrent().catch(() => {})
        void studio.refreshProjects().catch(() => {})
      }
      else if (job.stage !== jobs.value[projectId]?.stage && studio.project?.id === projectId) {
        void studio.reloadCurrent().catch(() => {})   // show the tracks as they come
      }
      jobs.value[projectId] = job
    }, 1000)
  }

  async function start(projectId: string, prompt: string, force = false) {
    const r = await api.post<{ job_id: string }>(`/projects/${projectId}/generate-song`,
      { prompt, language: currentLocale(), force })
    track(projectId, r.job_id)
  }

  // a reloaded page picks up a song that is still being made
  watch(() => studio.project?.id, async (id) => {
    if (!id || jobs.value[id]) return
    const job = await api.get<{ id: string } | null>(`/projects/${id}/generate-song`).catch(() => null)
    if (job && !jobs.value[id]) track(id, job.id)
  }, { immediate: true })

  function dismiss() {
    if (studio.project) delete jobs.value[studio.project.id]
  }
  return { current, busy, track, start, dismiss }
})
