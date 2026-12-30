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
5. **Back to tempo** (`takes.faster`), for quick phrases only, see below.
6. **Placing**. Phrases are kept on disk by content. Changing one line sings
   one phrase again; a repeated chorus is sung once.

**Quick words**. The singing model keeps up to about two and a half syllables
per second. Above three it falls behind the melody and skips a whole line to
catch up: in a punk song at 174 bpm that cost 12 to 16 words per phrase, however
short the phrases were made. So a quick phrase (`takes.slowness`) is sung up to
2.2 times slower, gets its voice at that tempo, and is sped up last of all. The
order matters, because the voice model blurs quick words too. Vibrato is calmed
first, or it would bleat. Rap is talking and does not need this. Measured on the
hardest six lines, 84 words with two takes each: 46 words missing as written,
6 at 1.4 times slower, 1 at 1.8 times, and 3 after the voice and the speeding
up. Another stated tempo or another style changed nothing.

**The words of the take, the colour of the voice**. The voice step is what blurs
words. In a loud punk song the takes themselves missed 1 word of 228, and 41
after the voice step. Both run in step at the same pitch, so for quick and loud
phrases `takes.colour` keeps the take and lays the spectrum of the voice over it
in broad strokes (200 Hz, 40 ms): 2 words missing, and 1.1 dB from the colour of
the voice instead of 2.6. `takes.bend` first gives the take the corrected pitch
curve. Calm songs still use the voice step as it is: whether a person's own voice
stays as recognisable this way has to be judged by ear.

**Honest about words**. When half the words of a line or more did not come
through in the version that is used, the result names that line.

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

**Loud enough**. Every sound leaves the voice at about -14 dB (LUFS), whatever
its compressor and room take away (`test_mix_sound.py` checks it). In a song with
a lead voice the automatic mix sets the instruments 2 dB lower and a band at
-17 dB. Up to 1.5 the effects left the voice 5 dB *below* the instruments.

`GET /api/voice/singer/progress` says what the voice or the band is doing, for
which song, how far it is and how many seconds are left. The worker is silent
during its long steps, so `singer/pace.py` estimates from the amount of work and
from how fast this computer was before (`analysis-cache/singer/pace.json`). The
bar under the menu shows it on every screen.

**Stop singing** ends the worker (`POST /api/voice/singer/stop`). The earlier
voice stays, and playing does not start the singing again until asked.

**Punk, rock and metal** are sung at full strength (`styles.is_loud`; "Soft"
turns it off). What decides this is height, not the description. The same chorus
an octave higher was 5 dB brighter and scored 0.70 instead of 0.32 on "shouted
punk" against "calm" and "talking" (CLAP). The words "powerful belted" alone gave
0.36. So:
- one octave for the whole song, seven semitones higher for a man than at ease;
- the caption calls a high male melody a tenor: with "warm baritone" the model
  often fell back an octave, now in 2 of 6 takes, which the judge rejects. The
  first starting point nearly always did, so loud songs skip it;
- `generate_vocal_melody(loud=True)` puts the chorus above the verse, gives four
  lines four courses, sings lines in pairs on one breath and holds the last note;
- a take that is an octave off all the same is put back by the voice step
  (`takes.octave_off`);
- the sound "punk" adds more grit and a small room.

A fiercer example of the voice for the voice step made no difference.

**Sing-alongs and levenslied** (`styles.BELTED`) use the same full voice with
another tune (`tune_kind`): three semitones lower, so that everybody can join in,
lines 1 and 3 share a tune, every second line comes home and the very last note
is held longest. The band has its own family, `schlager`: accordion, oompah bass
and chords on the offbeat.

**Rap** is spoken, not sung: `generate_vocal_melody` lays the words on the
16th grid at talking speed, with the small rises and the falling line end of
speech, and the model gets another description. The voice stays at talking
height (`takes.octave_shift(spoken=True)`), seven semitones below singing.

## The band

A track of type `band` (`live_band.py`) replaces the separate MIDI instruments
by one recording. The same model that sings plays the song: the MIDI mix goes in
as its score, the words of the genre say how it should sound (`SOUND`).
`takes.follows` then compares chords and attacks with the score. A performance
that strays is played once more and the better one is kept.

- The recording belongs to the song as it was written (`fingerprint`). After a
  change the separate instruments sound until the band has played again. Volume,
  pan and effects of the instruments do not count as a change.
- Mute the band, or solo an instrument, and the written parts are heard.
- It follows what it is given, so a wrong style is first mended in
  `music_gen.py`. A part that drowns in the example is not played: `score` makes
  every part well audible. `open_up` corrects a recording that still came out
  dull.
- It is one recording: a single instrument cannot be balanced afterwards.
- "Make a full song" adds a band by itself in the genres of `PLAYS_WELL`: rock, schlager,
  pop and hip hop. The chat and MCP use `play_with_band`, in any genre.

Measured on an RTX 3050 with 8 GB, eight bars each: all twelve genres kept to
the chords and were at most 23 ms off the beat, at the first try, in half a
minute per 20 seconds of music plus one to two minutes of loading. A song of
2:35 took four minutes; `Dit.seconds` keeps more of the card free for a longer
piece, without it the same song was not done after six. The limit is five
minutes of music. A general
sound classifier (CLAP) recognised rock and hip hop. It heard jazz in our written
parts but mostly rock in the recording, whatever the description, which is why
jazz does not get a band by itself. For the other genres the classifier could
not tell either version apart: only listening can decide there. Following the
score for only part of the steps (`FOLLOW`) did not improve the genre and made
jazz lose the chords at 0.35.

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
- **A worker that stumbles gets one fresh start.** After working for a while the
  graphics driver can refuse something it did before ("resource already
  mapped"). A waiting worker that fails is replaced once; a fresh one that fails
  says why.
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
