import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { api } from '../api/client'
import type { PlaybackManifest } from '../api/types'
import * as synth from '../lib/synth'
import { useStudioStore } from './studio'

const NOT_IN_BAND = ['band', 'sample', 'lead_vocal', 'backing_vocal']

/**
 * Playback engine.
 * - If the project has rendered stems, they are played via Web Audio with
 *   per-track gain/pan taken from the manifest mixer state.
 * - Without stems, the transport still runs a synchronized clock so the
 *   playhead, timeline and karaoke view work.
 * All timing comes from the PlaybackManifest; nothing is guessed here.
 */
export const usePlaybackStore = defineStore('playback', () => {
  const studio = useStudioStore()

  const playing = ref(false)
  const playhead = ref(0) // seconds
  const stemsLoaded = ref(0)
  // Both by song: another song must not have to wait for this one.
  const loadingId = ref('')         // play was pressed, the sound is on its way
  const preparingId = ref('')       // auto-render in progress
  const isOpen = (id: string) => !!id && studio.manifest?.project_id === id
  const loading = computed(() => isOpen(loadingId.value))
  const preparing = computed(() => isOpen(preparingId.value))
  const singing = ref(false)        // the singer takes minutes: never blocks playing
  const singingStopped = ref(false) // by the user: wait until they ask again
  let singNext = ''                 // the song that asked while it was singing
  const renderWarnings = ref<string[]>([])
  const metronome = ref(false)

  // --- metronome: lookahead-scheduled clicks via WebAudio ---
  let metroTimer: number | null = null
  let nextBeatIndex = 0

  function metroClick(when: number, accent: boolean) {
    if (!ctx) return
    const osc = ctx.createOscillator()
    const g = ctx.createGain()
    osc.frequency.value = accent ? 1568 : 1046
    g.gain.setValueAtTime(0.22, when)
    g.gain.exponentialRampToValueAtTime(0.001, when + 0.05)
    osc.connect(g).connect(ctx.destination)
    osc.start(when)
    osc.stop(when + 0.06)
  }

  function startMetronome() {
    const m = studio.manifest
    if (!ctx || !m || metroTimer !== null) return
    const spb = 60 / m.bpm
    nextBeatIndex = Math.ceil((playhead.value - 1e-6) / spb)
    metroTimer = window.setInterval(() => {
      if (!ctx || !playing.value || !metronome.value) return
      const songNow = startedAtSongTime + (ctx.currentTime - startedAtCtxTime)
      while (nextBeatIndex * spb < songNow + 0.15) {
        const beatTime = nextBeatIndex * spb
        if (beatTime >= songNow - 0.02) {
          metroClick(startedAtCtxTime + (beatTime - startedAtSongTime),
                     nextBeatIndex % m.beats_per_bar === 0)
        }
        nextBeatIndex++
      }
    }, 60)
  }

  function stopMetronome() {
    if (metroTimer !== null) {
      clearInterval(metroTimer)
      metroTimer = null
    }
  }

  watch(metronome, (on) => {
    if (on && playing.value) startMetronome()
    if (!on) stopMetronome()
  })

  let ctx: AudioContext | null = null
  let sources: AudioBufferSourceNode[] = []
  let sourceOf = new Map<string, AudioBufferSourceNode>() // track_id -> what plays now
  let buffers = new Map<string, AudioBuffer>() // track_id -> buffer
  let startedAtCtxTime = 0
  let startedAtSongTime = 0
  let raf = 0

  // Persistent per-track gain/pan chains + master gain. Sources plug into
  // these, so mixer changes (volume/pan/mute/solo/master) apply LIVE during
  // playback instead of only on the next play.
  let trackChains = new Map<string, { gain: GainNode; pan: StereoPannerNode }>()
  let masterGain: GainNode | null = null
  let glueIn: AudioNode | null = null
  let limiterIn: AudioNode | null = null

  function ensureMaster(): GainNode {
    if (!masterGain) {
      masterGain = ctx!.createGain()
      // the export has a limiter too: several loud tracks must not crackle
      const limiter = ctx!.createDynamicsCompressor()
      limiter.threshold.value = -2
      limiter.knee.value = 0
      limiter.ratio.value = 20
      limiter.attack.value = 0.002
      limiter.release.value = 0.12
      limiter.connect(ctx!.destination)
      limiterIn = limiter
      glueIn = makeGlue(limiter)
      applyGlue()
    }
    return masterGain
  }

  /** The whole band held together, as in the export (render/effects.py). */
  function makeGlue(to: AudioNode): AudioNode {
    const press = ctx!.createDynamicsCompressor()
    press.threshold.value = -20
    press.knee.value = 0
    press.ratio.value = 1.8
    press.attack.value = 0.03
    press.release.value = 0.2
    // the browser turns up what it pressed down, the export does not
    const level = ctx!.createGain()
    level.gain.value = 10 ** (-0.6 * 20 * (1 - 1 / 1.8) / 20)
    const warmth = ctx!.createWaveShaper()
    const drive = 1.35
    warmth.curve = Float32Array.from({ length: 2049 },
      (_, i) => Math.tanh((i / 1024 - 1) * drive) / Math.tanh(drive))
    press.connect(level).connect(warmth).connect(to)
    return press
  }

  function applyGlue() {
    if (!masterGain || !glueIn || !limiterIn) return
    masterGain.disconnect()
    masterGain.connect(studio.project?.mix_settings.glue ? glueIn : limiterIn)
  }
  watch(() => studio.project?.mix_settings.glue, applyGlue)

  function ensureChain(trackId: string) {
    let c = trackChains.get(trackId)
    if (!c) {
      const gain = ctx!.createGain()
      const pan = ctx!.createStereoPanner()
      gain.connect(pan).connect(ensureMaster())
      c = { gain, pan }
      trackChains.set(trackId, c)
    }
    return c
  }

  /** Current mixer state, live from the project being edited (mixer faders
   *  write there immediately), falling back to the manifest snapshot. */
  function mixerTracks(): { id: string; type: string; volume: number; pan: number;
                            mute: boolean; solo: boolean }[] {
    const p = studio.project
    if (p) return p.tracks.map((t) => ({ id: t.id, type: t.track_type, volume: t.volume,
      pan: t.pan, mute: t.mute, solo: t.solo }))
    return (studio.manifest?.tracks ?? []).map((t) => ({ id: t.track_id, type: t.track_type,
      volume: t.volume, pan: t.pan, mute: t.mute, solo: t.solo }))
  }

  /** The tracks a band recording takes the place of right now. The manifest
   *  only lists that recording when it fits the song as it is written. */
  const played = computed(() => {
    const tracks = mixerTracks()
    const band = tracks.find((t) => t.type === 'band')
    if (!band || band.mute || tracks.some((t) => t.solo)
        || !studio.manifest?.stems.some((s) => s.track_id === band.id)) return new Set<string>()
    return new Set(tracks.filter((t) => !NOT_IN_BAND.includes(t.type)).map((t) => t.id))
  })

  /** Push mixer state into the running audio graph. Smoothed by default to
   *  avoid zipper noise while dragging faders. */
  function applyMixer(smooth = true) {
    if (!ctx) return
    const tracks = mixerTracks()
    const anySolo = tracks.some((t) => t.solo)
    const now = ctx.currentTime
    const T = 0.03
    for (const [trackId, chain] of trackChains) {
      const t = tracks.find((x) => x.id === trackId)
      if (!t) continue
      const target = (anySolo ? t.solo : !t.mute && !played.value.has(trackId)) ? t.volume : 0
      if (smooth) {
        chain.gain.gain.setTargetAtTime(target, now, T)
        chain.pan.pan.setTargetAtTime(t.pan, now, T)
      } else {
        chain.gain.gain.value = target
        chain.pan.pan.value = t.pan
      }
    }
    const mv = studio.project?.mix_settings.master_volume
      ?? studio.manifest?.mix_settings?.master_volume ?? 1
    if (masterGain) {
      if (smooth) masterGain.gain.setTargetAtTime(mv, now, T)
      else masterGain.gain.value = mv
    }
  }

  // live-follow mixer edits (Mixer panel + track-header M/S/volume all write
  // to studio.project) while the song is playing
  watch(
    () => {
      const p = studio.project
      if (!p) return ''
      return p.tracks.map((t) =>
        `${t.id}:${t.volume}:${t.pan}:${t.mute}:${t.solo}`).join('|')
        + `#${p.mix_settings.master_volume}`
    },
    () => { if (playing.value) applyMixer() },
  )

  // Effects are part of the audio of a track. A change is heard a moment
  // later, without stopping the song.
  const effectsOf = () => new Map((studio.project?.tracks ?? []).map((t) =>
    [t.id, JSON.stringify((t.effects?.effects ?? []).filter((e) => e.enabled)
      .map((e) => [e.effect_type, e.params]))]))
  let heardEffects = new Map<string, string>()
  let effectsTimer = 0
  watch(() => JSON.stringify([studio.project?.id, ...effectsOf()]), () => {
    window.clearTimeout(effectsTimer)
    if (!buffers.size) return
    effectsTimer = window.setTimeout(() => void refreshEffects(), 500)
  })

  async function refreshEffects() {
    const id = studio.manifest?.project_id
    if (!id || studio.project?.id !== id) return
    const now = effectsOf()
    const changed = [...buffers.keys()].filter((t) => now.get(t) !== heardEffects.get(t))
    if (!changed.length) return
    await studio.flushSave()
    await Promise.all(changed.map(async (trackId) => {
      try {
        const buf = await fetchStem(id, trackId)
        if (studio.manifest?.project_id !== id || !buffers.has(trackId)) return
        buffers.set(trackId, buf)
        heardEffects.set(trackId, now.get(trackId) ?? '')
        const old = sourceOf.get(trackId)
        if (!playing.value || !old || !ctx) return
        startSource(trackId, buf, startedAtSongTime + ctx.currentTime - startedAtCtxTime)
        try { old.stop() } catch { /* already ended */ }
      } catch (e) {
        renderWarnings.value = [...renderWarnings.value, String(e)]
      }
    }))
  }

  async function fetchStem(projectId: string, trackId: string): Promise<AudioBuffer> {
    const res = await fetch(`/api/projects/${projectId}/stems/${trackId}/file?effects=true`)
    if (!res.ok) throw new Error(`audio unavailable (${res.status})`)
    return ctx!.decodeAudioData(await res.arrayBuffer())
  }

  function startSource(trackId: string, buf: AudioBuffer, at: number) {
    const src = ctx!.createBufferSource()
    src.buffer = buf
    src.connect(ensureChain(trackId).gain)
    src.start(0, Math.min(at, buf.duration))
    sources.push(src)
    sourceOf.set(trackId, src)
  }

  const duration = computed(() => studio.manifest?.duration_seconds ?? 0)

  function manifestStems(m: PlaybackManifest) {
    return m.stems ?? []
  }

  const PATIENCE = 1500       // ms; a slow track joins later
  let onTheWay = new Set<string>()

  /** Fetch the audio of every track. With `patience` it returns once that time
   *  is over and something can be heard; the other tracks join in time. */
  async function loadStems(m: PlaybackManifest, patience = 0) {
    if (!ctx) ctx = new AudioContext()
    const mine = new Map<string, AudioBuffer>()
    const waiting = new Set(manifestStems(m).map((s) => s.track_id))
    let handedOver = false
    // A stem that fails to load is a track you silently cannot hear — the
    // hardest kind of bug to report ("the vocal is missing"). Never swallow
    // it: name the track in renderWarnings so it shows up in the UI.
    const trackName = (id: string) =>
      studio.project?.tracks.find((t) => t.id === id)?.name ?? id.slice(0, 8)
    const jobs = manifestStems(m).map(async (s) => {
      const effects = effectsOf().get(s.track_id) ?? ''
      try {
        const buf = await fetchStem(m.project_id, s.track_id)
        mine.set(s.track_id, buf)
        if (handedOver && buffers !== mine) return      // another song, or newer audio
        heardEffects.set(s.track_id, effects)
        if (!handedOver) return
        stemsLoaded.value = mine.size
        if (!playing.value) return
        startSource(s.track_id, buf, startedAtSongTime + ctx!.currentTime - startedAtCtxTime)
        applyMixer(false)
      } catch (e) {
        if (studio.manifest?.project_id !== m.project_id) return
        renderWarnings.value = [...renderWarnings.value,
          `${trackName(s.track_id)}: ${e instanceof Error ? e.message : 'audio could not be decoded'}`]
      } finally { waiting.delete(s.track_id) }
    })
    const all = Promise.all(jobs)
    if (patience) {
      await Promise.race([all, new Promise((ok) => setTimeout(ok, patience))])
      while (!mine.size && waiting.size) await new Promise((ok) => setTimeout(ok, 50))
    } else await all
    if (studio.manifest?.project_id !== m.project_id) return
    buffers = mine
    onTheWay = waiting
    handedOver = true
    stemsLoaded.value = mine.size
    // an effect that was changed while this was loading
    void all.then(() => { if (buffers === mine) void refreshEffects() })
  }

  function stopSources() {
    for (const s of sources) { try { s.stop() } catch { /* already stopped */ } }
    sources = []
    stopLiveSynth()
  }

  // --- live synth: instrument tracks with no rendered stem yet play through
  //     the built-in WebAudio synth so there is sound before/without a render
  let liveVoices: synth.Voice[] = []

  function stopLiveSynth() {
    if (!ctx) { liveVoices = []; return }
    const now = ctx.currentTime
    for (const v of liveVoices) { try { v.stop(now) } catch { /* done */ } }
    liveVoices = []
  }

  async function scheduleLiveSynth(m: PlaybackManifest) {
    const p = studio.project
    if (!ctx || !p) return
    await synth.loadPatches()
    const spb = 60 / m.bpm
    for (const track of p.tracks) {
      if (!synth.isSynthTrack(track) || buffers.has(track.id)
          || onTheWay.has(track.id) || played.value.has(track.id)) continue
      const spec = synth.getPatch(synth.patchIdForTrack(track))
      if (!spec) continue
      const gain = ensureChain(track.id).gain
      for (const clip of track.clips) {
        if (clip.clip_type !== 'midi') continue
        for (const note of clip.note_events) {
          const songT = (clip.start_beat + note.start_beat) * spb
          if (songT < playhead.value - 0.01) continue
          const when = startedAtCtxTime + (songT - startedAtSongTime)
          liveVoices.push(synth.playVoice(ctx, gain, spec, note.midi_note,
            when, note.duration_beats * spb, note.velocity))
        }
      }
    }
  }

  function tick() {
    if (!playing.value) return
    const now = ctx ? ctx.currentTime : performance.now() / 1000
    playhead.value = startedAtSongTime + (now - startedAtCtxTime)
    if (duration.value > 0 && playhead.value >= duration.value) {
      pause()
      playhead.value = duration.value
      return
    }
    raf = requestAnimationFrame(tick)
  }

  async function play() {
    const m = studio.manifest
    if (!m || playing.value || loading.value || preparing.value) return
    if (playhead.value >= duration.value - 0.05) playhead.value = 0     // it had ended
    // start INSTANTLY: existing stems play, and any instrument track without a
    // fresh stem sounds live via the built-in synth — no wait for a render
    loadingId.value = m.project_id
    try { await startPlayback(m) } finally { if (loadingId.value === m.project_id) loadingId.value = '' }
    if (studio.manifest?.project_id !== m.project_id) return
    // then refresh stems in the background and hand off to them when ready, so
    // the final sound is the true render without ever blocking playback
    if (m.clips.length > 0) {
      preparingId.value = m.project_id
      try {
        const res = await render(m.project_id, false)
        renderWarnings.value = [...(res.errors ?? []), ...(res.warnings ?? [])]
        if (studio.project?.id !== m.project_id) return
        if (res.changed) await swapStems()
        if (res.vocals_pending && !singingStopped.value) void sing(m.project_id)
      } catch { /* rendering unavailable — the live synth keeps playing */ }
      finally { if (preparingId.value === m.project_id) preparingId.value = '' }
    }
  }

  /** The sound changed: make it now, and go over to it when it is ready. */
  async function refresh() {
    const m = studio.manifest
    if (!m || preparingId.value) return
    preparingId.value = m.project_id
    try {
      const res = await render(m.project_id, false)
      if (studio.project?.id !== m.project_id) return
      renderWarnings.value = [...(res.errors ?? []), ...(res.warnings ?? [])]
      if (res.changed) await swapStems()
    } finally { if (preparingId.value === m.project_id) preparingId.value = '' }
  }

  type Rendered = { changed: boolean; vocals_pending: boolean; stopped?: boolean; errors: string[]; warnings: string[] }
  const render = (id: string, vocals: boolean) =>
    api.post<Rendered>(`/projects/${id}/render/auto?vocals=${vocals}`)

  /** Continue with freshly rendered stems, without a gap in the song. */
  async function swapStems() {
    await studio.flushSave()      // an edit still on its way must not be lost
    await studio.reloadCurrent()
    const m = studio.manifest
    if (!m) return
    // the old sound goes on until the new one is complete
    if (playing.value) await loadStems(m)
    else buffers = new Map()
    if (playing.value) await startPlayback(m)
  }

  /** The band already plays; the voice joins as soon as it is sung. */
  async function sing(id: string) {
    singingStopped.value = false
    if (singing.value) { singNext = id; return }
    singing.value = true
    singNext = ''
    try {
      const res = await render(id, true)
      if (studio.project?.id !== id) return
      renderWarnings.value = [...(res.errors ?? []), ...(res.warnings ?? [])]
      if (res.stopped && !singNext) singingStopped.value = true
      if (res.changed) await swapStems()
    } catch (e) {
      renderWarnings.value = [String(e)]
    } finally {
      singing.value = false
      // something else was asked for meanwhile
      if (singNext && !singingStopped.value && studio.project?.id === singNext) void sing(singNext)
    }
  }

  /** Singing takes minutes. After stopping, playing does not start it again:
   *  that is up to the user (singNow). */
  async function stopSinging() {
    singNext = ''
    singingStopped.value = true
    try { await api.post('/voice/singer/stop') } catch (e) { renderWarnings.value = [String(e)] }
  }

  function singNow() {
    if (studio.project) void sing(studio.project.id)
  }

  /** Start WebAudio playback from the current playhead WITHOUT the
   *  auto-render check — used by play() after rendering and by seek(),
   *  where a render round-trip would make every jump feel like a hang. */
  async function startPlayback(m: PlaybackManifest) {
    if (!ctx) ctx = new AudioContext()
    await ctx.resume()
    if (buffers.size === 0 && manifestStems(m).length > 0) await loadStems(m, PATIENCE)
    if (studio.manifest?.project_id !== m.project_id) return     // another song by now

    cancelAnimationFrame(raf)
    stopSources()
    // start EVERY buffered track; mute/solo act through the gain nodes, so
    // toggling them mid-song is instant and stays sample-synced
    for (const [trackId, buf] of buffers) {
      startSource(trackId, buf, playhead.value)
    }
    applyMixer(false)
    startedAtCtxTime = ctx.currentTime
    startedAtSongTime = playhead.value
    playing.value = true
    // instrument tracks lacking a rendered stem sound live via the synth
    void scheduleLiveSynth(m)
    if (metronome.value) startMetronome()
    raf = requestAnimationFrame(tick)
  }

  function pause() {
    playing.value = false
    cancelAnimationFrame(raf)
    stopSources()
    stopMetronome()
  }

  function stop() {
    pause()
    playhead.value = 0
  }

  function seek(seconds: number) {
    const wasPlaying = playing.value
    pause()
    playhead.value = Math.max(0, Math.min(seconds, duration.value))
    // resume instantly from loaded buffers — no render/auto round-trip
    if (wasPlaying && studio.manifest) void startPlayback(studio.manifest)
  }

  // reset when switching projects
  watch(() => studio.manifest?.project_id, () => {
    stop()
    singingStopped.value = false
    buffers = new Map()
    stemsLoaded.value = 0
    // drop the old project's track chains so stale ids don't accumulate
    for (const c of trackChains.values()) {
      try { c.gain.disconnect(); c.pan.disconnect() } catch { /* detached */ }
    }
    trackChains = new Map()
  })

  return { playing, playhead, duration, stemsLoaded, loading, preparing, singing, played, singingStopped, stopSinging, singNow, renderWarnings,
           metronome, play, refresh, pause, stop, seek }
})
