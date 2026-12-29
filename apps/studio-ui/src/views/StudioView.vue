<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { ChevronDown } from 'lucide-vue-next'
import { useStudioStore } from '../stores/studio'
import { usePlaybackStore } from '../stores/playback'
import { resizer } from '../composables/resize'
import { showChat } from '../composables/uiPrefs'
import TransportControls from '../components/TransportControls.vue'
import TimelinePanel from '../components/TimelinePanel.vue'
import MixerPanel from '../components/MixerPanel.vue'
import ChatPanel from '../components/ChatPanel.vue'
import BaseDialog from '../components/BaseDialog.vue'
import ExportDialog from '../components/ExportDialog.vue'
import { useGenerationStore } from '../stores/generation'
import FullerBar from '../components/FullerBar.vue'
import GenerationBar from '../components/GenerationBar.vue'
import StartScreen from '../components/StartScreen.vue'
import TabBar from '../components/TabBar.vue'
import LyricsKaraokeView from '../components/LyricsKaraokeView.vue'
import TrackInspector from '../components/TrackInspector.vue'
import SampleList from '../components/SampleList.vue'
import ClipEditor from '../components/ClipEditor.vue'

const { t } = useI18n()
const studio = useStudioStore()
const playback = usePlaybackStore()
const generation = useGenerationStore()
const showExport = ref(false)

// Opening another song brings up that song's conversation. ChatPanel loads
// the per-project history itself.
watch(() => studio.project?.id, (id, prev) => {
  if (!id || id === prev) return
  showChat.value = true
  bottomTab.value = ''
})

// context-aware tab labels: show WHAT the Track/Editor tabs will act on
const selTrackName = computed(() =>
  studio.project?.tracks.find((x) => x.id === studio.selectedTrackId)?.name ?? '')
const selClipTrackName = computed(() => {
  const sel = studio.selectedClip
  if (!sel) return ''
  return studio.project?.tracks.find((x) => x.id === sel.trackId)?.name ?? ''
})
const short = (s: string) => (s.length > 12 ? s.slice(0, 11) + '…' : s)
// '' = closed: the tracks get the room until you ask for a tool
const bottomTab = ref('')
const bottomTabs = computed(() => [
  { id: 'track', label: t('studio.track'), context: short(selTrackName.value) },
  { id: 'editor', label: t('studio.editor'), context: short(selClipTrackName.value) },
  { id: 'lyrics', label: t('studio.lyrics') },
  { id: 'samples', label: t('studio.samples') },
  { id: 'mixer', label: t('studio.mixer') },
])

watch(() => studio.editorRequest, () => { bottomTab.value = 'editor' })
watch(() => studio.inspectorRequest, () => { bottomTab.value = 'track' })

// Notes needs a clip: take the one at the playhead, or the first
watch(bottomTab, (tab) => {
  if (tab !== 'editor' || studio.selectedClip) return
  const tracks = studio.project?.tracks ?? []
  const track = tracks.find((x) => x.id === studio.selectedTrackId && x.clips.length)
    ?? tracks.find((x) => x.clips.length)
  if (!track || !studio.manifest) return
  const beat = (playback.playhead * studio.manifest.bpm) / 60
  const clip = track.clips.find((c) => beat >= c.start_beat && beat < c.start_beat + c.duration_beats)
    ?? track.clips[0]
  studio.selectedTrackId = track.id
  studio.selectedClip = { trackId: track.id, clipId: clip.id }
})

const bottomH = ref(300)
const bottomSize = resizer(bottomH, 'y', -1, 150, () => window.innerHeight * 0.75)

// draggable chat width (persisted)
const rightW = ref(Number(localStorage.getItem('mity-w-right')) || 330)
watch(rightW, () => localStorage.setItem('mity-w-right', String(rightW.value)))

const sideMax = () => window.innerWidth * 0.45
const rightSize = resizer(rightW, 'x', -1, 240, sideMax)

