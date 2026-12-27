import { AudioLines, Drum, Guitar, KeyboardMusic, Mic, Music2, Piano, Shapes, Sparkles,
         AudioWaveform, Bell, Disc3, Zap } from 'lucide-vue-next'
import type { Clip, SongProject, Track } from '../api/types'

/** One line of /assets/samples/browse. */
export interface Sample {
  id: string; filename: string; title: string; kind: string
  bpm: number | null; key: string | null; seconds: number | null
  loop: boolean; tags: string[]; note: string
}

export const KINDS: Record<string, { icon: unknown; color: string }> = {
  drums: { icon: Drum, color: '#e6a23c' }, kick: { icon: Disc3, color: '#d98e2b' },
  snare: { icon: Zap, color: '#e0c341' }, hihat: { icon: AudioLines, color: '#e8a13c' },
  percussion: { icon: Bell, color: '#d98e2b' }, bass: { icon: AudioWaveform, color: '#f2555a' },
  melody: { icon: KeyboardMusic, color: '#9d6ff2' }, keys: { icon: Piano, color: '#4f9cf9' },
  guitar: { icon: Guitar, color: '#f78fb3' }, orchestra: { icon: Music2, color: '#3ecf8e' },
  vocal: { icon: Mic, color: '#ff7eb6' }, fx: { icon: Sparkles, color: '#41c9e0' },
  other: { icon: Shapes, color: '#8d96a8' },
}
const UNPITCHED = ['drums', 'kick', 'snare', 'hihat', 'percussion', 'fx', 'other']

/** Same rules as the backend: half and double time are the same tempo. */
export function tempoOff(bpm: number, song: number) {
  return Math.min(...[bpm, bpm / 2, bpm * 2].map((b) => Math.abs(b / song - 1)))
}
export const MAX_STRETCH = 0.1

const NOTES: Record<string, number> = { C: 0, 'C#': 1, Db: 1, D: 2, 'D#': 3, Eb: 3, E: 4, F: 5, 'F#': 6, Gb: 6,
                                        G: 7, 'G#': 8, Ab: 8, A: 9, 'A#': 10, Bb: 10, B: 11 }
function readKey(key: string) {
  const m = /^([A-G][#b]?)\s*(minor|major|min|maj|m)?/i.exec(key.trim())
  if (!m) return null
  const root = NOTES[m[1][0].toUpperCase() + m[1].slice(1)]
  const minor = !m[2] ? null : /^m(in|$)/i.test(m[2])
  return root === undefined ? null : { root, minor }
}
/** The same scale, so also relative major and minor. A bare note counts for both. */
export function keysFit(a: string | null | undefined, b: string | null | undefined) {
  const x = readKey(a ?? ''), y = readKey(b ?? '')
  if (!x || !y) return true
  const scales = (k: { root: number; minor: boolean | null }) => k.minor === null
    ? [k.root, (k.root + 3) % 12] : [k.minor ? (k.root + 3) % 12 : k.root]
  return scales(x).some((s) => scales(y).includes(s))
}

/** How well a sample suits a song: null = not, otherwise lower is better.
 *  Loops nearest to the tempo first, then sounds that have no tempo at all. */
export function fit(s: Sample, song: SongProject): number | null {
  if (!UNPITCHED.includes(s.kind) && !keysFit(s.key, song.key)) return null
  if (!s.bpm) return s.loop ? null : 2
  const off = tempoOff(s.bpm, song.bpm)
  return off > MAX_STRETCH ? null : off + (s.loop ? 0 : 1)
}

const id = () => crypto.randomUUID().replace(/-/g, '')

/** Put a sample in the song: a loop from start to end, following the song's
 *  tempo, anything else once at `atBeat`. It goes on the selected sample track,
 *  or the first with room there, or else on a track of its own. */
export function placeSample(song: SongProject, s: Sample, loop: boolean, atBeat: number,
                            beatsPerBar: number, selected: string | null): Track {
  const last = song.sections[song.sections.length - 1]
  const start = loop ? 0 : atBeat
  const length = loop ? (last ? last.start_bar + last.length_bars : 8) * beatsPerBar
    : Math.max(((s.seconds ?? 2) * song.bpm) / 60, 1)
  const free = (t: Track) => t.track_type === 'sample'
    && !t.clips.some((c) => c.start_beat < start + length && start < c.start_beat + c.duration_beats)
  const tracks = [...song.tracks].sort((a, b) => Number(b.id === selected) - Number(a.id === selected))
  let track = tracks.find(free)
  if (!track) {
    song.tracks.push({
      id: id(), name: s.title, track_type: 'sample',
      instrument_config: { soundfont_asset_id: null, program: 0, is_drum_kit: false, bank: 0 },
      clips: [], effects: { effects: [] }, volume: 1, pan: 0, mute: false, solo: false,
      voice_profile_id: null, vocal_style: 'sing',
    } as Track)
    track = song.tracks[song.tracks.length - 1]
  }
  track.clips.push({
    id: id(), section_id: '', clip_type: 'sample', start_beat: start, duration_beats: length,
    note_events: [], source_asset_id: s.id, gain_db: 0, loop, ...followTempo(s, song, loop),
    fade_in_seconds: 0, fade_out_seconds: 0, source_offset_seconds: 0,
  } as Clip)
  return track
}

/** Only a loop follows the tempo, and only when it need not stretch too far. */
export const followTempo = (s: Sample, song: SongProject, loop: boolean) => ({
  source_bpm: loop && s.bpm && tempoOff(s.bpm, song.bpm) <= 0.35 ? s.bpm : undefined })
