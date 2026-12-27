"""Reading sheet music from a PDF, a scan or a photo, with the user's own AI.

The AI copies what is printed into a small text notation, bar by bar; it never
composes and never makes sound. What it writes down is then checked here,
because a reading model makes small mistakes with great confidence:

- a page is read twice, independently;
- every voice must fill its bar, every sung note needs its syllable, and the
  notes must fit the chord printed above them;
- bars that fail, or that the two readings do not agree on, are read again
  from an enlarged picture of just that line of music.

What is still in doubt after that is reported, not hidden. score_song.py turns
the result into a song.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..config import get_config
from . import chords
from .llm import provider as llm
from .llm import settings as llm_settings
from .llm.settings import LlmSettings

log = logging.getLogger(__name__)

READER = 1                  # raise when the reading itself gets better
MAX_PAGES = 12
PAGE_WIDTH = 1700           # pixels; small photos are enlarged to this
REPAIR_ROUNDS = 2


class ScoreVisionError(Exception):
    pass


# --- who reads ---------------------------------------------------------------

class _OtherKey(llm.OpenAIProvider):
    """A vision service whose key was found in the environment."""

    def __init__(self, model: str, base_url: str, key: str) -> None:
        super().__init__(LlmSettings(provider="custom", model=model,
                                     base_url=base_url), "custom")
        self._key = key

    def _client(self):
        from openai import OpenAI
        return OpenAI(api_key=self._key, base_url=self.settings.base_url)


_BY_KEY = (("GEMINI_API_KEY", "Google Gemini", "gemini-2.5-flash",
            "https://generativelanguage.googleapis.com/v1beta/openai/"),
           ("OPENROUTER_API_KEY", "OpenRouter", "google/gemini-3.5-flash",
            "https://openrouter.ai/api/v1"))


def _choice() -> tuple[str, str, str] | None:
    """(which, name, how it is paid for). The AI the user chose goes first,
    then their ChatGPT plan; a key that costs money per use comes last."""
    from . import ai_status
    s = llm_settings.load_settings()
    route = ai_status.chat_route(s)
    if route["ready"] and s.provider not in ("mock", "claude_code"):
        return "chosen", route["name"], route["billing"]
    from .llm import chatgpt_login
    if chatgpt_login.status()["signed_in"]:
        return "chatgpt", "ChatGPT", ai_status.PLAN
    if llm_settings.key_source("openai"):
        return "openai", "OpenAI", ai_status.API
    for env, name, _, _ in _BY_KEY:
        if os.environ.get(env):
            return env, name, ai_status.API
    return None


def reader_name() -> tuple[str, str] | None:
    """(name, billing) of the AI that would read a photo. No network."""
    found = _choice()
    return None if found is None else found[1:]


def _reader() -> llm.LlmProvider:
    found = _choice()
    if found is None:
        raise ScoreVisionError(
            "reading a photo or PDF needs an AI that can see: sign in with "
            "ChatGPT in Settings, or add an API key there")
    which = found[0]
    if which == "chosen":
        return llm.get_provider(llm_settings.load_settings())
    if which == "chatgpt":
        from .llm.subscription import ChatGptPlanProvider, chatgpt_models
        models = chatgpt_models()
        if not models:
            raise ScoreVisionError("your ChatGPT account offers no models")
        return ChatGptPlanProvider(LlmSettings(provider="chatgpt",
                                               model=models[0]))
    if which == "openai":
        return llm.OpenAIProvider(LlmSettings(
            provider="openai", model=llm_settings.default_model("openai")))
    _, _, model, url = next(k for k in _BY_KEY if k[0] == which)
    return _OtherKey(model, url, os.environ[which])


# --- pages -------------------------------------------------------------------

def _png(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def load_pages(path: Path) -> tuple[list, str, int]:
    """(pictures, the text a PDF holds, number of pages in the document)"""
    from PIL import Image, ImageOps
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(path))
            try:
                count, pages, text = len(pdf), [], []
                for i in range(min(count, MAX_PAGES)):
                    page = pdf[i]
                    scale = PAGE_WIDTH / max(page.get_width(), 1)
                    pages.append(page.render(scale=min(scale, 6)).to_pil()
                                 .convert("RGB"))
                    text.append(page.get_textpage().get_text_bounded())
                return pages, "\n".join(text), count
            finally:
                pdf.close()
        # a phone stores the rotation next to the picture
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except Exception as e:  # noqa: BLE001 — shown to the user
        raise ScoreVisionError(f"this file could not be opened ({e})") from e
    factor = PAGE_WIDTH / image.width
    if factor > 1.05 or image.width > 2600:
        factor = min(factor, 3)
        image = image.resize((round(image.width * factor),
                              round(image.height * factor)), Image.LANCZOS)
    return [image], "", 1


def find_systems(image) -> list[tuple[int, int]]:
    """(top, bottom) of every line of music on the page: staves that share a
    bar line belong together."""
    dark = np.asarray(image.convert("L")) < 140
    height, width = dark.shape
    # a staff line crosses most of the page
    rows = np.flatnonzero(dark.mean(1) > 0.5)
    if rows.size < 5:
        return []
    lines = [int(r) for i, r in enumerate(rows)
             if i == 0 or r - rows[i - 1] > 1]
    gaps = np.diff(lines)
    if gaps.size < 4:
        return []
    space = float(np.median(gaps[gaps < height * 0.03])) \
        if (gaps < height * 0.03).any() else 0
    if space < 3:
        return []
    staves: list[list[int]] = [[lines[0]]]
    for line in lines[1:]:
        if line - staves[-1][-1] <= space * 1.5:
            staves[-1].append(line)
        else:
            staves.append([line])
    boxes = [(s[0], s[-1]) for s in staves if len(s) >= 4]
    systems: list[list[int]] = []
    for top, bottom in boxes:
        if systems:
            between = dark[systems[-1][1] + 2:top - 2]
            # the brace or bar line at the left runs on between the staves
            edge = between[:, :max(int(width * 0.25), 1)]
            if len(between) and edge.mean(0).max() > 0.9:
                systems[-1][1] = bottom
                continue
        systems.append([top, bottom])
    # up to halfway the neighbours: chords above, words below
    out = []
    for i, (top, bottom) in enumerate(systems):
        a = (systems[i - 1][1] + top) // 2 if i else max(0, top - int(16 * space))
        b = (bottom + systems[i + 1][0]) // 2 if i + 1 < len(systems) \
            else min(height, bottom + int(12 * space))
        out.append((int(max(0, a - 2 * space)), int(min(height, b + 2 * space))))
    return out


# --- what we ask -------------------------------------------------------------

_NOTES = """Notes, per part, are tokens separated by spaces:
- pitch and octave as written in the staff (C4 = middle C, on the ledger line
  below the treble staff), notes struck together joined with "+", then ":" and
  the length in quarter notes: whole 4, half 2, dotted quarter 1.5, eighth .5,
  sixteenth .25, eighth triplet 1/3. A rest is r with its length: r:.5
