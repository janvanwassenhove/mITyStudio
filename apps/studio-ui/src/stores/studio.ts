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

  /** Load the outside version; the state before it stays reachable by undo. */
  async function pullExternal(id: string, revision: string) {
    const fresh = await api.get<SongProject>(`/projects/${id}`)
    const freshManifest = await api.get<PlaybackManifest>(`/projects/${id}/playback-manifest`)
    if (project.value?.id !== id) return
    if (lastSaved) {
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
    if (!id || loading.value || saving) return
    try {
      const revision = await fetchRevision(id)
      if (saving || loading.value || project.value?.id !== id) return
      if (revision !== externalRevision) await pullExternal(id, revision)
    } catch { /* backend briefly unreachable — next poll retries */ }
  }

  /** Save, unless an outside AI changed the project first: then take over
   *  that version instead of overwriting it. */
  async function putProject(data: SongProject): Promise<boolean> {
    saving++
    try {
      project.value = await api.put<SongProject>(`/projects/${data.id}`, data,
        { 'X-Mity-Revision': externalRevision })
      return true
    } catch (e) {
      if (!(e instanceof ApiError) || e.status !== 409) throw e
      await pullExternal(data.id, await fetchRevision(data.id))
      return false
    } finally {
      saving--
    }
  }

  async function restoreSnapshot(snap: string) {
    const data = JSON.parse(snap) as SongProject
    if (!await putProject(data)) return
    manifest.value = await api.get<PlaybackManifest>(`/projects/${data.id}/playback-manifest`)
    lastSaved = JSON.stringify(project.value)
  }

  async function undo() {
    const snap = undoStack.pop()
    if (!snap) return
    redoStack.push(lastSaved)
    await restoreSnapshot(snap)
    syncHistoryFlags()
  }

  async function redo() {
    const snap = redoStack.pop()
    if (!snap) return
    undoStack.push(lastSaved)
    await restoreSnapshot(snap)
    syncHistoryFlags()
  }

  async function openProject(id: string) {
    loading.value = true
    error.value = ''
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
    if (project.value) await openProject(project.value.id)
  }

  async function createProject(title: string, style = '', bpm = 120) {
    const p = await api.post<SongProject>('/projects', { title, style, bpm })
    await refreshProjects()
    await openProject(p.id)
    return p
  }

  async function saveProject() {
    if (!project.value) return
    const before = lastSaved
    if (!await putProject(project.value)) return
    if (before) {
      undoStack.push(before)
      if (undoStack.length > 50) undoStack.shift()
      redoStack.length = 0
    }
    manifest.value = await api.get<PlaybackManifest>(`/projects/${project.value.id}/playback-manifest`)
    lastSaved = JSON.stringify(project.value)
    syncHistoryFlags()
  }

  return {
    projects, project, manifest, selectedTrackId, selectedClip, editorRequest,
    inspectorRequest, timeMode, loading, error, openClipEditor,
    openTrackInspector, canUndo, canRedo, undo, redo,
    refreshProjects, openProject, reloadCurrent, createProject, saveProject,
    syncExternal,
  }
})
