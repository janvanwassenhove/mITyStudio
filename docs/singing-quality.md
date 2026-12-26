# The singing voice

One engine sings everything (`apps/studio-api/app/services/singer/`). It
replaced the speech-stretching, DiffSinger and RVC engines in December 2026,
after a blind listening test: five versions of the same Dutch line, and the
new one was chosen.

## How a line is sung

1. **Phrases** (`engine.py`). The vocal track is cut into phrases of at most
   20 seconds; a rest longer than 2.5 seconds starts a new one. Each syllable
   gets its note.
2. **Singing** (`worker/sing.py`). LAION's MIDI singing model, built on
   ACE-Step 1.5, sings the words on the notes. The melody goes in as a piano
   guide.
3. **Listening** (`takes.py`). Each phrase is sung at least twice. Whisper
   writes down what it hears and the pitch is measured; the take with the
   fewest wrong words wins, then the one closest to the melody. When no take is
   good enough, two more are sung. A word that is missing, or that was sung
   twice, counts as wrong.
4. **The voice**. SoulX-Singer gives the winning take the chosen voice, from
   twelve seconds of that person (`reference.py`), or of a demo voice.
5. **Placing**. Phrases are kept on disk by content. Changing one line sings
   one phrase again; a repeated chorus is sung once.

**Sing this line again** raises `take` on the lyric line (and on the same words
elsewhere, so a chorus stays the same). The phrase is sung from another
starting point and only that line is replaced, with the seam in the pause
between two lines. Because the take is part of the song, undo brings the
earlier one back, without singing. In the chat this is `sing_again`.

**Other versions**. Up to three good takes per phrase are kept. In the lyrics
the user hears and picks one per line (`pick`), without waiting: they get their
voice right after the result was delivered.

## Style, autotune and sound

| Choice | Field | What it does |
|---|---|---|
| Vocal style | `Track.vocal_genre` | Goes to the singing model in the words it was trained with (`styles.py`). Empty: neutral. A new vocal gets the style of the song. Changing it sings again. |
| Autotune | `Track.vocal_tune`, 0 to 1 | Pulls the pitch to the written notes while the voice is made. The takes are reused, so only the last step runs again. |
| Vocal sound | `Track.vocal_sound` | A ready chain of effects (`vocal_sounds.py`): dry, pop, intimate, warm, rock, hip-hop, hall, robotic autotune, telephone. Empty: what fits the style. No singing needed. |

The studio plays every track with its effects
(`render/stem_effects.py`), the same audio as the final mix. The chat and MCP
set all three with `set_vocal_style`.

**Stop singing** ends the worker (`POST /api/voice/singer/stop`). The earlier
voice stays, and playing does not start the singing again until asked.

## The melody it gets

`music_gen.generate_vocal_melody` writes one note per syllable. Stressed
syllables (`lyric_text.line_stresses`, a rule of thumb per language) fall on the
strong steps and last longer; small words slip in between or lead in; the last
note is held. With bars to spare a long line breathes halfway. The tune depends
on the kind of section, so a returning chorus is the same tune.

The worker is a separate process in its own Python environment: it needs other
package versions than the app. While the app runs it stays for five minutes
after the last song, with its models in ordinary memory when at least 6 GB
stays free for other programs. Its memory is only free once it ends.

## What was measured

RTX 3050 Laptop, 8 GB:

| What | Result |
|---|---|
| Unseen Dutch, German and English lines, four phrases | no wrong words according to Whisper |
| Distance to the melody | 12 to 45 cents |
| Singing two lines, first time | about 3 minutes |
| The same with the models loaded | 2 to 3 minutes |
| Other autotune, no new singing | 40 to 70 seconds |
| Singing, per take of about 12 seconds | about 20 seconds |

Whisper and a pitch meter do not hear everything. An earlier change scored
better on words and was rightly called worse by a listener. Compare versions by
ear, blind, on the same line, before replacing anything.

## Rules that follow from it

- **Leave memory free on the card** (2.3 GB). When it is full Windows moves
  data to ordinary memory without saying so and everything takes several times
  as long.
- **Count promised memory, not only free RAM.** Windows also reserves ordinary
  memory for what is on the card. When RAM and page file together are promised,
  the card reports "out of memory" with gigabytes free. Models only wait in
  memory when there is enough of both; a waiting worker that still runs out is
  replaced once by a fresh one.
- **Never let the worker's libraries see the pipe on standard input.** On
  Windows, looking at it waits for the pending read: forever. The worker listens
  on a copy.
- **Never hide a failure behind another engine.** Without the singing voice
  nothing is sung and the app says why.
- **The lyrics' language matters**: Dutch, English, French and German. It is
  detected from the text when nobody set it.
- **Write for a singer**: 5 to 12 syllables per line, numbers written
  out, about two bars per line. The chat planner is told the same.

## Checking it

`tests/test_singer.py` covers everything around the model with a stand-in
singer. The model itself is checked by installing it and listening: the
installation ends with both demo voices singing a line, and every voice has a
"Hear it sing" button. `analysis-cache/singer/worker.log` in the workspace shows
time and memory per step.

## Models and licences

ACE-Step 1.5 (MIT), LAION's MIDI singing weights and 25 Hz tokenizer
(Apache-2.0), SoulX-Singer (Apache-2.0), Whisper (MIT). `models.json` pins every
file to a revision and a checksum.
