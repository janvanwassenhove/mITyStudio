# Asset Library

The asset registry (SQLite, `analysis-cache/studio.db`) tracks every musical
asset in the workspace. **Original files are never modified, moved or renamed.**

## Asset types

`score`, `soundfont`, `sample`, `voice_recording`, `voice_profile`,
`rendered_stem`, `vocal_stem`, `exported_mix`

## Supported formats

- Scores: `.mid .midi .musicxml .xml .gp3 .gp4 .gp5 .gpx .pdf .jpg .jpeg .png`
  (`.mscz` must be exported to MIDI or MusicXML first)
- SoundFonts: `.sf2 .sf3` (`.sfz` registered, not yet renderable)
- Samples / voice: `.wav .mp3 .flac .ogg .aiff .aif .m4a`

## How scanning works

`POST /api/assets/rescan` walks `scores/`, `soundfonts/`, `samples/` and
`voices/recordings/`:

- **New files** are registered with a UUID, file facts and a content hash
  (sha256 of size + first/last 64 KB — fast on multi-GB libraries, reliably
  detects audio content changes).
- **Unchanged files** (same size and date) are not read again, so a scan of
  thousands of files takes a moment. The library scans whenever it is opened.
- **Changed files** (hash mismatch) get refreshed facts; the asset id and all user metadata are preserved.
- **Missing files** are flagged `is_missing=true`; metadata is never deleted.
  If the file returns, the flag clears and identity is preserved.
- **New and changed samples** are then listened to in the background (tempo,
  key, kind). `to_analyse` in the answer says how many are left.
- User metadata (`tags`, `user_description`, `license_notes`) always survives
  rescans.

## API

| Endpoint | Purpose |
|---|---|
| `GET /api/assets[?asset_type=]` | list all assets |
| `GET /api/assets/scores` / `soundfonts` / `samples` / `voice-recordings` | list by type |
| `GET /api/assets/{id}` | single asset |
| `GET /api/assets/{id}/file` | serve original file (preview/download) |
| `POST /api/assets/rescan` | scan folders, then analyse new samples in the background |
| `POST /api/assets/upload` | add a sample or SoundFont (keeps its name, never twice) |
| `GET /api/assets/samples/browse` | every sample in one light list: title, kind, bpm, key, length |
| `GET /api/assets/instruments` | every playable sound, by kind |
| `PATCH /api/assets/{id}/metadata` | edit tags / description / license notes |
| `POST /api/assets/{id}/analyse` | run sample analysis (Phase 8) |
| `GET /api/assets/search` | search by text/tags/bpm/key/type (Phase 8) |

## Samples in a song

- What a file name says about tempo, key and kind (`services/sample_names.py`)
  goes before what was measured. A measured tempo only counts when it makes the
  sample a whole number of bars.
- A loop **follows the song's tempo**: `Clip.source_bpm` holds its own tempo and
  the renderer stretches it without changing the pitch. Half and double time
  count as the same tempo. "Suits my song" and the AI stay within 10%.
- One-shots are never stretched.

## Sheet music from a PDF, scan or photo

`services/score_vision.py` lets the user's own AI copy the page into a small
text notation; `services/score_song.py` makes the song. The AI never composes.

- **Who reads:** the AI chosen for the chat if it can see, else the ChatGPT
  plan of a signed-in user, else an API key. A failing subscription is reported
  and never replaced by a paid key.
- **Checking:** every page is read twice (once when a PDF holds its words as
  text). Voices must fill their bar, sung notes need a syllable, notes must fit
  the printed chord. Bars that fail, or that differ between the readings, are
  read again from an enlarged picture of their line. Bars that stay in doubt
  are named when the song opens.
- **Staves** are taken over note by note: the melody on its own words, both
  hands of a piano as one track, other staves on their own instrument, repeats,
  endings, D.C./D.S. and later verses written out. No instruments are added.
- **Chord sheets** hold no notes. Every chord stays on its own word and the
  capo is counted, but the tune and the band are written by the studio, and the
  user is told so.
- `Section.chords` keeps the harmony, so parts added later (`generate_*`) play
  the chords of the sheet. `set_chords` changes them, `change_key` moves them.
- Readings are kept in `analysis-cache/scores`; `{"fresh": true}` on
  `POST /api/scores/{id}/import` reads again. Reading takes one to three
  minutes a page; `GET /api/scores/{id}/progress` tells how far it is
  (`value`, 0-1, only goes forward). The bar under the menu shows it on every
  screen (`stores/scoreImport.ts`).

Not read: grace notes, dynamics, articulation, ornaments. At most 12 pages.

## Adding assets

Use **Add files** in the library or drop them on it. Files put in `scores/`,
`soundfonts/` or `samples/` by hand show up when the library is opened. Voice
recordings belong to the Voices screen and live in `voices/recordings/`.

## Legacy note

`samples/sample_metadata.json` is a pre-existing file with stale absolute
paths; the studio ignores it and never modifies it.
