<script setup lang="ts">
/** First thing you see: say what you want to hear. Everything else is second. */
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { Ellipsis, FileMusic, Music, PackageOpen, Plus, Sparkles } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import type { Asset, ProjectSummary } from '../api/types'
import { confirmAction } from '../composables/confirm'
import { useMenu } from '../composables/menu'
import { useAiStore } from '../stores/ai'
import { useGenerationStore } from '../stores/generation'
import { useStudioStore } from '../stores/studio'
import AiBadge from './AiBadge.vue'
import ContextMenu from './ContextMenu.vue'

const { t } = useI18n()
const studio = useStudioStore()
const generation = useGenerationStore()
const ai = useAiStore()

const EXAMPLES = ['pop', 'jazz', 'ballad'] as const
const wish = ref('')
const wishEl = ref<HTMLTextAreaElement | null>(null)
const busy = ref('')          // what is being done right now, in words
const error = ref('')
const showAll = ref(false)
const RECENT = 6
const recent = computed(() =>
  showAll.value ? studio.projects : studio.projects.slice(0, RECENT))

function useExample(key: string) {
  wish.value = t('start.ex.' + key)
  wishEl.value?.focus()
}

async function run(label: string, work: () => Promise<void>) {
  busy.value = label
  error.value = ''
  try { await work() } catch (e) {
    error.value = e instanceof ApiError && typeof e.detail === 'string' ? e.detail : String(e)
  } finally { busy.value = '' }
}

const titleFrom = (text: string) => {
  const line = text.trim().split('\n')[0]
  return line.length > 48 ? line.slice(0, 47).trimEnd() + '…' : line
}

function makeSong() {
  const text = wish.value.trim()
  if (!text || busy.value || ai.blocked) return
  void run(t('start.starting'), async () => {
    const p = await studio.createProject(titleFrom(text))
    await generation.start(p.id, text)
  })
}

function makeEmpty() {
  void run(t('start.starting'), async () => { await studio.createProject(t('start.untitled')) })
}

const scoreInput = ref<HTMLInputElement | null>(null)
function fromScore(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  void run(t('assets.readingScore'), async () => {
    const asset = await api.upload<Asset>('/scores/upload', f, f.name)
    const r = await api.post<{ project_id?: string; warnings: string[] }>(
      `/scores/${asset.id}/import`,
      { create_project: true, title: f.name.replace(/\.[^.]+$/, '') })
    if (!r.project_id) throw new ApiError(422, r.warnings.join('; ') || t('start.scoreFailed'))
    await studio.refreshProjects()
    await studio.openProject(r.project_id)
    studio.notices = r.warnings
  })
}

const bundleInput = ref<HTMLInputElement | null>(null)
function fromBundle(e: Event) {
  const input = e.target as HTMLInputElement
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  void run(t('ctx.importing'), async () => {
    const r = await api.upload<{ project_id: string; warnings?: string[] }>('/projects/import', f, f.name)
    await studio.refreshProjects()
    await studio.openProject(r.project_id)
    studio.notices = r.warnings ?? []
  })
}

// --- the songs you already have ---
const { menu, openMenu } = useMenu()
// inline rename: Electron does not support window.prompt()
const renamingId = ref('')
const renameDraft = ref('')

function projectMenu(e: MouseEvent, p: ProjectSummary) {
  openMenu(e, [
    { label: t('ctx.rename'), action: () => startRename(p) },
    { label: t('ctx.exportBundle'),
      action: () => { window.open(`/api/projects/${p.id}/export/bundle`, '_blank') } },
    { label: t('ctx.delete'), danger: true, action: () => void remove(p) },
  ])
}

function startRename(p: ProjectSummary) {
  renamingId.value = p.id
  renameDraft.value = p.title
  void nextTick(() => document.getElementById('rename-' + p.id)?.focus())
}

function commitRename(p: ProjectSummary) {
  if (renamingId.value !== p.id) return      // Escape already cancelled it
  const title = renameDraft.value.trim()
  renamingId.value = ''
  if (!title || title === p.title) return
  void run('', async () => {
    const proj = await api.get<{ [k: string]: unknown }>(`/projects/${p.id}`)
    proj.title = title
    await api.put(`/projects/${p.id}`, proj)
    await studio.refreshProjects()
  })
}

async function remove(p: ProjectSummary) {
  const ok = await confirmAction({ title: t('ctx.deleteTitle', { name: p.title }),
                                   body: t('ctx.deleteBody'), action: t('common.delete') })
  if (!ok) return
  await run('', async () => {
    await api.del(`/projects/${p.id}`)
    await studio.refreshProjects()
  })
}

const photoNote = computed(() => {
  const p = ai.photo
  if (!p) return ''
  return p.ready ? t('start.photoVia', { name: p.name }) : t('start.photoNone')
})
</script>