- write a flat b, a sharp #, a natural sign n (En4). Repeat an accidental on
  every note it holds for in that bar. Notes changed by the key signature may
  be written with or without its sign.
- "~" after the length when the note is tied to the same pitch that follows:
  C4:.5~ . A slur between different pitches is not a tie.
- two voices in one staff are separated by " | "; every voice fills the whole
  bar by itself. Leave out grace notes.
- for a drum staff use kick, snare, rim, hat, openhat, ride, crash, tom1,
  tom2, tom3 instead of pitches.
- for guitar tab give the pitches the strings and frets make.
The lengths of every voice add up to exactly one bar."""

_WORDS = """"words": one list per verse, in the order printed. Such a list has one item for
every note of the singing part that is struck in this bar (not for rests, nor
for a note that is only held on by a tie): its syllable, with "-" at the end
when the word goes on, or "_" when the syllable before is carried on to this
note. [] when that verse has no words in this bar. Copy the words exactly.
When small notes give verse 2 its own rhythm in a bar, write the singing part
of that bar as two complete voices: verse 1 | verse 2. Otherwise the singing
part has one voice."""

_BARS = f"""{{"n": 1, "system": 1, "chords": [["Ab", 0]],
  "notes": {{"V": "r:2 r:.5 G4:.5 A4:1~", "R": "C4+E4:4", "L": "C3:4"}},
  "words": [["Hel-", "lo"], []]}}