// --- keyboard shortcuts -----------------------------------------------------
const showShortcuts = ref(false)

function inTextField(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement
  return ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable
}

async function deleteSelectedClip() {
  const p = studio.project
  const sel = studio.selectedClip
  if (!p || !sel) return
  const track = p.tracks.find((t) => t.id === sel.trackId)
  if (!track) return
  track.clips = track.clips.filter((c) => c.id !== sel.clipId)
  studio.selectedClip = null
  await studio.saveProject()
}

function onKeydown(e: KeyboardEvent) {
  if (inTextField(e) || !studio.project) return
  const mod = e.ctrlKey || e.metaKey
  if (e.code === 'Space') {
    // reached with the keyboard: Space presses that button, as everywhere
    if ((e.target as HTMLElement).closest('button, a, summary, [role]:not([role=log])')?.matches(':focus-visible')) return
    e.preventDefault()
    if (studio.manifest) playback.playing ? playback.pause() : void playback.play()
  } else if (generation.busy) {
    return
  } else if (mod && !e.shiftKey && e.key.toLowerCase() === 'z') {
    e.preventDefault()
    void studio.undo()
  } else if ((mod && e.shiftKey && e.key.toLowerCase() === 'z') ||
             (mod && e.key.toLowerCase() === 'y')) {
    e.preventDefault()
    void studio.redo()
  } else if ((e.key === 'Delete' || e.key === 'Backspace') && studio.selectedClip) {
    e.preventDefault()
    void deleteSelectedClip()
  } else if (e.key === '?') {
    showShortcuts.value = !showShortcuts.value
  }
}

// an AI app connected over MCP can change the open song at any time
let externalTimer = 0
let projectListTimer = 0

onMounted(async () => {
  externalTimer = window.setInterval(() => void studio.syncExternal(), 2500)
  projectListTimer = window.setInterval(
    () => void studio.refreshProjects().catch(() => {}), 10000)
  await studio.refreshProjects()
  window.addEventListener('keydown', onKeydown)
  // deep link: /?project=<id> opens a project directly (docs, screenshots)
  const wanted = new URLSearchParams(window.location.search).get('project')
  if (wanted) void studio.openProject(wanted)
})
onUnmounted(() => {
  window.clearInterval(externalTimer)
  window.clearInterval(projectListTimer)
  window.removeEventListener('keydown', onKeydown)
})

const SHORTCUTS = computed(() => [
  ['Space', t('shortcuts.playPause')],
  ['Ctrl+Z', t('shortcuts.undo')],
  ['Ctrl+Shift+Z / Ctrl+Y', t('shortcuts.redo')],
  ['Delete', t('shortcuts.deleteClip')],
  [t('shortcuts.dblClickClip'), t('shortcuts.openClipEditor')],
  [t('shortcuts.dblClickTrack'), t('shortcuts.openInspector')],
  [t('shortcuts.dragRuler'), t('shortcuts.scrub')],
  ['?', t('shortcuts.toggleHelp')],
])
</script>

