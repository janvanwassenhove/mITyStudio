import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api, ApiError } from '../api/client'
import type { PlaybackManifest, ProjectSummary, SongProject } from '../api/types'

export const useStudioStore = defineStore('studio', () => {
  const projects = ref<ProjectSummary[]>([])
  const project = ref<SongProject | null>(null)
  const manifest = ref<PlaybackManifest | null>(null)
  const selectedTrackId = ref<string | null>(null)
  const selectedClip = ref<{ trackId: string; clipId: string } | null>(null)
  const editorRequest = ref(0)     // bumped to open the clip editor tab
  const inspectorRequest = ref(0)  // bumped to open the track inspector tab
  const timeMode = ref<'bars' | 'seconds'>('bars')

  function openTrackInspector(trackId: string) {
    selectedTrackId.value = trackId
    inspectorRequest.value++
  }
  const loading = ref(false)
  const error = ref('')
  const saveError = ref('')   // the last change did not reach the disk
  const savePending = ref(false)
  const notices = ref<string[]>([])   // things to know about the song just opened

  function openClipEditor(trackId: string, clipId: string) {
    selectedTrackId.value = trackId
    selectedClip.value = { trackId, clipId }
    editorRequest.value++
  }

  async function refreshProjects() {
    projects.value = await api.get<ProjectSummary[]>('/projects')
  }

  // --- undo/redo: a snapshot of every saved state this session (cap 50) ---
  const undoStack: string[] = []
  const redoStack: string[] = []
  const canUndo = ref(false)
  const canRedo = ref(false)
  let lastSaved = ''

  function syncHistoryFlags() {
    canUndo.value = undoStack.length > 0
    canRedo.value = redoStack.length > 0
  }

  // --- changes made outside the studio (an AI app connected over MCP) ---
  let externalRevision = ''
  let saving = 0

  async function fetchRevision(id: string) {
    return (await api.get<{ revision: string }>(`/projects/${id}/external-revision`)).revision
  }

  /** Rendering and exporting also write to the project; that is no edit. */
  function withoutRender(json: string): string {
    const { stems, midi_files, render_status, updated_at, ...rest } = JSON.parse(json)
    return JSON.stringify(rest)
  }

  /** Load the outside version; the state before it stays reachable by undo. */
  async function pullExternal(id: string, revision: string) {
    const fresh = await api.get<SongProject>(`/projects/${id}`)
    const freshManifest = await api.get<PlaybackManifest>(`/projects/${id}/playback-manifest`)
    if (project.value?.id !== id) return
    if (lastSaved && withoutRender(lastSaved) !== withoutRender(JSON.stringify(fresh))) {
      undoStack.push(lastSaved)
      if (undoStack.length > 50) undoStack.shift()
      redoStack.length = 0
    }
    project.value = fresh
    manifest.value = freshManifest
    externalRevision = revision
    lastSaved = JSON.stringify(fresh)
    syncHistoryFlags()
  }

  async function syncExternal() {
    const id = project.value?.id
    if (!id || loading.value || saving || savePending.value) return
    try {
      const revision = await fetchRevision(id)
      if (saving || loading.value || project.value?.id !== id) return
      if (revision !== externalRevision) await pullExternal(id, revision)
    } catch { /* backend briefly unreachable — next poll retries */ }
  }

  /** Save, unless an outside AI changed the project first: then take over
   *  that version instead of overwriting it. Gives the saved version. */
  async function putProject(data: SongProject): Promise<SongProject | null> {
    saving++
    const before = JSON.stringify(project.value)
    try {
      const saved = await api.put<SongProject>(`/projects/${data.id}`, data,
        { 'X-Mity-Revision': externalRevision })
      // closed meanwhile: do not reopen it. Edited meanwhile: keep the newer
      // edit, its own save is on the way.
      if (project.value?.id === data.id && JSON.stringify(project.value) === before) {
        project.value = saved
      }
      return saved
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 409) throw e
      await pullExternal(data.id, await fetchRevision(data.id))
      return null
    } finally {
      saving--
    }
  }

  async function restoreSnapshot(snap: string) {
    const data = JSON.parse(snap) as SongProject
    const saved = await putProject(data)
    if (!saved) return
    lastSaved = JSON.stringify(saved)
    await loadManifest(data.id)
  }

  async function loadManifest(id: string) {
    const m = await api.get<PlaybackManifest>(`/projects/${id}/playback-manifest`)
    if (project.value?.id === id) manifest.value = m
  }

  async function undo() {
    await flushSave()
    const snap = undoStack.pop()
    if (!snap) return
    redoStack.push(lastSaved)
    await restoreSnapshot(snap)
    syncHistoryFlags()
  }

  async function redo() {
    await flushSave()
    const snap = redoStack.pop()
    if (!snap) return
    undoStack.push(lastSaved)
    await restoreSnapshot(snap)
    syncHistoryFlags()
  }

  async function openProject(id: string) {
    loading.value = true
    error.value = saveError.value = ''
    notices.value = []
    try {
      // revision first: a change in between is then picked up by the next poll
      externalRevision = await fetchRevision(id)
      project.value = await api.get<SongProject>(`/projects/${id}`)
      manifest.value = await api.get<PlaybackManifest>(`/projects/${id}/playback-manifest`)
      undoStack.length = 0
      redoStack.length = 0
      lastSaved = JSON.stringify(project.value)
      syncHistoryFlags()
    } catch (e) {
      error.value = String(e)
    } finally {
      loading.value = false
    }
  }

  async function reloadCurrent() {
    const id = project.value?.id
    if (!id) return
    if (loading.value) return openProject(id)
    // not openProject(): that clears undo, and a change made by the AI is
    // exactly the kind of change you want to be able to take back
    await pullExternal(id, await fetchRevision(id))
  }

  /** Give up the unsaved change and take the song as it is on disk. */
  async function discardUnsaved() {
    if (!project.value) return
    window.clearTimeout(timer)
    timer = 0
    chain = Promise.resolve()
    savePending.value = false
    await openProject(project.value.id)
  }

  /** Back to the songs, once the last change is safe. If that fails the song
   *  stays open, with the message that says what to do. */
  async function closeProject() {
    try {
      if (saveError.value) await saveProject()
      else await flushSave()
    } catch { return }
    saveError.value = ''
    project.value = null
    manifest.value = null
    selectedTrackId.value = null
    selectedClip.value = null
  }

  async function createProject(title: string, style = '', bpm = 120) {
    const p = await api.post<SongProject>('/projects', { title, style, bpm })
    await refreshProjects()
    await openProject(p.id)
    return p
  }

  // --- saving: one at a time, in order, always the newest state ---
  let chain: Promise<void> = Promise.resolve()
  let timer = 0

  function saveProject(): Promise<void> {
    window.clearTimeout(timer)
    timer = 0
    savePending.value = true
    const run: Promise<void> = chain.catch(() => {}).then(saveNow).finally(() => {
      if (chain === run && !timer) savePending.value = false
    })
    chain = run
    return run
  }

  /** Save shortly after the last change: for sliders, dragging, held keys. */
  function queueSave() {
    window.clearTimeout(timer)
    savePending.value = true
    timer = window.setTimeout(() => void saveProject().catch(() => {}), 400)
  }

  async function flushSave() {
    if (timer) await saveProject()
    else await chain
  }

  async function saveNow() {
    if (!project.value) return
    const id = project.value.id
    const before = lastSaved
    let saved: SongProject | null
    try {
      saved = await putProject(project.value)
      saveError.value = ''
    } catch (e) {
      saveError.value = e instanceof ApiError ? [e.detail].flat().map(String).join('; ') : String(e)
      throw e
    }
    if (!saved) return
    lastSaved = JSON.stringify(saved)
    if (before && withoutRender(before) !== withoutRender(lastSaved)) {
      undoStack.push(before)
      if (undoStack.length > 50) undoStack.shift()
      redoStack.length = 0
    }
    syncHistoryFlags()
    await loadManifest(id)
  }

  return {
    projects, project, manifest, selectedTrackId, selectedClip, editorRequest,
    inspectorRequest, timeMode, loading, error, saveError, savePending, notices, discardUnsaved, openClipEditor,
    openTrackInspector, canUndo, canRedo, undo, redo,
    refreshProjects, openProject, closeProject, reloadCurrent, createProject, saveProject, queueSave, flushSave,
    syncExternal,
  }
})