"n" counts the bars on this page from 1; "system" is the line of music on the
page. "chords": the symbols printed above the staff with the beat on which they
stand, in quarter notes from the start of the bar.
{_NOTES}
{_WORDS}
Add to a bar only when printed there: "repeat_start": true, "repeat_end": true,
"ending": [1] (the numbers in the bracket), "section": "Chorus" (a rehearsal
mark or section name), "time": "2/4" (a new time signature), "key": "C major" (a
new key signature), "jump": "D.C." | "D.S." | "D.C. al Fine" | "D.S. al Fine" |
"D.C. al Coda" | "D.S. al Coda", "mark": ["segno" | "coda" | "to coda" | "fine"]."""

READ = f"""You copy printed or photographed music into data, exactly, like a music
engraver. You never guess, simplify or add. Look at every single notehead: which
line or space it sits on, its stem, flags, beam, dot, tie and accidental.
Return ONLY one JSON object:
{{"kind": "notation" | "chords" | "none",
 "title": "", "artist": "", "style": "the genre in two or three words",
 "language": "en", "bpm": 90, "bpm_printed": true,
 "key": "Ab major", "time_signature": "4/4", ...}}
Without a printed tempo give one that suits the song and "bpm_printed": false.
"language" is the language of the words. Use kind "none" with "reason" when this
is not readable music.

kind "notation" (staves with notes, or tab with rhythm) also has:
"parts": [{{"id": "V", "name": "Voice", "instrument": "voice", "transpose": 0}}]
one entry per staff, from top to bottom; the staves of one piano are separate
parts, both with instrument "piano". instrument is one of voice, piano, organ,
guitar, bass, strings, brass, woodwind, synth, drums. "transpose": semitones from
written to sounding pitch (guitar and bass staves -12, B flat trumpet -2, else 0;
tab 0).
"bars": [{_BARS}]

kind "chords" (words with chord symbols, no staves) also has:
"capo": 0, "beats_per_chord": null (only when the sheet shows it),
"sections": [{{"name": "Verse 1", "lines": [{{"text": "the words of one sung line",
  "chords": [["C", 0], ["Em", 3]]}}]}}]
