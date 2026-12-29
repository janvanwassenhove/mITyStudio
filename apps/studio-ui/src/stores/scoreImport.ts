import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, ApiError } from '../api/client'
import type { Asset } from '../api/types'
import { i18n } from '../i18n'
import { useAiStore } from './ai'
import { useStudioStore } from './studio'

export interface ScoreJob {
  assetId: string
  name: string
  status: 'running' | 'done' | 'error'
  text: string        // what is being done, or what went wrong
  value: number       // 0-1
  seconds: number
  songId: string
  notes: string[]
}

/** Turning sheet music into a song. A photo or PDF takes minutes and goes on
 *  whatever screen is open, so it lives here and not in a screen. */
export const useScoreImportStore = defineStore('scoreImport', () => {
  const t = i18n.global.t
  const ai = useAiStore()
  const studio = useStudioStore()
  const current = ref<ScoreJob | null>(null)          // the bar at the top
  const jobs = ref<Record<string, ScoreJob>>({})      // by score, for its card
  const busy = computed(() => current.value?.status === 'running')

  /** `from` is a score you have, or a file to add first. */
  async function start(from: Asset | File, name: string, fresh = false): Promise<ScoreJob | null> {
    if (busy.value) return null
    current.value = { assetId: '', name, status: 'running', text: t('assets.readingScore'),
                      value: 0, seconds: 0, songId: '', notes: [] }
    const job = current.value
    const began = Date.now()
    const timer = window.setInterval(async () => {
      job.seconds = Math.round((Date.now() - began) / 1000)
      if (!job.assetId) return
      try {
        const p = await api.get<{ stage: string; page: number; pages: number; value?: number }>(
          `/scores/${job.assetId}/progress`)
        if (!p.stage || job.status !== 'running') return
        job.text = t(`score.${p.stage}`, { page: p.page, pages: p.pages, name: ai.photo?.name ?? '' })
        job.value = Math.max(job.value, p.value ?? 0)
      } catch { /* the import itself reports what goes wrong */ }
    }, 1000)
    try {
      const asset = from instanceof File ? await api.upload<Asset>('/scores/upload', from, from.name) : from
      job.assetId = asset.id
      jobs.value[asset.id] = job
      const r = await api.post<{ project_id?: string; warnings: string[] }>(
        `/scores/${asset.id}/import`, { create_project: true, title: name, fresh })
      if (!r.project_id) throw new ApiError(422, r.warnings.join('; ') || t('start.scoreFailed'))
      Object.assign(job, { status: 'done', text: t('assets.songCreated'), value: 1,
                           songId: r.project_id, notes: r.warnings })
      void studio.refreshProjects().catch(() => {})
    } catch (e) {
      const d = e instanceof ApiError ? e.detail as unknown : null
      const why = (d as { warnings?: string[] } | null)?.warnings?.join('; ')
      Object.assign(job, { status: 'error', text: why || (typeof d === 'string' ? d : String(e)) })
    } finally { window.clearInterval(timer) }
    return job
  }

  async function open(job: ScoreJob) {
    if (current.value === job) current.value = null
    await studio.openProject(job.songId)
    studio.notices = job.notes
  }

  /** Who reads a photo or PDF, and who pays. */
  function photoNote() {
    const p = ai.photo
    if (!p) return ''
    return p.ready ? t(`score.via.${p.billing}`, { name: p.name }) : t('score.none')
  }
  const dismiss = () => { if (!busy.value) current.value = null }
  return { current, jobs, busy, start, open, dismiss, photoNote }
})
