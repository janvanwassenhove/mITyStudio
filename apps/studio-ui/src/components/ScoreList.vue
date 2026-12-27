<script setup lang="ts">
/** Your sheet music, and one button to make a song of it. */
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { Eye, FileMusic, FileText, Music } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import type { Asset } from '../api/types'
import { useScoreImport } from '../composables/scoreImport'
import { useAiStore } from '../stores/ai'
import { useStudioStore } from '../stores/studio'
import BaseDialog from './BaseDialog.vue'

const props = defineProps<{ reload?: number }>()
const emit = defineEmits<{ empty: [boolean] }>()
const { t } = useI18n()
const router = useRouter()
const ai = useAiStore()
const studio = useStudioStore()
const { importScore, photoNote } = useScoreImport()

const PICTURES = ['.jpg', '.jpeg', '.png']
const needsAi = (a: Asset) => a.extension === '.pdf' || PICTURES.includes(a.extension)
const fileUrl = (a: Asset) => `/api/assets/${a.id}/file`
// an upload gets a date behind its name; that is for the computer, not for you
const title = (a: Asset) => a.filename.replace(/\.[^.]+$/, '').replace(/_\d{8}-\d{6}$/, '').replace(/_/g, ' ').trim()

const scores = ref<Asset[]>([])
async function load() {
  scores.value = (await api.get<Asset[]>('/assets/scores')).filter((a) => !a.is_missing)
  emit('empty', !scores.value.length)
}
onMounted(() => { void load(); void ai.refresh() })
watch(() => props.reload, load)

const viewing = ref<Asset | null>(null)
interface Result { text: string; bad?: boolean; song?: string; notes: string[] }
const results = ref<Record<string, Result>>({})
const busy = ref('')

async function make(a: Asset, fresh = false) {
  busy.value = a.id
  const say = (text: string) => { results.value[a.id] = { text, notes: [] } }
  try {
    const r = await importScore(a.id, title(a), say, fresh)
    results.value[a.id] = r.project_id
      ? { text: t('assets.songCreated'), song: r.project_id, notes: r.warnings }
      : { text: r.warnings.join('; ') || t('start.scoreFailed'), bad: true, notes: [] }
    if (r.project_id) await studio.refreshProjects()
  } catch (e) {
    results.value[a.id] = { bad: true, notes: [],
      text: e instanceof ApiError && typeof e.detail === 'string' ? e.detail : String(e) }
  } finally { busy.value = '' }
}
async function open(r: Result) {
  await studio.openProject(r.song!)
  studio.notices = r.notes
  void router.push('/')
}
</script>

<template>
  <div class="scores">
    <p v-if="scores.some(needsAi)" class="note">{{ photoNote() }}
      <RouterLink v-if="ai.photo && !ai.photo.ready" to="/settings#ai">{{ t('ai.fix') }}</RouterLink></p>
    <article v-for="a in scores" :key="a.id" class="panel">
      <button class="thumb" :disabled="!needsAi(a)" :aria-label="t('assets.view', { name: title(a) })" @click="viewing = a">
        <img v-if="PICTURES.includes(a.extension)" :src="fileUrl(a)" alt="" loading="lazy" />
        <component :is="a.extension === '.pdf' ? FileText : FileMusic" v-else :size="34" aria-hidden="true" />
      </button>
      <div class="txt">
        <h2 :title="a.filename">{{ title(a) }}</h2>
        <p class="note">{{ a.extension.slice(1).toUpperCase() }}</p>
        <p v-if="results[a.id]" :class="results[a.id].bad ? 'err-box' : 'note'" role="status">{{ results[a.id].text }}</p>
        <ul v-if="results[a.id]?.notes.length" class="note">
          <li v-for="n in results[a.id].notes" :key="n">{{ n }}</li></ul>
        <div class="acts">
          <template v-if="results[a.id]?.song">
            <button class="primary" @click="open(results[a.id])">{{ t('assets.openInStudio') }}</button>
            <button v-if="needsAi(a)" :disabled="!!busy" @click="make(a, true)">{{ t('score.again') }}</button>
          </template>
          <button v-else class="primary" :disabled="!!busy || (needsAi(a) && !ai.photo?.ready)" @click="make(a)">
            <Music class="icon" :size="15" aria-hidden="true" /> {{ busy === a.id ? t('assets.reading') : t('assets.turnIntoSong') }}</button>
          <button v-if="needsAi(a)" @click="viewing = a"><Eye class="icon" :size="15" aria-hidden="true" /> {{ t('assets.show') }}</button>
        </div>
      </div>
    </article>
    <BaseDialog v-if="viewing" :title="title(viewing)" :width="900" @close="viewing = null">
      <iframe v-if="viewing.extension === '.pdf'" :src="fileUrl(viewing)" :title="title(viewing)" />
      <img v-else class="full" :src="fileUrl(viewing)" :alt="title(viewing)" />
    </BaseDialog>
  </div>
</template>

<style scoped>
.scores { overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 12px; height: 100%; }
article { display: flex; gap: 18px; padding: 14px; flex: none; }
.thumb { width: 104px; height: 128px; padding: 0; flex: none; overflow: hidden; display: flex; align-items: center; justify-content: center; color: var(--text-dim); }
.thumb img { width: 100%; height: 100%; object-fit: cover; object-position: top; }
.thumb:disabled { opacity: 1; }
.txt { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
h2 { margin: 0; font-size: var(--font-lg); overflow-wrap: anywhere; }
ul { margin: 0; padding-left: 18px; }
.acts { display: flex; gap: 8px; flex-wrap: wrap; margin-top: auto; padding-top: 6px; }
iframe { width: 100%; height: 74vh; border: 0; background: #fff; border-radius: var(--radius-md); }
.full { max-width: 100%; }
</style>
