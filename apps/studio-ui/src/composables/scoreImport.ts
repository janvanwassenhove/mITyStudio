import { useI18n } from 'vue-i18n'
import { api } from '../api/client'
import { useAiStore } from '../stores/ai'

export interface ScoreImport { project_id?: string; warnings: string[] }

/** Turning sheet music into a song. A photo or PDF takes minutes, so `say`
 * hears what is going on in the meantime. */
export function useScoreImport() {
  const { t } = useI18n()
  const ai = useAiStore()

  async function importScore(id: string, title: string, say: (text: string) => void, fresh = false) {
    say(t('assets.readingScore'))
    const timer = window.setInterval(async () => {
      try {
        const p = await api.get<{ stage: string; page: number; pages: number }>(`/scores/${id}/progress`)
        if (p.stage) say(t(`score.${p.stage}`, { page: p.page, pages: p.pages, name: ai.photo?.name ?? '' }))
      } catch { /* the import itself reports what goes wrong */ }
    }, 1500)
    try {
      return await api.post<ScoreImport>(`/scores/${id}/import`, { create_project: true, title, fresh })
    } finally { window.clearInterval(timer) }
  }

  /** Who reads a photo or PDF, and who pays. */
  function photoNote() {
    const p = ai.photo
    if (!p) return ''
    return p.ready ? t(`score.via.${p.billing}`, { name: p.name }) : t('score.none')
  }
  return { importScore, photoNote }
}
