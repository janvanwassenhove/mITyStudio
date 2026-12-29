# Rendering pipeline

```
SongProject
 ├─ MIDI generation      midi/{project}/         (mido, one file per track + full song)
 ├─ instrument stems     stems/{project}/        (FluidSynth CLI + .sf2 per track)
 ├─ sample stems         stems/{project}/        (numpy: placement, loop, gain, fades)
 ├─ vocal stems          stems/{project}/        (services/singer: phrases, cached one by one)
 ├─ effects              applied during mixdown  (gain/pan/delay/reverb/distortion)
 ├─ mixdown              volume/pan/mute/solo → stereo sum → normalize/limit
 └─ export               exports/{project}/      (WAV always, MP3 via ffmpeg)
```

## Endpoints (in pipeline order)

| Endpoint | What it does |
|---|---|
| `POST /api/projects/{id}/midi/export` | tracks → MIDI files |
| `POST /api/projects/{id}/render/instrument-stems` | MIDI + SoundFont → WAV per track |
| `POST /api/projects/{id}/render/sample-stems` | sample clips → WAV per sample track |
| `POST /api/projects/{id}/vocals/render` | vocal tracks → mock vocal WAV + lyrics alignment |
| `POST /api/projects/{id}/render/apply-effects` | reports effect chains (applied non-destructively at mixdown) |
| `GET /api/projects/{id}/stems/{track_id}/file` | serve a stem for playback |

All render results are written under `stems/`, registered as `rendered_stem` /
`vocal_stem` assets, and referenced in `project.stems` with a
`source_fingerprint` — unchanged tracks are skipped on re-render, changed
tracks re-render automatically (the mix export calls all of this itself).

## SoundFont selection (smart preset matching)

Each instrument track can set `instrument_config.soundfont_asset_id` — via
the Track inspector UI, the chat operation `assign_soundfont`, or the project
API. Tracks **without** one are auto-matched at render time: the studio
parses every `.sf2`'s preset headers (`app/services/sf2_parser.py`, pure
stdlib, cached in SQLite) and scores fonts per track type — preset-name
keywords (e.g. "bass" for bass tracks), bank 128 for drum kits, General MIDI
program ranges. The chosen bank/program is written into the track config and
the MIDI file (bank-select CC0 + program change), so FluidSynth plays the
right preset. `GET /api/assets/{id}/soundfont-presets` exposes the inventory
to the UI. Missing FluidSynth or missing SoundFonts produce per-track errors,
never crashes.

FluidSynth invocation: `fluidsynth -ni -g 0.7 -r 44100 -F out.wav font.sf2 in.mid`

`soundfonts/MuseScore_General.sf3` (free, MIT-licensed, ships with MuseScore)
is included as the General MIDI reference bank — it gives every track type a
solid default preset. `.sf3` works because FluidSynth decompresses it on load.

After that `real_sounds.deeper()` looks for a richer recording of the same
instrument in the library, see [song-quality.md](song-quality.md) section 12.

### Why SoundFonts (and what would be "better")

SoundFonts + FluidSynth are the right v1 choice for a local-first studio:
free, offline, instant, cover all GM instruments, and the user can drop in
higher-quality banks at any time. The upgrade paths, in order of effort:
1. **Better SoundFonts** — commercial/free .sf2 banks per instrument
   (works today, zero code).
2. **SFZ + a renderer** (e.g. sfizz) — bigger, more expressive sample sets.
3. **VST3 hosting** — real instrument plugins; needs a plugin host process
   and licensing care.
4. **Neural audio synthesis** — highest ceiling, heavy models/GPU.
The renderer interface (`InstrumentRenderer`) is where any of these plug in.

## Effects (all real DSP)

Implemented in pure numpy (`app/services/render/effects.py`):

| Effect | Params |
|---|---|
| `gain` | gain_db |
| `pan` | position −1..1 (constant-power) |
| `eq` | low/mid/high_gain_db, low/mid/high_freq, mid_q — FFT 3-band (zero-phase, offline) |
| `compressor` | threshold_db, ratio, attack_seconds, release_seconds, makeup_db — 10 ms envelope follower |
| `reverb` | mix, decay (comb bank) |
| `delay` | time_seconds, feedback, mix |
| `distortion` | drive, mix (tanh) |
| punch | `amount` |
| amp | `drive`, `mix` |
| rotary | `mix`, `rate_hz` |
| tremolo | `amount`, `rate_hz` |
| wah | `mix` |
| echo_ends (only the last word of a line) | `mix`, `time_seconds`, `feedback` |
| kick_room (steps back at the bass drum) | `amount_db`, `release_seconds` |

Chains apply in order at mixdown; stems on disk stay dry. The **master bus**
has its own chain (`mix_settings.master_effects`, chat target
`track: "master"`), applied after track summing, before normalization.

## Playing, doubling and levels

Before a part is rendered `services/performance.py` turns the written notes
into a performance, if `mix_settings.feel` is set. A track with `double` is
rendered twice with small differences and placed left and right. With
`mix_settings.leveled` each instrument stem is brought to the same loudness.
See section 11 of [song-quality.md](song-quality.md).

## Waveforms

After each render, per-stem peak arrays (200 buckets) are cached at
`projects/{id}/waveforms.json` and served in the PlaybackManifest, so the
timeline draws waveforms without decoding audio in the browser.