Copy all words exactly and completely, also of repeated parts. Give for each chord
the number of the word it stands above, counted from 0 within that line; a chord
after the last word gets the number of words. A line the paper was too narrow for
is still one line: join it, and keep every chord on its own word. A line with only
chords has "text": "". Two columns are read one after the other."""

AGAIN = f"""You check a copy of printed music against the picture, and correct it. The
picture is an enlarged part of the page. Return ONLY {{"bars": [...]}} with the bars
you are asked for, complete, in this form:
{_BARS}"""


def _json(text: str) -> dict:
    try:
        data = llm._extract_json(text)
    except llm.LlmProviderError as e:
        raise ScoreVisionError(f"the AI gave no usable answer ({e})") from e
    return data


# --- the small notation ------------------------------------------------------

_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_SIGN = {"": None, "n": 0, "b": -1, "bb": -2, "#": 1, "##": 2, "x": 2}
_PITCH = re.compile(r"^([A-G])(bb|b|##|#|x|n)?(-?\d)$")
DRUMS = {"kick": 36, "snare": 38, "rim": 37, "hat": 42, "openhat": 46,
         "ride": 51, "crash": 49, "tom1": 50, "tom2": 47, "tom3": 45}
_FLATS, _SHARPS = "BEADGCF", "FCGDAEB"
_FIFTHS = {"C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
           "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7}


def key_signs(key: str) -> dict[str, int]:
    """"Ab major" -> {"B": -1, "E": -1, "A": -1, "D": -1}"""
    m = re.match(r"\s*([A-G][#b]?)\s*(.*)$", key or "")
    if not m:
        return {}
    minor = m[2].lower().startswith("m") and not m[2].lower().startswith("maj")
    fifths = _FIFTHS.get(m[1])
    if minor:
        relative = chords.transpose_key(f"{m[1]} major", 3).split()[0]
        fifths = {"D#": 6, "G#": 5, "A#": 7}.get(m[1], _FIFTHS.get(relative))
    if fifths is None:
        return {}
    return {letter: (1 if fifths > 0 else -1)
            for letter in (_SHARPS if fifths > 0 else _FLATS)[:abs(fifths)]}


def _length(text: str) -> float:
    if "/" in text:
        a, b = text.split("/")
        return float(a) / float(b)
    return float(text)


def parse_voice(text: str, signs: dict[str, int]) -> list[dict]:
    """[{"midis": [...], "names": [...], "beats": 1.0, "tie": False}]; raises
    ValueError at anything that is not in the notation. A name is (letter,
    octave, written with a sign): a tie decides what a bare letter is."""
    out = []
    for token in text.split():
        body, _, rest = token.partition(":")
        tie = rest.endswith("~") or body.endswith("~")
        beats = _length(rest.rstrip("~"))
        if not 0 < beats <= 32:
            raise ValueError(token)
        event = {"midis": [], "names": [], "beats": beats, "tie": tie}
        if body.lower() not in ("r", "rest"):
            for name in body.rstrip("~").split("+"):
                if name.lower() in DRUMS:
                    event["midis"].append(DRUMS[name.lower()])
                    event["names"].append((name.lower(), 0, True))
                    continue
                m = _PITCH.match(name)
                if not m:
                    raise ValueError(token)
                natural = (int(m[3]) + 1) * 12 + _PC[m[1]]
                sign = _SIGN[m[2] or ""]
                event["midis"].append(natural + (
                    signs.get(m[1], 0) if sign is None else sign))
                event["names"].append((m[1], int(m[3]), sign is not None))
        out.append(event)
    return out


def bar_beats(time_signature: str) -> float:
    try:
        a, b = (int(x) for x in time_signature.split("/"))
        return a * 4.0 / b
    except (ValueError, ZeroDivisionError):
        return 4.0


def voices_of(bar: dict, part_id: str) -> list[str]:
    text = str((bar.get("notes") or {}).get(part_id) or "")
    return [v.strip() for v in text.split("|") if v.strip()]


def bar_filled(bar: dict, part: dict) -> float:
    """How many beats of the bar are written out, rests included."""
    longest = 0.0
    for text in voices_of(bar, part["id"]):
        try:
            longest = max(longest, sum(
                e["beats"] for e in parse_voice(text, {})))
        except ValueError:
            pass
    return longest


def voice_part(reading: dict) -> dict | None:
    return next((p for p in reading.get("parts", [])
                 if p.get("instrument") == "voice"), None)


def play_through(reading: dict, part: dict, order: list[tuple[dict, int]]
                 ) -> list[list[dict]]:
    """The notes of a part for bars in the order they sound. Per bar a list of
    {midi, at, beats, voice, struck}; tied notes are one long note, struck
    where it began. `order` is [(bar, voice to take or -1 for all)]."""
    result: list[list[dict]] = []
    held: dict[int, dict] = {}            # pitch -> note that waits for more
    was_held: dict[tuple, int] = {}       # (letter, octave) -> its pitch
    for bar, only in order:
        signs, length = key_signs(bar["key"]), bar["beats"]
        voices = voices_of(bar, part["id"])
        if only >= 0 and voices:
            voices = [voices[min(only, len(voices) - 1)]]
        here: list[dict] = []
        now_held: dict[int, dict] = {}
        now_letters: dict[tuple, int] = {}
        for vi, text in enumerate(voices):
            at, mine, letters = 0.0, dict(held), dict(was_held)
            try:
                events = parse_voice(text, signs)
            except ValueError:
                continue
            for e in events:
                keep: dict[int, dict] = {}
                names: dict[tuple, int] = {}
                for midi, (letter, octave, signed) in zip(e["midis"],
                                                          e["names"]):
                    if not signed:                 # the tie carries its sign
                        midi = letters.get((letter, octave), midi)
                    note = mine.get(midi)
                    if note is not None and at < length:
                        note["beats"] += e["beats"]
                    else:
                        note = {"midi": midi, "at": at, "beats": e["beats"],
                                "voice": vi}
                        here.append(note)
                    if e["tie"]:
                        keep[midi] = note
                        names[(letter, octave)] = midi
                mine, letters = keep, names
                at += e["beats"]
                if at > length + 0.05:
                    break
            now_held.update(mine)
            now_letters.update(letters)
        held, was_held = now_held, now_letters
        result.append(sorted(here, key=lambda n: (n["at"], n["midi"])))
    return result


# --- does it add up? ---------------------------------------------------------

def _tidy(reading: dict) -> None:
    """Every bar knows its own key and length; lists are lists."""
    key = reading.get("key") or "C major"
    time = reading.get("time_signature") or "4/4"
    bars = [b for b in reading.get("bars") or [] if isinstance(b, dict)]
    for b in bars:
        key, time = b.get("key") or key, b.get("time") or time
        b["key"], b["beats"] = key, bar_beats(time)
        b["words"] = [w if isinstance(w, list) else str(w).split()
                      for w in b.get("words") or []]
        b["chords"] = [c for c in b.get("chords") or []
                       if isinstance(c, list) and len(c) == 2]
    reading["bars"] = bars
    _drop_held_words(reading)


def _drop_held_words(reading: dict) -> None:
    """A "_" for a note that is only held on by a tie counts for nothing."""
    singer, bars = voice_part(reading), reading["bars"]
    if singer is None:
        return
    for k in range(max((len(b["words"]) for b in bars), default=0)):
        struck = play_through(reading, singer, [(b, k) for b in bars])
        for bar, notes in zip(bars, struck):
            words = bar["words"][k] if k < len(bar["words"]) else []
            while len(words) > len(notes) and words[0] == "_":
                del words[0]
            if words and all(w == "_" for w in words) and not notes:
                words.clear()


def problems(reading: dict) -> dict[int, list[str]]:
    """What cannot be right, by index in reading["bars"]."""
    bars, found = reading["bars"], {}

    def say(i: int, text: str) -> None:
        found.setdefault(i, []).append(text)
    for i, bar in enumerate(bars):
        for part in reading.get("parts", []):
            for v, text in enumerate(voices_of(bar, part["id"])):
                try:
                    total = sum(e["beats"] for e in
                                parse_voice(text, key_signs(bar["key"])))
                except ValueError as e:
                    say(i, f"part {part['id']}: {e} is not a valid note")
                    continue
                edge = bar.get("repeat_end") or bar.get("repeat_start") \
                    or i in (0, len(bars) - 1)
                if total > bar["beats"] + 0.05 or (
                        total < bar["beats"] - 0.05 and not edge):
                    say(i, f"part {part['id']} voice {v + 1} has {total:g} "
                           f"beats, the bar has {bar['beats']:g}")
        for c in bar["chords"]:
            if chords.pitch_classes(c[0]) is None and \
                    not str(c[0]).upper().startswith("N"):
                say(i, f"chord {c[0]!r} is not a chord symbol")
    singer = voice_part(reading)
    if singer is not None:
        verses = max((len(b["words"]) for b in bars), default=0)
        for k in range(verses):
            struck = play_through(reading, singer, [(b, k) for b in bars])
            for i, bar in enumerate(bars):
                words = bar["words"][k] if k < len(bar["words"]) else []
                if words and len(words) != len(struck[i]):
                    say(i, f"verse {k + 1} has {len(words)} syllables for "
                           f"{len(struck[i])} struck notes in part "
                           f"{singer['id']}")
    for i in _off_chord(reading):
        say(i, "the notes do not fit the chord printed above them; look at "
               "the lines and accidentals again")
    return found


def _off_chord(reading: dict) -> list[int]:
    """Bars in which hardly a note belongs to the chord above it: usually a
    staff read one line too high, or the wrong clef."""
    bars, out = reading["bars"], []
    parts = [p for p in reading.get("parts", [])
             if p.get("instrument") not in ("drums", "voice")]
    if not parts:
        return []
    played = [play_through(reading, p, [(b, -1) for b in bars]) for p in parts]
    chord = None
    for i, bar in enumerate(bars):
        good = total = 0.0
        changes = sorted(((float(b), c) for c, b in bar["chords"]
                          if isinstance(b, (int, float))), key=lambda x: x[0])
        for part, notes in zip(parts, played):
            for n in notes[i]:
                sounding = chord
                for beat, symbol in changes:
                    if beat <= n["at"] + 0.01:
                        sounding = symbol
                pcs = chords.pitch_classes(sounding) if sounding else None
                if pcs:
                    pc = (n["midi"] + int(part.get("transpose") or 0)) % 12
                    low = chords.bass_note(sounding)
                    good += n["beats"] * (pc in pcs or pc == low)
                    total += n["beats"]
        if changes:
            chord = changes[-1][1]
        if total and good / total < 0.4:
            out.append(i)
    return out


def _same(reading: dict, a: dict, b: dict) -> bool:
    """Do two readings of a bar sound the same?"""
    def sounds(bar):
        out = []
        for part in reading.get("parts", []):
            notes = play_through(reading, part, [(bar, -1)])[0]
            out.append(sorted((n["midi"], round(n["at"], 2),
                               round(n["beats"], 2)) for n in notes))
        return out, [[re.sub(r"\W", "", str(w)).lower() for w in v]
                     for v in bar["words"] if v], \
            [(chords.pitch_classes(c[0]), c[1]) for c in bar["chords"]]
    return sounds(a) == sounds(b)


# --- reading -----------------------------------------------------------------

def _look(reader: llm.LlmProvider, instructions: str, question: str,
          images: list) -> dict:
    try:
        text = reader.look(instructions, question, [_png(i) for i in images])
    except llm.LlmProviderError as e:
        raise ScoreVisionError(str(e)) from e
    return _json(text)


def _plain(bar: dict) -> dict:
    return {k: v for k, v in bar.items() if k not in ("beats", "page")}


def _repair(reader, page, reading: dict, other: dict | None,
            tell) -> dict[int, list[str]]:
    """Read bars again that cannot be right or that two readings differ on."""
    bars = reading["bars"]
    wrong = problems(reading)
    doubt: dict[int, dict | None] = {i: None for i in wrong}
    if other is not None and len(other["bars"]) == len(bars):
        bad = problems(other)
        for i, (a, b) in enumerate(zip(bars, other["bars"])):
            if _same(reading, a, b):
                continue
            if i in wrong and i not in bad:
                bars[i] = b                # the other one does add up
                b = a
            doubt[i] = b
    elif other is not None:
        log.info("two readings differ in the number of bars: %d and %d",
                 len(bars), len(other["bars"]))
    systems = find_systems(page)
    for _ in range(REPAIR_ROUNDS):
        if not doubt:
            break
        tell("checking")
        by_line: dict[int, list[int]] = {}
        for i in sorted(doubt):
            by_line.setdefault(int(bars[i].get("system") or 0), []).append(i)
        fits = len(systems) == max(int(b.get("system") or 0) for b in bars)

        def ask(item: tuple[int, list[int]]) -> dict[int, dict]:
            line, todo = item
            first = min((i for i, b in enumerate(bars)
                         if b.get("system") == line), default=0)
            picture = page
            if fits and 1 <= line <= len(systems):
                top, bottom = systems[line - 1]
                picture = page.crop((0, top, page.width, bottom))
                k = min(2.0, 2600 / picture.width)
                picture = picture.resize((round(picture.width * k),
                                          round(picture.height * k)))
            lines = []
            for i in todo:
                where = f"Bar {bars[i].get('n', i + 1)}" + (
                    f" (number {i - first + 1} in this picture)"
                    if picture is not page else "")
                lines.append(f"{where}\nfirst copy: "
                             f"{json.dumps(_plain(bars[i]), ensure_ascii=False)}")
                if doubt[i] is not None:
                    lines.append("second copy: " + json.dumps(
                        _plain(doubt[i]), ensure_ascii=False))
                if wrong.get(i):
                    lines.append("wrong: " + "; ".join(wrong[i]))
            head = (f"Parts: {json.dumps(reading.get('parts', []))}. Key "
                    f"{bars[todo[0]]['key']}, bar length "
                    f"{bars[todo[0]]['beats']:g} quarter notes.\n")
            answer = _look(reader, AGAIN, head + "\n".join(lines), [picture])
            got = [b for b in answer.get("bars") or [] if isinstance(b, dict)]
            by_n = {b.get("n"): b for b in got}
            return {i: by_n[bars[i].get("n")] for i in todo
                    if bars[i].get("n") in by_n}

        with ThreadPoolExecutor(max_workers=3) as pool:
            for fixed in pool.map(ask, by_line.items()):
                for i, new in fixed.items():
                    old = bars[i]
                    bars[i] = {**{k: old[k] for k in ("system", "n")
                                  if k in old}, **new}
                    for k in ("key", "time"):      # not asked, so keep it
                        if k in old and k not in new:
                            bars[i][k] = old[k]
        _tidy(reading)
        wrong = problems(reading)
        doubt = {i: None for i in wrong}
    return wrong


def _read_page(reader, page, number: int, first: dict | None, twice: bool,
               tell) -> dict:
    question = "Copy this page."
    if first is not None:
        question = (
            f"This is page {number} of the same piece. Its parts are "
            f"{json.dumps(first.get('parts', []))}, key at the start "
            f"{first.get('key')}, time signature {first.get('time_signature')}"
            f"; use the same part ids. kind is \"{first['kind']}\".")
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(_look, reader, READ, question, [page])
                for _ in range(2 if twice else 1)]
        answers, error = [], None
        for job in jobs:
            try:
                answers.append(job.result())
            except ScoreVisionError as e:
                error = e
    if not answers:
        raise error or ScoreVisionError("the page could not be read")
    for a in answers:
        if first is not None:
            for k in ("key", "time_signature"):
                a[k] = a.get(k) or first.get(k)
            if a.get("kind") == "notation" and not a.get("parts"):
                a["parts"] = first["parts"]
        _tidy(a)
    if len(answers) == 2 and answers[1].get("kind") == "notation" and (
            answers[0].get("kind") != "notation"
            or len(problems(answers[1])) < len(problems(answers[0]))):
        answers.reverse()
    reading = answers[0]
    if reading.get("kind") == "notation":
        other = answers[1] if len(answers) == 2 \
            and answers[1].get("kind") == "notation" else None
        left = _repair(reader, page, reading, other, tell)
        reading["doubts"] = sorted(left)
    return reading


def _letters(text: str) -> list[str]:
    return re.findall(r"[a-zà-öø-ÿœ]+", text.lower().replace("'", "")
                      .replace("\u2019", ""))


def missing_words(reading: dict, printed: str) -> list[str]:
    """Words the PDF holds as text that did not arrive in the reading."""
    from collections import Counter
    read = Counter(w for s in reading.get("sections", [])
                   for line in s.get("lines", [])
                   for w in _letters(str(line.get("text", ""))))
    # only what is printed often enough to be a word of the song counts
    extra = Counter(_letters(printed)) - read
    names = set(_letters(" ".join(
        [str(reading.get(k, "")) for k in ("title", "artist")]
        + [str(s.get("name", "")) for s in reading.get("sections", [])]
        + ["page chords by difficulty beginner intermediate advanced tuning "
           "capo fret strumming pattern bpm key author verse chorus bridge "
           "intro outro"])))
    return [w for w in extra if len(w) > 2 and w not in names
            and chords.pitch_classes(w.capitalize()) is None]


def read_score(path: Path, tell=lambda *_a, **_k: None,
               fresh: bool = False) -> dict:
    """Everything that is on the paper, as data. Kept, so that making another
    song from the same sheet does not ask the AI again."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:24]
    folder = get_config().analysis_cache_dir / "scores"
    kept = folder / f"{digest}-{READER}.json"
    if kept.exists() and not fresh:
        try:
            return json.loads(kept.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    reader = _reader()
    pages, printed, count = load_pages(path)
    tell("reading", page=1, pages=len(pages))
    # words that are in the file as text need no second pair of eyes
    is_text = len(_letters(printed)) > 40 and not find_systems(pages[0])
    first = _read_page(reader, pages[0], 1, None, not is_text, tell)
    if first.get("kind") not in ("notation", "chords"):
        raise ScoreVisionError("no music could be read from this file"
                               + (f": {first['reason']}"
                                  if first.get("reason") else ""))
    rest = []
    if len(pages) > 1:
        tell("reading", page=2, pages=len(pages))
        with ThreadPoolExecutor(max_workers=3) as pool:
            rest = list(pool.map(
                lambda x: _read_page(reader, x[1], x[0], first, not is_text,
                                     tell), enumerate(pages[1:], 2)))
    reading, notes = first, []
    if first["kind"] == "notation":
        for page in rest:
            offset = len(reading["bars"])
            if page.get("kind") != "notation" or not page["bars"]:
                continue
            page["bars"][0].setdefault("time", page["time_signature"])
            reading["bars"] += page["bars"]
            reading["doubts"] += [offset + i for i in page.get("doubts", [])]
        for i, b in enumerate(reading["bars"]):
            b["n"] = i + 1
        _tidy(reading)
    else:
        for page in rest:
            for s in page.get("sections") or []:
                # a verse that runs on over the page
                if not s.get("name") and reading["sections"]:
                    reading["sections"][-1]["lines"] += s.get("lines") or []
                else:
                    reading["sections"].append(s)
        if is_text:
            lost = missing_words(reading, printed)
            if len(lost) > 2:
                tell("checking")
                again = _look(
                    reader, READ, "Copy all of these pages as one song. In an "
                    "earlier copy these words were missing: "
                    + ", ".join(lost[:40]), pages)
                if again.get("kind") == "chords" and \
                        len(missing_words(again, printed)) < len(lost):
                    reading = again
                    lost = missing_words(reading, printed)
            if lost:
                notes.append("words that may be missing: "
                             + ", ".join(lost[:12]))
    if count > len(pages):
        notes.append(f"only the first {len(pages)} of {count} pages were read")
    reading["notes"] = notes
    folder.mkdir(parents=True, exist_ok=True)
    kept.write_text(json.dumps(reading, ensure_ascii=False), encoding="utf-8")
    return reading