<template>
  <div class="start">
    <div class="inner">
      <section class="hero panel">
        <h1><label for="wish">{{ t('start.title') }}</label></h1>
        <textarea id="wish" ref="wishEl" v-model="wish" rows="3" :placeholder="t('start.placeholder')"
                  @keydown.enter.exact.prevent="makeSong" />
        <div class="examples">
          <span class="note">{{ t('start.try') }}</span>
          <button v-for="k in EXAMPLES" :key="k" class="chip" @click="useExample(k)">{{ t('start.ex.' + k) }}</button>
        </div>
        <div class="go">
          <AiBadge class="who" />
          <button class="primary big" :disabled="!wish.trim() || !!busy || ai.blocked" @click="makeSong">
            <Sparkles class="icon" :size="18" aria-hidden="true" /> {{ t('start.make') }}</button>
        </div>
        <p v-if="ai.blocked" class="err-box">{{ t('start.blocked') }}
          <RouterLink to="/settings#ai">{{ t('ai.fix') }}</RouterLink></p>
        <p v-if="busy" class="note" role="status">{{ busy }}</p>
        <p v-if="error || studio.error" class="err-box" role="alert">{{ error || studio.error }}</p>
      </section>

      <section class="other">
        <h2>{{ t('start.other') }}</h2>
        <div class="ways">
          <button :disabled="!!busy" @click="makeEmpty">
            <Plus :size="20" aria-hidden="true" /><span><strong>{{ t('start.empty') }}</strong>
              <span class="note">{{ t('start.emptyNote') }}</span></span></button>
          <button :disabled="!!busy" @click="scoreInput?.click()">
            <FileMusic :size="20" aria-hidden="true" /><span><strong>{{ t('start.score') }}</strong>
              <span class="note">{{ t('start.scoreNote') }} {{ photoNote }}</span></span></button>
          <button :disabled="!!busy" @click="bundleInput?.click()">
            <PackageOpen :size="20" aria-hidden="true" /><span><strong>{{ t('start.bundle') }}</strong>
              <span class="note">{{ t('start.bundleNote') }}</span></span></button>
        </div>
        <input ref="scoreInput" type="file" hidden
               accept=".mid,.midi,.musicxml,.xml,.mxl,.gp3,.gp4,.gp5,.mscz,.pdf,.jpg,.jpeg,.png" @change="fromScore" />
        <input ref="bundleInput" type="file" hidden accept=".zip" @change="fromBundle" />
      </section>

      <section v-if="studio.projects.length">
        <h2>{{ t('start.recent') }}</h2>
        <ul class="songs">
          <li v-for="p in recent" :key="p.id" @contextmenu="projectMenu($event, p)">
            <input v-if="renamingId === p.id" :id="'rename-' + p.id" v-model="renameDraft"
                   :aria-label="t('ctx.renamePrompt')"
                   @keyup.enter="($event.target as HTMLInputElement).blur()"
                   @keyup.esc="renamingId = ''" @blur="commitRename(p)" />
            <button v-else class="song" @click="studio.openProject(p.id)">
              <Music :size="18" aria-hidden="true" />
              <span><strong>{{ p.title }}</strong>
                <span class="note">{{ p.bpm }} BPM · {{ t('sidebar.trackCount', { n: p.track_count }, p.track_count) }}</span></span>
            </button>
            <button v-if="renamingId !== p.id" class="icon-btn" aria-haspopup="menu" :aria-label="t('ctx.more', { name: p.title })"
                    :title="t('ctx.more', { name: p.title })" @click="projectMenu($event, p)">
              <Ellipsis :size="16" aria-hidden="true" /></button>
          </li>
        </ul>
        <ContextMenu v-if="menu" v-bind="menu" @close="menu = null" />
        <button v-if="studio.projects.length > RECENT" class="link" @click="showAll = !showAll">
          {{ showAll ? t('start.less') : t('start.all', { n: studio.projects.length }) }}</button>
      </section>
    </div>
  </div>
</template>

<style scoped>
.start { height: 100%; overflow-y: auto; padding: 32px 20px; }
.inner { max-width: 860px; margin: 0 auto; display: flex; flex-direction: column; gap: 28px; }
.hero { padding: 26px; display: flex; flex-direction: column; gap: 14px; }
h1 { margin: 0; font-size: var(--font-xl); }
h2 { margin: 0 0 10px; font-size: var(--font-lg); }
textarea { font-size: var(--font-lg); line-height: 1.5; resize: vertical; padding: 12px 14px; }
.examples { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.chip { border-radius: 16px; font-size: var(--font-sm); padding: 5px 12px; }
.go { display: flex; gap: 14px; align-items: stretch; flex-wrap: wrap; }
.who { flex: 1; min-width: 240px; }
.big { font-size: var(--font-lg); font-weight: 600; padding: 12px 22px; }
.ways, .songs { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 10px; }
.songs { list-style: none; margin: 0; padding: 0; }
.ways button, .songs .song {
  width: 100%; height: 100%; display: flex; gap: 12px; align-items: flex-start; text-align: left; padding: 12px 14px;
  background: var(--bg-panel);
}
.ways svg, .song svg { color: var(--accent); flex: none; margin-top: 1px; }
.ways button > span, .song > span { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.songs li { position: relative; min-width: 0; }
.songs li > input { width: 100%; height: 100%; min-height: 56px; }
.songs .song { padding-right: 44px; }
.songs .icon-btn { position: absolute; right: 8px; top: 12px; }
.songs strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
