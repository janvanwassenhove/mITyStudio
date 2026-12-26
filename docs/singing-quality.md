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
   good enough, two more are sung.
4. **The voice**. SoulX-Singer gives the winning take the chosen voice, from
   twelve seconds of that person (`reference.py`), or of a demo voice.
5. **Placing**. Phrases are kept on disk by content. Changing one line sings
   one phrase again; a repeated chorus is sung once.

**Sing this line again** raises `take` on the lyric line (and on the same words
elsewhere, so a chorus stays the same). The phrase is sung from another
starting point and only that line is replaced, with the seam in the pause
between two lines. Because the take is part of the song, undo brings the
earlier one back, without singing. In the chat this is `sing_again`.

**Stop singing** ends the worker (`POST /api/voice/singer/stop`). The earlier
voice stays, and playing does not start the singing again until asked.

## The melody it gets

`music_gen.generate_vocal_melody` writes one note per syllable. Stressed
syllables (`lyric_text.line_stresses`, a rule of thumb per language) fall on the
strong steps and last longer; small words slip in between or lead in; the last
note is held. With bars to spare a long line breathes halfway. The tune depends
on the kind of section, so a returning chorus is the same tune.

The worker is a separate process in its own Python environment: it needs other
package versions than the app, and its memory is only free once it ends.

## What was measured

RTX 3050 Laptop, 8 GB:

| What | Result |
|---|---|
| Unseen Dutch, German and English lines, four phrases | no wrong words according to Whisper |
| Distance to the melody | 12 to 45 cents |
| Loading, per render | about 90 seconds |
| Singing, per take of about 12 seconds | about 20 seconds |

Whisper and a pitch meter do not hear everything. An earlier change scored
better on words and was rightly called worse by a listener. Compare versions by
ear, blind, on the same line, before replacing anything.

## Rules that follow from it

- **Leave memory free on the card** (2.3 GB). When it is full Windows moves
  data to ordinary memory without saying so and everything takes several times
  as long.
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
