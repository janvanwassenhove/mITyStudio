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
