<script setup lang="ts">
/** Everything you can put in a song: samples, instruments, sheet music.
 *  New files show up by themselves; adding is a button or a drop. */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Upload } from 'lucide-vue-next'
import { api, ApiError } from '../api/client'
import InstrumentList from '../components/InstrumentList.vue'
import SampleList from '../components/SampleList.vue'
import ScoreList from '../components/ScoreList.vue'
import TabBar from '../components/TabBar.vue'
import { useStudioStore } from '../stores/studio'

const { t } = useI18n()
const route = useRoute()
const router = useRouter()
const studio = useStudioStore()

const TABS = ['sample', 'instrument', 'score'] as const
type Tab = typeof TABS[number]
const tabs = computed(() => TABS.map((id) => ({ id, label: t(`assets.tab.${id}`) })))
// in the address, so back and a link bring you to the same list
const tab = computed<string>({
  get: () => TABS.includes(route.query.tab as Tab) ? route.query.tab as string : 'sample',
  set: (v) => { void router.replace({ query: { ...route.query, tab: v } }) },
})

const reload = ref(0)
const status = ref('')
const error = ref('')
const empty = ref(false)
watch(tab, () => { empty.value = false })

let gone = false
let timer = 0
onUnmounted(() => { gone = true; window.clearTimeout(timer) })

/** Files put in the folders by hand. Samples are listened to in the
 *  background; until that is done the list is refreshed now and then. */
async function look() {
  try {
    const r = await api.post<{ new: number; changed: number; missing: number; to_analyse: number }>('/assets/rescan')
    if (gone) return
    if (r.new || r.changed || r.missing || status.value) reload.value++
    status.value = r.to_analyse ? t('assets.listening', { n: r.to_analyse }) : ''
    if (r.to_analyse) timer = window.setTimeout(look, 4000)
  } catch { /* offline: the banner says so */ }
}
onMounted(look)

const TYPES: Record<Tab, string> = {
  sample: '.wav,.mp3,.flac,.ogg,.aiff,.aif,.m4a',
  instrument: '.sf2,.sf3',
  score: '.mid,.midi,.musicxml,.xml,.mxl,.gp3,.gp4,.gp5,.mscz,.pdf,.jpg,.jpeg,.png',
}
const ALL = Object.values(TYPES).join(',')
const typeOf = (name: string) => TABS.find((x) =>
  TYPES[x].split(',').includes('.' + (name.split('.').pop() ?? '').toLowerCase()))
const adding = ref(false)

async function add(files: File[]) {
  if (!files.length || adding.value) return
  adding.value = true
  error.value = ''
  const bad: string[] = []
  let last: Tab | undefined
  let done = 0
  for (const f of files) {
    status.value = t('assets.addingFile', { n: done + bad.length + 1, total: files.length, name: f.name })
    const type = typeOf(f.name)
    try {
      if (!type) throw new ApiError(422, t('assets.unknownType'))
      await api.upload(type === 'score' ? '/scores/upload' : '/assets/upload', f, f.name)
      last = type
      done++
    } catch (e) {
      bad.push(`${f.name}: ${e instanceof ApiError && typeof e.detail === 'string' ? e.detail : String(e)}`)
    }
  }
  adding.value = false
  error.value = bad.join(' · ')
  status.value = done ? t('assets.addedFiles', { n: done }, done) : ''
  reload.value++
  if (last) tab.value = last
  window.clearTimeout(timer)
  timer = window.setTimeout(look, 2500)
}
const input = ref<HTMLInputElement | null>(null)
function chosen(e: Event) {
  const el = e.target as HTMLInputElement
  void add([...(el.files ?? [])])
  el.value = ''
}

const over = ref(false)
function dragging(e: DragEvent) {
  if (!e.dataTransfer?.types.includes('Files')) return
  e.preventDefault()
  over.value = true
}
function drop(e: DragEvent) {
  e.preventDefault()
  over.value = false
  void add([...(e.dataTransfer?.files ?? [])])
}
</script>

<template>
  <div class="library" @dragover="dragging" @dragleave.self="over = false" @drop="drop">
    <header>
      <h1>{{ t('nav.assets') }}</h1>
      <TabBar v-model="tab" :tabs="tabs" :label="t('nav.assets')" />
      <span class="note grow" role="status">{{ status }}</span>
      <button v-if="studio.project" @click="router.push('/')">
        <ArrowLeft class="icon" :size="15" aria-hidden="true" /> {{ t('assets.backTo', { name: studio.project.title }) }}</button>
      <input ref="input" type="file" hidden multiple :accept="ALL" @change="chosen" />
      <button class="primary" :disabled="adding" @click="input?.click()">
        <Upload class="icon" :size="15" aria-hidden="true" /> {{ t('assets.addFiles') }}</button>
    </header>
    <p v-if="error" class="err-box" role="alert">{{ error }}</p>
    <div class="panel content" :class="{ over }">
      <SampleList v-if="tab === 'sample'" v-show="!empty" :reload="reload" @empty="empty = $event" />
      <InstrumentList v-else-if="tab === 'instrument'" :reload="reload" />
      <ScoreList v-else v-show="!empty" :reload="reload" @empty="empty = $event" />
      <div v-if="empty" class="empty">
        <p>{{ t(`assets.empty.${tab}`) }}</p>
        <button class="primary" @click="input?.click()"><Upload class="icon" :size="15" aria-hidden="true" /> {{ t('assets.addFiles') }}</button>
      </div>
      <div v-if="over" class="dropping" aria-hidden="true">{{ t('assets.dropHere') }}</div>
    </div>
    <p class="note foot">{{ t(`assets.folder.${tab}`) }}
      <template v-if="!studio.project && tab !== 'score'">{{ t('assets.openSongFirst') }}</template></p>
  </div>
</template>

<style scoped>
.library { display: flex; flex-direction: column; height: 100%; max-width: 1180px; margin: 0 auto; padding: 18px 20px 10px; gap: 12px; }
header { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; flex: none; }
h1 { margin: 0; font-size: var(--font-xl); }
.grow { flex: 1; min-width: 60px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.content { flex: 1; min-height: 0; position: relative; overflow: hidden; }
.content.over { border-color: var(--accent); }
.dropping { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; font-size: var(--font-lg); font-weight: 600;
  background: color-mix(in srgb, var(--bg-panel) 88%, transparent); border: 2px dashed var(--accent); border-radius: inherit; pointer-events: none; }
.empty { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px; height: 100%; padding: 24px; text-align: center; }
.empty p { margin: 0; max-width: 52ch; line-height: 1.6; }
.foot { flex: none; }
</style>
