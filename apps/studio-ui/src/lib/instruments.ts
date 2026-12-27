import type { Track } from '../api/types'

/** One sound from /assets/instruments: a SoundFont preset or a built-in synth. */
export interface CatalogPreset {
  label: string; asset_id: string; soundfont: string
  bank: number; program: number; synth_patch?: string
}
export interface CatalogCategory { category: string; presets: CatalogPreset[] }

/** The renderer lets a built-in synth win over a SoundFont, so choosing one
 *  kind must clear the other or the choice is silently ignored. */
export function applyPreset(track: Track, p: CatalogPreset) {
  const cfg = track.instrument_config
  if (p.synth_patch) {
    cfg.synth_patch = p.synth_patch
    cfg.soundfont_asset_id = null
    cfg.is_drum_kit = p.synth_patch === 'drum_kit'
  } else {
    cfg.synth_patch = ''
    cfg.soundfont_asset_id = p.asset_id
    cfg.is_drum_kit = p.bank === 128
  }
  cfg.bank = p.bank
  cfg.program = p.program
}

export function isActivePreset(track: Track, p: CatalogPreset): boolean {
  const cfg = track.instrument_config
  if (cfg.synth_patch || p.synth_patch) return (cfg.synth_patch ?? '') === (p.synth_patch ?? '')
  return cfg.soundfont_asset_id === p.asset_id && cfg.bank === p.bank && cfg.program === p.program
}

/** Text key for a category name from the backend: "Sax & Winds" → cat.sax_winds. */
export const catKey = (category: string) =>
  'cat.' + category.toLowerCase().replace(/[^a-z]+/g, '_')

/** What a new track with this kind of sound is, and whether the studio can
 *  write a part that suits it. */
export function trackTypeFor(category: string): { type: string; write: boolean } {
  const type: Record<string, string> = {
    'Piano & Keys': 'keys', Organ: 'keys', Guitar: 'guitar', Bass: 'bass', Strings: 'strings',
    Brass: 'brass', 'Sax & Winds': 'brass', 'Voice & Choir': 'strings', 'Synth Lead': 'synth',
    'Synth Pad': 'synth', 'Drum Kits': 'drums',
  }
  return { type: type[category] ?? 'synth', write: category in type }
}