<template>
  <StartScreen v-if="!studio.project" />
  <div v-else class="studio">
    <TransportControls @export="showExport = true" />
    <div class="body-row">
      <section class="center">
        <GenerationBar />
        <FullerBar v-if="!generation.current" />
        <div v-if="studio.saveError" class="err-box save-err" role="alert">
          <span><strong>{{ t('studio.saveFailed') }}</strong> {{ studio.saveError }}</span>
          <button @click="studio.saveProject().catch(() => {})">{{ t('studio.saveRetry') }}</button>
          <button @click="studio.discardUnsaved()">{{ t('studio.saveDiscard') }}</button>
        </div>
        <div v-if="studio.notices.length" class="warn-box save-err" role="status">
          <span><strong>{{ t('studio.importNotes') }}</strong> {{ studio.notices.join(' · ') }}</span>
          <button @click="studio.notices = []">{{ t('common.close') }}</button>
        </div>
        <div class="timeline panel" :inert="generation.busy"><TimelinePanel /></div>
        <div class="bottom panel" :inert="generation.busy" :style="bottomTab ? { height: bottomH + 'px' } : undefined">
          <div v-if="bottomTab" class="resize-handle" role="separator" tabindex="0" aria-orientation="horizontal"
               :title="t('studio.dragResize')" :aria-label="t('studio.dragResize')" :aria-valuenow="bottomH"
               @pointerdown="bottomSize.onPointerdown" @keydown="bottomSize.onKeydown" />
          <div class="tools" :class="{ open: bottomTab }">
            <TabBar v-model="bottomTab" collapsible :tabs="bottomTabs" :label="t('studio.bottomLabel')" />
            <button v-if="bottomTab" class="icon-btn" :title="t('common.close')" :aria-label="t('common.close')"
                    @click="bottomTab = ''"><ChevronDown :size="16" aria-hidden="true" /></button>
          </div>
          <MixerPanel v-if="bottomTab === 'mixer'" />
          <TrackInspector v-else-if="bottomTab === 'track'" />
          <ClipEditor v-else-if="bottomTab === 'editor'" />
          <SampleList v-else-if="bottomTab === 'samples'" for-song />
          <LyricsKaraokeView v-else-if="bottomTab === 'lyrics'" />
        </div>
      </section>
      <div v-if="showChat" class="vsplit" role="separator" tabindex="0" aria-orientation="vertical"
           :aria-label="t('studio.resizeRight')" :aria-valuenow="rightW"
           @pointerdown="rightSize.onPointerdown" @keydown="rightSize.onKeydown" />
      <aside v-if="showChat" class="rightbar panel" :aria-label="t('studio.chat')"
             :style="{ width: rightW + 'px' }">
        <ChatPanel :inert="generation.busy" />
      </aside>
    </div>

    <ExportDialog v-if="showExport" @close="showExport = false" />
    <!-- keyboard shortcuts reference (press ?) -->
    <BaseDialog v-if="showShortcuts" :title="t('shortcuts.title')" @close="showShortcuts = false">
      <table class="shortcuts">
        <tr v-for="[key, desc] in SHORTCUTS" :key="key">
          <td><kbd>{{ key }}</kbd></td>
          <td>{{ desc }}</td>
        </tr>
      </table>
    </BaseDialog>
  </div>
</template>

<style scoped>
.studio { display: flex; flex-direction: column; height: 100%; padding: 8px; gap: 8px; }
.body-row { flex: 1; display: flex; gap: 8px; min-height: 0; }
/* splitter occupies exactly one flex gap (8px) via negative margins */
.vsplit { flex: none; width: 8px; margin: 0 -8px; cursor: ew-resize; border-radius: 3px; z-index: 5; }
.vsplit:hover { background: var(--accent); opacity: 0.5; }
.center { flex: 1; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.save-err { display: flex; align-items: center; gap: 10px; flex: none; }
.save-err span { flex: 1; }
.timeline { flex: 1; min-height: 0; overflow: hidden; }
.bottom { flex: none; display: flex; flex-direction: column; overflow: hidden; position: relative; }
.resize-handle { height: 7px; cursor: ns-resize; flex: none; background: transparent; }
.resize-handle:hover { background: var(--accent); opacity: 0.5; }
.shortcuts td { padding: 3px 14px 3px 0; font-size: var(--font-sm); }
.shortcuts kbd { background: var(--bg-elevated); border: 1px solid var(--border); border-radius: 4px; padding: 1px 7px; font-size: var(--font-xs); }
.rightbar { flex: none; display: flex; flex-direction: column; overflow: hidden; position: relative; }
.tools { display: flex; align-items: center; justify-content: space-between; padding: 4px 6px; flex: none; }
.tools.open { border-bottom: 1px solid var(--border); }
</style>
